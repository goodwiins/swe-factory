"""Tests for bin/factory-bisect (layer 5-lite: find the develop merge that broke a test).

Run from the checkout: ./run-tests.sh test_bisect.py

Every test builds a throwaway git repository with a linear history whose
commit k breaks a tiny test (a Python script, or a Node script on the
frontend side). `uv` and `corepack` are fakes on PATH that record their calls,
so nothing is downloaded. The bisect worktree goes to <factory>/bisect/worktrees,
outside the repository, exactly as on a real Mac (GOO-875).
"""
from __future__ import annotations

import fcntl
import importlib.machinery
import importlib.util
import json
import os
import secrets
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import re

import pytest

BIN = Path(__file__).resolve().parent.parent / "bin"
TOOL = BIN / "factory-bisect"
PY = "/usr/bin/python3" if Path("/usr/bin/python3").exists() else sys.executable
# Throwaway repos live under BISECT_TEST_TMP, else the system temp dir.
TMP_ROOT = Path(os.environ.get("BISECT_TEST_TMP") or
                Path(tempfile.gettempdir()) / "factory-bisect-tests")


def load(name: str, path: Path):
    loader = importlib.machinery.SourceFileLoader(name, str(path))
    spec = importlib.util.spec_from_loader(name, loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


B = load("factory_bisect", TOOL)

T_PY = """import os, sys, time
state = open("state.txt").read().strip()
if state == "hang":
    mark = os.environ.get("BISECT_MARK")
    if mark:
        open(mark, "a").write(f"{os.getpid()}\\n")
    time.sleep(120)
sys.exit(1 if state == "broken" else 0)
"""
T_JS = """const fs = require("fs");
const state = fs.readFileSync("state.txt", "utf8").trim();
if (state === "hang") { setTimeout(() => {}, 120000); }
else { process.exit(state === "broken" ? 1 : 0); }
"""
FAKE_UV = """#!/bin/sh
echo "uv $*" >> "$FAKE_LOG"
if [ "$1" = venv ]; then
  for a; do d="$a"; done
  mkdir -p "$d/bin"
  ln -sf "$FAKE_PY" "$d/bin/python"
  ln -sf "$FAKE_PY" "$d/bin/python3"
  exit 0
fi
if [ "$1" = pip ]; then
  if [ -n "$FAKE_PIP_SLEEP" ]; then sleep "$FAKE_PIP_SLEEP"; fi
  prev=""
  for a; do
    if [ "$prev" = "-r" ] && [ "${a#/}" != "$a" ]; then cat "$a" >> "$FAKE_LOG"; fi
    prev="$a"
  done
  exit "${FAKE_PIP_RC:-0}"
fi
exit 0
"""
FAKE_COREPACK = """#!/bin/sh
echo "corepack $*" >> "$FAKE_LOG"
mkdir -p node_modules
exit 0
"""


class Repo:
    def __init__(self, root: Path):
        self.root = root
        self.path = root / "repo"
        self.fac = root / "factory"
        self.fake = root / "fakebin"
        self.fake_log = root / "fake.log"
        self.wts = self.fac / "bisect" / "worktrees"  # where bisect worktrees go
        self.in_repo = self.path / ".claude" / "worktrees"  # where earlier versions put them
        self.shas: list[str] = []
        self.path.mkdir(parents=True)
        self.fake.mkdir()
        for name, body in (("uv", FAKE_UV), ("corepack", FAKE_COREPACK)):
            f = self.fake / name
            f.write_text(body)
            f.chmod(0o755)
        self.git("init", "-q", "-b", "develop")
        self.git("config", "user.email", "t@example.com")
        self.git("config", "user.name", "t")
        self.git("config", "commit.gpgsign", "false")
        (self.path / ".gitignore").write_text("node_modules/\n.claude/\n__pycache__/\n")

    def git(self, *args: str) -> str:
        return subprocess.run(["git", *args], cwd=self.path, check=True, capture_output=True,
                              text=True).stdout.strip()

    def commit(self, subject: str, files: dict) -> str:
        for name, body in files.items():
            f = self.path / name
            f.parent.mkdir(parents=True, exist_ok=True)
            f.write_text(body)
        self.git("add", "-A")
        self.git("commit", "-q", "--allow-empty", "-m", subject)
        sha = self.git("rev-parse", "HEAD")
        self.shas.append(sha)
        return sha

    def env(self, **extra) -> dict:
        env = dict(os.environ)
        env.update(FACTORY_BISECT_REPO=str(self.path), FACTORY_BISECT_FACTORY=str(self.fac),
                   FACTORY_BISECT_NODE_BIN=str(self.fake), FAKE_LOG=str(self.fake_log),
                   FAKE_PY=PY, PATH=f"{self.fake}{os.pathsep}{env.get('PATH', '')}")
        env.update({k: str(v) for k, v in extra.items()})
        return env

    def run(self, good: str, bad: str, test: str, side: str = "backend", *more: str,
            **extra) -> tuple[int, dict | None, str]:
        p = subprocess.run([PY, str(TOOL), good, bad, "--test", test, "--side", side, *more],
                           cwd=self.root, env=self.env(**extra), capture_output=True, text=True,
                           timeout=300)
        try:
            out = json.loads(p.stdout) if p.stdout.strip() else None
        except ValueError:
            out = None
        return p.returncode, out, p.stderr

    def fake_calls(self, prefix: str) -> list[str]:
        if not self.fake_log.exists():
            return []
        return [x for x in self.fake_log.read_text().splitlines() if x.startswith(prefix)]

    def assert_clean(self) -> None:
        """No worktree, bisect state, venv or run folder survives a run."""
        wts = self.git("worktree", "list", "--porcelain")
        assert wts.count("worktree ") == 1, wts
        assert not list(self.wts.glob("bisect-*"))
        assert not list(self.in_repo.glob("bisect-*"))
        assert self.git("for-each-ref", "refs/bisect") == ""
        assert not (self.path / ".git" / "BISECT_LOG").exists()
        assert not list((self.fac / "venvs").glob("bisect-*")) if (self.fac / "venvs").is_dir() \
            else True
        assert not list((self.fac / "bisect").glob("run-*"))
        assert self.git("status", "--porcelain") == ""
        assert self.git("rev-parse", "--abbrev-ref", "HEAD") == "develop"


@pytest.fixture
def repo():
    TMP_ROOT.mkdir(parents=True, exist_ok=True)
    root = TMP_ROOT / f"t-{secrets.token_hex(4)}"
    root.mkdir()
    r = Repo(root)
    yield r
    subprocess.run(["git", "worktree", "prune"], cwd=r.path, capture_output=True)
    shutil.rmtree(root, ignore_errors=True)


def history(r: Repo, states: list[str], script: str = "t.py", body: str = T_PY,
            extra=None) -> list[str]:
    """Commit i sets state.txt to states[i]; subjects end in (#100i)."""
    for i, s in enumerate(states):
        files = {"state.txt": s + "\n", "counter.txt": f"{i}\n"}
        if i == 0:
            files[script] = body
        if extra:
            files.update(extra(i))
        r.commit(f"feat: change {i} (#{1000 + i})", files)
    return r.shas


def broken_from(k: int, n: int) -> list[str]:
    return ["ok" if i < k else "broken" for i in range(n)]


# ------------------------------------------------------------ results ----

def test_backend_finds_culprit_and_cleans_up(repo):
    shas = history(repo, broken_from(6, 11))
    head = repo.git("rev-parse", "HEAD")
    rc, out, err = repo.run(shas[0], shas[10], "python t.py")
    assert rc == 0, err
    assert out["culprit"] == shas[6]
    assert out["pr"] == 1006
    assert out["subject"] == "feat: change 6 (#1006)"
    assert 1 <= out["steps"] <= 5 and out["skipped"] == 0
    log = Path(out["log"])
    assert log.is_file() and re.search(r"first '?bad'? commit", log.read_text())
    # identical requirement files across the range: one venv, built at bad
    assert len(repo.fake_calls("uv venv")) == 1
    assert repo.git("rev-parse", "HEAD") == head
    repo.assert_clean()


def test_short_shas_and_single_commit_range(repo):
    shas = history(repo, broken_from(3, 5))
    rc, out, err = repo.run(shas[2][:10], shas[3][:10], "python t.py")
    assert rc == 0, err
    assert out["culprit"] == shas[3] and out["pr"] == 1003
    repo.assert_clean()


def test_frontend_node_culprit_one_install(repo):
    if not shutil.which("node", path=repo.env()["PATH"]):
        pytest.skip("node not installed")
    shas = history(repo, broken_from(4, 9), "t.js", T_JS,
                   extra=lambda i: {"pnpm-lock.yaml": "lockfileVersion: '9.0'\n"} if i == 0 else {})
    rc, out, err = repo.run(shas[0], shas[8], "node t.js", "frontend")
    assert rc == 0, err
    assert out["culprit"] == shas[4] and out["pr"] == 1004
    installs = repo.fake_calls("corepack")
    assert installs == ["corepack pnpm@10.18.2 install --frozen-lockfile --prefer-offline"]
    repo.assert_clean()


def test_frontend_reinstalls_only_when_lockfile_changes(repo):
    if not shutil.which("node", path=repo.env()["PATH"]):
        pytest.skip("node not installed")
    shas = history(repo, broken_from(6, 9), "t.js", T_JS,
                   extra=lambda i: {"pnpm-lock.yaml": f"v{1 if i < 3 else 2}\n"}
                   if i in (0, 3) else {})
    rc, out, err = repo.run(shas[0], shas[8], "node t.js", "frontend")
    assert rc == 0, err
    assert out["culprit"] == shas[6]
    # bad (v2) -> good (v1) -> every bisect step is at >= 3, v2 again: 3 installs at most
    assert 2 <= len(repo.fake_calls("corepack")) <= 3
    repo.assert_clean()


def test_first_parent_names_the_merge_not_the_side_commit(repo):
    shas = history(repo, ["ok"] * 4)
    repo.git("checkout", "-q", "-b", "side")
    s1 = repo.commit("side: break it", {"state.txt": "broken\n"})
    repo.commit("side: more", {"other.txt": "x\n"})
    repo.git("checkout", "-q", "develop")
    repo.git("merge", "-q", "--no-ff", "side", "-m", "Merge side into develop (#2000)")
    merge = repo.git("rev-parse", "HEAD")
    last = repo.commit("feat: after (#2001)", {"counter.txt": "after\n"})
    rc, out, err = repo.run(shas[0], last, "python t.py")
    assert rc == 0, err
    assert out["culprit"] == merge and out["culprit"] != s1
    assert out["pr"] == 2000
    repo.assert_clean()


# ---------------------------------------------------------- pre-checks ----

def test_not_reproducible_at_bad(repo):
    shas = history(repo, ["ok"] * 5)
    rc, out, err = repo.run(shas[0], shas[4], "python t.py")
    assert rc == 1, err
    assert out["culprit"] is None
    assert out["reason"].startswith("not reproducible at bad")
    assert out["steps"] == 0
    repo.assert_clean()


def test_already_failing_at_good(repo):
    shas = history(repo, ["broken"] * 5)
    rc, out, err = repo.run(shas[0], shas[4], "python t.py")
    assert rc == 1, err
    assert out["reason"].startswith("already failing at good")
    repo.assert_clean()


def test_pytest_exit_4_or_5_at_bad_is_a_usage_error(repo):
    """Fix round, blocker: pytest exit 4 (usage) or 5 (no tests) at bad is a
    wrong --test command (exit 2 with pytest's own error line), never a skip
    that reads as "not reproducible"."""
    shas = history(repo, broken_from(2, 4))
    cmd = ("python -c \"print('ERROR: usage: python -m pytest [options] [file_or_dir]');"
           "print('python -m pytest: error: unrecognized arguments: -P');raise SystemExit(4)\"")
    rc, out, err = repo.run(shas[0], shas[3], cmd)
    assert rc == 2 and out is None, err
    assert "pytest exit 4 at bad" in err and "unrecognized arguments: -P" in err
    assert "python -P -m pytest" in err  # names the right form
    rc, out, err = repo.run(shas[0], shas[3], "python -c 'raise SystemExit(5)'")
    assert rc == 2 and "pytest exit 5 at bad: no tests collected" in err
    repo.assert_clean()


def test_frontend_exit_4_at_bad_is_still_a_failure(repo):
    """Exit 4/5 means "pytest did not run" only on the backend side."""
    shas = history(repo, broken_from(2, 4))
    rc, out, err = repo.run(shas[0], shas[3], "python -c 'raise SystemExit(4)'", "frontend")
    assert rc == 1 and out["reason"] == "already failing at good: the test fails", err
    repo.assert_clean()


T_PYTEST = """def test_it():
    assert open("state.txt").read().strip() != "broken"
"""


def real_pytest_python(repo) -> str:
    """A python that has pytest and knows -P (3.11+), wrapped so the fake
    venv's bin/python runs it."""
    if sys.version_info < (3, 11):
        pytest.skip("needs Python 3.11+ for -P")
    w = repo.fake / "pywrap"
    w.write_text(f'#!/bin/sh\nexec "{sys.executable}" "$@"\n')
    w.chmod(0o755)
    return str(w)


def test_backend_pytest_command_form(repo):
    """Fix round, blocker: the documented `python -P -m pytest ...` form finds
    the culprit with real pytest; the old `python -m pytest -P ...` form is a
    usage error (exit 2), not "not reproducible"."""
    fake_py = real_pytest_python(repo)
    shas = history(repo, broken_from(3, 6), "tests/test_thing.py", T_PYTEST)
    ids = "tests/test_thing.py::test_it"
    rc, out, err = repo.run(shas[0], shas[5],
                            f"python -P -m pytest -q -p no:cacheprovider {ids}",
                            FAKE_PY=fake_py)
    assert rc == 0, err
    assert out["culprit"] == shas[3] and out["pr"] == 1003
    assert out["failure_at_bad"] == {"rc": 1, "ids": [ids]}  # read from real pytest output
    rc, out, err = repo.run(shas[0], shas[5],
                            f"python -m pytest -P -q -p no:cacheprovider {ids}",
                            FAKE_PY=fake_py)
    assert rc == 2 and "pytest exit 4 at bad" in err, err
    assert "-P" in err
    repo.assert_clean()


def test_docs_name_the_right_pytest_form():
    doc = TOOL.read_text()
    assert "python -P -m pytest -q -p no:cacheprovider -c backend/pytest.ini" in doc
    assert "pytest -P" not in doc


def test_missing_test_program_is_a_usage_error(repo):
    """Fix round, minor: a test program not on PATH exits 2, not 6."""
    shas = history(repo, broken_from(2, 4))
    rc, out, err = repo.run(shas[0], shas[3], "no-such-binary-xyz --flag")
    assert rc == 2 and out is None, err
    assert "program not found at bad: 'no-such-binary-xyz'" in err
    assert "INTERNAL ERROR" not in err
    repo.assert_clean()


T_NEW = "import sys\nsys.exit(1)\n"


def test_new_test_file_since_good(repo):
    """Fix round, minor: a test file added after good cannot be bisected; the
    result says so and names the commit that added it."""
    shas = history(repo, ["ok"] * 6, extra=lambda i: {"tests/test_new.py": T_NEW}
                   if i == 3 else {})
    rc, out, err = repo.run(shas[0], shas[5], "python tests/test_new.py")
    assert rc == 1, err
    assert out["reason"].startswith("new test since good: tests/test_new.py did not exist")
    assert "without a culprit" in out["reason"]
    assert out["culprit"] is None and out["steps"] == 0
    assert out["added_in"]["sha"] == shas[3] and out["added_in"]["pr"] == 1003
    repo.assert_clean()


T_PY4 = T_PY.replace('sys.exit(1 if state == "broken" else 0)',
                     'sys.exit(4 if state == "missing" else 1 if state == "broken" else 0)')


T_TESTFILE_OLD = "def test_other():\n    pass\n"
T_TESTFILE_NEW = T_TESTFILE_OLD + "\n\ndef test_x():\n    pass\n"


def test_pytest_exit_4_at_good_is_a_new_test(repo):
    """Fix round, minor: pytest exit 4/5 at good means the test id did not
    exist there; reason "new test since good", not "already failing".
    GOO-865: only when that is proven (here: test_x is not in the file at
    good); see the config-error test below for the unproven case."""
    shas = history(repo, ["missing", "missing", "broken", "broken"], body=T_PY4,
                   extra=lambda i: {"tests/test_t.py": T_TESTFILE_OLD} if i == 0 else
                   {"tests/test_t.py": T_TESTFILE_NEW} if i == 2 else {})
    rc, out, err = repo.run(shas[0], shas[3], "python t.py tests/test_t.py::test_x")
    assert rc == 1, err
    assert out["reason"].startswith("new test since good: pytest exit 4 at good")
    assert "did not exist at good" in out["reason"]
    assert out["added_in"]["sha"] == shas[2]
    assert out["remembered"] is True
    repo.assert_clean()


# ------------------------------------------------------- skip, timeout ----

def test_timed_out_steps_are_skipped(repo):
    hang = (4, 5, 6, 7)  # the middle of the range, away from the culprit
    states = broken_from(10, 13)
    for i in hang:
        states[i] = "hang"
    shas = history(repo, states)
    mark = repo.root / "hang.pids"
    rc, out, err = repo.run(shas[0], shas[12], "python t.py", "backend", "--timeout", "2",
                            BISECT_MARK=mark)
    assert rc == 0, err
    assert out["culprit"] == shas[10]
    assert out["skipped"] >= 1
    assert set(out["skipped_shas"]) <= {shas[i] for i in hang}
    # Git setup time varies with runner load. Verify the timeout for each skipped process.
    log = Path(out["log"]).read_text().splitlines()
    assert log.count("# timed out after 2s") == out["skipped"]
    pids = [int(x) for x in mark.read_text().split()]
    assert len(pids) == out["skipped"]
    for pid in pids:  # the timed-out test's process group was stopped
        with pytest.raises(ProcessLookupError):
            os.kill(pid, 0)
    repo.assert_clean()


def test_a_timed_out_step_stops_without_waiting_out_the_grace(tmp_path):
    t0 = time.monotonic()
    with open(tmp_path / "log", "w") as log:
        assert B.run_tracked(["sleep", "60"], tmp_path, dict(os.environ), 0.2, log, None) is None
    assert time.monotonic() - t0 < 5  # kill_group's wait after SIGTERM


def test_skip_next_to_culprit_leaves_candidates(repo):
    states = broken_from(6, 11)
    states[5] = "hang"
    shas = history(repo, states)
    rc, out, err = repo.run(shas[0], shas[10], "python t.py", "backend", "--timeout", "2")
    assert rc == 1, err
    assert out["culprit"] is None
    assert out["reason"].startswith("no single culprit")
    assert {shas[5], shas[6]} <= set(out["candidates"])
    repo.assert_clean()


def test_max_steps(repo):
    shas = history(repo, broken_from(9, 17))
    rc, out, err = repo.run(shas[0], shas[16], "python t.py", "backend", "--max-steps", "1")
    assert rc == 1, err
    assert out["reason"] == "max steps reached (1)"
    assert out["steps"] == 1
    repo.assert_clean()


# ------------------------------------------------------------- backend ----

LOCK_TEXT = ("fastapi==0.1\n"
             "torch @ https://download.pytorch.org/whl/cpu/torch-2.6.0%2Bcpu-cp311-cp311-"
             "linux_x86_64.whl ; platform_system == 'Linux'\n")


def test_backend_venv_from_lock_with_torch_swapped(repo):
    shas = history(repo, broken_from(3, 6), extra=lambda i: {
        "backend/requirements-cpu-lock.txt": LOCK_TEXT, "backend/requirements-ci.txt": "pytest\n",
        "backend/constraints-ci.txt": "setuptools<81\n"} if i == 0 else {})
    rc, out, err = repo.run(shas[0], shas[5], "python t.py")
    assert rc == 0, err
    assert out["culprit"] == shas[3]
    text = repo.fake_log.read_text()
    assert "torch==2.6.0" in text and "download.pytorch.org" not in text
    pip = repo.fake_calls("uv pip install")
    assert len(pip) == 1
    assert "-r backend/requirements-ci.txt" in pip[0] and "-b backend/constraints-ci.txt" in pip[0]
    assert "hypothesis==6.112.2" in pip[0]
    repo.assert_clean()


def test_backend_rebuilds_only_when_requirements_change(repo):
    shas = history(repo, broken_from(6, 11), extra=lambda i: {
        "backend/requirements-ci.txt": f"pytest=={1 if i < 3 else 2}\n"} if i in (0, 3) else {})
    rc, out, err = repo.run(shas[0], shas[10], "python t.py")
    assert rc == 0, err
    assert out["culprit"] == shas[6]
    # one venv per requirements hash (bad's and good's), reused afterwards
    assert len(repo.fake_calls("uv venv")) == 2
    repo.assert_clean()


def test_requirements_churn(repo):
    shas = history(repo, broken_from(8, 17), extra=lambda i: {
        "backend/requirements-ci.txt": f"pytest=={i}\n"})
    rc, out, err = repo.run(shas[0], shas[16], "python t.py")
    assert rc == 1, err
    assert out["reason"].startswith("requirements churn")
    assert len(repo.fake_calls("uv venv")) == 3  # the first build plus 2 rebuilds
    repo.assert_clean()


def test_install_failure_in_precheck(repo):
    shas = history(repo, broken_from(2, 4))
    rc, out, err = repo.run(shas[0], shas[3], "python t.py", FAKE_PIP_RC=1)
    assert rc == 1, err
    assert out["reason"] == "not reproducible at bad: dependency install failed"
    repo.assert_clean()


# ------------------------------------------------------------- signals ----

def test_sigterm_stops_the_test_and_cleans_up(repo):
    states = broken_from(6, 11)
    for i in range(1, 6):
        states[i] = "hang"
    shas = history(repo, states)
    mark = repo.root / "hang.pid"
    p = subprocess.Popen([PY, str(TOOL), shas[0], shas[10], "--test", "python t.py",
                          "--side", "backend", "--timeout", "100"],
                         cwd=repo.root, env=repo.env(BISECT_MARK=mark),
                         stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    try:
        end = time.time() + 60
        while not mark.exists() and time.time() < end and p.poll() is None:
            time.sleep(0.1)
        assert mark.exists(), "the hanging step never started"
        assert _until(lambda: _mark_pid(mark) and len(list(repo.wts.glob("bisect-*"))) == 1)
        hang_pid = _mark_pid(mark)
        wts = list(repo.wts.glob("bisect-*"))
        p.send_signal(signal.SIGTERM)
        out, err = p.communicate(timeout=60)
    finally:
        if p.poll() is None:
            p.kill()
    assert p.returncode == 143, err
    with pytest.raises(ProcessLookupError):
        os.kill(hang_pid, 0)
    assert not wts[0].exists()
    repo.assert_clean()


# ---------------------------------------------------- usage, transient ----

def test_usage_errors(repo):
    shas = history(repo, broken_from(2, 4))
    assert repo.run(shas[0], shas[3], "")[0] == 2
    assert repo.run(shas[0], shas[3], "python t.py", "middle")[0] == 2
    assert repo.run(shas[0], shas[3], "python t.py", "backend", "--timeout", "0")[0] == 2
    assert repo.run("not-a-sha", shas[3], "python t.py")[0] == 2
    rc, _, err = repo.run(shas[3], shas[0], "python t.py")
    assert rc == 2 and "not an ancestor" in err
    rc, _, err = repo.run(shas[1], shas[1], "python t.py")
    assert rc == 2
    repo.assert_clean()


def test_unknown_sha_and_fetch_failure_is_transient(repo):
    shas = history(repo, broken_from(2, 4))
    repo.git("remote", "add", "origin", str(repo.root / "no-such-remote"))
    rc, _, err = repo.run("deadbeefdeadbeef", shas[3], "python t.py")
    assert rc == 5 and "git fetch origin develop failed" in err
    repo.assert_clean()


def test_another_bisect_running_exits_3(repo):
    shas = history(repo, broken_from(2, 4))
    (repo.fac / "bisect").mkdir(parents=True)
    with open(repo.fac / "bisect" / "lock", "w") as held:
        fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
        rc, _, err = repo.run(shas[0], shas[3], "python t.py")
    assert rc == 3 and "another factory-bisect" in err


@pytest.mark.parametrize("where", ["outside", "in-repo"])
def test_sweeps_only_its_own_leftovers(repo, where):
    """Fix round, major: the sweep removes exactly the worktree and venvs of
    a run-<8 hex> record; any other bisect-* folder survives untouched.
    GOO-875: "in-repo" is a run of an earlier version, whose worktree is in
    <repo>/.claude/worktrees: it is still swept."""
    shas = history(repo, broken_from(2, 4))
    wts = repo.wts if where == "outside" else repo.in_repo
    for d in (repo.wts, repo.in_repo):
        d.mkdir(parents=True, exist_ok=True)
    stale = wts / "bisect-dead0001"
    repo.git("worktree", "add", "-q", "--detach", str(stale), shas[1])
    (repo.fac / "venvs" / "bisect-dead0001-1").mkdir(parents=True)
    run_dir = repo.fac / "bisect" / "run-dead0001"
    run_dir.mkdir(parents=True)
    (run_dir / "state.json").write_text(json.dumps(
        {"worktree": str(stale), "created": [str(repo.fac / "venvs" / "bisect-dead0001-1")]}))
    # someone else's work: a named worktree with uncommitted changes, an
    # 8-hex one with no run record, and venvs the tool did not record
    mine = repo.in_repo / "bisect-kg-fanout-investigation"
    repo.git("worktree", "add", "-q", "-b", "wip/bisect-notes", str(mine), shas[1])
    (mine / "notes.md").write_text("uncommitted\n")
    (mine / "state.txt").write_text("edited\n")
    orphan = wts / "bisect-cafe0002"
    repo.git("worktree", "add", "-q", "--detach", str(orphan), shas[1])
    for v in ("2026-11-24-some-job", "bisect-other", "bisect-cafe0002-1"):
        (repo.fac / "venvs" / v).mkdir()
    rc, out, err = repo.run(shas[0], shas[3], "python t.py")
    assert rc == 0, err
    assert not stale.exists() and not run_dir.exists()
    assert not (repo.fac / "venvs" / "bisect-dead0001-1").exists()
    assert (mine / "notes.md").read_text() == "uncommitted\n"
    assert (mine / "state.txt").read_text() == "edited\n"
    assert orphan.is_dir()
    for v in ("2026-11-24-some-job", "bisect-other", "bisect-cafe0002-1"):
        assert (repo.fac / "venvs" / v).is_dir()
    for w in (mine, orphan):
        repo.git("worktree", "remove", "--force", str(w))
    for v in ("bisect-other", "bisect-cafe0002-1"):
        (repo.fac / "venvs" / v).rmdir()
    repo.assert_clean()


# --------------------------------------------------- step failures ----

T_CRASH = """import glob, os, sys
n_file = os.environ["BISECT_COUNT"]
n = int(open(n_file).read()) + 1 if os.path.exists(n_file) else 1
open(n_file, "w").write(str(n))
if n == 3:  # the first bisect step: make the run log unopenable for the next
    for f in glob.glob(os.environ["BISECT_LOGS"] + "/*.log"):
        os.chmod(f, 0)
sys.exit(1 if open("state.txt").read().strip() == "broken" else 0)
"""


def test_step_failure_outside_the_test_never_names_a_culprit(repo):
    """Fix round, major (review probe J): a step that cannot open the log
    used to exit 6, which git bisect read as bad: exit 0 with a wrong
    culprit. Now the step aborts, the parent exits 6 and prints no culprit."""
    shas = history(repo, broken_from(9, 11), body=T_CRASH)
    rc, out, err = repo.run(shas[0], shas[10], "python t.py",
                            BISECT_COUNT=repo.root / "count",
                            BISECT_LOGS=repo.fac / "bisect")
    assert rc == 6, err
    assert out is None  # nothing on stdout: no culprit
    assert "bisect step crashed" in err
    hist = [json.loads(x) for x in (repo.fac / "bisect-history.jsonl").read_text().splitlines()]
    assert hist[-1]["exit"] == 6 and hist[-1]["culprit"] is None
    assert hist[-1]["kind"] == "attempt"  # a crash is not a result: never "already bisected"
    repo.assert_clean()


def test_step_entry_always_aborts_on_failure():
    TMP_ROOT.mkdir(parents=True, exist_ok=True)
    sd = TMP_ROOT / f"step-{secrets.token_hex(4)}"
    assert B.step_entry(["_step"]) == B.ABORT  # no state dir
    assert B.step_entry(["_step", str(sd / "missing")]) == B.ABORT  # no state.json
    sd.mkdir()
    try:
        # a live parent, a worktree that does not exist: git fails outside the
        # test (crash), and the reset after it fails too (abort)
        B.save_state(sd, {"parent": os.getpid(), "worktree": str(sd / "gone"),
                          "log": str(sd / "log"), "max_steps": 5})
        assert B.step_entry(["_step", str(sd)]) == B.ABORT
        assert (sd / "crash").is_file() and (sd / "abort").is_file()
        st = B.load_state(sd)
        assert st["crash"] and st["abort"].startswith("step cleanup failed")
    finally:
        shutil.rmtree(sd, ignore_errors=True)


def test_confirm_culprit():
    g, a, b, c = "g" * 40, "a" * 40, "b" * 40, "c" * 40
    res = [{"sha": a, "verdict": "good"}, {"sha": b, "verdict": "bad"}]
    assert B.confirm_culprit(res, b, a, g, c) is None
    assert B.confirm_culprit(res, c, b, g, c) is not None  # parent judged bad
    assert B.confirm_culprit(res, a, g, g, c) is not None  # culprit judged good
    assert B.confirm_culprit([], c, g, g, c) is None  # single-commit range
    assert B.confirm_culprit([{"sha": a, "verdict": "skip"}], c, a, g, c) is not None


# -------------------------------------------------------------- memory ----

def history_lines(repo) -> list:
    f = repo.fac / "bisect-history.jsonl"
    return [json.loads(x) for x in f.read_text().splitlines()] if f.exists() else []


def test_history_refuses_a_rerun_unless_forced(repo):
    """Fix round, major: every result is remembered by good + bad SHA + test
    command (GOO-865: good is part of the key); the same key again exits 1
    "already bisected" without a new run."""
    shas = history(repo, broken_from(6, 11))
    rc, out, err = repo.run(shas[0], shas[10], "python t.py")
    assert rc == 0, err
    h = history_lines(repo)
    assert len(h) == 1 and h[0]["bad"] == shas[10] and h[0]["test"] == "python t.py"
    assert h[0]["culprit"] == shas[6] and h[0]["exit"] == 0
    calls = len(repo.fake_calls("uv venv"))
    rc, out, err = repo.run(shas[0][:12], shas[10][:12], "python t.py")  # short SHAs
    assert rc == 1, err
    assert out["reason"].startswith("already bisected") and out["culprit"] is None
    assert out["previous"]["culprit"] == shas[6]
    assert len(repo.fake_calls("uv venv")) == calls  # no new run
    assert len(history_lines(repo)) == 1  # a refusal is not a result
    rc, out, err = repo.run(shas[0], shas[10], "python  t.py", "backend", "--force")
    assert rc == 0 and out["culprit"] == shas[6], err
    assert len(history_lines(repo)) == 2
    rc, out, err = repo.run(shas[0], shas[10], "python t.py -v")  # another command
    assert rc == 0, err
    repo.assert_clean()


def test_history_remembers_no_culprit(repo):
    shas = history(repo, ["ok"] * 5)
    rc, out, _ = repo.run(shas[0], shas[4], "python t.py")
    assert rc == 1 and out["reason"].startswith("not reproducible at bad")
    assert out["remembered"] is True
    h = history_lines(repo)
    assert h[-1]["exit"] == 1 and h[-1]["culprit"] is None and h[-1]["kind"] == "result"
    assert h[-1]["reason"].startswith("not reproducible at bad")
    rc, out, _ = repo.run(shas[0], shas[4], "python t.py")
    assert rc == 1 and out["reason"].startswith("already bisected")
    assert out["previous"]["reason"].startswith("not reproducible at bad")
    repo.assert_clean()


def test_history_skips_usage_and_transient_results(repo):
    shas = history(repo, broken_from(2, 4))
    assert repo.run(shas[3], shas[0], "python t.py")[0] == 2  # not an ancestor
    repo.git("remote", "add", "origin", str(repo.root / "no-such-remote"))
    assert repo.run("deadbeefdeadbeef", shas[3], "python t.py")[0] == 5
    assert history_lines(repo) == []


# ---------------------------------------------------------- time limit ----

def test_max_total_stops_git_bisect_run(repo):
    """Fix round, minor: --max-total bounds the whole git bisect run."""
    states = broken_from(10, 13)
    for i in range(1, 10):
        states[i] = "hang"
    shas = history(repo, states)
    mark = repo.root / "hang.pids"
    t0 = time.time()
    rc, out, err = repo.run(shas[0], shas[12], "python t.py", "backend", "--timeout", "100",
                            "--max-total", "3", BISECT_MARK=mark)
    assert rc == 1, err
    assert out["reason"].startswith("time limit reached: the run passed --max-total 3s")
    assert out["remembered"] is False
    assert out["culprit"] is None
    assert time.time() - t0 < 60
    for pid in [int(x) for x in mark.read_text().split()]:
        with pytest.raises(ProcessLookupError):
            os.kill(pid, 0)
    repo.assert_clean()


# -------------------------------------------------------------- CI env ----

WORKFLOW = """name: Test Pipeline
env:
  PYTHON_VERSION: "3.11"
  SUPABASE_JWT_SECRET: "ci-test-not-real"
  PATH: "/evil"
  # a comment
jobs:
  lint-backend:
    name: Lint Backend
    env:
      LINT_ONLY: "1"
    steps:
      - run: ruff check
        env:
          DATABASE_URL: postgresql://lint
  unit-tests:
    name: Unit Tests
    env:
      JOB_LEVEL: yes
    steps:
      - name: Install dependencies
        run: pip install pytest
        env:
          INSTALL_ONLY: "1"
      - name: Run unit tests
        run: |
          pytest backend/tests/ \
            -c backend/pytest.ini
        # a comment between run and env
        env:
          ENVIRONMENT: testing
          DATABASE_URL: "sqlite:///:memory:"  # in memory
          AZURE_OPENAI_API_KEY: 'test-key-not-real'
          CI_SECRET: ${{ secrets.REAL_SECRET }}
          CI_EXPR: "${{ github.sha }}"
      - name: Other tests
        run: pytest tests/unit/scripts/
        env:
          OTHER_STEP: "1"
  golden-replay:
    steps:
      - run: pytest backend/tests/eval
        env:
          GOLDEN: "1"
"""


def test_ci_env_reads_literal_unit_job_values_only():
    env = B.ci_env(WORKFLOW)
    assert env == {"PYTHON_VERSION": "3.11", "SUPABASE_JWT_SECRET": "ci-test-not-real",
                   "JOB_LEVEL": "yes", "ENVIRONMENT": "testing",
                   "DATABASE_URL": "sqlite:///:memory:",
                   "AZURE_OPENAI_API_KEY": "test-key-not-real"}
    assert B.ci_env("") == {} and B.ci_env("jobs:\n  other:\n") == {}


def test_ci_env_matches_the_real_workflow():
    """The repo's own workflow, when this machine has it."""
    repo = Path.home() / "development" / "RAG_system"
    r = subprocess.run(["git", "show", f"origin/develop:{B.WORKFLOW}"], cwd=repo,
                       capture_output=True, text=True) if repo.is_dir() else None
    if r is None or r.returncode != 0:
        pytest.skip("no RAG_system checkout")
    env = B.ci_env(r.stdout)
    assert env["ENVIRONMENT"] == "testing" and env["DATABASE_URL"] == "sqlite:///:memory:"
    assert env["AZURE_OPENAI_API_KEY"] == "test-key-not-real"
    assert not any("${{" in v for v in env.values())


T_CIENV = """import os, sys
ok = os.environ.get("ENVIRONMENT") == "testing" and "CI_SECRET" not in os.environ
if not ok:
    sys.exit(3)
sys.exit(1 if open("state.txt").read().strip() == "broken" else 0)
"""


def test_backend_test_gets_ci_env(repo):
    """Fix round, minor: the test runs with the CI unit job's dummy values
    from the workflow at bad; secrets (`${{ }}`) are never set."""
    shas = history(repo, broken_from(4, 7), body=T_CIENV, extra=lambda i: {
        ".github/workflows/test-pipeline.yml": WORKFLOW} if i == 0 else {})
    rc, out, err = repo.run(shas[0], shas[6], "python t.py")
    assert rc == 0, err
    assert out["culprit"] == shas[4]
    repo.assert_clean()


# ------------------------------------------------------------- cleanup ----

def test_cleanup_errors_never_escape(monkeypatch):
    """Fix round, minor: each cleanup action is guarded; one failing never
    stops the next, and nothing raises."""
    calls = []

    def boom(name):
        def f(*a, **kw):
            calls.append(name)
            raise RuntimeError(name)
        return f

    class Bad:
        def write(self, *_):
            raise OSError("log gone")

        def close(self):
            calls.append("close")
            raise OSError("close")

    monkeypatch.setattr(B, "git", boom("git"))
    monkeypatch.setattr(B, "remove_worktree", boom("remove_worktree"))
    monkeypatch.setattr(B, "remove_venvs", boom("remove_venvs"))
    TMP_ROOT.mkdir(parents=True, exist_ok=True)
    sd = TMP_ROOT / f"cl-{secrets.token_hex(4)}"
    sd.mkdir()
    (sd / "state.json").write_text("{not json")
    c = {"sd": sd, "bisecting": True, "wt": sd / "wt", "repo": sd, "venv_root": sd,
         "token": "abcd1234", "log": Bad(), "lock": Bad()}
    B.cleanup(c)  # must not raise
    assert calls.count("git") == 2  # bisect reset and worktree prune both tried
    assert "remove_worktree" in calls and calls.count("remove_venvs") == 1
    assert calls.count("close") == 2  # log and lock
    assert not sd.exists()  # the run folder still went


def test_git_timeout_is_a_failed_result(monkeypatch):
    def slow(*a, **kw):
        raise subprocess.TimeoutExpired(a[0], kw.get("timeout"))
    monkeypatch.setattr(B.subprocess, "run", slow)
    assert B.git("status", cwd=Path("."), check=False).returncode == -1
    with pytest.raises(RuntimeError):
        B.git("status", cwd=Path("."))


# ---------------------------------------------------------------- units ----

def test_swap_torch():
    assert B.swap_torch(LOCK_TEXT) == "fastapi==0.1\ntorch==2.6.0\n"
    assert B.swap_torch("torch @ https://x/whl/other.whl\n") == "torch==2.6.0\n"
    assert B.swap_torch("torchvision==0.21\n") == "torchvision==0.21\n"


def test_parse_bisect_log():
    sha = "a" * 40
    old_git = f"git bisect bad x\n# first bad commit: [{sha}] s (#1)\n"
    assert B.parse_bisect_log(old_git) == (sha, [])
    two = ("# only skipped commits left to test\n"
           f"# possible first bad commit: [{sha}] a\n"
           f"# possible first bad commit: [{'b' * 40}] b\n")
    assert B.parse_bisect_log(two) == (None, [sha, "b" * 40])
    line = f"# first 'bad' commit: [{sha}] s\n"
    quoted = f"{line}git bisect good x\n{line}"
    assert B.parse_bisect_log(quoted) == (sha, [])
    assert B.parse_bisect_log(two.replace("first bad", "first 'bad'"))[1] == [sha, "b" * 40]


def test_parse_args():
    a = B.parse_args(["abc1", "def2", "--test", "python -P -m pytest x.py::t",
                      "--side=frontend", "--max-steps", "4"])
    assert a["test"] == ["python", "-P", "-m", "pytest", "x.py::t"] and a["side"] == "frontend"
    assert a["max_steps"] == 4 and a["timeout"] == B.DEFAULT_TIMEOUT
    assert a["max_total"] == 3600 and a["force"] is False
    a = B.parse_args(["abc1", "def2", "--test", "x", "--side", "backend", "--force",
                      "--max-total=90"])
    assert a["force"] is True and a["max_total"] == 90
    with pytest.raises(B.Fail) as e:
        B.parse_args(["abc1", "def2", "--test", "x", "--side", "backend", "--max-total", "0"])
    assert e.value.code == 2
    with pytest.raises(B.Fail) as e:
        B.parse_args(["abc1", "def2", "--test", "x", "--side", "backend", "--bogus", "1"])
    assert e.value.code == 2


def test_runs_under_system_python_39():
    """The tool must parse and import under /usr/bin/python3 (3.9 on macOS)."""
    if not Path("/usr/bin/python3").exists():
        pytest.skip("no /usr/bin/python3")
    p = subprocess.run(["/usr/bin/python3", str(TOOL), "--help"], capture_output=True, text=True)
    assert p.returncode == 0 and "factory-bisect" in p.stdout


def test_orphaned_step_aborts_when_its_parent_is_gone():
    """A step whose factory-bisect was SIGKILLed stops the orphaned bisect."""
    TMP_ROOT.mkdir(parents=True, exist_ok=True)
    sd = TMP_ROOT / f"orphan-{secrets.token_hex(4)}"
    sd.mkdir()
    try:
        dead = subprocess.Popen(["true"])
        dead.wait()
        B.save_state(sd, {"parent": dead.pid, "worktree": str(sd / "gone"),
                          "log": str(sd / "log")})
        assert B.step_main(sd) == B.ABORT
    finally:
        shutil.rmtree(sd, ignore_errors=True)


# ======================================================= fix round 2 ====

# ---- (1) only code-caused results are remembered

def test_code_caused_classification():
    assert B.code_caused(0, None)
    for r in ("not reproducible at bad: the test passes",
              "already failing at good: the test fails",
              "new test since good: tests/test_x.py did not exist at good"):
        assert B.code_caused(1, r), r
    for code, r in ((1, "not reproducible at bad: dependency install failed"),
                    (1, "not reproducible at bad: the test timed out"),
                    (1, "already failing at good: dependency install failed"),
                    (1, "already failing at good: the test timed out"),
                    (1, "time limit reached: the run passed --max-total 3s"),
                    (1, "max steps reached (1)"), (1, "requirements churn: x"),
                    (1, "no single culprit: x"),
                    (2, "program not found at bad: 'x'"), (2, "pytest exit 4 at bad: x"),
                    (6, "internal error: x"), (1, None)):
        assert not B.code_caused(code, r), r
    # an entry written before kinds existed is classified by its outcome
    assert B.is_result({"exit": 1, "reason": "already failing at good: the test fails"})
    assert not B.is_result({"exit": 1, "reason": "not reproducible at bad: "
                                                 "dependency install failed"})
    assert not B.is_result({"exit": 0, "kind": "attempt"})


def test_failed_install_is_not_remembered(repo):
    """Fix round 2, minor (review probe Q): an install that fails once (network
    down) is an attempt; the next run bisects instead of "already bisected"."""
    shas = history(repo, broken_from(3, 6))
    rc, out, err = repo.run(shas[0], shas[5], "python t.py", FAKE_PIP_RC=1)
    assert rc == 1 and out["reason"] == "not reproducible at bad: dependency install failed"
    assert out["remembered"] is False and out["previous_attempts"] == 0
    assert [h["kind"] for h in history_lines(repo)] == ["attempt"]
    rc, out, err = repo.run(shas[0], shas[5], "python t.py")
    assert rc == 0, err
    assert out["culprit"] == shas[3] and out["previous_attempts"] == 1
    assert out["remembered"] is True
    rc, out, err = repo.run(shas[0], shas[5], "python t.py")  # now a result: refused
    assert rc == 1 and out["reason"].startswith("already bisected")
    assert out["previous"]["culprit"] == shas[3]
    repo.assert_clean()


def test_missing_program_is_not_remembered(repo):
    """Fix round 2, minor (review probe H): exit 2 "program not found" is not
    remembered; after installing the program the rerun bisects."""
    shas = history(repo, broken_from(3, 6))
    rc, out, err = repo.run(shas[0], shas[5], "run-the-test-xyz")
    assert rc == 2 and "program not found at bad" in err
    assert [h["kind"] for h in history_lines(repo)] == ["attempt"]
    prog = repo.fake / "run-the-test-xyz"
    prog.write_text('#!/bin/sh\nexec python t.py "$@"\n')
    prog.chmod(0o755)
    rc, out, err = repo.run(shas[0], shas[5], "run-the-test-xyz")
    assert rc == 0, err
    assert out["culprit"] == shas[3] and out["previous_attempts"] == 1
    repo.assert_clean()


def test_timeout_at_bad_is_not_remembered(repo):
    states = broken_from(3, 6)
    states[5] = "hang"
    shas = history(repo, states)
    rc, out, err = repo.run(shas[0], shas[5], "python t.py", "backend", "--timeout", "1")
    assert rc == 1 and out["reason"] == "not reproducible at bad: the test timed out", err
    assert out["remembered"] is False
    rc, out, err = repo.run(shas[0], shas[5], "python t.py", "backend", "--timeout", "1")
    assert rc == 1 and out["reason"] == "not reproducible at bad: the test timed out"
    assert out["previous_attempts"] == 1  # retried, not refused
    repo.assert_clean()


def test_already_failing_at_good_is_remembered(repo):
    shas = history(repo, ["broken"] * 4)
    rc, out, _ = repo.run(shas[0], shas[3], "python t.py")
    assert rc == 1 and out["reason"] == "already failing at good: the test fails"
    assert out["remembered"] is True
    rc, out, _ = repo.run(shas[0], shas[3], "python t.py")
    assert rc == 1 and out["reason"].startswith("already bisected")
    repo.assert_clean()


# ---- (2) only the tests the command names count for "new test since good"

def test_test_args_skip_option_values_and_config_files():
    py = ["python", "-P", "-m", "pytest", "-q", "-p", "no:cacheprovider",
          "-c", "backend/pytest.ini", "--rootdir", "backend", "--confcutdir=backend/tests",
          "-k", "test_a", "backend/tests/conftest.py", "backend/tests/test_a.py::test_x[1]",
          "tests/b_test.py", "backend/tests/checks.py::test_y", "backend/tests/"]
    assert B.test_args(py) == ["backend/tests/test_a.py::test_x[1]", "tests/b_test.py",
                               "backend/tests/checks.py::test_y"]
    vt = ["corepack", "pnpm", "--dir", "frontend", "exec", "vitest", "run",
          "--config", "vitest.config.ts", "src/a.test.tsx", "src/b.spec.ts",
          "-t", "the test name", "src/setupTests.ts", "vitest.config.ts", "src/c.test.mjs"]
    assert B.test_args(vt) == ["src/a.test.tsx", "src/b.spec.ts", "src/c.test.mjs"]
    # a test file given as the value of -c is still a config value, not a test
    assert B.test_args(["python", "-c", "tests/test_x.py"]) == []


def test_test_paths_ignores_config_files(repo):
    TMP_ROOT.mkdir(parents=True, exist_ok=True)
    wt = repo.root / "wt"
    for f in ("backend/pytest.ini", "backend/tests/conftest.py", "frontend/vitest.config.ts",
              "backend/tests/test_a.py", "frontend/src/x.test.tsx", "backend/tests/checks.py"):
        (wt / f).parent.mkdir(parents=True, exist_ok=True)
        (wt / f).write_text("")
    cmd = ["python", "-P", "-m", "pytest", "-c", "backend/pytest.ini",
           "backend/tests/conftest.py", "backend/tests/test_a.py::t",
           "backend/tests/checks.py::t2"]
    assert B.test_paths(cmd, wt) == ["backend/tests/test_a.py", "backend/tests/checks.py"]
    cmd = ["corepack", "pnpm", "--dir", "frontend", "exec", "vitest", "run", "--config",
           "vitest.config.ts", "vitest.config.ts", "src/x.test.tsx"]
    assert B.test_paths(cmd, wt) == ["frontend/src/x.test.tsx"]


def test_config_file_added_in_range_is_not_a_new_test(repo):
    """Fix round 2, minor (review probe P): a config file or conftest.py added
    inside the range used to stop the run as "new test since good"."""
    shas = history(repo, broken_from(4, 7), extra=lambda i: {
        "backend/pytest.ini": "[pytest]\n", "backend/tests/conftest.py": "\n",
        "frontend/vitest.config.ts": "export default {}\n"} if i == 2 else {})
    rc, out, err = repo.run(shas[0], shas[6], "python t.py -c backend/pytest.ini "
                            "backend/tests/conftest.py --config frontend/vitest.config.ts")
    assert rc == 0, err
    assert out["culprit"] == shas[4] and "added_in" not in out
    repo.assert_clean()


# ---- (3) the next run reaps a SIGKILLed run's groups


def _until(ok, wait: float = 60.0) -> bool:
    """GOO-1043: poll `ok()` until it is true (at most `wait` s), instead of a
    sleep that assumes another process got there."""
    end = time.monotonic() + wait
    while True:
        try:
            if ok():
                return True
        except (OSError, ValueError, IndexError):
            pass
        if time.monotonic() > end:
            return False
        time.sleep(0.05)


def _mark_pid(mark: Path) -> int:
    return int(mark.read_text().split()[0])

def _gone(pid: int) -> bool:
    try:
        os.killpg(pid, 0)
    except ProcessLookupError:
        return True
    except PermissionError:
        return False
    return False


def test_next_run_reaps_a_sigkilled_runs_groups(repo):
    """Fix round 2, minor (review probe C): after SIGKILL of factory-bisect,
    its test (own session) and `git bisect run` lived on until the step
    timeout. The next run now stops both before removing the leftovers."""
    states = broken_from(8, 11)
    for i in (2, 3, 4, 5):
        states[i] = "hang"
    shas = history(repo, states)
    mark = repo.root / "hang.pid"
    p = subprocess.Popen([PY, str(TOOL), shas[0], shas[10], "--test", "python t.py",
                          "--side", "backend", "--timeout", "100"],
                         cwd=repo.root, env=repo.env(BISECT_MARK=mark),
                         stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    hang_pid = git_pgid = None
    try:
        end = time.time() + 60
        while not mark.exists() and time.time() < end and p.poll() is None:
            time.sleep(0.1)
        assert mark.exists(), "the hanging step never started"
        assert _until(lambda: B.read_pgid(next((repo.fac / "bisect").glob("run-*")) / "child.pgid")[0]
                      == _mark_pid(mark))
        hang_pid = _mark_pid(mark)
        runs = list((repo.fac / "bisect").glob("run-*"))
        assert len(runs) == 1
        git_pgid, stamp = B.read_pgid(runs[0] / "bisect.pgid")
        assert git_pgid > 1 and stamp  # recorded with the leader's start time
        assert B.read_pgid(runs[0] / "child.pgid")[0] == hang_pid
        p.kill()  # SIGKILL: no cleanup runs
        p.communicate(timeout=30)
        time.sleep(0.5)
        assert not _gone(hang_pid) and not _gone(git_pgid)  # the gap the sweep closes
        t0 = time.time()
        rc, out, err = repo.run(shas[6], shas[10], "python t.py")
        assert rc == 0, err
        assert out["culprit"] == shas[8]
        assert time.time() - t0 < 40  # not the orphan's 100 s timeout
        assert _gone(hang_pid) and _gone(git_pgid)
        assert not runs[0].exists()
        repo.assert_clean()
    finally:
        if p.poll() is None:
            p.kill()
        for g in (hang_pid, git_pgid):
            if g:
                try:
                    os.killpg(g, signal.SIGKILL)
                except (ProcessLookupError, PermissionError):
                    pass


def test_reap_recorded_never_stops_a_reused_pid():
    """A recorded group is stopped only when its leader has the recorded start
    time (or is gone while the group lives on)."""
    import threading
    TMP_ROOT.mkdir(parents=True, exist_ok=True)
    pf = TMP_ROOT / f"pgid-{secrets.token_hex(4)}"
    p = subprocess.Popen(["sleep", "30"], start_new_session=True)
    try:
        pf.write_text(f"{p.pid} Mon Jan  1 00:00:00 2001")  # someone else's start time
        assert B.reap_recorded(pf) is False and p.poll() is None
        pf.write_text(f"{p.pid}")  # no start time: not provable
        assert B.reap_recorded(pf) is False and p.poll() is None
        assert B.reap_recorded(pf.with_name("missing")) is False
        threading.Thread(target=p.wait, daemon=True).start()  # reap the zombie
        pf.write_text(f"{p.pid} {B.proc_start(p.pid)}")
        assert B.reap_recorded(pf) is True
        assert p.wait(timeout=10) is not None
        # leader gone, group alive (a grandchild): provably the recorded group
        q = subprocess.run(["sh", "-c", "sleep 30 >/dev/null 2>&1 & echo $$"],
                           capture_output=True, text=True, start_new_session=True)
        pg = int(q.stdout.strip())
        assert not _gone(pg)
        pf.write_text(f"{pg} Mon Jan  1 00:00:00 2001")
        assert B.reap_recorded(pf) is True
        end = time.time() + 10
        while not _gone(pg) and time.time() < end:
            time.sleep(0.05)
        assert _gone(pg)
    finally:
        if p.poll() is None:
            p.kill()
        pf.unlink() if pf.exists() else None


# ---- (4) --max-total covers the pre-checks and installs too

def test_max_total_covers_a_hanging_install(repo):
    shas = history(repo, broken_from(3, 6))
    t0 = time.time()
    rc, out, err = repo.run(shas[0], shas[5], "python t.py", "backend", "--max-total", "3",
                            FAKE_PIP_SLEEP=60)
    assert rc == 1, err
    assert out["reason"].startswith("time limit reached: the run passed --max-total 3s")
    assert time.time() - t0 < 25  # not the 1800 s install timeout
    assert out["remembered"] is False and history_lines(repo)[-1]["kind"] == "attempt"
    repo.assert_clean()


def test_max_total_covers_a_hanging_precheck(repo):
    states = broken_from(3, 6)
    states[5] = "hang"
    shas = history(repo, states)
    mark = repo.root / "hang.pid"
    t0 = time.time()
    rc, out, err = repo.run(shas[0], shas[5], "python t.py", "backend", "--timeout", "100",
                            "--max-total", "3", BISECT_MARK=mark)
    assert rc == 1, err
    assert out["reason"].startswith("time limit reached: the run passed --max-total 3s")
    assert time.time() - t0 < 25  # not the 100 s test timeout
    assert _gone(int(mark.read_text().split()[0]))
    repo.assert_clean()


def test_docs_state_the_deadline_and_the_sigkill_gap():
    doc = TOOL.read_text()
    assert "one deadline for the whole run" in doc
    assert "SIGKILL gap" in doc


# ========================================================== GOO-865 ====

# ---- (1) a culprit is re-run, with its parent, before it is a result

T_FLAKY = """import os, sys
n_file = os.environ["BISECT_COUNT"]
n = int(open(n_file).read()) + 1 if os.path.exists(n_file) else 1
open(n_file, "w").write(str(n))
if n == 3:  # one chance failure, at the first bisect step (after both pre-checks)
    sys.exit(1)
sys.exit(1 if open("state.txt").read().strip() == "broken" else 0)
"""


def test_a_chance_failure_never_becomes_a_remembered_culprit(repo):
    """GOO-865 (1): 16 commits, a real regression at 10 and one chance
    failure at the first bisect step used to print a wrong culprit with
    remembered true, and every rerun was refused. The culprit and its parent
    are now re-run: an unstable pair is an attempt, and the next run finds
    the real culprit."""
    shas = history(repo, broken_from(10, 16), body=T_FLAKY)
    count = repo.root / "count"
    rc, out, err = repo.run(shas[0], shas[15], "python t.py", BISECT_COUNT=count)
    assert rc == 1, (err, out)
    assert out["reason"].startswith("culprit not confirmed"), out["reason"]
    assert out["culprit"] is None and out["remembered"] is False
    assert out["unconfirmed"]["sha"] in shas[1:10]  # the commit the chance failure blamed
    assert "good" in out["confirm"]["culprit"]
    assert history_lines(repo)[-1]["kind"] == "attempt"
    rc, out, err = repo.run(shas[0], shas[15], "python t.py", BISECT_COUNT=count)
    assert rc == 0, err
    assert out["culprit"] == shas[10] and out["remembered"] is True
    assert out["previous_attempts"] == 1
    assert out["confirm"] == {"runs": 3, "culprit": ["bad"] * 3, "parent": ["good"] * 3}
    repo.assert_clean()


T_FLAKY_PARENT = T_PY.replace(
    'sys.exit(1 if state == "broken" else 0)',
    'if state == "flaky":\n'
    '    f = os.environ["BISECT_COUNT"]\n'
    '    n = int(open(f).read()) + 1 if os.path.exists(f) else 1\n'
    '    open(f, "w").write(str(n))\n'
    '    sys.exit(1 if n % 2 == 0 else 0)  # passes the first time, fails the second\n'
    'sys.exit(1 if state == "broken" else 0)')


def test_a_flaky_parent_leaves_the_culprit_unconfirmed(repo):
    states = broken_from(6, 11)
    states[5] = "flaky"
    shas = history(repo, states, body=T_FLAKY_PARENT)
    rc, out, err = repo.run(shas[0], shas[10], "python t.py",
                            BISECT_COUNT=repo.root / "count")
    assert rc == 1, (err, out)
    assert out["reason"].startswith("culprit not confirmed")
    assert out["unconfirmed"]["sha"] == shas[6]
    assert out["confirm"]["culprit"] == ["bad"] * 3 and "bad" in out["confirm"]["parent"]
    assert out["remembered"] is False
    repo.assert_clean()


def test_confirm_runs_option():
    a = B.parse_args(["abc1", "def2", "--test", "x", "--side", "backend"])
    assert a["confirm_runs"] == 3
    a = B.parse_args(["abc1", "def2", "--test", "x", "--side", "backend", "--confirm-runs", "5"])
    assert a["confirm_runs"] == 5
    with pytest.raises(B.Fail) as e:
        B.parse_args(["abc1", "def2", "--test", "x", "--side", "backend", "--confirm-runs=0"])
    assert e.value.code == 2


# ---- (2) only the failure seen at bad is bad; anything else is a skip

T_PY2 = T_PY.replace('sys.exit(1 if state == "broken" else 0)',
                     'sys.exit(2 if state == "collect" else 1 if state == "broken" else 0)')


def test_collection_error_in_range_is_skipped_not_bad(repo):
    """GOO-865 (2): commits with an unrelated collection error (pytest exit
    2), fixed later, used to read as bad: a wrong culprit."""
    states = broken_from(9, 12)
    for i in (4, 5, 6, 7):
        states[i] = "collect"
    shas = history(repo, states, body=T_PY2)
    rc, out, err = repo.run(shas[0], shas[11], "python t.py")
    assert rc == 0, err
    assert out["culprit"] == shas[9]
    assert out["skipped"] >= 1
    assert set(out["skipped_shas"]) <= {shas[i] for i in (4, 5, 6, 7)}
    repo.assert_clean()


def test_collection_error_at_bad_is_not_the_failure(repo):
    shas = history(repo, ["ok", "ok", "collect", "collect"], body=T_PY2)
    rc, out, err = repo.run(shas[0], shas[3], "python t.py")
    assert rc == 1, err
    assert out["reason"] == ("not reproducible at bad: the test did not run "
                             "(pytest exit 2: interrupted, e.g. collection errors)")
    assert out["remembered"] is False and out["culprit"] is None
    repo.assert_clean()


T_IDS = """import sys
state = open("state.txt").read().strip()
if state == "broken":
    print("FAILED tests/test_a.py::test_main - AssertionError: x")
    sys.exit(1)
if state == "other":
    print("FAILED tests/test_b.py::test_unrelated - ImportError: y")
    sys.exit(1)
sys.exit(0)
"""


def test_a_different_failure_than_at_bad_is_skipped(repo):
    """GOO-865 (2): a step that fails other tests than bad did (an unrelated
    breakage, fixed later) is a skip, not bad."""
    states = broken_from(9, 12)
    for i in (4, 5, 6, 7):
        states[i] = "other"
    shas = history(repo, states, body=T_IDS)
    rc, out, err = repo.run(shas[0], shas[11], "python t.py")
    assert rc == 0, err
    assert out["culprit"] == shas[9]
    assert out["failure_at_bad"] == {"rc": 1, "ids": ["tests/test_a.py::test_main"]}
    assert out["skipped"] >= 1
    assert set(out["skipped_shas"]) <= {shas[i] for i in (4, 5, 6, 7)}
    assert "a different failure than at bad" in Path(out["log"]).read_text()
    repo.assert_clean()


def test_verdicts_and_failure_matching():
    assert B.test_verdict("backend", 0) == "good"
    assert B.test_verdict("backend", 1) == "bad"
    for rc in (2, 3, 4, 5, 126, 127, 137, -9, None):
        assert B.test_verdict("backend", rc) == "skip", rc
    assert B.test_verdict("frontend", 4) == "bad" and B.test_verdict("frontend", 2) == "bad"
    for rc in (126, 139, -15, None):
        assert B.test_verdict("frontend", rc) == "skip", rc
    assert B.same_failure({"rc": 1, "ids": ["a", "b"]}, {"rc": 1, "ids": ["b", "c"]})
    assert not B.same_failure({"rc": 1, "ids": ["a"]}, {"rc": 1, "ids": ["c"]})
    assert not B.same_failure({"rc": 1, "ids": ["a"]}, {"rc": 1, "ids": []})
    assert B.same_failure({"rc": 1, "ids": []}, {"rc": 1, "ids": []})
    assert not B.same_failure({"rc": 1, "ids": []}, {"rc": 7, "ids": []})


def test_failure_ids_reads_pytest_and_vitest_lines(tmp_path):
    log = tmp_path / "log"
    log.write_text("old output\nFAILED before/the_offset.py::t - x\n")
    offset = log.stat().st_size
    with open(log, "a") as f:
        f.write("$ python -m pytest\n# a note\n"
                "FAILED backend/tests/test_a.py::test_x[a b] - AssertionError: no\n"
                "ERROR backend/tests/test_b.py - ImportError: nope\n"
                "ERROR: not found: backend/tests/test_c.py::t\n"
                " FAIL  src/a.test.tsx > suite > renders\n"
                "\x1b[31m FAIL \x1b[39m src/b.spec.ts > other\n")
    assert B.failure_ids(str(log), offset) == [
        "backend/tests/test_a.py::test_x[a b]", "backend/tests/test_b.py",
        "src/a.test.tsx > suite > renders", "src/b.spec.ts > other"]


# ---- (3) good is part of the history key; exit 4 at good needs a proof

def test_history_key_includes_good(repo):
    """GOO-865 (3): a first run with a wrong good (already failing there)
    used to block the retry with the right good for good."""
    shas = history(repo, broken_from(6, 11))
    rc, out, _ = repo.run(shas[7], shas[10], "python t.py")
    assert rc == 1 and out["reason"] == "already failing at good: the test fails"
    assert out["remembered"] is True
    rc, out, err = repo.run(shas[0], shas[10], "python t.py")
    assert rc == 0, err
    assert out["culprit"] == shas[6] and out["previous_attempts"] == 0
    rc, out, _ = repo.run(shas[7], shas[10], "python t.py")  # the first key again
    assert rc == 1 and out["reason"].startswith("already bisected")
    assert out["previous"]["reason"] == "already failing at good: the test fails"
    repo.assert_clean()


def test_pytest_exit_4_at_good_with_the_test_present_is_a_config_error(repo):
    """GOO-865 (3): exit 4 at good used to be read as "new test since good"
    (and remembered) even when the test existed there."""
    shas = history(repo, ["missing", "missing", "broken", "broken"], body=T_PY4,
                   extra=lambda i: {"tests/test_t.py": T_TESTFILE_NEW} if i == 0 else {})
    rc, out, err = repo.run(shas[0], shas[3], "python t.py tests/test_t.py::test_x")
    assert rc == 1, err
    assert out["reason"].startswith("config error at good: pytest exit 4 at good"), out["reason"]
    assert out["remembered"] is False and "added_in" not in out
    assert history_lines(repo)[-1]["kind"] == "attempt"
    # a command that names no test file proves nothing either
    rc, out, err = repo.run(shas[0], shas[3], "python t.py")
    assert rc == 1 and out["reason"].startswith("config error at good"), err
    repo.assert_clean()


# ---- (4) the caller's Python, pytest and Node settings stay out

T_ENV = """import os, sys
leak = [k for k in ("PYTHONPATH", "PYTEST_ADDOPTS", "PYTEST_PLUGINS", "NODE_PATH")
        if k in os.environ]
if leak:
    print("leaked: " + " ".join(leak))
    sys.exit(7)
sys.exit(1 if open("state.txt").read().strip() == "broken" else 0)
"""


def test_caller_python_and_pytest_env_never_reach_the_test(repo):
    shas = history(repo, broken_from(3, 6), body=T_ENV)
    empty = repo.root / "empty"
    empty.mkdir()
    rc, out, err = repo.run(shas[0], shas[5], "python t.py", PYTHONPATH=empty,
                            PYTEST_ADDOPTS="-x", PYTEST_PLUGINS="nope", NODE_PATH=empty)
    assert rc == 0, (err, out)
    assert out["culprit"] == shas[3]
    assert "leaked" not in Path(out["log"]).read_text()
    repo.assert_clean()


# ========================================================== GOO-875 ====
# Bisect worktrees live outside every checkout: Node and Vite look for
# packages in every folder above a file, so a worktree inside the repo could
# load the main checkout's node_modules instead of the commit's own.

T_CWD = """import os, sys
open(os.environ["BISECT_MARK"], "a").write(os.getcwd() + "\\n")
sys.exit(1 if open("state.txt").read().strip() == "broken" else 0)
"""


def test_worktrees_live_outside_the_repo(repo):
    shas = history(repo, broken_from(4, 9), body=T_CWD)
    mark = repo.root / "cwd.txt"
    rc, out, err = repo.run(shas[0], shas[8], "python t.py", BISECT_MARK=mark)
    assert rc == 0, err
    assert out["culprit"] == shas[4]
    cwds = {Path(x).resolve() for x in mark.read_text().split()}
    assert len(cwds) == 1  # one worktree for the whole run
    wt = cwds.pop()
    assert wt.parent == repo.wts.resolve() and re.fullmatch(r"bisect-[0-9a-f]{8}", wt.name)
    assert repo.path.resolve() not in wt.parents
    assert not repo.in_repo.exists()  # nothing made in the repo's .claude/worktrees
    repo.assert_clean()


T_LEAK = """const fs = require("fs");
try {
  require.resolve("bisect-leak-probe");
  console.log("LEAKED: a node_modules above the worktree");
  process.exit(9);
} catch (e) {}
const state = fs.readFileSync("state.txt", "utf8").trim();
process.exit(state === "broken" ? 1 : 0);
"""


def test_frontend_never_loads_the_main_checkouts_node_modules(repo):
    """The issue itself: a package in the main checkout's node_modules (and
    in none of the commits) must not be found by the test."""
    if not shutil.which("node", path=repo.env()["PATH"]):
        pytest.skip("node not installed")
    shas = history(repo, broken_from(3, 7), "t.js", T_LEAK,
                   extra=lambda i: {"pnpm-lock.yaml": "lockfileVersion: '9.0'\n"} if i == 0 else {})
    probe = repo.path / "node_modules" / "bisect-leak-probe"
    probe.mkdir(parents=True)
    (probe / "index.js").write_text("module.exports = 1;\n")
    rc, out, err = repo.run(shas[0], shas[6], "node t.js", "frontend")
    assert rc == 0, (err, out and out.get("reason"))
    assert out["culprit"] == shas[3]
    assert "LEAKED" not in Path(out["log"]).read_text()
    repo.assert_clean()


@pytest.mark.parametrize("where", ["worktrees", "factory", "above"])
def test_refuses_when_node_modules_is_above_the_worktrees(repo, where):
    """The guarantee is checked, not assumed: a node_modules in the worktrees
    folder or any folder above it stops the run before anything is built."""
    shas = history(repo, broken_from(2, 4))
    base = {"worktrees": repo.wts, "factory": repo.fac, "above": repo.root}[where]
    (base / "node_modules").mkdir(parents=True)
    rc, out, err = repo.run(shas[0], shas[3], "python t.py")
    assert rc == 1, err
    assert out["culprit"] is None and out["remembered"] is False
    assert out["reason"].startswith("Node package files above the bisect worktrees: ")
    assert str(base / "node_modules") in out["reason"]
    assert not (repo.fac / "bisect-history.jsonl").exists()  # a machine outcome: not stored
    assert repo.fake_calls("uv") == []  # nothing built
    assert not list(repo.wts.glob("bisect-*"))
    repo.assert_clean()


def test_node_modules_above_follows_the_real_path(tmp_path):
    """Node resolves a file's real path before it looks upward."""
    real = tmp_path / "real"
    (real / "node_modules").mkdir(parents=True)
    (real / "deep").mkdir()
    (tmp_path / "home").mkdir()
    link = tmp_path / "home" / "factory"
    link.symlink_to(real / "deep")
    found = B.node_modules_above(link / "bisect" / "worktrees")
    assert [p.resolve() for p in found] == [(real / "node_modules").resolve()]
    assert B.node_modules_above(tmp_path / "home" / "bisect" / "worktrees") == []
    (tmp_path / "home" / "node_modules").mkdir()
    assert B.node_modules_above(tmp_path / "home" / "bisect" / "worktrees") \
        == [tmp_path / "home" / "node_modules"]



@pytest.mark.parametrize("name", ["package.json", "pnpm-workspace.yaml", ".npmrc"])
def test_node_files_above_the_worktrees_are_found(tmp_path, name):
    """GOO-891: not only node_modules: a package.json, a pnpm workspace file
    or an .npmrc above the worktrees changes what Node, pnpm or Vite load."""
    wts = tmp_path / "home" / "bisect" / "worktrees"
    wts.mkdir(parents=True)
    assert B.node_modules_above(wts) == []
    (tmp_path / "home" / name).write_text("{}\n")
    assert B.node_modules_above(wts) == [tmp_path / "home" / name]


def test_the_users_own_npmrc_in_home_is_not_refused(repo):
    """npm and pnpm read the user's ~/.npmrc from every folder, so the one in
    HOME, above the worktrees, changes nothing a bisect could avoid: no
    refusal. Elsewhere above the worktrees it is refused (next test)."""
    shas = history(repo, broken_from(2, 4))
    (repo.root / ".npmrc").write_text("fund=false\n")
    assert B.node_modules_above(repo.wts) == [repo.root / ".npmrc"]
    rc, out, err = repo.run(shas[0], shas[3], "python t.py", HOME=repo.root)
    assert rc == 0, (err, out and out.get("reason"))
    assert out["culprit"] == shas[2]
    repo.assert_clean()


def test_an_npmrc_between_home_and_the_worktrees_is_refused(repo):
    shas = history(repo, broken_from(2, 4))
    (repo.root / ".npmrc").write_text("fund=false\n")
    (repo.fac / ".npmrc").parent.mkdir(parents=True, exist_ok=True)
    (repo.fac / ".npmrc").write_text("registry=https://registry.example.invalid/\n")
    rc, out, err = repo.run(shas[0], shas[3], "python t.py", HOME=repo.root)
    assert rc == 1, err
    head = "Node package files above the bisect worktrees: "
    assert out["reason"].startswith(head), out["reason"]
    assert out["reason"][len(head):].split("; ")[0].split(", ") == [str(repo.fac / ".npmrc")]
    assert repo.fake_calls("uv") == []  # nothing built
    repo.assert_clean()


# ========================================================== GOO-899 ====
# Node also loads packages from its global folders (~/.node_modules,
# ~/.node_libraries, $PREFIX/lib/node). One that holds packages is refused,
# like a node_modules above the worktrees; a missing or empty one, and npm's
# global folder $PREFIX/lib/node_modules (which Node does not search), are not.

def fake_node(prefix: Path) -> Path:
    """An executable `node` in <prefix>/bin: the bin folder."""
    (prefix / "bin").mkdir(parents=True)
    node = prefix / "bin" / "node"
    node.write_text("#!/bin/sh\nexit 0\n")
    node.chmod(0o755)
    return prefix / "bin"


def test_node_global_folders_are_listed_only_when_they_hold_packages(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    cellar = tmp_path / "Cellar" / "node" / "24.0.0"
    fake_node(cellar)
    # Homebrew's form: <opt>/bin/node is a link into the Cellar; Node's
    # PREFIX is the real one.
    (tmp_path / "opt" / "bin").mkdir(parents=True)
    (tmp_path / "opt" / "bin" / "node").symlink_to(cellar / "bin" / "node")
    node = str(tmp_path / "opt" / "bin" / "node")
    assert B.node_global_folders(node) == []
    for f in (home / ".node_modules", home / ".node_libraries", cellar / "lib" / "node"):
        f.mkdir(parents=True)
    (home / ".node_libraries" / ".DS_Store").write_text("")
    (cellar / "lib" / "node_modules" / "npm").mkdir(parents=True)   # npm's global folder
    (tmp_path / "opt" / "lib" / "node" / "pkg").mkdir(parents=True)  # not the real PREFIX
    assert B.node_global_folders(node) == []
    (home / ".node_modules" / "left-pad").mkdir()
    (home / ".node_libraries" / "x.js").write_text("module.exports = 1;\n")
    (cellar / "lib" / "node" / "@scope").mkdir()
    assert B.node_global_folders(node) == [str(home / ".node_modules"), str(home / ".node_libraries"),
                                           str(cellar / "lib" / "node")]
    assert B.node_global_folders(None) == [str(home / ".node_modules"), str(home / ".node_libraries")]


@pytest.mark.skipif(os.geteuid() == 0, reason="root lists any folder")
def test_a_node_global_folder_that_cannot_be_listed_counts_as_holding_packages(tmp_path, monkeypatch):
    """chmod 111: Node still loads a package from the folder (it needs only
    to reach `<folder>/<name>`), so the check must not read it as empty. A
    folder that cannot even be reached (its parent is closed) is not
    listed: Node cannot reach it either."""
    home = tmp_path / "home"
    (home / ".node_modules" / "left-pad").mkdir(parents=True)
    monkeypatch.setenv("HOME", str(home))
    try:
        (home / ".node_modules").chmod(0o111)
        assert B.node_global_folders(None) == [f"{home / '.node_modules'} (cannot be listed)"]
        (home / ".node_modules").chmod(0o755)
        home.chmod(0o000)
        assert B.node_global_folders(None) == []
    finally:
        home.chmod(0o755)
        (home / ".node_modules").chmod(0o755)


@pytest.mark.parametrize("where", [".node_modules", ".node_libraries", "lib/node"])
def test_a_node_global_folder_that_holds_packages_is_refused(repo, where):
    """GOO-899: Node loads a package from its global folders when no
    node_modules has it, so the test could load code from outside the
    worktree: the run stops before anything is built, and the reason names
    the folder."""
    shas = history(repo, broken_from(2, 4))
    home = repo.root / "home"
    home.mkdir()
    node_bin = fake_node(repo.root / "node-prefix")
    folder = (repo.root / "node-prefix" / where) if where == "lib/node" else home / where
    (folder / "some-package").mkdir(parents=True)
    rc, out, err = repo.run(shas[0], shas[3], "node t.js", "frontend", HOME=home,
                            FACTORY_BISECT_NODE_BIN=node_bin)
    assert rc == 1, err
    head = "Node's global folders hold packages: "
    assert out["reason"].startswith(head), out["reason"]
    # $PREFIX is on the node binary's real path, as Node's own
    named = os.path.realpath(folder) if where == "lib/node" else str(folder)
    assert out["reason"][len(head):].split("; ")[0].split(", ") == [named]
    assert out["culprit"] is None and out["remembered"] is False
    assert not (repo.fac / "bisect-history.jsonl").exists()  # a machine outcome: not stored
    assert repo.fake_calls("corepack") == [] and repo.fake_calls("uv") == []  # nothing built
    repo.assert_clean()


def test_empty_node_global_folders_and_npms_global_folder_are_not_refused(repo):
    """Only a global folder that holds packages stops a run: an empty one
    does not, and npm's global folder ($PREFIX/lib/node_modules, where
    Homebrew's `npm install -g` puts packages) is not one Node searches."""
    shas = history(repo, broken_from(2, 4))
    home = repo.root / "home"
    (home / ".node_modules").mkdir(parents=True)
    (home / ".node_libraries").mkdir()
    node_bin = fake_node(repo.root / "node-prefix")
    (repo.root / "node-prefix" / "lib" / "node").mkdir(parents=True)
    (repo.root / "node-prefix" / "lib" / "node_modules" / "npm").mkdir(parents=True)
    rc, out, err = repo.run(shas[0], shas[3], "python t.py", HOME=home,
                            PATH=f"{node_bin}{os.pathsep}{repo.env()['PATH']}")
    assert rc == 0, (err, out and out.get("reason"))
    assert out["culprit"] == shas[2]
    repo.assert_clean()


def test_the_backend_side_checks_paths_node_not_the_frontends(repo):
    """The backend's test runs with PATH as given: FACTORY_BISECT_NODE_BIN
    (the frontend's node) is not the node whose PREFIX is checked there."""
    shas = history(repo, broken_from(2, 4))
    home = repo.root / "home"
    home.mkdir()
    node_bin = fake_node(repo.root / "frontend-node")
    (repo.root / "frontend-node" / "lib" / "node" / "some-package").mkdir(parents=True)
    path_bin = fake_node(repo.root / "path-node")
    rc, out, err = repo.run(shas[0], shas[3], "python t.py", HOME=home,
                            FACTORY_BISECT_NODE_BIN=node_bin,
                            PATH=f"{path_bin}{os.pathsep}{repo.env()['PATH']}")
    assert rc == 0, (err, out and out.get("reason"))
    assert out["culprit"] == shas[2]
    repo.assert_clean()


def test_a_frontend_run_without_node_bin_checks_paths_node(repo):
    """No frontend node folder (FACTORY_BISECT_NODE_BIN empty): the run
    uses the node on PATH, so that node's PREFIX is the one checked."""
    shas = history(repo, broken_from(2, 4))
    home = repo.root / "home"
    home.mkdir()
    path_bin = fake_node(repo.root / "path-node")
    folder = repo.root / "path-node" / "lib" / "node"
    (folder / "some-package").mkdir(parents=True)
    rc, out, err = repo.run(shas[0], shas[3], "node t.js", "frontend", HOME=home,
                            FACTORY_BISECT_NODE_BIN="",
                            PATH=f"{path_bin}{os.pathsep}{repo.env()['PATH']}")
    assert rc == 1, err
    head = "Node's global folders hold packages: "
    assert out["reason"].startswith(head), out["reason"]
    assert out["reason"][len(head):].split("; ")[0].split(", ") == [os.path.realpath(folder)]
    assert repo.fake_calls("corepack") == []
    repo.assert_clean()
