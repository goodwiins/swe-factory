"""The Claude Code sessions a job page links to (readers/sessions.py)."""

from __future__ import annotations

import hashlib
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


def logged(sid: str) -> str:
    """The id the helper writes in the parallel log for the session `sid`."""
    return hashlib.sha1(sid.encode()).hexdigest()[:8]


def transcript(root: Path, sid: str, bridge: str | None, project: str = "-Users-x-repo",
               owner: str | None = None, pad: int = 0) -> Path:
    """A Claude Code transcript as `projects/<project>/<sid>.jsonl`."""
    folder = root.parent / "projects" / project
    folder.mkdir(parents=True, exist_ok=True)
    lines = [json.dumps({"type": "user", "sessionId": sid, "message": "x" * pad})]
    if bridge is not None:
        lines.append(json.dumps({"type": "bridge-session", "sessionId": owner or sid,
                                 "bridgeSessionId": bridge, "ownerAccountUuid": "never-shown"}))
    lines.append(json.dumps({"type": "assistant", "sessionId": sid}))
    path = folder / f"{sid}.jsonl"
    path.write_text("\n".join(lines) + "\n")
    return path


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


def test_codex_lease_shows_short_thread_id(root: Path) -> None:
    row, = sessions.for_job(root, JOB, {"lease": {"session": "codex-" + FULL_A}})
    assert (row["short"], row["url"], row["why"]) == (FULL_A[:8], None, "codex")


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
                    "url": "https://claude.ai/code/" + RC_A, "source": "lease", "why": None}]


def write_log(root: Path, *sids: str) -> None:
    (root / "parallel-log.jsonl").write_text(
        "".join(json.dumps({"kind": "claim", "job": JOB, "sid": s}) + "\n" for s in sids))


def test_the_parallel_log_is_the_last_resort(root: Path) -> None:
    # The log's `sid` is the first 8 hex characters of sha1(session id), not
    # the start of the id.
    (root / "parallel-log.jsonl").write_text("\n".join([
        json.dumps({"kind": "claim", "job": JOB, "sid": logged(FULL_A)}),
        json.dumps({"kind": "claim", "job": "other", "sid": logged(FULL_B)}),
        "not json",
        json.dumps({"kind": "wake", "job": JOB, "sid": logged(FULL_A)}),
    ]) + "\n")
    live(root, 1, FULL_A, RC_A)
    out = sessions.for_job(root, JOB, {}, now=1000)
    # The whole 8-character log id is shown: it is a hash, no part of the id.
    assert [(s["short"], s["url"], s["source"], s["why"]) for s in out] == [
        (logged(FULL_A), "https://claude.ai/code/" + RC_A, "parallel-log", None)]
    assert FULL_A not in json.dumps(out) and FULL_A[:8] not in json.dumps(out)


def test_a_log_id_that_only_starts_a_session_id_is_no_match(root: Path) -> None:
    write_log(root, FULL_A[:8])
    live(root, 1, FULL_A, RC_A)
    out = sessions.for_job(root, JOB, {}, now=1000)
    assert [(s["short"], s["url"], s["why"]) for s in out] == [(FULL_A[:8], None, "unmatched")]


def test_two_sessions_with_the_same_log_id_get_no_link(root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sessions, "log_id", lambda sid: "abcdef01")
    write_log(root, "abcdef01")
    live(root, 1, FULL_A, RC_A)
    transcript(root, FULL_B, "cse_" + RC_B[len("session_"):])
    out = sessions.for_job(root, JOB, {}, now=1000)
    assert [(s["url"], s["why"]) for s in out] == [(None, "ambiguous")]


def test_an_ended_session_is_linked_from_its_transcript(root: Path) -> None:
    write_log(root, logged(FULL_B))
    transcript(root, FULL_B, "cse_" + RC_B[len("session_"):])
    out = sessions.for_job(root, JOB, {}, now=1000)
    assert out == [{"short": logged(FULL_B), "host": None, "since": None,
                    "url": "https://claude.ai/code/" + RC_B, "source": "parallel-log", "why": None}]
    assert "never-shown" not in json.dumps(out)
    # A recorded session with no `rc` and no running process is found the same way.
    out = sessions.for_job(root, JOB, {"sessions": [{"session": FULL_B}]}, now=1000)
    assert [(s["short"], s["url"], s["why"]) for s in out] == [
        ("ba6a8460", "https://claude.ai/code/" + RC_B, None)]


def test_the_last_remote_control_id_of_a_transcript_wins(root: Path) -> None:
    path = transcript(root, FULL_B, "cse_01OLDOLDOLDOLDOLD")
    with path.open("a") as fh:
        fh.write(json.dumps({"type": "bridge-session", "sessionId": FULL_B,
                             "bridgeSessionId": RC_B}) + "\n")
    out = sessions.for_job(root, JOB, {"sessions": [{"session": FULL_B}]}, now=1000)
    assert out[0]["url"] == "https://claude.ai/code/" + RC_B


@pytest.mark.parametrize("bridge, owner", [
    (None, None),                              # Remote Control never on
    ("https://evil.example/x", None),          # not an id
    ("cse_short", None),                       # fails RC_ID
    ("cse_01BBBBBBBBBBBBBBBBBBBBBB", FULL_A),  # a row of another session
])
def test_a_transcript_without_a_valid_id_gives_no_link(root: Path, bridge, owner) -> None:
    transcript(root, FULL_B, bridge, owner=owner)
    out = sessions.for_job(root, JOB, {"sessions": [{"session": FULL_B}]}, now=1000)
    assert (out[0]["url"], out[0]["why"]) == (None, "ended")


def test_a_quoted_bridge_row_inside_a_message_is_not_an_id(root: Path) -> None:
    folder = root.parent / "projects" / "p"
    folder.mkdir(parents=True)
    quoted = json.dumps({"type": "bridge-session", "sessionId": FULL_B, "bridgeSessionId": RC_B})
    (folder / f"{FULL_B}.jsonl").write_text(
        json.dumps({"type": "user", "sessionId": FULL_B, "message": quoted}) + "\n")
    out = sessions.for_job(root, JOB, {"sessions": [{"session": FULL_B}]}, now=1000)
    assert out[0]["url"] is None


def test_a_running_session_with_remote_control_off_says_so(root: Path) -> None:
    live(root, 7, FULL_B, None)
    transcript(root, FULL_B, "cse_" + RC_B[len("session_"):])  # an older, closed bridge
    out = sessions.for_job(root, JOB, {"sessions": [{"session": FULL_B}]}, now=1000)
    assert (out[0]["url"], out[0]["why"]) == (None, "rc-off")


def test_a_symlinked_transcript_or_project_folder_is_not_followed(root: Path, tmp_path: Path) -> None:
    real = transcript(root, FULL_B, RC_B, project="real")
    outside = tmp_path / "outside"
    real.rename(tmp_path / "moved.jsonl")
    os.symlink(tmp_path / "moved.jsonl", real)
    outside.mkdir()
    (outside / f"{FULL_A}.jsonl").write_text(json.dumps(
        {"type": "bridge-session", "sessionId": FULL_A, "bridgeSessionId": RC_A}) + "\n")
    os.symlink(outside, root.parent / "projects" / "linked")
    out = sessions.for_job(root, JOB, {"sessions": [{"session": FULL_A}, {"session": FULL_B}]}, now=1000)
    assert [s["url"] for s in out] == [None, None]


def test_only_the_tail_of_a_large_transcript_is_read(root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from factory_ui import paths
    monkeypatch.setattr(paths, "READ_CAP", 4096)
    # The bridge row sits before 20 kB of later rows: outside the tail read.
    path = transcript(root, FULL_B, RC_B)
    with path.open("a") as fh:
        fh.write(json.dumps({"type": "user", "message": "x" * 20000}) + "\n")
    out = sessions.for_job(root, JOB, {"sessions": [{"session": FULL_B}]}, now=1000)
    assert out[0]["url"] is None
    with path.open("a") as fh:
        fh.write(json.dumps({"type": "bridge-session", "sessionId": FULL_B,
                             "bridgeSessionId": RC_B}) + "\n")
    sessions._cache.clear()
    assert sessions.for_job(root, JOB, {"sessions": [{"session": FULL_B}]}, now=1000)[0]["url"]


def test_transcript_reads_are_bounded_and_cached(root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from factory_ui import paths
    ids = [f"{i:08x}-0000-4000-8000-000000000000" for i in range(sessions.MAX_READS + 3)]
    for sid in ids:
        transcript(root, sid, RC_B)
    reads: list[Path] = []
    real = paths.safe_read

    def counting(base: Path, path: Path, tail: bool = False):
        reads.append(path)
        return real(base, path, tail=tail)

    monkeypatch.setattr(paths, "safe_read", counting)
    cache = {"sessions": [{"session": s} for s in ids]}
    out = sessions.for_job(root, JOB, cache, now=1000)
    assert len(reads) == sessions.MAX_READS
    assert [bool(s["url"]) for s in out] == [True] * sessions.MAX_READS + [False] * 3
    # Newest first, so the sessions the page shows are the ones looked up;
    # a second look within the TTL reads only what the first one skipped.
    sessions.for_job(root, JOB, cache, now=1001)
    assert len(reads) == sessions.MAX_READS + 3
    sessions.for_job(root, JOB, cache, now=1002)
    assert len(reads) == sessions.MAX_READS + 3


def test_the_transcript_listing_is_bounded(root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sessions, "MAX_TRANSCRIPTS", 2)
    for i in range(4):
        transcript(root, f"{i:08x}-0000-4000-8000-000000000000", RC_B, project=f"p{i}")
    assert len(sessions.transcript_index(root, now=1000)) == 2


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
