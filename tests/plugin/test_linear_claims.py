"""Two isolated writers using the real claim size guard and Linear request bodies."""
from copy import deepcopy
import json
from pathlib import Path
import runpy
from threading import Barrier

import pytest

TOOL = Path(__file__).resolve().parents[2] / "tools" / "check-linear-claims.py"


@pytest.fixture
def probe(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    api = runpy.run_path(str(TOOL))
    engine = api["load_engine"]()
    monkeypatch.setattr(engine.LinearStore, "key", lambda self: "synthetic")
    issue = {"identifier": "GOO-1234", "id": "test-issue", "title": api["TITLE"],
             "team": {"id": "test-team", "key": "GOO"}, "project": {"id": api["PROJECT"]}}
    records = {}
    writes = []
    barrier = Barrier(2, timeout=5)
    change = {}
    failures = {}

    def request(req, timeout):
        data = json.loads(req.data)
        query, args = data["query"], data["variables"]
        if "issue(id:" in query:
            if failures.pop("retry_once", False):
                raise engine.LinearTransportError("Linear HTTP 429: private details")
            return {"issue": deepcopy(issue)}
        if "attachmentCreate" in query:
            barrier.wait()
            entry = args["in"]
            assert entry["issueId"] == issue["id"]
            assert entry["url"].startswith("https://example.invalid/")
            assert entry["url"] not in records
            node = {"id": entry["metadata"]["id"], "url": entry["url"],
                    "issue": {k: v for k, v in issue.items() if k != "title"},
                    "metadata": entry["metadata"]}
            records[node["url"]] = node
            writes.append(entry["metadata"])
            if failures.pop("unconfirmed", False):
                return {"attachmentCreate": {"success": False}}
            return {"attachmentCreate": {"success": True, "attachment": {"id": node["id"]}}}
        if "attachmentUpdate" in query:
            node, = (row for row in records.values() if row["id"] == args["i"])
            node["metadata"] = args["in"]["metadata"]
            writes.append(node["metadata"])
            return {"attachmentUpdate": {"success": True}}
        assert "attachmentsForURL" in query
        assert "issue{" in query and "url metadata" in query
        node = deepcopy(records[args["u"]])
        node.update(change)
        return {"attachmentsForURL": {"nodes": [node], "pageInfo": {"hasNextPage": False}}}

    monkeypatch.setattr(engine.LinearStore, "_request", staticmethod(request))
    return lambda: api["measure"](engine, "GOO-1234"), issue, writes, change, failures, engine, api


def test_two_workers_round_trip_claims_and_exclusive_fallback(probe):
    measure, _, writes, _, *_ = probe
    result = measure()
    assert len(writes) == 4
    assert len({doc["id"] for doc in writes}) == 2
    for doc in writes:
        if doc["files"].get("exclusive"):
            assert doc["files"] == {"exclusive": True}
        else:
            assert len(json.dumps(doc).encode()) == 14 * 1024
            assert len(doc["files"]["predicted"]) == len(doc["files"]["actual"]) == 40
    assert result["requests"] == 9
    assert result["read_retries"] == result["http_429"] == 0
    assert result["input_bytes"] == [14336, 14337]
    assert result["workers"] == 2
    assert "notes" not in json.dumps(result)


@pytest.mark.parametrize("field", ["title", "identifier", "team", "project", "id"])
def test_reject_non_test_issue_before_writing(probe, field):
    measure, issue, writes, _, *_ = probe
    issue[field] = None
    with pytest.raises(ValueError):
        measure()
    assert not writes


@pytest.mark.parametrize("field", ["id", "url", "issue", "metadata"])
def test_wrong_readback_never_permits_an_update(probe, field):
    measure, _, writes, change, *_ = probe
    change[field] = "wrong"
    with pytest.raises(ValueError):
        measure()
    assert len(writes) == 2 and all("predicted" in d["files"] for d in writes)


def test_transient_read_does_not_hide_a_rate_limit(probe):
    measure, _, writes, _, failures, *_ = probe
    failures["retry_once"] = True
    result = measure()
    assert len(writes) == 4
    assert result["requests"] == 10
    assert result["read_retries"] == result["http_429"] == 1
    assert "private details" not in json.dumps(result)


def test_one_uncertain_mutation_stops_both_workers_before_updates(probe):
    measure, _, writes, _, failures, engine, _ = probe
    failures["unconfirmed"] = True
    with pytest.raises(engine.StoreError, match="did not confirm"):
        measure()
    assert len(writes) == 2
    assert all("predicted" in doc["files"] for doc in writes)


def test_operator_error_does_not_print_provider_output(probe, capsys, monkeypatch):
    *_, engine, api = probe

    def unavailable(req, timeout):
        raise engine.StoreError("sensitive response with metadata")

    monkeypatch.setattr(engine.LinearStore, "_request", staticmethod(unavailable))
    with pytest.raises(SystemExit) as stopped:
        api["main"](engine, ["--write-test-issue", "GOO-1234"])
    assert stopped.value.code == 1
    output = capsys.readouterr()
    assert not output.out and "Check stopped" in output.err and "sensitive" not in output.err
