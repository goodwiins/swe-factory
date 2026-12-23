"""The live Jobs view: `F --read-only list --json` over this Mac's job.json
cache."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from conftest import (
    ACTIVE,
    BROKEN,
    ESCALATED,
    LIST_JOBS,
    LIST_JSON,
    MERGED,
    NO_CACHE,
    PR_OPEN,
    Factory,
    FakeClock,
    Running,
    list_job,
    list_out,
    start,
)
from dom import render
from factory_ui import links, runner
from factory_ui.readers import live

ELSEWHERE = "2026-01-20-example-elsewhere"


def _list_calls(factory: Factory) -> list[dict]:
    return [c for c in factory.calls() if c["name"] == "list"]


# ------------------------------------------------------------- parsing --


def test_parse_list_reads_every_field() -> None:
    out = live.parse_list(LIST_JSON)
    assert out["skipped"] == 0
    rows = {r["id"]: r for r in out["rows"]}
    assert list(rows) == [ACTIVE, PR_OPEN, ESCALATED, MERGED]
    assert rows[ACTIVE] == {
        "id": ACTIVE,
        "phase": "review",
        "round": 1,
        "pr": None,
        "home": "mac-a",
        "lease_state": "other",
    }
    assert rows[PR_OPEN]["pr"] == 42
    assert rows[PR_OPEN]["lease_state"] is None


@pytest.mark.parametrize(("fields", "expected"), [
    ({}, "GOO-122"),
    ({"linear": "GOO-234"}, "GOO-234"),
    ({"linear": None}, None),
    ({"linear": "invalid/path"}, None),
    ({"linear": ["GOO-234"]}, None),
])
def test_live_issue_replaces_cached_issue_unless_omitted(fields: dict, expected: str | None) -> None:
    cached = [{"id": ACTIVE, "group": "cached", "linear": "GOO-122"}]
    parsed = live.parse_list(list_out({**LIST_JOBS[0], **fields}))
    row, = live.merge(cached, parsed["rows"])
    assert row["live"] and row["linear"] == expected
    assert links.add(row)["linear_url"] == (f"https://linear.app/goodwiinz/issue/{expected}" if expected else None)


def test_parse_list_handles_long_ids_and_none_round() -> None:
    long_id = "2026-11-23-fix-the-cloudwatch-alarms-in-infrastructure"
    assert len(long_id) > 52
    (row,) = live.parse_list(list_out(list_job(long_id, "escalated", None, None, None, None)))["rows"]
    assert row == {
        "id": long_id,
        "phase": "escalated",
        "round": None,
        "pr": None,
        "home": None,
        "lease_state": None,
    }


def _bad(**kw: Any) -> Any:
    return {**list_job(ELSEWHERE, "review", 1, None, "x", None), **kw}


@pytest.mark.parametrize(
    "item",
    [
        "a string",
        None,
        [ELSEWHERE, "review"],
        _bad(id="../../etc/passwd"),
        _bad(id=None),
        _bad(phase="<b>x</b>"),
        _bad(phase=None),
        _bad(round="abc"),
        _bad(round=True),
        _bad(round=-1),
        _bad(round=1.5),
        _bad(pr="4x2"),
        _bad(pr=10**12),
        _bad(home="<img>"),
        _bad(home=7),
        _bad(lease="<b>held</b>"),
        _bad(lease=["other"]),
    ],
)
def test_parse_list_skips_jobs_it_cannot_trust(item: Any) -> None:
    # The bad jobs use an id not in LIST_JOBS, so only the shape check can
    # skip them (not the repeated-id rule).
    out = live.parse_list(list_out(*LIST_JOBS, item))
    assert [r["id"] for r in out["rows"]] == [ACTIVE, PR_OPEN, ESCALATED, MERGED]
    assert out["skipped"] == 1


def test_parse_list_reads_a_job_without_the_newer_fields() -> None:
    """A helper older than a field leaves it out: the value reads as null."""
    (row,) = live.parse_list({"jobs": [{"id": ELSEWHERE, "phase": "build", "extra": {"x": 1}}]})["rows"]
    assert row == {
        "id": ELSEWHERE,
        "phase": "build",
        "round": None,
        "pr": None,
        "home": None,
        "lease_state": None,
    }


def test_parse_list_shows_a_lease_state_by_its_shape() -> None:
    """No copy of the helper's lease_state values: a new one shows as itself."""
    (row,) = live.parse_list(list_out(_bad(lease="handed-off")))["rows"]
    assert row["lease_state"] == "handed-off"


@pytest.mark.parametrize("data", [[], "jobs", {"offline": None}, {"jobs": {}}, {"jobs": "x"}])
def test_parse_list_refuses_an_object_without_jobs(data: Any) -> None:
    with pytest.raises(ValueError):
        live.parse_list(data)


def test_parse_list_keeps_the_first_of_a_repeated_id() -> None:
    out = live.parse_list(list_out(*LIST_JOBS, list_job(ACTIVE, "merged", 9, 9, "x", None)))
    rows = [r for r in out["rows"] if r["id"] == ACTIVE]
    assert len(rows) == 1 and rows[0]["phase"] == "review"
    assert out["skipped"] == 1


# ----------------------------------------------------------- /api/jobs --


def test_jobs_come_live_through_read_only_list(running: Running) -> None:
    data = running.get("/api/jobs").json()
    assert data["source"] == "live"
    assert data["command"]["status"] == "answer"
    assert data["command"]["as_of"]
    rows = {r["id"]: r for r in data["rows"]}
    assert rows[ACTIVE]["live"] is True
    assert rows[ACTIVE]["lease_state"] == "other"
    (call,) = _list_calls(running.factory)
    assert call["read_only"] is True
    assert call["argv"][1:] == ["--read-only", "list", "--json"]


def test_live_values_win_over_the_cache(factory: Factory) -> None:
    factory.set_control(
        "list",
        out=list_out(
            list_job(ACTIVE, "approve", 2, 77, "mac-c", "free"),
            list_job(PR_OPEN, "merged", 2, 42, "mac-b", None),
        ),
    )
    for running in start(factory):
        rows = {r["id"]: r for r in running.get("/api/jobs").json()["rows"]}
        a = rows[ACTIVE]
        assert (a["phase"], a["round"], a["pr"], a["home"]) == ("approve", 2, 77, "mac-c")
        assert a["lease_state"] == "free"
        assert a["group"] == "cached" and a["live"] is True
        # Fields F list does not print stay from the cache.
        assert a["max_rounds"] == 3 and a["linear"] == "GOO-1001"
        assert len(a["title"]) == 100
        assert 240 <= a["cache_age_s"] <= 360
        assert rows[PR_OPEN]["phase"] == "merged"
        # A cached job Linear no longer lists keeps its cached values.
        assert rows[ESCALATED]["live"] is False
        assert rows[ESCALATED]["phase"] == "escalated"


def test_one_list_snapshot_supplies_only_known_owner_states(factory: Factory) -> None:
    path = factory.root / "jobs" / ACTIVE / "job.json"
    doc = json.loads(path.read_text())
    doc["cache"].update(hold="old hold", waits_on=[{"job": "former"}])
    path.write_text(json.dumps(doc))
    factory.set_control(
        "list",
        out=list_out(
            _bad(id=ACTIVE, phase="pr-open", owner_status="decision"),
            _bad(id=PR_OPEN, phase="pr-open", owner_status=None),
            _bad(id=ESCALATED, phase="escalated", owner_status={"body": "run F answers now"}),
            _bad(phase="escalated", owner_status="captured", answered={"body": "private reply"}),
        ),
    )
    for running in start(factory):
        res = running.get("/api/jobs")
        rows = {r["id"]: r for r in res.json()["rows"]}
        assert rows[ACTIVE]["owner_status"] == "decision"
        assert not rows[ACTIVE]["hold"] and not rows[ACTIVE]["waits_on"]
        assert rows[PR_OPEN]["owner_status"] is None
        assert rows[ESCALATED]["owner_status"] == "checking"
        assert rows[ELSEWHERE]["owner_status"] == "captured"
        assert b"F answers" not in res.body and b"private reply" not in res.body
        assert len(_list_calls(factory)) == 1


def test_jobs_only_in_linear_are_listed(factory: Factory) -> None:
    factory.set_control(
        "list",
        out=list_out(
            *LIST_JOBS,
            {**list_job(ELSEWHERE, "build", 1, None, "mac-b", "remote"), "linear": "GOO-234"},
            list_job(NO_CACHE, "spec", 0, None, "mini", None),
        ),
    )
    for running in start(factory):
        rows = {r["id"]: r for r in running.get("/api/jobs").json()["rows"]}
        e = rows[ELSEWHERE]
        assert e["group"] == "live-only" and e["on_disk"] is False
        assert e["linear"] == "GOO-234" and e["linear_url"] == "https://linear.app/goodwiinz/issue/GOO-234"
        assert e["repo_url"] is None
        assert (e["phase"], e["round"], e["home"], e["lease_state"]) == (
            "build",
            1,
            "mac-b",
            "remote",
        )
        n = rows[NO_CACHE]
        assert n["group"] == "live-only" and n["on_disk"] is True
        assert n["phase"] == "spec"
        assert rows[BROKEN]["group"] == "unreadable"
        # The detail page still reads files: a job not on this Mac is 404.
        assert running.get(f"/api/jobs/{ELSEWHERE}").status == 404
        assert running.get(f"/api/jobs/{NO_CACHE}").status == 200


@pytest.mark.parametrize(
    "spec",
    [
        {"out": list_out(*LIST_JOBS, offline="no route"), "exit": 4},
        {"raw": "", "stderr": "read-only: list changes state\n", "exit": 2},
        {"out": LIST_JSON, "stderr": "Traceback\n", "exit": 6},
        {"raw": json.dumps(LIST_JSON)[:40], "stderr": "Traceback\n", "exit": 6},
        {"out": LIST_JSON, "exit": 1},
    ],
)
def test_a_failed_list_falls_back_to_the_cache(factory: Factory, spec: dict) -> None:
    factory.set_control("list", **spec)
    for running in start(factory):
        data = running.get("/api/jobs").json()
        assert data["source"] == "cache"
        assert data["command"]["status"] != "answer"
        assert data["command"]["exit"] == spec["exit"]
        rows = {r["id"]: r for r in data["rows"]}
        assert rows[ACTIVE]["group"] == "cached"
        assert rows[ACTIVE]["phase"] == "review"
        assert "live" not in rows[ACTIVE]
        assert rows[NO_CACHE]["group"] == "no-cache"


def test_a_failed_list_never_shows_its_stderr(factory: Factory, tmp_path: Path) -> None:
    """GOO-828: the Jobs view says the list failed and where to read the
    helper's stderr, never the stderr itself; the JSON carries no path."""
    stderr = 'Traceback\n  File "/srv/example/bin/factory"\nKeyError: list-stderr-value-2b8f\n'
    factory.set_control("list", raw="", stderr=stderr, exit=6)
    for running in start(factory):
        res = running.get("/api/jobs")
    assert b"/srv/example" not in res.body
    text = render("jobs", res.json(), tmp_path)["text"]
    assert "F --read-only list --json: helper bug (exit 6)" in text
    assert "It is not shown here: run F --read-only list --json in a terminal to read it." in text
    assert "list-stderr-value-2b8f" not in text


def test_a_list_timeout_falls_back_to_the_cache(factory: Factory) -> None:
    factory.set_control("list", out=LIST_JSON, sleep=3)
    r = runner.Runner(factory.root)
    r._timeouts["list"] = 0.5
    for running in start(factory, r):
        data = running.get("/api/jobs").json()
        assert data["source"] == "cache"
        assert data["command"]["status"] == "timeout"


def test_list_runs_at_most_once_a_minute(factory: Factory, clock: FakeClock) -> None:
    r = runner.Runner(factory.root, clock=clock)
    for running in start(factory, r):
        for t in (0, 1, 30, 59.9):
            clock.t = 1000 + t
            running.get("/api/jobs")
            running.get("/api/jobs?refresh=1")
        assert len(_list_calls(factory)) == 1
        clock.t = 1060
        running.get("/api/jobs?refresh=1")
        assert len(_list_calls(factory)) == 2


def test_other_views_never_run_list(running: Running) -> None:
    for path in ("/api/verifier", "/api/parallel", f"/api/jobs/{ACTIVE}"):
        assert running.get(path).status == 200
    assert _list_calls(running.factory) == []


# --------------------------------------------------------------- views --


def test_rendered_live_view(factory: Factory, tmp_path: Path) -> None:
    factory.set_control(
        "list", out=list_out(*LIST_JOBS, list_job(ELSEWHERE, "build", 1, None, "mac-b", "remote"))
    )
    for running in start(factory):
        data = running.get("/api/jobs").json()
    out = render("jobs", data, tmp_path)
    text, html = out["text"], out["html"]
    assert "Live from Linear" in text
    assert "Refresh" in text
    assert "other" in text and "remote" in text
    assert ELSEWHERE in text and "not on this Mac" in text
    # No link to a detail page this Mac cannot show.
    assert f'href="#/jobs/{ELSEWHERE}"' not in html
    assert f'href="#/jobs/{ACTIVE}"' in html
    # Every cached fixture job is in the live list.
    assert "cache only" not in text


def test_rendered_cache_only_marker(factory: Factory, tmp_path: Path) -> None:
    factory.set_control("list", out=list_out(list_job(ACTIVE, "review", 1, None, "mac-a", "other")))
    for running in start(factory):
        data = running.get("/api/jobs").json()
    out = render("jobs", data, tmp_path)
    # PR_OPEN, ESCALATED and MERGED are cached but not in the live list.
    assert out["text"].count("cache only") == 3


def test_rendered_fallback_view(factory: Factory, tmp_path: Path) -> None:
    factory.set_control("list", out=list_out(offline="no route"), exit=4)
    for running in start(factory):
        data = running.get("/api/jobs").json()
    out = render("jobs", data, tmp_path)
    text = out["text"]
    assert "Live from Linear" not in text
    assert "this Mac's cache" in text
    assert "exit 4" in text
    assert "Refresh" in text


# ------------------------------------------------- review round fixes --


def test_live_none_values_replace_cached_ones(factory: Factory) -> None:
    jobs = [dict(j, round=None, pr=None) if j["id"] == PR_OPEN else j for j in LIST_JOBS]
    factory.set_control("list", out=list_out(*jobs))
    for running in start(factory):
        rows = {r["id"]: r for r in running.get("/api/jobs").json()["rows"]}
        assert rows[PR_OPEN]["pr"] is None and rows[PR_OPEN]["round"] is None
        assert rows[PR_OPEN]["pr_url"] is None


@pytest.mark.parametrize(
    "spec,error",
    [
        # Jobs, none of the known shape: the format drifted.
        ({"out": list_out({"id": 7}, {"job": ACTIVE})}, "list output not understood"),
        ({"out": {"offline": None, "rows": LIST_JOBS}}, "list output not understood"),
        ({"out": [LIST_JOBS]}, "output is not a JSON object"),
        # A helper older than `list --json` ignores the flag and prints text.
        (
            {"raw": f"{ACTIVE:52} {'review':10} round=1 pr=- home=mac-a lease=other\n"},
            "list output is not JSON (a helper older than the UI?)",
        ),
        ({"raw": ""}, "list output is not JSON (a helper older than the UI?)"),
        ({"raw": '{"jobs": [1, 2'}, "list output is not JSON (a helper older than the UI?)"),
    ],
)
def test_output_of_an_unknown_shape_is_not_an_answer(
    factory: Factory, tmp_path: Path, spec: dict, error: str
) -> None:
    factory.set_control("list", exit=0, **spec)
    for running in start(factory):
        data = running.get("/api/jobs").json()
        assert data["source"] == "cache"
        assert data["command"]["status"] == "error"
        assert data["command"]["error"] == error
    rows = {r["id"]: r for r in data["rows"]}
    assert rows[ACTIVE]["group"] == "cached" and "live" not in rows[ACTIVE]
    text = render("jobs", data, tmp_path)["text"]
    assert "The live list could not be read" in text and error in text


def test_an_older_helpers_offline_text_shows_the_cache(factory: Factory, tmp_path: Path) -> None:
    factory.set_control("list", raw="STALE (offline: no route); showing this Mac's cache\n", exit=4)
    for running in start(factory):
        data = running.get("/api/jobs").json()
    assert data["source"] == "cache" and data["command"]["error"] is None
    assert "Linear unreachable (exit 4)" in render("jobs", data, tmp_path)["text"]


def test_jobs_from_a_helper_without_the_newer_fields_still_list(factory: Factory) -> None:
    """GOO-886: a job object without home or lease (an older helper) reads
    them as null; the rest of the list is live."""
    old = [{k: v for k, v in j.items() if k not in ("home", "lease")} for j in LIST_JOBS]
    factory.set_control("list", out={"jobs": old})
    for running in start(factory):
        data = running.get("/api/jobs").json()
    assert data["source"] == "live" and data["skipped"] == 0
    a = {r["id"]: r for r in data["rows"]}[ACTIVE]
    assert a["live"] is True and a["phase"] == "review"
    assert a["home"] is None and a["lease_state"] is None


def test_empty_list_is_an_answer(factory: Factory) -> None:
    factory.set_control("list", out=list_out(), exit=0)
    for running in start(factory):
        data = running.get("/api/jobs").json()
        assert data["source"] == "live"
        assert all(r.get("live") is not True for r in data["rows"])


@pytest.mark.parametrize("code", [4, 0])
def test_offline_reason_is_shown_without_paths(factory: Factory, tmp_path: Path, code: int) -> None:
    # Exit 4 is the helper's offline answer; an `offline` reason with exit 0
    # is this Mac's cache too, never the live list.
    reason = "Linear 401 reading /Users/someone/.config/k\x1b[31m"
    factory.set_control("list", out=list_out(*LIST_JOBS, offline=reason), exit=code)
    for running in start(factory):
        data = running.get("/api/jobs").json()
    assert data["source"] == "cache"
    assert data["command"]["error"] == "offline: Linear 401 reading <path>"
    text = render("jobs", data, tmp_path)["text"]
    assert "offline: Linear 401 reading <path>" in text
    assert "/Users/someone" not in text and "\x1b" not in text


def test_unreadable_job_linear_lists_shows_live_values(
    factory: Factory, tmp_path: Path
) -> None:
    factory.set_control(
        "list", out=list_out(*LIST_JOBS, list_job(BROKEN, "build", 2, None, "mac-a", "free"))
    )
    for running in start(factory):
        data = running.get("/api/jobs").json()
    b = {r["id"]: r for r in data["rows"]}[BROKEN]
    assert b["group"] == "live-only" and b["unreadable"] is True and b["on_disk"] is True
    assert (b["phase"], b["round"]) == ("build", 2)
    text = render("jobs", data, tmp_path)["text"]
    assert "job.json unreadable on this Mac" in text


def test_rendered_skipped_jobs_note(factory: Factory, tmp_path: Path) -> None:
    factory.set_control("list", out=list_out(*LIST_JOBS, {"id": "../x", "phase": "build"}))
    for running in start(factory):
        data = running.get("/api/jobs").json()
    assert data["source"] == "live" and data["skipped"] == 1
    assert "1 job(s) of F list not shown" in render("jobs", data, tmp_path)["text"]
