"""The Claude Code sessions a job page links to (readers/sessions.py)."""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest
from factory_ui.readers import jobs, sessions

FULL_A = "1079d46b-127c-4acf-9665-385db15bf2c5"
FULL_B = "ba6a8460-0000-4000-8000-000000000001"
RC_A = "session_012ogwfWLgdmySPzzL6tEnqQ"
RC_B = "session_01BBBBBBBBBBBBBBBBBBBBBB"
JOB = "2026-11-30-daily-brief-comments-and-docs-from"


@pytest.fixture
def root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setattr(sessions, "_cache", {})
    r = tmp_path / "factory"
    (r / "jobs" / JOB).mkdir(parents=True)
    (tmp_path / "sessions").mkdir()
    return r


def live(root: Path, pid: int, sid: str, rc: str | None) -> None:
    meta = {"pid": pid, "sessionId": sid}
    if rc is not None:
        meta["bridgeSessionId"] = rc
    (root.parent / "sessions" / f"{pid}.json").write_text(json.dumps(meta))


def test_recorded_sessions_link_newest_first_and_never_show_a_full_id(root: Path) -> None:
    cache = {"sessions": [
        {"session": FULL_A, "host": "mini", "since": 100, "rc": RC_A},
        {"session": FULL_B, "host": "mbp", "since": 200},
    ]}
    out = sessions.for_job(root, JOB, cache, now=1000)
    assert [(s["short"], s["host"], s["url"]) for s in out] == [
        ("ba6a8460", "mbp", None), ("1079d46b", "mini", "https://claude.ai/code/" + RC_A)]
    assert FULL_A not in json.dumps(out) and FULL_B not in json.dumps(out)


def test_a_running_session_supplies_the_link_the_record_lacks(root: Path) -> None:
    live(root, 70731, FULL_B, RC_B)
    live(root, 70732, FULL_A, "https://evil.example/x")  # not a session_ id
    (root.parent / "sessions" / "70731.abc.key").write_text("never read")
    cache = {"sessions": [{"session": FULL_A}, {"session": FULL_B}]}
    out = sessions.for_job(root, JOB, cache, now=1000)
    assert [s["url"] for s in out] == ["https://claude.ai/code/" + RC_B, None]


def test_a_symlinked_session_file_is_not_followed(root: Path, tmp_path: Path) -> None:
    other = tmp_path / "elsewhere.json"
    other.write_text(json.dumps({"sessionId": FULL_A, "bridgeSessionId": RC_A}))
    os.symlink(other, root.parent / "sessions" / "123.json")
    out = sessions.for_job(root, JOB, {"sessions": [{"session": FULL_A}]}, now=1000)
    assert out[0]["url"] is None


def test_the_lease_holder_stands_in_for_a_job_without_records(root: Path) -> None:
    live(root, 1, FULL_A, RC_A)
    cache = {"lease": {"session": FULL_A, "host": "mini", "since": 5}}
    out = sessions.for_job(root, JOB, cache, now=1000)
    assert out == [{"short": "1079d46b", "host": "mini", "since": 5,
                    "url": "https://claude.ai/code/" + RC_A, "source": "lease"}]


def test_the_parallel_log_is_the_last_resort(root: Path) -> None:
    (root / "parallel-log.jsonl").write_text("\n".join([
        json.dumps({"kind": "claim", "job": JOB, "sid": "1079d46b"}),
        json.dumps({"kind": "claim", "job": "other", "sid": "ba6a8460"}),
        "not json",
        json.dumps({"kind": "wake", "job": JOB, "sid": "1079d46b"}),
    ]) + "\n")
    live(root, 1, FULL_A, RC_A)
    out = sessions.for_job(root, JOB, {}, now=1000)
    assert [(s["short"], s["url"], s["source"]) for s in out] == [
        ("1079", "https://claude.ai/code/" + RC_A, "parallel-log")]
    # Two running sessions share the prefix: no link rather than a guess.
    live(root, 2, FULL_A[:8] + "-ffff-4000-8000-000000000000", RC_B)
    sessions._cache.clear()
    assert sessions.for_job(root, JOB, {}, now=1000)[0]["url"] is None


def test_no_sessions_at_all(root: Path) -> None:
    assert sessions.for_job(root, JOB, {"sessions": "odd", "lease": None}, now=1) == []


def test_job_detail_carries_the_links_and_hides_full_ids(root: Path) -> None:
    doc = {"id": JOB, "cache": {"id": JOB, "phase": "pr-open", "round": 1, "sessions": [
        {"session": FULL_A, "host": "mini", "since": 1, "rc": RC_A}]}, "cache_at": 1}
    (root / "jobs" / JOB / "job.json").write_text(json.dumps(doc))
    detail = jobs.job_detail(root, JOB, now=1000)
    assert detail["row"]["sessions"][0]["url"] == "https://claude.ai/code/" + RC_A
    assert detail["summary"]["cache"]["sessions"][0]["session"] == "1079d46b"
    assert FULL_A not in json.dumps(detail)
