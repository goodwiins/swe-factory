"""Acceptance criterion 8: paths, symlinks and the size cap."""

from __future__ import annotations

import json
import os
import threading
from pathlib import Path

import pytest
from conftest import ACTIVE, LINKED, MERGED, OUTSIDE_BYTES, Running, list_job, list_out
from dom import render
from factory_ui import paths
from factory_ui.readers import live

BAD = [
    f"/api/jobs/{ACTIVE}/artifact/../job",
    f"/api/jobs/{ACTIVE}/artifact/..%2fjob",
    f"/api/jobs/{ACTIVE}/artifact/%2e%2e/job",
    f"/api/jobs/{ACTIVE}/artifact/%252e%252e%252fjob",
    f"/api/jobs/{ACTIVE}/artifact/round-1%2freview-code",
    f"/api/jobs/{ACTIVE}/artifact/spec%00",
    f"/api/jobs/{ACTIVE}/artifact/spec\x00.md",
    f"/api/jobs/{ACTIVE}/artifact//etc/passwd",
    "/api/jobs/%2e%2e/artifact/spec",
    "/api/jobs/..%2f..%2foutside/artifact/spec",
    "/api/jobs//etc/artifact/spec",
    "/api/jobs/2026-01-09-not-listed",
    "/api/jobs/2026-01-09-not-listed/artifact/spec",
    f"/api/jobs/{ACTIVE}/artifact/answers",
    f"/api/jobs/{ACTIVE}/artifact/rework-note",
    f"/api/jobs/{ACTIVE}/artifact/scratch/x",
    f"/api/jobs/{ACTIVE}/artifact/xmodel-raw.json",
    f"/api/jobs/{ACTIVE}/artifact/xmodel-raw",
    f"/api/jobs/{ACTIVE}/artifact/job.json",
    f"/api/jobs/{ACTIVE}/artifact/job",
    f"/api/jobs/{ACTIVE}/artifact/round-0/review-code",
    f"/api/jobs/{ACTIVE}/artifact/round-1/review-CODE",
    f"/api/jobs/{ACTIVE}/artifact/round-1/review-toolonglensname",
    f"/api/jobs/{ACTIVE}/artifact/decision-10",
    # A symlink in the job folder pointing outside the root.
    f"/api/jobs/{ACTIVE}/artifact/pr-body",
    # A symlinked job folder.
    f"/api/jobs/{LINKED}",
    f"/api/jobs/{LINKED}/artifact/spec",
    "/static/../factory_ui/config.py",
    "/static/%2e%2e/factory_ui/config.py",
    "/static/",
    "/static/app.js/",
]


def test_bad_paths_answer_400_or_404(running: Running) -> None:
    for path in BAD:
        res = running.get(path)
        assert res.status in (400, 404), path
        assert OUTSIDE_BYTES.encode() not in res.body, path


def test_outside_bytes_appear_nowhere(running: Running) -> None:
    for path in ["/api/jobs", "/api/verifier", f"/api/jobs/{ACTIVE}"]:
        res = running.get(path)
        assert res.status == 200
        assert OUTSIDE_BYTES.encode() not in res.body
        assert LINKED.encode() not in res.body


def test_oversize_file_is_cut_with_notice(running: Running) -> None:
    res = running.get(f"/api/jobs/{MERGED}/artifact/build")
    assert res.status == 200
    data = res.json()
    assert data["truncated"] is True
    assert paths.CUT_NOTICE in data["text"]
    assert len(data["text"].encode()) <= paths.READ_CAP + len(paths.CUT_NOTICE) + 8


@pytest.mark.parametrize(
    "key,expected",
    [
        ("spec", ("spec.md",)),
        ("decision-3", ("decision-3.md",)),
        ("round-2/review-security", ("round-2", "review-security.md")),
        ("round-9/shadow-verify", ("round-9", "shadow-verify.md")),
        ("round-1/shadow-code", None),
        ("spec.md", None),
        ("SPEC", None),
        ("../spec", None),
    ],
)
def test_key_mapping(key: str, expected: tuple[str, ...] | None) -> None:
    assert paths.key_parts(key) == expected


JOB_IDS = ("A", "GOO-1234", "Example.2", "2026-12-14-sample_demo", "2026-01-01-example-job", "x" * 121)
INVALID_IDS = ("", "x" * 122, "-leading", ".hidden", "../escape", "a b", "a/b", "name?query", "é")


def test_job_ids_in_list_history_and_decision(running: Running) -> None:
    for job in JOB_IDS:
        folder = running.factory.root / "jobs" / job
        folder.mkdir()
        cache = {"phase": "review", "verdicts": {"1": {"code": {"verdict": "PASS"}}}}
        (folder / "job.json").write_text(json.dumps({"id": job, "cache": cache}))
        (folder / "decision.md").write_text("ESCALATE\nKIND: POLICY\n## For the human\nSample\n")
        path = "/api/jobs/" + job
        detail = running.get(path).json()
        assert detail["id"] == job
        assert detail["rounds"][0]["reviews"][0]["state"] == "PASS"
        assert "Sample" in running.get(path + "/artifact/decision").json()["text"]
    assert set(JOB_IDS) <= {row["id"] for row in running.get("/api/jobs").json()["rows"]}
    items = [list_job(job, "review", 1, None, None, None) for job in JOB_IDS + INVALID_IDS]
    assert [r["id"] for r in live.parse_list(list_out(*items))["rows"]] == list(JOB_IDS)
    for bad in INVALID_IDS:
        assert not paths.JOB_RE.fullmatch(bad)


def test_job_routes(tmp_path: Path) -> None:
    hashes = ["#/jobs/" + job for job in JOB_IDS + INVALID_IDS]
    routes = render("routes", hashes, tmp_path)["routes"]
    assert routes == [{"view": "job", "id": job} for job in JOB_IDS] + [None] * len(INVALID_IDS)


def test_symlinked_directory_below_root_is_never_followed(tmp_path: Path) -> None:
    """Every directory below the root is opened with O_NOFOLLOW, so a
    directory swapped for a symlink after any check is refused, whether it
    points outside the root or inside it."""
    root = tmp_path / "root"
    (root / "jobs" / "real").mkdir(parents=True)
    (root / "jobs" / "real" / "spec.md").write_text("inside\n")
    outside = tmp_path / "out"
    outside.mkdir()
    (outside / "spec.md").write_text(OUTSIDE_BYTES)
    os.symlink(outside, root / "jobs" / "to-outside")
    os.symlink(root / "jobs" / "real", root / "jobs" / "to-inside")
    read = paths.safe_read(root, root / "jobs" / "real" / "spec.md")
    assert read is not None and read.text == "inside\n"
    assert paths.safe_read(root, root / "jobs" / "to-outside" / "spec.md") is None
    assert paths.safe_read(root, root / "jobs" / "to-inside" / "spec.md") is None
    assert paths.safe_read(root, outside / "spec.md") is None


def test_named_pipe_artifact_is_refused_without_blocking(tmp_path: Path) -> None:
    root = tmp_path / "root"
    (root / "jobs" / "2026-01-01-x").mkdir(parents=True)
    fifo = root / "jobs" / "2026-01-01-x" / "spec.md"
    os.mkfifo(fifo)
    result: list = []
    t = threading.Thread(target=lambda: result.append(paths.safe_read(root, fifo)))
    t.daemon = True
    t.start()
    t.join(10)
    assert not t.is_alive(), "opening a named pipe blocked"
    assert result == [None]


def test_hard_link_to_an_outside_file_is_refused(running: Running) -> None:
    # A hard link passes every path check: it is a regular file, no symlink,
    # under the root. Its content is still the outside file's.
    root = running.factory.root
    spec = root / "jobs" / ACTIVE / "spec.md"
    spec.unlink()
    os.link(running.factory.outside / "secret.md", spec)
    res = running.get(f"/api/jobs/{ACTIVE}/artifact/spec")
    assert res.status == 404
    assert OUTSIDE_BYTES.encode() not in res.body
    assert paths.safe_read(root, spec) is None


def test_single_link_file_still_reads(running: Running) -> None:
    root = running.factory.root
    spec = root / "jobs" / ACTIVE / "spec.md"
    assert os.stat(spec).st_nlink == 1
    assert paths.safe_read(root, spec) is not None


def test_rounds_and_decisions_past_nine_are_listed(running: Running) -> None:
    folder = running.factory.root / "jobs" / ACTIVE
    (folder / "round-10").mkdir()
    (folder / "round-10" / "review-code.md").write_text("VERDICT: PASS\n")
    (folder / "round-2").mkdir()
    (folder / "round-2" / "review-code.md").write_text("VERDICT: PASS\n")
    (folder / "decision-10.md").write_text("APPROVE\n")
    detail = running.get(f"/api/jobs/{ACTIVE}").json()
    keys = [a["key"] for a in detail["artifacts"] if a["present"]]
    assert "round-10/review-code" in keys and "decision-10" in keys
    assert keys.index("round-2/review-code") < keys.index("round-10/review-code")
    assert [r["round"] for r in detail["rounds"]][-1] == "10"
    for key in ("round-10/review-code", "decision-10"):
        assert running.get(f"/api/jobs/{ACTIVE}/artifact/{key}").status == 200
    assert paths.key_parts("round-1000/review-code") is None
