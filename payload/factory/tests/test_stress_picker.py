"""Picker stress tests using the bundled fake Linear store and bounded GitHub replies."""

import json
import subprocess
import time

import pytest
import test_factory

F, jobs = test_factory.F, test_factory.jobs

ISSUE = "GOO-1087"


def trace(**data):
    print("AUDIT", json.dumps(data, sort_keys=True), flush=True)


def row(i, claimed=False):
    return {
        "number": i,
        "body": ("Fixes " if claimed else "See follow-up ") + ISSUE,
        "title": "Update the docs",
        "headRefName": f"work/{i}",
    }


def pick(monkeypatch, capsys, gh, ids=(ISSUE,)):
    monkeypatch.setattr(F, "git", lambda *a, **kw: "")
    monkeypatch.setattr(F, "gh", gh)
    capsys.readouterr()
    F.cmd_claimable(list(ids))
    return json.loads(capsys.readouterr().out)


@pytest.mark.parametrize("position", [1, 49, 50, 51, 75])
def test_pr_search_boundary(jobs, monkeypatch, capsys, position):
    data = [row(i, claimed=(i == position)) for i in range(1, 76)]
    limits = []

    def search(*args, **kw):
        limit = int(args[args.index("--limit") + 1])
        limits.append(limit)
        return subprocess.CompletedProcess(args, 0, json.dumps(data[:limit]), "")

    got = pick(monkeypatch, capsys, search)
    trace(
        kind="claim-window",
        position=position,
        limits=limits,
        free=got["free"],
        taken=got["taken"],
        next=got["next"],
    )
    assert ISSUE not in got["free"], "A real claiming PR exists after the returned page"


@pytest.mark.parametrize(
    "shape",
    [
        "timeout",
        "bad-json",
        "no-hits",
        "rate-limited",
        "missing",
        "body-only",
        "number-only",
        "wrong-type",
        "null-title",
        "complete",
    ],
)
def test_pr_read_shapes(jobs, monkeypatch, capsys, shape):
    item = row(12)
    if shape == "missing":
        item.pop("headRefName")
    if shape == "number-only":
        item = {"number": 12}
    if shape == "body-only":
        item = {"number": 12, "body": "Just a follow-up"}
    if shape == "wrong-type":
        item["title"] = ["not a string"]
    if shape == "null-title":
        item["title"] = None

    def search(*args, **kw):
        if shape == "timeout":
            raise subprocess.TimeoutExpired(args, 30)
        if shape == "bad-json":
            return subprocess.CompletedProcess(args, 0, "[", "")
        if shape == "rate-limited":
            return subprocess.CompletedProcess(args, 1, "", "rate limit")
        return subprocess.CompletedProcess(args, 0, json.dumps([] if shape == "no-hits" else [item]), "")

    got = pick(monkeypatch, capsys, search)
    trace(kind="claim-shape", shape=shape, free=got["free"], next=got["next"])
    if shape in ("complete", "no-hits"):
        assert got["free"] == [ISSUE]
    else:
        assert ISSUE not in got["free"], "Incomplete search row incorrectly treated as an unclaimed issue"


def test_mixed_15_with_outages(jobs, monkeypatch, capsys):
    ids = [f"GOO-{i}" for i in range(1, 16)]

    def search(*args, **kw):
        iss = args[args.index("--search") + 1].strip('"')
        i = int(iss.split("-")[1])
        if i % 3 == 0:
            raise subprocess.TimeoutExpired(args, 30)
        return subprocess.CompletedProcess(
            args, 0, json.dumps([dict(row(i), title=iss)] if i % 3 == 1 else []), ""
        )

    got = pick(monkeypatch, capsys, search, ids)
    trace(
        kind="mixed-window", free=len(got["free"]), unchecked=len(got.get("unchecked", [])), next=got["next"]
    )
    assert got["free"] == ids[1::3]
    assert set(got["taken"]) == set(ids[::3] + ids[2::3])
    assert got["next"] == "continue"


def test_15_timeouts_cost(jobs, monkeypatch, capsys):
    deadlines = []
    monkeypatch.setattr(F.time, "monotonic", lambda: sum(deadlines))

    def fail(*args, **kw):
        deadlines.append(kw.get("timeout"))
        raise subprocess.TimeoutExpired(args, 30)

    got = pick(monkeypatch, capsys, fail, [f"GOO-{i}" for i in range(1, 16)])
    trace(
        kind="timeouts",
        process_count=len(deadlines),
        per_request=deadlines[0],
        modeled_seconds=sum(d or 0 for d in deadlines),
        next=got["next"],
    )
    assert not got["free"] and len(got["unchecked"]) == 15
    assert sum(deadlines) <= 60 and got["next"] == "retry_next_tick"


@pytest.mark.parametrize("size", [100, 1000, 5000])
def test_long_closing_list(jobs, size):
    body = "Fixes " + ", ".join(f"GOO-{10000 + i}" for i in range(size)) + ". See follow-up GOO-1087."
    t = time.monotonic()
    assert not F.body_closes_issue(body, ISSUE)
    assert F.body_closes_issue(body, f"GOO-{9999 + size}")
    trace(kind="closing-list", refs=size, ms_two_lookups=round(1000 * (time.monotonic() - t), 3))


def test_full_page_is_not_proof_of_no_claim(jobs, monkeypatch, capsys):
    def full(*args, **kw):
        limit = int(args[args.index("--limit") + 1])
        return subprocess.CompletedProcess(args, 0, json.dumps([row(i + 1) for i in range(limit)]), "")

    got = pick(monkeypatch, capsys, full)
    assert got["unchecked"] == [ISSUE] and got["next"] == "retry_next_tick"


def test_batch_deadline_preserves_verified_work(jobs, monkeypatch, capsys):
    clock = [0]
    deadlines = []
    monkeypatch.setattr(F.time, "monotonic", lambda: clock[0])

    def slow(*args, timeout, **kw):
        deadlines.append(timeout)
        if len(deadlines) == 1:
            clock[0] += 10
            return subprocess.CompletedProcess(args, 0, "[]", "")
        clock[0] += timeout
        raise subprocess.TimeoutExpired(args, timeout)

    ids = [f"GOO-{i}" for i in range(1, 16)]
    got = pick(monkeypatch, capsys, slow, ids)
    assert deadlines == [30, 30, 20] and clock[0] == 60
    assert got["free"] == ids[:1] and got["unchecked"] == ids[1:]
    assert got["next"] == "continue"
