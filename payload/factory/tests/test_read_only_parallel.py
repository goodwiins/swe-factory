"""--read-only beside the parallel and ci-stale modes (stage-final merge).

stage-ro's read-only flag was built on a helper without parallel jobs and
without the ci-stale log. In modes shadow and on the merged helper adds
writers that the allowlisted read commands reach:
  - parallel-log.jsonl and ci-stale-log.jsonl rows (log_row; `evidence`
    in ci-stale shadow or on logs one),
  - the two lock files (_FileLock),
  - the pair truth of `F stats` (par_pairs: merge-tree --write-tree and
    commit-tree write objects into .git),
  - git calls through _git_run, whose shadow and on path made its own
    subprocess call without ro_call_env's emptied filter drivers.
test_read_only.py runs with both modes absent, so it never met them. Before
the merge fixes, the first test below failed for `stats` and `evidence` in
both mode pairs (an internal error, exit 2).
"""
import os
import subprocess
import time

import pytest

from test_factory import F
from test_read_only import (GIT_ENV, J1, RO_CMDS, RO_NEW, _r6_worktree_config, build_home, drive,
                            snapshot)

MODES = {
    "par-shadow+ci-shadow": {"parallel.mode": "shadow\n", "ci-stale.mode": "shadow\n"},
    "par-on+ci-on": {"parallel.mode": "on 2 2026-11-01\n", "ci-stale.mode": "on\n"},
}


def _set_modes(built: dict, files: dict) -> None:
    fac = built["home"] / ".claude" / "factory"
    for name, text in files.items():
        (fac / name).write_text(text)


@pytest.fixture(scope="module", params=sorted(MODES))
def par_home(request, tmp_path_factory):
    tmp = tmp_path_factory.mktemp("ro-par")
    built = build_home(tmp)
    _set_modes(built, MODES[request.param])
    return tmp, built


@pytest.mark.parametrize("argv", RO_CMDS + RO_NEW, ids=lambda a: " ".join(a))
def test_read_only_writes_nothing_in_parallel_modes(par_home, argv):
    tmp, built = par_home
    before = snapshot(built["home"])
    out = drive(tmp, built, ["--read-only", *argv], tag="par-ro-" + argv[0])
    assert "read-only" not in out["stderr"] or "was not recorded" in out["stderr"], out["stderr"]
    assert "INTERNAL ERROR" not in out["stderr"], out["stderr"]
    assert out["calls"] == [], out["calls"]
    after = snapshot(built["home"])
    changed = sorted(k for k in set(before) | set(after) if before.get(k) != after.get(k))
    assert changed == [], changed
    assert out["docs"] == built["store"]["docs"]


def test_read_only_stats_names_the_skipped_pair_truth(par_home):
    tmp, built = par_home
    out = drive(tmp, built, ["--read-only", "stats"], tag="par-ro-stats-out")
    assert out["code"] == 0, out["stderr"][-1500:]
    assert '"skipped": "read-only: the pair truth writes git objects' in out["stdout"]


def test_without_the_flag_the_modes_do_write(tmp_path):
    """Control: in mode shadow the same commands write what the flag
    prevents, so the test above can see it."""
    built = build_home(tmp_path)
    _set_modes(built, MODES["par-shadow+ci-shadow"])
    fac = built["home"] / ".claude" / "factory"
    drive(tmp_path, built, ["evidence", "41"], tag="ctl-ev")
    assert (fac / "ci-stale-log.jsonl").exists()
    out = drive(tmp_path, built, ["stats"], tag="ctl-st")
    assert "read-only" not in out["stdout"]


@pytest.mark.parametrize("mode", ["off\n", "shadow\n", "on 2 2026-11-01\n"])
@pytest.mark.parametrize("args", [["status", "--porcelain"], ["fetch", "origin"], ["ls-remote", "origin"]])
def test_git_run_passes_ro_call_env_in_every_mode(tmp_path, monkeypatch, mode, args):
    """_git_run hands ro_call_env(cwd) to the git process on each of its
    paths (mode off; a plain call; a writing call under git.lock; a network
    call in its own process group). Outside --read-only ro_call_env is None
    and nothing changes."""
    monkeypatch.setattr(F, "PAR_MODE_FILE", tmp_path / "parallel.mode")
    monkeypatch.setattr(F, "PAR_LOCK", tmp_path / "parallel.lock")
    monkeypatch.setattr(F, "PAR_GIT_LOCK", tmp_path / "git.lock")
    monkeypatch.setattr(F, "PAR_LOG", tmp_path / "parallel-log.jsonl")
    (tmp_path / "parallel.mode").write_text(mode)
    sentinel = {"PATH": os.environ.get("PATH", ""), "RO_SENTINEL": "1"}
    seen = []
    monkeypatch.setattr(F, "ro_call_env", lambda cwd: (seen.append(str(cwd)), sentinel)[1])

    class P:
        returncode, pid = 0, 0

        def communicate(self, timeout=None):
            return "", ""

    def fake_run(argv, **kw):
        envs.append(kw.get("env"))
        return subprocess.CompletedProcess(argv, 0, "", "")

    def fake_popen(argv, **kw):
        envs.append(kw.get("env"))
        return P()

    envs = []
    monkeypatch.setattr(F.subprocess, "run", fake_run)
    monkeypatch.setattr(F.subprocess, "Popen", fake_popen)
    F._git_run(args, tmp_path)
    assert envs == [sentinel] and seen == [str(tmp_path)]
    monkeypatch.setattr(F, "ro_call_env", lambda cwd: None)
    envs.clear()
    F._git_run(args, tmp_path)
    assert envs == [None]


@pytest.mark.parametrize("argv", [("list",), ("show", J1), ("stats",)])
def test_read_only_runs_no_worktree_filter_in_mode_shadow(tmp_path, argv):
    """End to end, mode shadow: a filter driver planted in the worktree's
    own config (config.worktree) never runs under --read-only."""
    built = build_home(tmp_path)
    _set_modes(built, MODES["par-shadow+ci-shadow"])
    repo = built["home"] / "development" / "RAG_system"
    wt = repo / ".claude" / "worktrees" / f"factory-{J1}"
    mark = tmp_path / "WRITTEN-BY-READ-ONLY"
    mon = tmp_path / "planted.sh"
    mon.write_text(f"#!/bin/sh\necho \"$0 $*\" >> {mark}\nexit 1\n")
    mon.chmod(0o755)
    _r6_worktree_config(repo, wt, mon)
    (wt / ".gitattributes").write_text("* filter=evil\n")
    for f in wt.iterdir():
        if f.is_file() and f.name != ".git":
            os.utime(f, (time.time() + 5, time.time() + 5))
    genv = {**os.environ, **GIT_ENV, "GIT_OPTIONAL_LOCKS": "0"}
    subprocess.run(["git", "status", "--porcelain"], cwd=wt, capture_output=True, text=True,
                   env=genv, stdin=subprocess.DEVNULL, timeout=60)
    assert mark.exists()  # the plant is live without the read-only environment
    mark.unlink()
    built["store"]["docs"][J1]["lease"] = {"session": "s-builder", "beat": time.time(),
                                           "host": "mini", "expires": time.time() + 600}
    out = drive(tmp_path, built, ["--read-only", *argv], tag="par-planted")
    assert out["code"] == 0, out["stderr"][-1500:]
    assert not mark.exists(), mark.read_text()
