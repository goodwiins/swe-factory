"""Parallel jobs v1 (PARALLEL-SPEC.md v0.4, PARALLEL-PLAN.md section 3).

Build step 1: process-id temp names, `parallel.mode` read by `par_mode`,
the two locks (`parallel.lock`, `git.lock`) and the git timeout. Build
step 2: `F parallel` (the owner sets the mode file) and the `parallel`
block of `F doctor`. Build step 3: the `## Files` parser, the classes
and the relation. Build step 4: the real set that `F commit` records, the
log and the `parallel` block of `F stats`. The numbers in the docstrings
are the tests of spec section 11.1.

Mode off, or no mode file, must stay today's behaviour byte for byte: the
differential test runs the same scripted commands through
`tests/reference/factory.pre-parallel` and the new helper and compares what they print,
their exit codes, the stored documents and every git call they make.

Run from the checkout: ./run-tests.sh test_parallel.py
"""
from __future__ import annotations

import builtins
import datetime as _dt
import hashlib
import io
import json
import os
import re
import subprocess
import sys
import time
import types
from pathlib import Path

import pytest

import par_driver
import sandbox_guard
from test_factory import (BIN, F, FakeLinear, as_owner, call, doc_path, git_repo, jobs, load_module,  # noqa: F401
                          helper_text, make_job, recorded_note, sh)

if not hasattr(F, "PAR_VERSION"):
    pytest.skip("the helper under test has no parallel layer (FACTORY_BIN names an older one)",
                allow_module_level=True)

TESTS = Path(__file__).resolve().parent
DRIVER = TESTS / "par_driver.py"
PAR_NAMES = ("PAR_MODE_FILE", "PAR_LOG", "PAR_LOCK", "PAR_GIT_LOCK")
# Where the helper would write on this Mac if a test lost its redirects
# (read at import, before any fixture patches them).
LIVE_PAR = tuple(Path(getattr(F, n)) for n in PAR_NAMES)
ON = "on 2 2026-11-26"


def _live_state() -> dict:
    out = {}
    for p in LIVE_PAR:
        try:
            st = p.lstat()
            out[str(p)] = (st.st_size, st.st_mtime_ns)
        except OSError:
            out[str(p)] = None
    return out


@pytest.fixture(autouse=True)
def _live_parallel_files_untouched():
    """No test of this module creates or changes the live mode file, log or
    lock files (the conftest guard moves the paths; this checks the disk)."""
    before = _live_state()
    yield
    assert _live_state() == before, "a test wrote the live parallel files"


@pytest.fixture(autouse=True)
def _mode_on_as_in_build_step_6(monkeypatch):
    """Fix round 2 of build step 5 (review par5-2, D-c R1): this build reads
    a mode file that says `on` as shadow (PAR_ON_READY False). The tests of
    mode on's rules run them as build step 6 will; the tests of the refusal
    set it back to False."""
    monkeypatch.setattr(F, "PAR_ON_READY", True)


def set_par_mode(text: str | None) -> None:
    """Write this test's parallel.mode (None: no file)."""
    p = Path(F.PAR_MODE_FILE)
    if text is None:
        if p.exists():
            p.replace(p.with_name("parallel.mode.gone"))
        return
    p.write_text(text + "\n")


# Close-out round (review parfinal-1, its incident): every helper process
# these tests start runs with one fake bin first on PATH, and child_env
# fails the test before any start unless herdr, claude, gh and launchctl
# resolve inside it. par_driver checks the same again and exits 97.
_FAKE_BIN: list = []


@pytest.fixture(autouse=True, scope="session")
def _par_fake_bin(tmp_path_factory):
    _FAKE_BIN[:] = [sandbox_guard.make_fake_bin(tmp_path_factory.mktemp("par-fakebin"))]
    yield _FAKE_BIN[0]


def child_env(root: Path, **extra) -> dict:
    env = {k: v for k, v in os.environ.items()
           if k not in F.CLAUDE_ENV + F.CODEX_ENV}
    env.update(PAR_ROOT=str(root), PYTHONDONTWRITEBYTECODE="1", FACTORY_HOST="mini", **extra)
    if not _FAKE_BIN:
        pytest.fail("child_env: no fake bin (it runs only inside a test of this module)", pytrace=False)
    env = sandbox_guard.env_with(_FAKE_BIN[0], env)
    bad = sandbox_guard.problems(env)
    if bad:
        pytest.fail("child_env: sandbox guard: " + "; ".join(bad), pytrace=False)
    return env


def driver(root: Path, *argv: str, **kw) -> subprocess.Popen:
    return subprocess.Popen([sys.executable, str(DRIVER), *argv], cwd=str(TESTS),
                            env=child_env(root), text=True, **kw)


def hold(root: Path, lock: str) -> subprocess.Popen:
    """A child helper process that holds `lock` (par_lock or git_lock) until a
    line arrives on its stdin."""
    code = (f"with F.{lock}():\n    print('held', flush=True)\n    sys.stdin.readline()\n"
            "print('released', flush=True)\n")
    p = driver(root, "--exec", code, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
               stderr=subprocess.PIPE)
    line = p.stdout.readline().strip()
    if line != "held":
        p.kill()
        raise AssertionError(f"holder did not start: {line!r} {p.stderr.read()}")
    return p


def let_go(p: subprocess.Popen) -> None:
    if p.poll() is None:
        try:
            p.stdin.write("\n")
            p.stdin.flush()
        except OSError:
            pass
        try:
            p.wait(timeout=10)
        except subprocess.TimeoutExpired:
            p.kill()
            p.wait()
    for f in (p.stdin, p.stdout, p.stderr):
        if f:
            f.close()


def try_lock(root: Path, lock: str, wait: float = 0.5) -> subprocess.CompletedProcess:
    """A child helper process that tries `lock` once, waiting `wait` s."""
    code = f"F.PAR_LOCK_WAIT = {wait}\nwith F.{lock}():\n    pass\n"
    return subprocess.run([sys.executable, str(DRIVER), "--exec", code], cwd=str(TESTS),
                          env=child_env(root), capture_output=True, text=True, timeout=60)


def fake_git(tmp_path: Path, body: str) -> Path:
    folder = tmp_path / "fakebin"
    folder.mkdir(exist_ok=True)
    g = folder / "git"
    g.write_text("#!/bin/sh\n" + body)
    g.chmod(0o755)
    return folder


# ------------------------------------------------------------ temp names --

@pytest.mark.parametrize("mode", [None, "off", "shadow", ON])
def test_temp_files_carry_the_process_id(jobs, monkeypatch, mode):
    """39: job.json and factory-targets.json are written through a temp
    name that holds the process id, in every mode."""
    set_par_mode(mode)
    seen = []
    real = os.replace

    def replace(src, dst, **kwargs):
        seen.append((Path(src).name, Path(dst).name))
        return real(src, dst, **kwargs)

    monkeypatch.setattr(os, "replace", replace)
    F.write_local({"id": "j", "worktree": "/x", "port": 4100, "phase": "build"})
    F.write_targets([{"pr": 5, "branch": "factory/j"}])
    pid = os.getpid()
    assert (f"job.json.{pid}.tmp", "job.json") in seen
    assert (f"factory-targets.json.{pid}.tmp", "factory-targets.json") in seen
    assert not list(Path(F.FACTORY).rglob("*.tmp"))
    assert json.loads((jobs / "j" / "job.json").read_text())["port"] == 4100


def test_two_processes_write_job_json_without_mixing(jobs, tmp_path):
    """Two helper processes write one job's job.json 200 times each while a
    third reads it: every read parses and no temp file is left. With the
    fixed name `job.tmp` one writer's rename takes the other's temp file."""
    code = ("for i in range(200):\n"
            "    F.write_local({'id': 'j', 'worktree': '/w/' + str(os.getpid()), 'port': 4100 + i,"
            " 'phase': 'build', 'pad': 'x' * 4000})\n")
    procs = [driver(tmp_path, "--exec", code, stderr=subprocess.PIPE) for _ in range(2)]
    reads = bad = 0
    try:
        while any(p.poll() is None for p in procs):
            try:
                json.loads((jobs / "j" / "job.json").read_text())
                reads += 1
            except FileNotFoundError:
                continue
            except ValueError:
                bad += 1
    finally:
        errs = [p.communicate()[1] for p in procs]
    assert [p.returncode for p in procs] == [0, 0], errs
    assert bad == 0 and reads > 0
    assert not list((jobs / "j").glob("*.tmp"))
    assert json.loads((jobs / "j" / "job.json").read_text())["port"] == 4299


# ------------------------------------------------------------- the mode --

@pytest.mark.parametrize("content", [None, b"", b"on", b"on 5 2026-11-26", b"on 2 notadate",
                                     b"\xff\xfe\x00\x81on 2 2026-11-26", b"ON 2 2026-11-26",
                                     b"on -1 2026-11-26", b"shadow 2", b"on 2 2026-11-26 x",
                                     b"on two 2026-11-26", b"gate 2026-11-26", "folder",
                                     # an Arabic-Indic two: digits are ASCII only (step 1-2 minor)
                                     "on \u0662 2026-11-26".encode()])
def test_mode_file_absent_garbled_or_unknown_is_off(jobs, content):
    p = Path(F.PAR_MODE_FILE)
    if content == "folder":
        p.mkdir()
    elif content is not None:
        p.write_bytes(content)
    assert F.par_mode() == ("off", 1, None)


@pytest.mark.parametrize("content,want", [
    ("off\n", ("off", 1, None)), ("shadow\n", ("shadow", 1, None)),
    ("on 2 2026-11-26\n", ("on", 2, "2026-11-26")), ("on 0 2026-11-26", ("on", 0, "2026-11-26")),
    ("  on 1 2026-11-26  \n", ("on", 1, "2026-11-26"))])
def test_mode_file_values(jobs, content, want):
    Path(F.PAR_MODE_FILE).write_text(content)
    assert F.par_mode() == want


# ------------------------------------------------------------- the locks --

@pytest.mark.parametrize("mode", [None, "off"])
def test_lock_is_a_noop_and_opens_no_file_when_off(jobs, tmp_path, monkeypatch, mode):
    """Mode off: neither lock file is ever opened or created, by the locks
    themselves, by a writing git call or by a nested pair."""
    set_par_mode(mode)
    wt = git_repo(tmp_path)
    monkeypatch.setattr(F, "REPO", wt)
    monkeypatch.setattr(F, "WORKTREES", tmp_path / "wts")
    locks = {str(F.PAR_LOCK), str(F.PAR_GIT_LOCK)}
    opened = []

    def spy(real):
        def f(file, *a, **k):
            opened.append(os.fspath(file) if isinstance(file, (str, bytes, os.PathLike)) else file)
            return real(file, *a, **k)
        return f
    monkeypatch.setattr(builtins, "open", spy(builtins.open))
    monkeypatch.setattr(io, "open", spy(io.open))
    monkeypatch.setattr(os, "open", spy(os.open))
    with F.par_lock():
        with F.git_lock():
            with F.par_lock():
                pass
    F.git("worktree", "prune")
    F.git("fetch", "origin", "develop", "--quiet", net=True)
    assert F.verify_worktree_add(tmp_path / "wts" / "v", F.git("rev-parse", "HEAD"), timeout=30)
    monkeypatch.undo()
    assert not locks & {str(x) for x in opened}
    assert not Path(F.PAR_LOCK).exists() and not Path(F.PAR_GIT_LOCK).exists()
    assert F._PAR_LOCK.fd is None and F._GIT_LOCK.fd is None


def test_lock_is_reentrant_within_one_process(jobs, tmp_path):
    """parallel.lock nested in one process returns at once; another process
    gets it only after the outer exit (depth 0)."""
    set_par_mode("shadow")
    with F.par_lock():
        t0 = time.monotonic()
        with F.par_lock():
            assert time.monotonic() - t0 < 0.5
            assert F._PAR_LOCK.depth == 2
            r = try_lock(tmp_path, "par_lock")
            assert r.returncode == 5 and "lock busy; run again" in r.stderr
        assert F._PAR_LOCK.depth == 1
        assert try_lock(tmp_path, "par_lock").returncode == 5
    assert F._PAR_LOCK.fd is None and F._PAR_LOCK.depth == 0
    assert try_lock(tmp_path, "par_lock").returncode == 0


def test_locks_and_git_timeout(jobs, tmp_path, monkeypatch, capsys):
    """42a (the lock part; init, claim, files and wake come in steps 5 and 6).
    PAR_LOCK_WAIT is 2 s. While another process holds git.lock a fetch
    exits 5 with `lock busy`, and diff and rev-parse still run. A fetch, an
    ls-remote and a push that hang exit 5 after PAR_GIT_TIMEOUT (1 s here)
    with today's text, and the git process group is gone."""
    set_par_mode("shadow")
    wt = git_repo(tmp_path)
    monkeypatch.setattr(F, "REPO", wt)
    monkeypatch.setattr(F, "PAR_LOCK_WAIT", 2)
    h = hold(tmp_path, "git_lock")
    try:
        t0 = time.monotonic()
        assert call(F.git, "fetch", "origin", "develop", "--quiet") == 5
        assert 1.9 <= time.monotonic() - t0 < 10
        assert "lock busy; run again" in capsys.readouterr().err
        assert F.git("rev-parse", "HEAD") == sh("git", "rev-parse", "HEAD", cwd=wt)
        assert F.git("diff") == ""
    finally:
        let_go(h)
    assert F.git("fetch", "origin", "develop", "--quiet", net=True) == ""
    # A git that never answers.
    pidf = tmp_path / "git.pid"
    fb = fake_git(tmp_path, 'sleep 30 &\necho $! > "$FAKE_GIT_PID"\nwait\n')
    monkeypatch.setenv("PATH", f"{fb}:{os.environ['PATH']}")
    monkeypatch.setenv("FAKE_GIT_PID", str(pidf))
    monkeypatch.setattr(F, "PAR_GIT_TIMEOUT", 1)
    for args, how in ((("fetch", "origin", "develop"), "git"), (("ls-remote", "origin", "x"), "git"),
                      (("push", "-u", "origin", "factory/j:factory/j"), "run")):
        pidf.unlink(missing_ok=True)
        t0 = time.monotonic()
        if how == "git":
            assert call(lambda: F.git(*args, net=True)) == 5
        else:
            assert call(F._git_run, list(args), wt) == 5
        assert time.monotonic() - t0 < 10
        err = capsys.readouterr().err
        assert f"git remote unreachable ({' '.join(args[:2])}: " in err and "run again later" in err
        pid = int(pidf.read_text())
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            try:
                os.kill(pid, 0)
            except ProcessLookupError:
                break
            time.sleep(0.05)
        else:
            raise AssertionError(f"the hung git's child {pid} survived the timeout")
    assert F._GIT_LOCK.fd is None   # the timeout released the lock


WRITERS = [("fetch", "origin", "develop"), ("push", "-u", "origin", "a:a"),
           ("worktree", "add", "--quiet", "/x", "HEAD"), ("worktree", "remove", "--force", "/x"),
           ("worktree", "prune"), ("branch", "-D", "factory/x"),
           ("branch", "--unset-upstream", "factory/x")]
READERS = [("ls-remote", "origin", "refs/heads/x"), ("worktree", "list", "--porcelain"),
           ("branch", "--show-current"), ("diff", "--cached"), ("rev-parse", "HEAD")]


def test_host_denied_git_lock_stops_before_fetch(jobs, monkeypatch, capsys):
    set_par_mode("on 2 2026-11-20")
    original = os.open

    def refuse(path, *args, **kwargs):
        if str(path) == str(F.git_lock().path()):
            raise PermissionError("Operation not permitted")
        return original(path, *args, **kwargs)

    monkeypatch.setattr(os, "open", refuse)
    monkeypatch.setattr(subprocess, "Popen", lambda *a, **k: pytest.fail("fetch started"))
    assert call(F.git, "fetch", "origin") == 5
    assert "host denied access to git.lock" in capsys.readouterr().err
    assert F.git_lock().fd is None


@pytest.mark.parametrize("args", WRITERS + READERS)
def test_git_lock_wraps_only_the_writers(jobs, tmp_path, monkeypatch, args):
    set_par_mode("shadow")
    monkeypatch.setenv("PATH", f"{fake_git(tmp_path, 'exit 0')}:{os.environ['PATH']}")

    class Spy:
        n = 0

        def __enter__(self):
            Spy.n += 1
            return self

        def __exit__(self, *a):
            return False
    monkeypatch.setattr(F, "git_lock", Spy)
    F.git(*args, check=False)
    want = 1 if args in WRITERS else 0
    assert (Spy.n, F._git_writes(args)) == (want, bool(want))
    # Mode off: no lock, whatever the call.
    set_par_mode("off")
    Spy.n = 0
    F.git(*args, check=False)
    assert Spy.n == 0


def test_lock_is_released_when_its_holder_dies(jobs, tmp_path):
    set_par_mode("shadow")
    h = hold(tmp_path, "git_lock")
    h.kill()   # SIGKILL: no cleanup runs in the holder
    h.wait()
    let_go(h)
    t0 = time.monotonic()
    with F.git_lock():
        assert time.monotonic() - t0 < 1


def test_lock_order_violation_is_an_internal_error(jobs, monkeypatch, capsys):
    """The order is parallel.lock, then git.lock. The other order is a
    helper bug: a RuntimeError, which run() turns into exit 6."""
    set_par_mode("shadow")
    with F.par_lock():
        with F.git_lock():
            pass
    with F.git_lock():
        with pytest.raises(RuntimeError, match="parallel.lock"):
            with F.par_lock():
                pass
        assert F._PAR_LOCK.fd is None and F._GIT_LOCK.depth == 1
    assert F._GIT_LOCK.fd is None

    def bad():
        with F.git_lock():
            with F.par_lock():
                pass
    monkeypatch.setattr(F, "main", bad)
    assert call(F.run) == 6
    assert "INTERNAL ERROR" in capsys.readouterr().err
    # Mode off: both are no-ops, so nothing is out of order.
    set_par_mode("off")
    bad()


def test_gc_keeps_a_worktree_when_git_lock_is_busy(jobs, tmp_path, monkeypatch, capsys):
    """F gc --apply removes a finished job's worktree under git.lock. A busy
    lock keeps that worktree for the next run, with a line, not an exit 5."""
    set_par_mode("shadow")
    repo = git_repo(tmp_path)
    monkeypatch.setattr(F, "REPO", repo)
    monkeypatch.setattr(F, "WORKTREES", tmp_path / "wts")
    monkeypatch.setattr(F, "PAR_LOCK_WAIT", 0.5)
    wt = tmp_path / "wts" / "factory-j"
    sh("git", "worktree", "add", "-q", "-b", "factory/k", str(wt), "develop", cwd=repo)
    make_job(jobs, "j", phase="closed", worktree=str(wt))
    h = hold(tmp_path, "git_lock")
    try:
        assert call(F.cmd_gc, True) == 0
        assert f"- keep worktree {wt.name}: lock busy" in capsys.readouterr().out
        assert wt.is_dir()
        assert {(r["kind"], r.get("where")) for r in log_rows()} == {("lock-busy", "gc")}
    finally:
        let_go(h)
    assert call(F.cmd_gc, True) == 0
    assert f"- remove worktree {wt.name}" in capsys.readouterr().out
    assert not wt.exists()


def test_verify_worktree_add_waits_for_git_lock_inside_its_budget(jobs, tmp_path, monkeypatch):
    """Q4: the verifier's direct `worktree add` (its own process group and
    timeout) runs under git.lock. A lock busy for the whole budget is a
    failed add inside that budget, never a wait of PAR_LOCK_WAIT."""
    set_par_mode("shadow")
    repo = git_repo(tmp_path)
    monkeypatch.setattr(F, "REPO", repo)
    monkeypatch.setattr(F, "WORKTREES", tmp_path / "wts")
    sha = sh("git", "rev-parse", "HEAD", cwd=repo)
    path = tmp_path / "wts" / f"verify-{'a' * 2 * F.VERIFY_TOKEN_BYTES}-abcd"
    h = hold(tmp_path, "git_lock")
    try:
        t0 = time.monotonic()
        assert F.verify_worktree_add(path, sha, timeout=1.5) is False
        assert time.monotonic() - t0 < 5 and not path.exists()
        # Fix round 1 minor: the give-up row names the verifier.
        assert [(r["kind"], r.get("where")) for r in log_rows()] == [("lock-busy", "verify-add")]
    finally:
        let_go(h)
    assert F.verify_worktree_add(path, sha, timeout=30) is True and path.is_dir()
    assert F._GIT_LOCK.fd is None
    F.verify_worktree_remove(path)
    assert not path.exists()


def test_push_takes_git_lock_and_keeps_its_failure_text(jobs, tmp_path, monkeypatch, capsys):
    """cmd_push's direct `git push` goes through _git_run: git.lock and
    the timeout in shadow, and the same `push failed: ...` on a failure."""
    set_par_mode("shadow")
    wt = git_repo(tmp_path)
    (wt / "a.py").write_text("x = 1\n")
    sh("git", "add", "a.py", cwd=wt)
    sh("git", "commit", "-qm", "feat: a", cwd=wt)
    monkeypatch.setattr(F, "REPO", wt)
    make_job(jobs, "j", phase="approve", worktree=str(wt), branch="factory/j")
    (jobs / "j" / "decision.md").write_text("APPROVE\n")
    monkeypatch.setattr(F, "approval_problems", lambda d, *args: [])
    monkeypatch.setattr(F, "cmd_preflight", lambda job, **k: None)
    taken = []
    real = F.git_lock
    monkeypatch.setattr(F, "git_lock", lambda: taken.append(1) or real())
    assert call(F.cmd_push, "j") == 0
    assert "PUSHED factory/j" in capsys.readouterr().out and taken
    assert sh("git", "ls-remote", "origin", "refs/heads/factory/j", cwd=wt)
    (wt / "b.py").write_text("y = 1\n")
    sh("git", "add", "b.py", cwd=wt)
    sh("git", "commit", "-qm", "feat: b", cwd=wt)
    sh("git", "remote", "set-url", "--push", "origin", str(tmp_path / "gone.git"), cwd=wt)
    F.STORE.docs["j"].update(phase="approve")
    assert call(F.cmd_push, "j") == 2
    assert "factory: push failed: " in capsys.readouterr().err


# ------------------------------------------------- 1: mode off is today --

F0 = load_module("factory_pre_parallel", BIN.parent / "tests" / "reference" / "factory.pre-parallel")
# Fresh loads whose paths are still the import-time ones (the conftest guard
# moves some of F's before a test runs): par_driver.point reads them.
REF = {F.__name__: load_module("factory_ref", BIN / os.environ.get("FACTORY_BIN", "factory"))}
T0 = 1_800_000_000.0   # frozen time.time for the differential run
ENV_DATE = "2026-11-26T10:00:00+00:00"


class _FrozenDateTime(_dt.datetime):
    @classmethod
    def now(cls, tz=None):
        return cls(2026, 11, 26, 10, 0, 0, tzinfo=tz)


class _FrozenDate(_dt.date):
    @classmethod
    def today(cls):
        return cls(2026, 11, 26)


FROZEN_DT = types.SimpleNamespace(**{k: getattr(_dt, k) for k in dir(_dt) if not k.startswith("__")})
FROZEN_DT.datetime, FROZEN_DT.date = _FrozenDateTime, _FrozenDate


def scenario(M, root: Path, monkeypatch, capsys, git_log: list, mode: str | None,
             owner_sets: bool = False) -> list:
    """One scripted pass over the existing commands, on the module M, in a
    folder of its own with its own origin and clone. Returns one row per
    step: argv, exit code, stdout, stderr and the stored documents, with
    the folder replaced by <ROOT> and the idle seconds blanked.

    owner_sets (Step 3 fix round, item 8): three more steps at the very
    end, the owner's `F set <job> overlap_ok=` with `123`, an empty value
    and `null` (the owner check is faked on M). Goal 3 row i lets them
    differ, and as the last steps they change no other row."""
    # The commit gates have dedicated tests. Hold their outcomes constant
    # here so the git trace measures coordination, not scanner preparation.
    for key in F.CODEX_ENV:
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setattr(M, "staged_secrets", lambda wt, only, **kwargs: False)
    if hasattr(M, "check_commit_tests"):
        monkeypatch.setattr(M, "check_commit_tests", lambda job, wt: (None, b""))
    # Session history is tested separately and did not exist in the reference helper.
    if hasattr(M, "note_session"):
        monkeypatch.setattr(M, "note_session", lambda job, sid: None)
    # The origin here is a local folder: publication allows only https and ssh.
    if hasattr(M, "PUBLISH_GIT_PROTOCOLS"):
        monkeypatch.setattr(M, "PUBLISH_GIT_PROTOCOLS", "https:ssh:file")
    root.mkdir()
    origin, repo = root / "origin.git", root / "repo"
    sh("git", "init", "-q", "--bare", "-b", "develop", str(origin), cwd=root)
    sh("git", "clone", "-q", str(origin), str(repo), cwd=root)
    sh("git", "config", "user.email", "t@example.com", cwd=repo)
    sh("git", "config", "user.name", "t", cwd=repo)
    (repo / "README").write_text("x\n")
    sh("git", "add", "README", cwd=repo)
    sh("git", "commit", "-qm", "base", cwd=repo)
    sh("git", "push", "-q", "origin", "develop", cwd=repo)
    fac = root / "factory"
    par_driver.point(M, fac, repo, setter=monkeypatch.setattr, ref=REF.get(M.__name__, M))
    (fac / "jobs").mkdir(parents=True)
    if mode:
        (fac / "parallel.mode").write_text(mode + "\n")   # the old helper never reads it
    store = FakeLinear()
    for name, val in (("STORE", store), ("SETTLE", 0), ("KEY_FILE", root / "linear.key"),
                      ("claude_ancestor", lambda: None), ("secrets", lambda text, where: []),
                      ("dt", FROZEN_DT), ("verify_inbound_blocked", lambda: True),
                      ("verify_orphan_sandboxed", lambda: []), ("node_version", lambda: "24.1.0"),
                      ("chromium_missing", lambda: False), ("_sandbox_check", lambda: None)):
        monkeypatch.setattr(M, name, val)
    prs = {"state": "OPEN"}
    # The load flake (Step 5): with several pytest sessions at once, another
    # session's run of this test binds the same port block for the same job
    # id at the same moment (port_free binds 127.0.0.1), and init picks the
    # next block in one helper only. port_free is the same function in both
    # helpers: here it answers "free" and records every port asked, and each
    # row compares those ports too, so the pick is still checked.
    probes: list = []
    monkeypatch.setattr(M, "port_free", lambda port: probes.append(port) is None)

    def gh(*args, **kw):
        if args[:2] == ("pr", "view"):
            return subprocess.CompletedProcess(args, 0, json.dumps({"state": prs["state"]}), "")
        return subprocess.CompletedProcess(args, 0, "[]", "")
    monkeypatch.setattr(M, "gh", gh)
    counter = {"n": 0}

    def urandom(n):
        counter["n"] += 1
        return (counter["n"].to_bytes(4, "big") * (n // 4 + 1))[:n]
    roots = sorted({str(root), os.path.realpath(root)}, key=len, reverse=True)

    def norm(text: str) -> str:
        for r in roots:
            text = text.replace(r, "<ROOT>")
        return re.sub(r'"idle_s": -?\d+', '"idle_s": N', text)

    rows = []
    mark = len(git_log)
    pmark = 0

    def step(*argv, owner: bool = False):
        nonlocal mark, pmark
        with monkeypatch.context() as m:
            if owner:
                m.setattr(M, "is_owner", lambda *a, **k: True)
                m.setattr(M, "owner_terminal", lambda: True, raising=False)   # GOO-907
            m.setattr(time, "time", lambda: T0)
            m.setattr(os, "urandom", urandom)
            m.setattr(sys, "argv", ["factory", *argv])
            code = call(M.run)
        out, err = capsys.readouterr()
        rows.append({"argv": norm(" ".join(argv)), "code": code, "out": norm(out), "err": norm(err),
                     "docs": norm(json.dumps(store.docs, sort_keys=True)),
                     "git": [norm(json.dumps(c)) for c in git_log[mark:]], "ports": probes[pmark:]})
        mark, pmark = len(git_log), len(probes)
        return code

    def doc(job):
        return store.docs[job]

    def side(*argv, out: str | None = None):
        """Build step 5: a call the new skill makes that the old helper has
        no command for (spec 5.7, "A pass with the mode off"): run on the
        new helper only, kept out of the compared rows. With the mode off
        (or no file) it prints `out`, exits 0, writes no document and runs
        no git; in shadow it exits 0 too."""
        nonlocal mark, pmark
        if not hasattr(M, "cmd_slot"):
            return
        docs = json.dumps(store.docs, sort_keys=True)
        with monkeypatch.context() as m:
            m.setattr(time, "time", lambda: T0)
            m.setattr(os, "urandom", urandom)
            m.setattr(sys, "argv", ["factory", *argv])
            code = call(M.run)
        got, err = capsys.readouterr()
        assert code == 0, (argv, got, err)
        if mode in (None, "off"):
            assert (got, err) == (out, ""), argv
            assert json.dumps(store.docs, sort_keys=True) == docs and git_log[mark:] == [], argv
        mark, pmark = len(git_log), len(probes)

    assert step("doctor") == 0
    assert step("init", "fix", "the", "thing", "--linear", "GOO-812") == 0
    job = next(iter(store.docs))
    assert step("init", "a", "second", "thing", "--linear", "GOO-813") == 1   # unfinished job
    assert step("list") == 0
    assert step("active") == 0
    side("slot", out='{"mode": "off", "go": true, "new": true, "resume": true}\n')
    assert step("claim", job) == 0
    side("files", job, out='{"mode": "off"}\n')
    assert step("set", job, "phase=build", "round=1") == 0
    wt = Path(M.read_local(job)["worktree"])
    (wt / "a.py").write_text("x = 1\n")
    (M.JOBS / job / "build.md").write_text("STATUS: READY\nCOMMIT: feat: add a\n")
    assert step("commit", job) == 0
    assert step("commit", job) == 1   # nothing to commit
    assert step("stats") == 0
    doc(job).update(phase="approve", lenses_round={"1": ["code", "security"]})
    (M.JOBS / job / "decision.md").write_text("APPROVE\n")
    monkeypatch.setattr(M, "approval_problems", lambda d, *args: [])
    monkeypatch.setattr(M, "cmd_preflight", lambda job, **k: None)
    assert step("push", job) == 0
    doc(job).update(phase="pr-open", pr=5)
    note = root / "note.md"
    note.write_text("CI failed on the lint step\n")
    assert step("reopen", job, "--to", "build", "--note", str(note)) == 0
    # Spec 5.7 (goal 3 row d): the new skill runs F claim right after a reopen.
    assert step("claim", job) == 0
    assert step("claimable", "GOO-812", "GOO-813") == 0
    assert step("gc") == 0
    doc(job).update(phase="pr-open")
    prs["state"] = "CLOSED"
    assert step("gc", "--apply") == 0
    assert step("list") == 0
    assert step("stats") == 0
    assert step("init", "a", "second", "thing", "--linear", "GOO-813") == 0
    assert step("doctor") == 0
    if owner_sets:
        for v in ("123", "", "null"):
            step("set", job, f"overlap_ok={v}", owner=True)
    return rows


GOO_868_NAMES = ["diff", "--cached", "--name-only", "-z", "--no-renames", "--diff-filter=d"]


def pre_goo_868(calls: list) -> list:
    """A commit's git trace as it was before GOO-868: no file-name scan,
    and the staged diff read with textconv and external diff drivers. And
    before the publication pins: no read of the git config's scopes or of
    the nested repositories' gitlinks."""
    out = []
    for c in map(json.loads, calls):
        argv = c[1]
        if any(argv[i:i + len(GOO_868_NAMES)] == GOO_868_NAMES for i in range(len(argv))):
            continue
        if argv[:3] == ["git", "config", "--list"] or argv[-3:] == ["ls-files", "--stage", "-z"]:
            continue
        if "--cached" in argv and "--text" in argv:
            c[1] = [x for x in argv if x not in ("--no-ext-diff", "--no-textconv")]
        out.append(c)
    return out


def without_next(row: dict) -> dict:
    """GOO-884: a command F.NEXT_PLAN covers ends its stdout with the
    `next` field (the last key of its JSON answer, or a last line
    `NEXT: {...}`) that the reference helper never printed. The row with
    it taken out, so the rest still compares byte for byte."""
    cmd = row["argv"].split()[0]
    if cmd not in F.NEXT_PLAN:
        return row
    out = re.sub(r'NEXT: \{"next": "[a-z_]+"\}\n\Z', "", row["out"])
    if out == row["out"]:
        out = re.sub(r',?\n?\s*"next": "[a-z_]+"(\n?)\}(\n?)\Z', r"\1}\2", out)
    assert out != row["out"], row
    return {**row, "out": out}


@pytest.mark.parametrize("mode", [None, "off"])
def test_mode_off_is_todays_behaviour(tmp_path, monkeypatch, capsys, mode):
    """1 (first part): the same scripted pass through the old helper
    (tests/reference/factory.pre-parallel) and the new one, with time, randomness and
    the date frozen, gives the same stdout, stderr, exit codes, stored
    documents and git calls, with no mode file and with `off`. No git call
    gets a timeout and no lock or log file is made."""
    for k in ("CLAUDECODE", "CLAUDE_CODE_ENTRYPOINT", "CLAUDE_PID", "FACTORY_BUDGET_LIMITS"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "sess-diff")
    monkeypatch.setenv("FACTORY_HOST", "mini")
    for k in ("GIT_AUTHOR_DATE", "GIT_COMMITTER_DATE"):
        monkeypatch.setenv(k, ENV_DATE)
    git_log: list = []
    real_run, real_popen = subprocess.run, subprocess.Popen

    def rec(args, kw, how):
        argv = list(args[0] if args else kw.get("args"))
        if argv and argv[0] == "git":
            cwd = kw.get("cwd")
            git_log.append([how, argv, str(cwd) if cwd is not None else None,
                            sorted(k for k in kw if k != "cwd")])

    def run(*args, **kw):
        rec(args, kw, "run")
        return real_run(*args, **kw)

    def popen(*args, **kw):
        rec(args, kw, "popen")
        return real_popen(*args, **kw)
    monkeypatch.setattr(subprocess, "run", run)
    monkeypatch.setattr(subprocess, "Popen", popen)
    # The old helper commits as git's config says and stores no commit_email:
    # so does the new one here (GOO-825 has its own tests).
    monkeypatch.setattr(F, "COMMIT_EMAIL", "")
    old = scenario(F0, tmp_path / "old", monkeypatch, capsys, git_log, mode, owner_sets=True)
    n_old = len(git_log)
    new = scenario(F, tmp_path / "new", monkeypatch, capsys, git_log, mode, owner_sets=True)
    assert Path(F.PAR_MODE_FILE) == tmp_path / "new" / "factory" / "parallel.mode"
    assert Path(F.PAR_MODE_FILE).exists() == bool(mode)
    # Step 2: `F doctor` gains one key, `parallel`, in every mode (the plan's
    # install check reads PAR_VERSION there with the mode off). Everything
    # else it prints is compared byte for byte.
    doctors = [b for b in new if b["argv"] == "doctor"]
    assert len(doctors) == 2
    for b in doctors:
        out = json.loads(b["out"])
        assert list(out)[-1] == "parallel"
        blk = out.pop("parallel")
        assert {k: blk[k] for k in ("mode", "slots", "since", "version")} == {
            "mode": "off", "slots": None, "since": None, "version": F.PAR_VERSION}
        assert isinstance(blk["free_gb"], float)
        assert (blk["waiting"], blk["migration_holders"], blk["warnings"]) == ([], [], [])
        # GOO-866: and `plugin`, just before it.
        assert list(out)[-1] == "plugin" and set(out.pop("plugin")) >= {"claude", "codex"}
        # GOO-911: and the self-check's `helper_files`, before `verify`.
        assert out.pop("helper_files").startswith(("ok: ", "not checked: "))
        b["out"] = json.dumps(out, indent=2) + "\n"
    # Goal 3 row i (Step 3 fix round, item 8): the owner's overlap_ok. The
    # old helper stores any value as written (`123` as a number, an empty
    # value as ""); the new one stores a list of job ids and refuses an
    # empty value with exit 2, storing nothing. `null` clears it in both.
    assert len(old) == len(new)
    (o1, o2, o3), (n1, n2, n3) = old[-3:], new[-3:]
    del old[-3:], new[-3:]

    def ok_values(r):
        return [d["overlap_ok"] for d in json.loads(r["docs"]).values() if "overlap_ok" in d]
    assert [r["code"] for r in (o1, o2, o3)] == [0, 0, 0] and [r["code"] for r in (n1, n2, n3)] == [0, 2, 0]
    assert (ok_values(o1), ok_values(o2), ok_values(o3)) == ([123], [""], [None])
    assert (ok_values(n1), ok_values(n2), ok_values(n3)) == ([["123"]], [["123"]], [None])
    assert n2["docs"] == n1["docs"] and n2["out"] == ""
    assert "overlap_ok takes job ids" in n2["err"] and o2["err"] == ""
    assert all(r["git"] == [] for r in (o1, o2, o3, n1, n2, n3))
    push_call_delta = goo_868_delta = 0
    new = [without_next(b) for b in new]
    # GOO-880: the projected decision also notes its writer (none here).
    # GOO-906: and the home Mac stores its writer-check decision (`off`
    # here: the frozen date is before WRITERS_DEFAULT_SINCE).
    for b in new:
        b["docs"] = b["docs"].replace(', "writer": null', "").replace(', "writers_off": true', "")
        b["out"] = b["out"].replace('\n  "writers_off": true,', "")
    # Phase history: a save that changes the phase also records the change.
    # The old helper has no such rows; everything else is compared as before.
    recorded: dict = {}
    for b in new:
        for d in json.loads(b["docs"]).values():
            if d.get("phase_history"):
                recorded[d["linear"]] = [(r["from"], r["to"]) for r in d["phase_history"]]
        b["docs"] = re.sub(r'"phase_history": \[[^\]]*\], ', "", b["docs"])
        b["out"] = re.sub(r',\n  "phase_history": \[\n.*?\n  \]', "", b["out"], flags=re.S)
    assert recorded == {
        "GOO-812": [(None, "spec"), ("spec", "build"), ("approve", "pushed"),
                    ("pr-open", "build"), ("pr-open", "closed")],
        "GOO-813": [(None, "spec")]}
    for a, b in zip(old, new):
        if a["argv"].startswith("init ") and a["code"] == 0:
            # Init now passes its recorded base SHA to worktree add. Compare
            # every other argument and call against the original trace.
            job = json.loads(a["out"])
            for i, entry in enumerate(a["git"]):
                trace = json.loads(entry)
                if trace[1][:3] == ["git", "worktree", "add"]:
                    assert trace[1][-1] == job["base"]
                    trace[1][-1] = job["base_sha"]
                    a["git"][i] = json.dumps(trace)
        if a["argv"].startswith("push "):
            # The publication guard deliberately changed the git calls. Keep
            # the parity check for the rest of the push's visible behavior.
            job = b["argv"].split()[1]
            branch = f"factory/{job}"
            head = b["out"].strip().split()[-1]
            dest = f"refs/heads/{branch}"
            old_push, = [c[1] for c in map(json.loads, a["git"]) if c[0] == "run" and c[1][:2] == ["git", "push"]]
            new_push, = [c[1] for c in map(json.loads, b["git"]) if c[0] == "run" and c[1][:2] == ["git", "push"]]
            assert old_push == ["git", "push", "-u", "origin", f"{branch}:{branch}"]
            assert new_push == ["git", "push", "--no-follow-tags", "--recurse-submodules=no",
                                f"--force-with-lease={dest}:", "origin", f"{head}:{dest}"]
            push_call_delta = len(b["git"]) - len(a["git"])
            assert {k: v for k, v in a.items() if k != "git"} == {k: v for k, v in b.items() if k != "git"}
        elif a["argv"].startswith("commit "):
            # GOO-868: the commit's personal-data scan reads the staged diff
            # without textconv or an external diff driver, and scans the
            # staged file names too. Every other git call stays the same.
            assert {k: v for k, v in a.items() if k != "git"} == {k: v for k, v in b.items() if k != "git"}
            assert [json.loads(c) for c in a["git"]] == pre_goo_868(b["git"]), a["argv"]
            goo_868_delta += len(b["git"]) - len(a["git"])
        else:
            assert a == b, a["argv"]
    # The port pick ran (two inits made a job, so each asked a port block).
    assert sum(1 for r in new if r["ports"]) >= 2, [r["argv"] for r in new if r["ports"]]
    assert not any("timeout" in c[3] for c in git_log), [c for c in git_log if "timeout" in c[3]]
    assert n_old * 2 + push_call_delta + goo_868_delta == len(git_log)
    fac = tmp_path / "new" / "factory"
    assert not (fac / "parallel.lock").exists() and not (fac / "git.lock").exists()
    assert not (fac / "parallel-log.jsonl").exists()


# ------------------------------------------- step 2: F parallel, doctor --

class NoLinear:
    """A store that fails the test on any use: proves no Linear call."""

    def __getattr__(self, name):
        raise AssertionError(f"a Linear call: STORE.{name}")


def par_json(capsys) -> dict:
    return json.loads(capsys.readouterr().out.strip().splitlines()[-1])


def as_session(monkeypatch, tty: bool = False) -> None:
    """A Claude session: its session id, and a terminal on stdin or none."""
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "loop")
    if tty:
        monkeypatch.setattr(F.sys, "stdin", type("T", (), {"isatty": lambda self: True})())
    else:
        monkeypatch.setattr(F.sys, "stdin", io.StringIO(""))


WRITES = (["off"], ["shadow"], ["on"], ["on", "--slots", "0"], ["on", "--slots", "1"],
          ["on", "--slots", "2"])


def test_parallel_mode_is_set_only_by_the_owner(jobs, monkeypatch, capsys):
    """2: a session is refused, with or without a terminal, and writes no
    file; the owner sets every mode. No path makes a Linear call."""
    monkeypatch.setattr(F, "STORE", NoLinear())
    monkeypatch.setattr(F, "PAR_ON_READY", True)      # as in build step 6
    for tty in (False, True):
        as_session(monkeypatch, tty)
        for argv in WRITES:
            assert call(F.cmd_parallel, list(argv)) == 1, argv
            err = capsys.readouterr().err
            assert "only the owner sets the parallel mode, from their own terminal" in err
        assert not Path(F.PAR_MODE_FILE).exists()
        assert call(F.cmd_parallel, []) == 0            # a session may read it
        assert par_json(capsys)["mode"] == "off"
    as_owner(monkeypatch)
    for argv in WRITES:
        assert call(F.cmd_parallel, list(argv)) == 0, argv
        assert par_json(capsys)["mode"] == argv[0]
    assert not list(Path(F.PAR_MODE_FILE).parent.glob("parallel.mode.*"))   # no temp left
    assert not Path(F.PAR_LOCK).exists() and not Path(F.PAR_GIT_LOCK).exists()
    assert not Path(F.PAR_LOG).exists()


def test_parallel_on_is_refused_until_build_step_6(jobs, monkeypatch, capsys):
    """Design review D-c R1 (fix rounds 1 and 2 of step 5): the owner's `F
    parallel on` is refused (exit 2, `not in this build`, no file) while
    PAR_ON_READY is False, as in an install of build step 5 alone; off and
    shadow are set; usage errors still exit 2 first. Build step 6 sets it
    True (test_on_ready_is_true_in_this_build)."""
    monkeypatch.setattr(F, "STORE", NoLinear())
    as_owner(monkeypatch)
    monkeypatch.setattr(F, "PAR_ON_READY", False)
    for argv in (["on"], ["on", "--slots", "1"], ["on", "--slots", "0"]):
        assert call(F.cmd_parallel, list(argv)) == 2, argv
        assert "parallel mode on is not in this build" in capsys.readouterr().err
        assert not Path(F.PAR_MODE_FILE).exists()
    assert call(F.cmd_parallel, ["on", "--slots", "7"]) == 2
    capsys.readouterr()
    assert call(F.cmd_parallel, ["shadow"]) == 0 and par_json(capsys)["mode"] == "shadow"


def test_parallel_from_a_session_process_is_refused(tmp_path):
    """The done-check from a Claude session, as a real process: the helper's
    own is_owner (no patch) refuses every write and leaves no file."""
    for argv in WRITES:
        r = subprocess.run([sys.executable, str(DRIVER), "parallel", *argv], cwd=str(TESTS),
                           env=child_env(tmp_path), stdin=subprocess.DEVNULL,
                           capture_output=True, text=True, timeout=60)
        assert r.returncode == 1, (argv, r.stderr)
        assert "only the owner sets the parallel mode" in r.stderr
    assert not (tmp_path / "parallel.mode").exists() and not (tmp_path / "store.json").exists()
    r = subprocess.run([sys.executable, str(DRIVER), "parallel"], cwd=str(TESTS),
                       env=child_env(tmp_path), stdin=subprocess.DEVNULL,
                       capture_output=True, text=True, timeout=60)
    assert r.returncode == 0 and json.loads(r.stdout) == {
        "mode": "off", "slots": None, "since": None, "host": "mini", "version": F.PAR_VERSION}
    assert not (tmp_path / "store.json").exists()


def test_parallel_prints_mode_slots_since_host_version(jobs, monkeypatch, capsys):
    """The JSON of `F parallel`, read and after each write, and the file each
    write leaves. `slots` is null outside `on`; `on` defaults to 2 slots and
    stores today's date."""
    monkeypatch.setattr(F, "STORE", NoLinear())
    monkeypatch.setattr(F, "PAR_ON_READY", True)      # as in build step 6
    today = _dt.date.today().isoformat()
    keys = ["mode", "slots", "since", "host", "version"]
    assert call(F.cmd_parallel, []) == 0
    out = capsys.readouterr().out
    assert out.endswith("\n") and list(json.loads(out)) == keys
    assert json.loads(out) == {"mode": "off", "slots": None, "since": None, "host": "mini",
                               "version": F.PAR_VERSION}
    as_owner(monkeypatch)
    for argv, text, want in (
            (["shadow"], "shadow\n", ["shadow", None, None]),
            (["on"], f"on 2 {today}\n", ["on", 2, today]),
            (["off"], "off\n", ["off", None, None]),
            (["on", "--slots", "0"], f"on 0 {today}\n", ["on", 0, today]),
            (["on", "--slots", "1"], f"on 1 {today}\n", ["on", 1, today])):
        assert call(F.cmd_parallel, argv) == 0, argv
        assert Path(F.PAR_MODE_FILE).read_text() == text
        assert par_json(capsys) == dict(zip(keys, want + ["mini", F.PAR_VERSION]))
        assert call(F.cmd_parallel, []) == 0
        assert par_json(capsys) == dict(zip(keys, want + ["mini", F.PAR_VERSION]))
    monkeypatch.setenv("FACTORY_HOST", "MBP")
    assert call(F.cmd_parallel, []) == 0 and par_json(capsys)["host"] == "mbp"


def test_parallel_writes_through_a_process_id_temp_name(jobs, monkeypatch, capsys):
    """2.5: `parallel.mode.<pid>.tmp`, then a rename; nothing is left."""
    as_owner(monkeypatch)
    seen = []
    real = Path.replace

    def spy(self, target):
        seen.append((self.name, Path(target).name))
        return real(self, target)
    monkeypatch.setattr(Path, "replace", spy)
    assert call(F.cmd_parallel, ["shadow"]) == 0
    assert seen == [(f"parallel.mode.{os.getpid()}.tmp", "parallel.mode")]
    assert sorted(p.name for p in Path(F.PAR_MODE_FILE).parent.glob("parallel.mode*")) == [
        "parallel.mode"]


def test_parallel_on_keeps_since_when_only_slots_change(jobs, monkeypatch, capsys):
    """Q3: `on` on a Mac that is already `on` changes only the slots; from
    any other mode `on` stores today's date."""
    as_owner(monkeypatch)
    monkeypatch.setattr(F, "PAR_ON_READY", True)      # as in build step 6
    today = _dt.date.today().isoformat()
    Path(F.PAR_MODE_FILE).write_text("on 2 2026-11-20\n")
    for argv, text in ((["on", "--slots", "0"], "on 0 2026-11-20\n"),
                       (["on"], "on 2 2026-11-20\n"),
                       (["on", "--slots", "1"], "on 1 2026-11-20\n")):
        assert call(F.cmd_parallel, argv) == 0
        assert Path(F.PAR_MODE_FILE).read_text() == text
        assert par_json(capsys)["since"] == "2026-11-20"
    assert call(F.cmd_parallel, ["shadow"]) == 0
    assert call(F.cmd_parallel, ["on", "--slots", "1"]) == 0
    assert Path(F.PAR_MODE_FILE).read_text() == f"on 1 {today}\n"
    Path(F.PAR_MODE_FILE).write_text("on 9 2026-11-20\n")     # malformed: read as off
    assert call(F.cmd_parallel, ["on"]) == 0
    assert Path(F.PAR_MODE_FILE).read_text() == f"on 2 {today}\n"


BAD_USAGE = (["bogus"], ["ON"], ["gate"], ["shadow", "--slots", "1"], ["off", "--slots", "0"],
             ["--slots", "1"], ["on", "--slots"], ["on", "--slots", "5"], ["on", "--slots", "-1"],
             ["on", "--slots", "x"], ["on", "--slots", ""], ["on", "2"], ["on", "--slots=1"],
             ["on", "--slots", "1", "--slots", "2"], ["on", "--slots", "1", "x"], ["off", "x"],
             ["shadow", "shadow"], ["on", "--since", "2026-11-20"],
             ["on", "--slots", "\u0662"], ["on", "--slots", "\uff11"])   # ASCII digits only


@pytest.mark.parametrize("argv", BAD_USAGE, ids=lambda a: " ".join(a) or "empty")
def test_parallel_usage_errors_exit_2(jobs, monkeypatch, capsys, argv):
    """Usage errors exit 2 before the owner check: also for a session, and
    no file is written. No Linear call."""
    monkeypatch.setattr(F, "STORE", NoLinear())
    for who in ("session", "owner"):
        if who == "session":
            as_session(monkeypatch)
        else:
            as_owner(monkeypatch)
        assert call(F.cmd_parallel, list(argv)) == 2, (who, argv)
        err = capsys.readouterr().err
        assert "usage: parallel [off | shadow | on [--slots N]]" in err
        assert not Path(F.PAR_MODE_FILE).exists()


def test_parallel_is_dispatched_and_documented(jobs, monkeypatch, capsys):
    """`F parallel` runs through main() with any argument list, and the
    command table names it."""
    monkeypatch.setattr(F, "STORE", NoLinear())
    monkeypatch.setattr(F.sys, "argv", ["factory", "parallel"])
    assert call(F.run) == 0 and par_json(capsys)["mode"] == "off"
    monkeypatch.setattr(F.sys, "argv", ["factory", "parallel", "on", "--slots", "7"])
    assert call(F.run) == 2
    as_owner(monkeypatch)
    monkeypatch.setattr(F, "PAR_ON_READY", True)      # as in build step 6
    monkeypatch.setattr(F.sys, "argv", ["factory", "parallel", "on", "--slots", "1"])
    assert call(F.run) == 0 and par_json(capsys)["slots"] == 1
    assert "parallel [off | shadow | on [--slots N]]" in F.__doc__


# ------------------------------------------------------------- doctor --

def doctor_setup(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(F, "KEY_FILE", tmp_path / "linear.key")
    monkeypatch.setattr(F, "verify_doctor", lambda: {"mode": "off"})


def run_doctor(capsys) -> tuple:
    code = call(F.cmd_doctor)
    out = json.loads(capsys.readouterr().out)
    return code, out


class CountingLinear(FakeLinear):
    def __init__(self):
        super().__init__()
        self.calls = []

    def __getattribute__(self, name):
        if name in ("get", "list", "write", "ping", "create_issue", "put_doc"):
            object.__getattribute__(self, "calls").append(name)
        return object.__getattribute__(self, name)


def test_doctor_has_the_parallel_block_and_keeps_its_exit_code(jobs, monkeypatch, tmp_path, capsys):
    """Linear offline: exit 1 as today, and the block still prints mode,
    slots, since, version and free disk; the job lists are null and a
    warning says why. Online: exit 0, the same first five keys."""
    doctor_setup(monkeypatch, tmp_path)
    Path(F.PAR_MODE_FILE).write_text("on 2 2026-11-20\n")
    F.STORE.offline = True
    code, out = run_doctor(capsys)
    assert code == 1 and out["linear"].startswith("Linear unreachable")
    # Merge stage-final: stage-ro's owner_chat key sits between them, and
    # (GOO-866) the plugin's state just before parallel.
    assert list(out)[-4:] == ["verify", "owner_chat", "plugin", "parallel"]
    blk = out["parallel"]
    assert list(blk) == ["mode", "slots", "since", "version", "free_gb", "waiting",
                         "migration_holders", "warnings"]
    assert (blk["mode"], blk["slots"], blk["since"], blk["version"]) == ("on", 2, "2026-11-20",
                                                                         F.PAR_VERSION)
    assert isinstance(blk["free_gb"], float) and blk["free_gb"] >= 0
    assert blk["waiting"] is None and blk["migration_holders"] is None
    assert blk["warnings"] == ["Linear unreachable: waiting jobs and migration holders not read"]
    F.STORE.offline = False
    code, out = run_doctor(capsys)
    assert code == 0 and out["jobs_in_linear"] == 0
    assert out["parallel"]["waiting"] == [] and out["parallel"]["warnings"] == []
    monkeypatch.setattr(F.shutil, "disk_usage", lambda p: (_ for _ in ()).throw(OSError("gone")))
    code, out = run_doctor(capsys)
    assert code == 0 and out["parallel"]["free_gb"] is None


def test_doctor_makes_no_linear_call_of_its_own(jobs, monkeypatch, tmp_path, capsys):
    """The block reads the job list doctor already fetched: one ping and one
    list, as today, in every mode."""
    doctor_setup(monkeypatch, tmp_path)
    for mode in (None, "off", "shadow", ON):
        store = CountingLinear()
        monkeypatch.setattr(F, "STORE", store)
        make_job(jobs, "w", phase="blocked", waits_on=[{"job": "h", "kind": "file", "paths": ["a"]}],
                 waiting_since=time.time() - 3600)
        set_par_mode(mode)
        code, out = run_doctor(capsys)
        assert code == 0 and store.calls == ["ping", "list"], (mode, store.calls)
        assert [w["id"] for w in out["parallel"]["waiting"]] == ["w"]


def test_doctor_lists_waiting_jobs_and_migration_holders(jobs, monkeypatch, tmp_path, capsys):
    """Waiting jobs (blocked with waits_on), oldest first, with their holders
    and hours; unmerged jobs that hold a migration class, and a warning when
    two of them hold the same class (spec 4.3). Mode off reads only the
    documents: a held claim (claimed_at) or a recorded real set (actual)."""
    doctor_setup(monkeypatch, tmp_path)
    monkeypatch.setattr(F, "gh", lambda *a, **k: pytest.fail(f"a GitHub call in mode off: {a}"))
    monkeypatch.setattr(F, "_git_run", lambda *a, **k: pytest.fail(f"a git call in mode off: {a}"))
    t = time.time()
    make_job(jobs, "w1", phase="blocked", home="mini", waiting_since=t - 2 * 3600,
             waits_on=[{"job": "h1", "kind": "file", "paths": ["a.py"]},
                       {"job": "h2", "kind": "alembic", "paths": []},
                       {"job": "h1", "kind": "ui", "paths": []}],
             files={"spec_sha": "s", "single": ["alembic"], "predicted": ["a.py"]})
    make_job(jobs, "w0", phase="blocked", home="mbp", waiting_since=t - 30 * 3600,
             waits_on=[{"job": "h2", "kind": "exclusive", "paths": []}])
    make_job(jobs, "b", phase="blocked")                                    # today's blocked: not waiting
    make_job(jobs, "e", phase="blocked", waits_on=[])                       # empty: not waiting
    make_job(jobs, "h1", phase="build", files={"single": ["alembic", "node-deps"], "claimed_at": t,
                                               "predicted": ["backend/alembic/versions/"]})
    make_job(jobs, "h2", phase="pr-open", pr=7, files={"single": ["alembic"], "claimed_at": t,
                                                       "actual": ["backend/alembic/versions/a1.py"]})
    make_job(jobs, "h3", phase="escalated", files={"actual": ["supabase/migrations/1.sql"]})
    make_job(jobs, "m", phase="merged", files={"single": ["alembic"], "actual": ["backend/alembic/env.py"]})
    make_job(jobs, "c", phase="closed", files={"single": ["alembic"], "claimed_at": t})
    make_job(jobs, "n", phase="build", files={"single": ["api-contract"], "claimed_at": t})  # not a migration
    make_job(jobs, "x", phase="build", files="garbled")                     # odd data: ignored
    # Step 1-2 review minor: a woken job is back in spec with its old lists
    # and no claimed_at, and an escalated job that never committed has no
    # real set: neither holds anything.
    make_job(jobs, "wk", phase="spec", files={"spec_sha": "s", "single": ["alembic"],
                                              "predicted": ["backend/alembic/versions/"]})
    make_job(jobs, "e2", phase="escalated", escalated_stage="spec", files={"single": ["alembic"]})
    code, out = run_doctor(capsys)
    blk = out["parallel"]
    assert code == 0 and out["jobs_in_linear"] == 13
    assert blk["waiting"] == [
        {"id": "w0", "home": "mbp", "holder": "h2", "hours": 30.0},
        {"id": "w1", "home": "mini", "holder": "h1, h2", "hours": 2.0}]
    assert blk["migration_holders"] == [
        {"id": "h1", "phase": "build", "classes": ["alembic"]},
        {"id": "h2", "phase": "pr-open", "classes": ["alembic"]},
        {"id": "h3", "phase": "escalated", "classes": ["supabase-migrations"]}]
    assert blk["warnings"] == ["h1 and h2 both hold a migration (alembic): only one "
                               "unmerged job should"]
    json.dumps(out)                                     # the whole block is plain JSON


def test_doctor_waiting_is_sorted_on_the_raw_time(jobs, monkeypatch, tmp_path, capsys):
    """Step 1-2 review minor: two waits 3 minutes apart round to the same
    hours; the older one still comes first, whatever the ids."""
    doctor_setup(monkeypatch, tmp_path)
    t = time.time()
    make_job(jobs, "a", phase="blocked", waiting_since=t - 3600,
             waits_on=[{"job": "h", "kind": "file", "paths": []}])
    make_job(jobs, "z", phase="blocked", waiting_since=t - 3600 - 180,
             waits_on=[{"job": "h", "kind": "file", "paths": []}])
    code, out = run_doctor(capsys)
    assert [w["id"] for w in out["parallel"]["waiting"]] == ["z", "a"]
    assert all("_since" not in w for w in out["parallel"]["waiting"])


def test_doctor_in_shadow_reads_branches_and_github_for_holders(jobs, monkeypatch, tmp_path, capsys):
    """Modes shadow and on: a holder's real set also comes from its local
    branch or its PR's file list (appendix 7), a PR merged on GitHub holds
    nothing (appendix 1, also while Linear still says pr-open), and a job
    whose set is unknown gets a warning."""
    doctor_setup(monkeypatch, tmp_path)
    set_par_mode("shadow")
    repo = git_repo(tmp_path)          # on factory/j, one commit ahead below
    (repo / "backend" / "alembic" / "versions").mkdir(parents=True)
    (repo / "backend" / "alembic" / "versions" / "a1.py").write_text("x = 1\n")
    sh("git", "add", "-A", cwd=repo)
    sh("git", "commit", "-qm", "rev", cwd=repo)
    sh("git", "branch", "factory/empty", "origin/develop", cwd=repo)
    monkeypatch.setattr(F, "REPO", repo)
    calls = []

    def gh(*a, **kw):
        calls.append(a)
        n = a[2]
        if "state" in a:
            return subprocess.CompletedProcess(a, 0, json.dumps({"state": {"8": "MERGED"}.get(n, "OPEN")}), "")
        files = {"9": ["supabase/migrations/2.sql"], "8": ["backend/alembic/versions/b2.py"]}.get(n, [])
        return subprocess.CompletedProcess(a, 0, json.dumps({"files": [{"path": x} for x in files]}), "")
    monkeypatch.setattr(F, "gh", gh)
    make_job(jobs, "j", phase="escalated", branch="factory/j")          # branch: alembic
    make_job(jobs, "p9", phase="pr-open", pr=9, branch="factory/gone")  # PR files: supabase
    make_job(jobs, "p8", phase="pr-open", pr=8, branch="factory/gone8")  # merged on GitHub
    make_job(jobs, "e0", phase="escalated", branch="factory/empty")     # no commit of its own
    make_job(jobs, "u", phase="build", branch="factory/none")            # rule U
    code, out = run_doctor(capsys)
    blk = out["parallel"]
    assert code == 0
    assert blk["migration_holders"] == [
        {"id": "j", "phase": "escalated", "classes": ["alembic"]},
        {"id": "p9", "phase": "pr-open", "classes": ["supabase-migrations"]}]
    assert blk["warnings"] == ["file set unknown (rule U) for u: no claim, no files.actual, no "
                               "branch with commits here and no PR file list"]
    assert sorted(c[2] + ":" + c[-1] for c in calls) == ["8:files", "8:state", "9:files", "9:state"]


def test_doctor_waiting_job_without_a_time_has_no_hours(jobs, monkeypatch, tmp_path, capsys):
    doctor_setup(monkeypatch, tmp_path)
    make_job(jobs, "w", phase="blocked", waits_on=[{"job": "h", "kind": "file", "paths": []}])
    make_job(jobs, "v", phase="blocked", waits_on=[{"kind": "file"}], waiting_since="soon")
    code, out = run_doctor(capsys)
    assert code == 0 and out["parallel"]["waiting"] == [
        {"id": "v", "home": "mini", "holder": "", "hours": None},
        {"id": "w", "home": "mini", "holder": "h", "hours": None}]


@pytest.mark.parametrize("content,warned", [
    (None, False), ("off\n", False), ("shadow\n", False), ("on 1 2026-11-20\n", False),
    ("on 5 2026-11-20\n", True), ("shadwo\n", True), ("", True), ("folder", True)])
def test_doctor_warns_when_the_mode_file_is_read_as_off(jobs, monkeypatch, tmp_path, capsys,
                                                       content, warned):
    """A mode file that is there but is not a valid mode reads as off; doctor
    says so, so the owner sees that their write did not take."""
    doctor_setup(monkeypatch, tmp_path)
    p = Path(F.PAR_MODE_FILE)
    if content == "folder":
        p.mkdir()
    elif content is not None:
        p.write_text(content)
    code, out = run_doctor(capsys)
    w = [x for x in out["parallel"]["warnings"] if "parallel.mode" in x]
    assert code == 0 and bool(w) == warned
    if warned:
        assert out["parallel"]["mode"] == "off"
        assert w == ["parallel.mode is not off, shadow or on <slots> <YYYY-MM-DD>: read as off"]


# ------------------------------------------- step 1-2 review minors --

def test_network_git_is_killed_when_the_helper_is_interrupted(jobs, tmp_path, monkeypatch):
    """Spec 5.5: the network git runs in its own process group. An
    interrupt of the helper (here a KeyboardInterrupt in the wait) kills
    that group before the exception goes on, so no git is left running
    without its timeout."""
    set_par_mode("shadow")
    pidfile = tmp_path / "git.pid"
    folder = fake_git(tmp_path, f'echo $$ > "{pidfile}"\nexec sleep 30\n')
    monkeypatch.setenv("PATH", f"{folder}{os.pathsep}{os.environ['PATH']}")
    real = subprocess.Popen.communicate

    def communicate(self, *a, **k):
        for _ in range(100):
            if pidfile.exists() and pidfile.read_text().strip():
                break
            time.sleep(0.05)
        raise KeyboardInterrupt
    monkeypatch.setattr(subprocess.Popen, "communicate", communicate)
    with pytest.raises(KeyboardInterrupt):
        F._git_run(["fetch", "origin"], tmp_path)
    monkeypatch.setattr(subprocess.Popen, "communicate", real)
    pid = int(pidfile.read_text())
    with pytest.raises(ProcessLookupError):
        os.kill(pid, 0)
    assert F._GIT_LOCK.fd is None          # the lock went with the exception


def test_failed_verify_add_cleans_up_under_the_lock_it_holds(jobs, tmp_path, monkeypatch):
    """Step 1-2 review minor: a failed timed add removes its leftovers while
    git.lock is still held, so the cleanup's remove and prune wait for
    nothing; a lock that took the whole budget starts and removes nothing."""
    set_par_mode("shadow")
    repo = git_repo(tmp_path)
    monkeypatch.setattr(F, "REPO", repo)
    monkeypatch.setattr(F, "WORKTREES", tmp_path / "wts")
    path = tmp_path / "wts" / f"verify-{'a' * 2 * F.VERIFY_TOKEN_BYTES}-abcd"
    seen = []
    real = F.verify_worktree_remove
    monkeypatch.setattr(F, "verify_worktree_remove",
                        lambda p: seen.append(F._GIT_LOCK.fd is not None) or real(p))
    t0 = time.monotonic()
    assert F.verify_worktree_add(path, "0" * 40, timeout=20) is False     # a bad sha: git fails
    assert seen == [True] and time.monotonic() - t0 < 10
    assert F._GIT_LOCK.fd is None and not path.exists()
    seen.clear()
    h = hold(tmp_path, "git_lock")
    try:
        assert F.verify_worktree_add(path, "0" * 40, timeout=1.2) is False
    finally:
        let_go(h)
    assert seen == []                       # nothing was started, so nothing is removed
    set_par_mode("off")                     # mode off: today's order (remove after the add)
    assert F.verify_worktree_add(path, "0" * 40, timeout=20) is False and seen == [False]


def test_gc_keeps_every_worktree_on_a_busy_lock_and_waits_once(jobs, tmp_path, monkeypatch, capsys):
    """Step 1-2 review minor: with git.lock busy, `F gc --apply` exits 0 and
    keeps each worktree with a line: two finished jobs' worktrees, an old
    canary worktree and an old verify worktree. Only the first one waits
    PAR_LOCK_WAIT; the others try the lock once."""
    set_par_mode("shadow")
    repo = git_repo(tmp_path)
    monkeypatch.setattr(F, "REPO", repo)
    wts = tmp_path / "wts"
    monkeypatch.setattr(F, "WORKTREES", wts)
    monkeypatch.setattr(F, "PAR_LOCK_WAIT", 1.0)
    for i, j in enumerate(("j1", "j2")):
        sh("git", "worktree", "add", "-q", "-b", f"factory/{j}", str(wts / f"factory-{j}"), "develop",
           cwd=repo)
        make_job(jobs, j, phase="closed", worktree=str(wts / f"factory-{j}"))
    sh("git", "worktree", "add", "-q", "--detach", str(wts / "canary-x"), "develop", cwd=repo)
    vwt = wts / f"verify-{'b' * 2 * F.VERIFY_TOKEN_BYTES}-abcd"
    sh("git", "worktree", "add", "-q", "--detach", str(vwt), "develop", cwd=repo)
    old = time.time() - 3 * 86400
    for p in (wts / "canary-x", vwt):
        os.utime(p, (old, old))
    h = hold(tmp_path, "git_lock")
    try:
        t0 = time.monotonic()
        assert call(F.cmd_gc, True) == 0
        took = time.monotonic() - t0
        out = capsys.readouterr().out
    finally:
        let_go(h)
    for line in ("- keep worktree factory-j1: lock busy", "- keep worktree factory-j2: lock busy",
                 "- keep canary worktree canary-x: lock busy", f"- keep verify worktree {vwt.name}: lock busy"):
        assert line in out, out
    assert "remove canary worktree" not in out
    assert took < 1.0 + 3.0, took
    assert all(p.is_dir() for p in (wts / "factory-j1", wts / "factory-j2", wts / "canary-x", vwt))
    assert F._GIT_SOFT == [] and F._GIT_LOCK.fd is None
    assert call(F.cmd_gc, True) == 0
    out = capsys.readouterr().out
    assert "- remove worktree factory-j1" in out and "- remove canary worktree canary-x" in out
    assert not (wts / "factory-j1").exists() and not vwt.exists()


def test_a_busy_lock_outside_gc_still_exits_5(jobs, tmp_path, monkeypatch, capsys):
    """The keep-on-busy rule is gc's only: a git writer elsewhere exits 5."""
    set_par_mode("shadow")
    monkeypatch.setattr(F, "PAR_LOCK_WAIT", 0.4)
    monkeypatch.setattr(F, "REPO", tmp_path)
    h = hold(tmp_path, "git_lock")
    try:
        assert call(lambda: F.git("worktree", "prune", cwd=tmp_path)) == 5
        assert "lock busy" in capsys.readouterr().err
    finally:
        let_go(h)


# ----------------------------------------- step 3: the ## Files parser --

FILES_SPEC = """# A title

## Acceptance criteria
1. It works.

## Files
Every file this job will change, create or delete. One per line, in
backticks. A folder (ending in `/`) only for new files.
- `backend/src/api/threads/threads.py`
- `backend/tests/api/threads/` new test file
* `backend/openapi.json` generated
  - `indented/not/an/entry.py` (prose: not at the line start)
Not an entry: prose.
- `./frontend/src/components/chat/Composer.tsx`
- `Backend/src/api/threads/threads.py` the same file in another case

## Verification
- `ignored/after/the/section.py`
"""


def base_repo(tmp_path: Path) -> tuple[Path, str]:
    """A repo with a few real paths, and its head as base_sha."""
    repo = git_repo(tmp_path)
    for p in ("backend/src/api/threads/threads.py", "backend/openapi.json", "backend/tests/__init__.py",
              "frontend/src/components/chat/Composer.tsx", "frontend/package.json", "Makefile",
              "backend/alembic/versions/a1.py", "infrastructure/helm/values.yaml",
              "frontend/src/types/generated/api.d.ts", "docs/engineering/runbook.md"):
        (repo / p).parent.mkdir(parents=True, exist_ok=True)
        (repo / p).write_text("x\n")
    sh("git", "add", "-A", cwd=repo)
    sh("git", "commit", "-qm", "tree", cwd=repo)
    return repo, sh("git", "rev-parse", "HEAD", cwd=repo)


def files_job(jobs: Path, monkeypatch, tmp_path: Path, spec: str | None, jid: str = "j", **kw):
    # Build step 6: in mode on F files needs the caller's own lease
    # (appendix 3), so the job is the calling session's unless a test
    # gives it another lease.
    kw.setdefault("lease", live(F.session_id() or "owner"))
    repo, sha = base_repo(tmp_path)
    monkeypatch.setattr(F, "REPO", repo)
    make_job(jobs, jid, phase="spec", base_sha=sha, **kw)
    if spec is not None:
        (jobs / jid / "spec.md").write_text(spec)
    return repo, sha


def test_files_section_parses_entries_and_ignores_prose():
    """5: every ``- `<path>` <text>`` line of the section (also `*`), and
    nothing else: prose, indented lines, other sections. spec_sha is the
    sha1 of the body with trailing white space stripped per line."""
    entries, sha = F.files_parse(FILES_SPEC)
    assert entries == ["backend/src/api/threads/threads.py", "backend/tests/api/threads/",
                       "backend/openapi.json", "./frontend/src/components/chat/Composer.tsx",
                       "Backend/src/api/threads/threads.py"]
    body = F.section(FILES_SPEC, "Files")
    assert sha == __import__("hashlib").sha1(body.encode()).hexdigest()
    spaced = FILES_SPEC.replace("generated\n", "generated   \n").replace("## Files\n", "## Files  \n")
    assert F.files_parse(spaced)[1] == sha                 # trailing white space: the same hash
    assert F.files_parse(FILES_SPEC.replace("threads.py`\n", "thread.py`\n", 1))[1] != sha
    assert F.files_parse("# t\n\n## Context\nx\n") == ([], None)
    assert F.files_parse("## Files\nNone yet.\n")[0] == []
    paths, probs = F.files_normalize(entries)
    assert probs == []
    assert paths == ["backend/src/api/threads/threads.py", "backend/tests/api/threads/",
                     "backend/openapi.json", "frontend/src/components/chat/Composer.tsx"]
    assert F.files_normalize(["frontend/next-env.d.ts", "a/b.py"]) == (["a/b.py"], [])   # PAR_IGNORE
    assert F.files_parse(FILES_SPEC.replace("Not an entry: prose.", "- not an entry"))[0] == entries


def test_files_list_items_that_are_not_entries_are_problems(jobs, monkeypatch, tmp_path):
    """GOO-867 (4): a `## Files` list item not of the form - `path` was read
    as prose, so a file written without backticks (or with `+` or `1.`) left
    the claim silently; only a section with no entry at all was a problem.
    Each such item is a problem now, named by its number. Prose lines and
    indented lines stay prose."""
    spec = ("# T\n\n## Files\nProse first, `in` backticks.\n- `backend/openapi.json` generated\n"
            "- backend/src/api/threads/threads.py\n+ `Makefile`\n1. `frontend/package.json`\n"
            "-`docs/engineering/runbook.md`\n  - `indented/prose.py`\n* `Makefile`\n\n## Verification\n- x\n")
    files_job(jobs, monkeypatch, tmp_path, spec)
    res = F.files_check(F.load("j"))
    assert res["predicted"] == ["backend/openapi.json", "Makefile"]
    assert [p for p in res["problems"] if "list item" in p] == [
        f"## Files list item {i} is not an entry: write each file as - `path`, and prose without a "
        "list marker" for i in (2, 3, 4, 5)]
    assert len(res["problems"]) == 4
    (jobs / "j" / "spec.md").write_text(FILES_SPEC)
    assert F.files_check(F.load("j"))["problems"] == []


BAD_ENTRIES = [
    ("/Users/jane/dev/app.py", "entry 1: an absolute or home path"),
    ("~/x/y.py", "entry 1: an absolute or home path"),
    ("/etc/hosts", "entry 1: an absolute or home path"),
    ("backend/-Users-jane-dev/a.py", "entry 1: an absolute or home path"),
    ("backend/../secrets.py", "`backend/../secrets.py`: `..` in the path"),
    ("backend/src/*.py", "a wildcard"), ("backend/src/a?.py", "a wildcard"),
    ("backend/src/[ab].py", "a wildcard"),
    ("backend/src/a b.py", "white space in the path"), ("   ", "entry 1: an empty entry"),
    ("a/" * 101 + "x.py", "longer than 200 characters"),
    ("backend//a.py", "an empty or `.` path segment"), ("backend/./a.py", "an empty or `.` path segment"),
    # Step 3 fix round (after Step 4), items 2 and 3 and own review: a line
    # number, an anchor or a list in the file name; a control character; a
    # backslash or a drive letter (named by number: it may hold a user name).
    ("backend/src/threads.py:42", "`backend/src/threads.py:42`: `:`, `#` or `,` in the file name"),
    ("backend/src/threads.py#L10", "`backend/src/threads.py#L10`: `:`, `#` or `,` in the file name"),
    ("a.py,b.py", "`a.py,b.py`: `:`, `#` or `,` in the file name"),
    ("backend/src/new:dir/", "`:`, `#` or `,` in the file name"),
    ("backend/src/a\x00.py", "entry 1: a control character in the path"),
    ("backend/\x1bx.py", "entry 1: a control character in the path"),
    ("backend/a\x7f.py", "entry 1: a control character in the path"),
    ("C:\\Users\\jane\\x.py", "entry 1: a backslash or a drive letter"),
    ("backend\\src\\a.py", "entry 1: a backslash or a drive letter"),
    ("c:/work/x.py", "entry 1: a backslash or a drive letter"),
]


@pytest.mark.parametrize("entry,want", BAD_ENTRIES, ids=[w for _, w in BAD_ENTRIES])
def test_files_normalize_refuses(entry, want):
    paths, probs = F.files_normalize([entry])
    assert paths == [] and len(probs) == 1 and want in probs[0], probs
    assert "/Users/" not in probs[0] and "-Users-" not in probs[0] and "~/" not in probs[0]
    assert "jane" not in probs[0] and "\x00" not in probs[0] and "\x1b" not in probs[0]


@pytest.mark.parametrize("files,problem", [
    ("", "## Files has no entry"),
    (None, "spec.md needs a '## Files' section"),
    ("- `/Users/jane/x.py`\n", "entry 1: an absolute or home path"),
    ("- `backend/../x.py`\n", "`..` in the path"),
    ("- `backend/src/*.py`\n", "a wildcard"),
    ("- `backend/x/~jane/a.py`\n- `/home/jane/a.py`\n", "entry 2: an absolute or home path"),
    ("- `nosuch/dir/a.py`\n", "`nosuch/dir/a.py`: unknown path"),
    ("- `backend/nosuch/a.py`\n", "`backend/nosuch/a.py`: unknown path"),
    ("- `nosuch/a.py`\n", "`nosuch/a.py`: unknown path"),
    # Step 3 fix round, item 6: the parent that passes must be a folder.
    ("- `Makefile/x.py`\n", "`Makefile/x.py`: unknown path"),
    ("- `backend/openapi.json/new/x.py`\n", "`backend/openapi.json/new/x.py`: unknown path"),
    ("- `Makefile/new/`\n", "`Makefile/new/`: unknown path"),
])
def test_files_problems(jobs, monkeypatch, tmp_path, capsys, files, problem):
    """6: each problem exits 2 in mode on with the list; shadow prints the
    same problems and exits 0."""
    spec = "# t\n\n## Acceptance criteria\n1. x\n\n" + ("" if files is None else "## Files\n" + files)
    files_job(jobs, monkeypatch, tmp_path, spec)
    for mode, code in ((ON, 2), ("shadow", 0)):
        set_par_mode(mode)
        assert call(F.cmd_files, "j") == code, mode
        out = json.loads(capsys.readouterr().out)
        assert any(problem in p for p in out["problems"]), out["problems"]
        assert "/Users/" not in json.dumps(out) and "/home/" not in json.dumps(out)


def test_files_accepts_new_files_and_new_folders_under_two_known_segments(jobs, monkeypatch, tmp_path,
                                                                          capsys):
    """6 (appendix 6): a new file or a new folder passes when its first two
    segments exist on the base (a two-segment entry: its first), and a
    repo-root entry has no parent test."""
    files_job(jobs, monkeypatch, tmp_path, "## Files\n" + "".join(f"- `{p}`\n" for p in (
        "frontend/src/features/newthing/hooks/", "backend/src/api/newmod/new.py", "backend/new.py",
        "NEWFILE.md", "backend/src/api/threads/threads.py", "frontend/src/components/chat/")))
    set_par_mode(ON)
    assert call(F.cmd_files, "j") == 0
    out = json.loads(capsys.readouterr().out)
    assert out["problems"] == [] and out["mode"] == "on" and out["id"] == "j"
    assert F.files_exist(["x/y.py"], "0" * 40) == (
        ["x/y.py"], [], "base_sha 000000000000 is not in this repo: the paths could not be checked")


def test_files_folder_without_its_slash_is_read_as_a_folder(jobs, monkeypatch, tmp_path, capsys):
    """Review fix (step 3 round 1): an entry that names a folder on the base
    without the trailing `/` is that folder entry: exclusive when broad, its
    classes, and it covers the files under it. A folder entry that names a
    file is that file. The pair `backend` and `backend/` is one entry."""
    _, sha = files_job(jobs, monkeypatch, tmp_path, "## Files\n" + "".join(f"- `{p}`\n" for p in (
        "backend", "backend/alembic/versions", "infrastructure/helm", "backend/openapi.json/",
        "backend/", "backend/src/api/newmod")))
    set_par_mode(ON)
    assert call(F.cmd_files, "j") == 0
    out = json.loads(capsys.readouterr().out)
    assert out["problems"] == [] and "check_error" not in out
    assert out["predicted"] == ["backend/", "backend/alembic/versions/", "infrastructure/helm/",
                                "backend/openapi.json", "backend/src/api/newmod"]
    assert out["exclusive"] is True and out["single"][:1] == ["alembic"] and "api-contract" in out["single"]
    assert out["implied"] == ["frontend/src/types/generated/api.d.ts"]
    theirs = {"paths": ["backend/alembic/versions/b2.py"], **F.par_classes(["backend/alembic/versions/b2.py"])}
    # GOO-867 (5): `backend/` holds backend/alembic/versions/, so it is in the class too.
    for raw, kinds in ((["backend/alembic/versions"], ["alembic", "file"]),
                       (["infrastructure/helm"], ["exclusive"]), (["backend"], ["alembic", "file", "exclusive"])):
        fixed, probs, err = F.files_exist(raw, sha)
        assert probs == [] and err is None and fixed == [raw[0] + "/"], raw
        mine = {"paths": fixed, **F.par_classes(fixed), "exclusive": F.files_exclusive(fixed)}
        assert [k for k, _ in F.claim_overlaps(mine, theirs, True)] == kinds, raw


@pytest.mark.parametrize("line,flagged", [
    ("- `backend/src/api/threads/threads.py`, `backend/openapi.json` two on one line\n", True),
    ("- `Makefile` and `config.yaml`\n", True),
    ("- `Makefile` see `/Users/jane/dev/x.py`\n", True),
    ("- `backend/openapi.json` regenerate with `make openapi`\n", False),
    ("- `backend/src/api/threads/threads.py` the `settings.debug` flag and `foo.bar()`\n", False),
    ("- `Makefile` see `https://example.com/a/b`\n", False),
    # Step 3 fix round (after Step 4), item 4 and own review: no false
    # positives on routes, MIME types, aliases, versions, `and/or`, and a
    # path the section lists anyway; extension-less file names and a token
    # whose first segment is a folder on the base are paths.
    ("- `backend/src/api/threads/threads.py` the `/api/v1/threads/{id}` endpoint\n", False),
    ("- `backend/src/api/threads/threads.py` the `/api/threads/{id}/archive` route\n", False),
    ("- `backend/src/api/threads/threads.py` and `/api/threads/archive`\n", False),
    ("- `frontend/package.json` returns `application/json`\n", False),
    ("- `backend/openapi.json` for the web `and/or` the CLI\n", False),
    ("- `frontend/package.json` imports `@/store/chat-store`\n", False),
    ("- `infrastructure/helm/values.yaml` sets `policy/v1`\n", False),
    ("- `backend/openapi.json` regenerate `backend/openapi.json` (also `./Backend/openapi.json`)\n", False),
    ("- `backend/openapi.json` like `docs/engineering/runbook.md`\n", False),
    ("- `backend/openapi.json` and `Dockerfile`\n", True),
    ("- `backend/openapi.json` and `CODEOWNERS`\n", True),
    ("- `backend/openapi.json` and `Makefile`\n", True),
    ("- `backend/openapi.json` and `frontend/Dockerfile.prod`\n", True),
    ("- `backend/openapi.json` and `frontend/src/components`\n", True),
    ("- `backend/openapi.json` and `backend/src/newdir/`\n", True),
    ("- `backend/openapi.json` see `/Users/jane/dev`\n", True),
    ("- `backend/openapi.json` see `backend/src/core/database.py:188`\n", True),
    ("- `backend/openapi.json` see `frontend/Dockerfile:12` and `frontend/Makefile#L3`\n", True),
    ("- `backend/openapi.json` with `sqlite+aiosqlite://` and `id-token: write` at `:313`\n", False),
    ("- `backend/src/api/threads/threads.py` around `threads.py:263` and `threads.py#L10`\n", False),
    ("- `backend/src/api/threads/threads.py` and `chat_service.py:273-274`\n", True),
])
def test_files_one_path_per_line(jobs, monkeypatch, tmp_path, capsys, line, flagged):
    """Review fix: a second backticked path on an entry line is not read, so
    it is a problem (exit 2 in mode on), named by the entry's number only.
    Code or a command in backticks is free text, and so is a path that the
    section lists on a line of its own."""
    files_job(jobs, monkeypatch, tmp_path, "## Files\n- `docs/engineering/runbook.md`\n" + line)
    set_par_mode(ON)
    assert call(F.cmd_files, "j") == (2 if flagged else 0)
    out = json.loads(capsys.readouterr().out)
    want = ["entry 2: one path per line (a second path in backticks on the same line is not read)"]
    assert out["problems"] == (want if flagged else [])
    assert "/Users/" not in json.dumps(out)


def test_files_section_with_crlf_line_ends_reads_as_lf():
    """Review fix: CRLF line ends give the same entries and the same
    spec_sha as LF, as the Verification reader does."""
    assert F.files_parse(FILES_SPEC.replace("\n", "\r\n")) == F.files_parse(FILES_SPEC)
    assert F.files_crowded(FILES_SPEC.replace("\n", "\r\n")) == []
    # Step 3 fix round, item 9: the CRLF case with a two-path line, so the
    # assertion can fail (FILES_SPEC alone has none).
    two = FILES_SPEC.replace("generated\n", "generated with `frontend/src/types/generated/api.d.ts`\n")
    want = ["entry 3: one path per line (a second path in backticks on the same line is not read)"]
    assert F.files_crowded(two) == want
    assert F.files_crowded(two.replace("\n", "\r\n")) == want


def test_files_git_failure_is_exit_5_and_not_a_spec_problem(jobs, monkeypatch, tmp_path, capsys):
    """Review fix: git itself failing (no repo, an error, a base not on this
    Mac) is not a problem of the spec: `check_error`, exit 5 in mode on (run
    again), exit 0 in shadow; `problems` keeps only the spec's own."""
    spec = "## Files\n- `backend/src/api/threads/threads.py`\n"
    files_job(jobs, monkeypatch, tmp_path, spec)
    make_job(jobs, "k", phase="spec", base_sha="0" * 40, lease=live(F.session_id()))
    (jobs / "k" / "spec.md").write_text(spec)
    norepo = tmp_path / "norepo"
    norepo.mkdir()
    for job, repo, want in (("k", None, "base_sha 000000000000 is not in this repo"),
                            ("j", norepo, "the paths could not be checked (git cat-file"),
                            ("j", tmp_path / "gone", "the paths could not be checked (git")):
        if repo is not None:
            monkeypatch.setattr(F, "REPO", repo)
        for mode, code in ((ON, 5), ("shadow", 0)):
            set_par_mode(mode)
            assert call(F.cmd_files, job) == code, (job, mode)
            out = json.loads(capsys.readouterr().out)
            assert out["problems"] == [] and out["check_error"].startswith(want), out
    monkeypatch.setattr(F.subprocess, "run", lambda *a, **k: (_ for _ in ()).throw(
        subprocess.TimeoutExpired(a[0], 60)))
    assert F.files_exist(["a/b.py"], "0" * 40)[2].startswith("the paths could not be checked (git")

def test_broad_folder_or_too_many_entries_is_exclusive(jobs, monkeypatch, tmp_path, capsys):
    """7: a folder entry under PAR_PREFIX_MIN_DEPTH segments, or more than
    PAR_MAX_PATHS entries: exclusive, and the job is still valid."""
    assert F.files_exclusive(["backend/src/"]) and F.files_exclusive(["docs/"])
    assert not F.files_exclusive(["backend/src/api/"]) and not F.files_exclusive(["backend/src.py"])
    assert not F.files_exclusive([f"backend/src/f{i}.py" for i in range(40)])
    assert F.files_exclusive([f"backend/src/f{i}.py" for i in range(41)])
    files_job(jobs, monkeypatch, tmp_path, "## Files\n" + "".join(
        f"- `backend/src/api/f{i}.py`\n" for i in range(45)))
    set_par_mode(ON)
    assert call(F.cmd_files, "j") == 0
    out = json.loads(capsys.readouterr().out)
    assert out["exclusive"] is True and out["problems"] == [] and len(out["predicted"]) == 40


NODE_FILES = ["pnpm-lock.yaml", "pnpm-workspace.yaml", ".npmrc"]


def test_expansion_adds_the_lockfile_and_the_contract_pair():
    """8: any package.json brings pnpm-lock.yaml (GOO-900: and the other
    root files of node-deps, pnpm-workspace.yaml and .npmrc); the contract
    files bring each other; a file an entry already covers is not added."""
    assert F.files_expand(["frontend/package.json"]) == NODE_FILES
    assert F.files_expand(["frontend/Package.JSON", "pnpm-lock.yaml"]) == ["pnpm-workspace.yaml", ".npmrc"]
    assert F.files_expand(["frontend/package.json", *NODE_FILES]) == []
    assert F.files_expand(["backend/openapi.json"]) == ["frontend/src/types/generated/api.d.ts"]
    assert F.files_expand(["frontend/src/types/generated/api.d.ts"]) == ["backend/openapi.json"]
    # A new folder may hold a package.json (GOO-890), so it brings the lockfile.
    assert F.files_expand(["frontend/src/types/generated/"]) == [*NODE_FILES, "backend/openapi.json"]
    assert F.files_expand(["backend/openapi.json", "frontend/src/types/generated/", *NODE_FILES]) == []
    assert F.files_expand(["frontend/src/types/generated/other.ts", "a/package.json/"]) == NODE_FILES


def test_a_folder_entry_holding_a_package_json_brings_the_lockfile(tmp_path, monkeypatch):
    """GOO-890: a folder entry brings pnpm-lock.yaml when the job's worktree
    holds a package.json under it, or the folder is new; a folder known to
    hold none does not. GOO-900: with maybe=False a new folder brings
    nothing, and a folder that is there but too big to read whole still
    brings it."""
    wt = tmp_path / "wt"
    (wt / "apps" / "web").mkdir(parents=True)
    (wt / "apps" / "web" / "package.json").write_text("{}")
    (wt / "docs").mkdir()
    (wt / "docs" / "a.md").write_text("x")
    monkeypatch.setattr(F.CTX, "REPO", tmp_path / "none")
    F._FOLDER_FILES.clear()
    assert F.files_expand(["apps/"], wt) == NODE_FILES
    assert F.files_expand(["docs/"], wt) == []
    assert F.files_expand(["brand-new/"], wt) == NODE_FILES
    assert F.files_expand(["apps/", *NODE_FILES], wt) == []
    for maybe in (True, False):
        assert F.files_expand(["apps/"], wt, maybe=maybe) == NODE_FILES
        assert F.files_expand(["docs/"], wt, maybe=maybe) == []
    assert F.files_expand(["brand-new/"], wt, maybe=False) == []
    monkeypatch.setattr(F, "PAR_FOLDER_SCAN_MAX", 0)
    monkeypatch.setattr(F, "_FOLDER_FILES", {})
    assert F.files_expand(["docs/"], wt, maybe=False) == NODE_FILES
    assert F.files_expand(["brand-new/"], wt, maybe=False) == []


CLASS_CASES = [
    ("backend/alembic/versions/a1_add.py", "alembic"), ("backend/alembic/env.py", "alembic"),
    ("backend/alembic.ini", "alembic"), ("backend/alembic/versions/", "alembic"),
    ("supabase/migrations/2026_x.sql", "supabase-migrations"), ("frontend/package.json", "node-deps"),
    ("pnpm-lock.yaml", "node-deps"), ("backend/requirements-dev.txt", "py-deps"),
    ("tests/integration/requirements.txt", "py-deps"), ("backend/openapi.json", "api-contract"),
    ("frontend/src/types/generated/api.d.ts", "api-contract"),
    ("frontend/quality-baseline.json", "ratchets"), ("backend/scripts/check_coverage_ratchet.py", "ratchets"),
    ("frontend/e2e/visual/__snapshots__/a.png", "visual-snapshots"),
    (".github/workflows/ci.yml", "ci"), (".github/actions/setup/action.yml", "ci"),
    (".github/dependabot.yml", "ci"), ("scripts/ci/x.sh", "ci"), ("backend/tests/conftest.py", "test-infra"),
    ("frontend/vitest.config.mts", "test-infra"), ("docs/engineering/feature-map.yaml", "test-infra"),
    ("backend/src/main.py", "entrypoints"), ("frontend/tsconfig.json", "entrypoints"), ("Makefile", "entrypoints"),
    ("deployment/k8s/app.yaml", "deploy"), ("backend/docker/Dockerfile.prod", "deploy"),
    ("docker-compose.yml", "deploy"), ("config/docker-compose/docker-compose.dev.yaml", "deploy"),
    ("Backend/Alembic/Versions/A1.py", "alembic"),                     # case is ignored
    (".github/CODEOWNERS", "ci"), ("frontend/Dockerfile", "deploy"), ("backend/makefile", "entrypoints"),
    # GOO-867 (5): a folder entry holds new files at any depth (backend/alembic/versions/).
    ("backend/alembic/", "alembic"),
]
NEAR_MISSES = ["evals/Dockerfile", "docs/ci.yml", ".github/ISSUE_TEMPLATE/bug_report.md",
               "backend/alembic/README", "frontend/src/types/other.ts", "backend/requirements/x.txt",
               "frontend/next-env.d.ts", "backend/alembic/foo/", "backend/req/"]


def on_disk(monkeypatch, root: Path, files=(), folders=()) -> Path:
    """GOO-878: REPO at `root`, with these files (and empty folders) on disk;
    the folder-content cache emptied."""
    for p in files:
        (root / p).parent.mkdir(parents=True, exist_ok=True)
        (root / p).write_text("x\n")
    for p in folders:
        (root / p).mkdir(parents=True, exist_ok=True)
    root.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(F, "REPO", root)
    monkeypatch.setattr(F, "_FOLDER_FILES", {})
    return root


@pytest.mark.parametrize("path,cls", CLASS_CASES, ids=[p for p, _ in CLASS_CASES])
def test_classes_match_the_tables(path, cls, monkeypatch, tmp_path):
    """9: one path per class of spec 8.1 (and a folder entry, on disk and
    holding no file of a name-only class: GOO-878)."""
    on_disk(monkeypatch, tmp_path / "repo", folders=[path] if path.endswith("/") else [])
    got = F.par_classes([path])
    assert got["single"] + got["wide"] == [cls]


@pytest.mark.parametrize("path", NEAR_MISSES)
def test_classes_near_misses(path, monkeypatch, tmp_path):
    on_disk(monkeypatch, tmp_path / "repo", folders=[path] if path.endswith("/") else [])
    got = F.par_classes([path])
    assert got["single"] + got["wide"] == []


FOLDER_CLASSES = [
    ("frontend/e2e/visual/", "visual-snapshots", "frontend/e2e/visual/__snapshots__/a.png"),
    ("frontend/src/types/", "api-contract", "frontend/src/types/generated/api.d.ts"),
    ("backend/src/core/", "entrypoints", "backend/src/core/config.py"),
    ("frontend/src/test/", "test-infra", "frontend/src/test/setup.ts"),
    ("supabase/", "supabase-migrations", "supabase/migrations/1_a.sql"),
    ("backend/scripts/", "ratchets", "backend/scripts/check_coverage_ratchet.py"),
]


@pytest.mark.parametrize("path,cls,held", FOLDER_CLASSES, ids=[p for p, _, _ in FOLDER_CLASSES])
def test_a_folder_entry_is_in_a_class_that_lies_under_it(path, cls, held, monkeypatch, tmp_path):
    """GOO-867 (5): a folder entry was classed by itself and `<entry>x` only,
    so `frontend/e2e/visual/` (new files may land in __snapshots__/),
    `frontend/src/types/` (generated/) and `backend/src/core/` (config.py)
    had no class, and a job holding a file of that class did not relate to
    it. A class whose literal start lies under the folder now applies."""
    on_disk(monkeypatch, tmp_path / "repo", folders=[path])
    got = F.par_classes([path])
    assert got["single"] + got["wide"] == [cls]
    mine = {"paths": [path], **got, "exclusive": False}
    theirs = {"paths": [held], **F.par_classes([held]), "exclusive": False}
    assert (cls, [path]) in F.claim_overlaps(mine, {**theirs, "paths": ["other.py"]}, True)


# GOO-878: a folder entry is a writer of each name-only class (`package.json`,
# `conftest.py`, `pytest.ini`, `tsconfig*.json`, `Makefile`) whose file is in
# it on disk, in the job's worktree, else REPO; on neither, of each of them.
NAME_ONLY_FILES = ["frontend/apps/web/package.json", "frontend/apps/web/tsconfig.json",
                   "frontend/apps/web/src/a.ts", "frontend/packages/ui/package.json",
                   "frontend/packages/ui/src/b.ts", "backend/tests/unit/conftest.py",
                   "backend/tests/unit/test_a.py", "backend/tests/api/conftest.py"]


def test_goo878_folders_with_a_package_json_conflict_only_on_the_class_they_share(monkeypatch, tmp_path):
    """Two jobs claim different folders, each holding a package.json, one
    also a tsconfig.json: they share node-deps only. Before, a folder entry
    took no name-only class, so the two jobs could both change package.json
    files (and pnpm-lock.yaml) at once."""
    on_disk(monkeypatch, tmp_path / "repo", NAME_ONLY_FILES)
    web, ui = claim(["frontend/apps/web/"], id="me"), claim(["frontend/packages/ui/"])
    assert (web["single"], web["wide"]) == (["node-deps"], ["entrypoints"])
    assert (ui["single"], ui["wide"]) == (["node-deps"], [])
    # GOO-890: each folder holds a package.json, so each claim brings the lockfile
    # (GOO-900: and the other root files of node-deps).
    assert F.claim_overlaps(web, ui, True) == [("file", NODE_FILES),
                                               ("node-deps", ["frontend/apps/web/", *NODE_FILES])]
    r = F.relation(web, holder("running"), ui, "claim", T)
    # GOO-890: both now name the lockfile, a file they share.
    assert (r["strength"], r["kind"]) == ("hard", "file")
    # what is under node_modules/ or .git/ is not the job's: never walked
    on_disk(monkeypatch, tmp_path / "repo", ["frontend/apps/x/node_modules/a/package.json",
                                             "frontend/apps/x/.git/Makefile", "frontend/apps/x/i.ts"])
    got = F.par_classes(["frontend/apps/x/"])
    assert got["single"] + got["wide"] == []


def test_goo878_a_folder_claim_overlaps_a_conftest_claim_inside_it(monkeypatch, tmp_path):
    """A folder claim holding a conftest.py is in test-infra, so it relates
    to a sibling job's explicit conftest.py claim inside it as that class
    (beside the same file), and to one in another folder by the class."""
    on_disk(monkeypatch, tmp_path / "repo", NAME_ONLY_FILES)
    mine = claim(["backend/tests/unit/"], id="me")
    assert (mine["single"], mine["wide"]) == ([], ["test-infra"])
    got = F.claim_overlaps(mine, claim(["backend/tests/unit/conftest.py"]), True)
    assert ("test-infra", ["backend/tests/unit/"]) in got and ("file", ["backend/tests/unit/"]) in got
    other = claim(["backend/tests/api/conftest.py"])
    assert F.claim_overlaps(mine, other, True) == [("test-infra", ["backend/tests/unit/"])]
    r = F.relation(mine, holder("running"), other, "claim", T)
    assert (r["strength"], r["kind"]) == ("hard", "test-infra")


def test_goo878_the_job_worktree_first_and_a_folder_on_no_disk_may_hold_each(jobs, monkeypatch, tmp_path):
    """The job's worktree is looked into first (a file the job added), then
    REPO. A folder on neither (a new one), a symlink, one with a part that
    cannot be read, or one over PAR_FOLDER_SCAN_MAX entries may hold each
    name-only file."""
    repo = on_disk(monkeypatch, tmp_path / "repo", NAME_ONLY_FILES)
    wt = tmp_path / "wt"
    (wt / "frontend/packages/ui").mkdir(parents=True)
    (wt / "frontend/packages/ui/Makefile").write_text("x\n")
    assert F.par_classes(["frontend/packages/ui/"])["wide"] == []
    got = F.par_classes(["frontend/packages/ui/"], wt)
    assert (got["single"], got["wide"]) == ([], ["entrypoints"])      # the worktree's, not REPO's
    assert F.par_classes(["frontend/apps/web/"], wt)["single"] == ["node-deps"]   # not in wt: REPO's
    everything = {"single": ["node-deps"], "wide": ["test-infra", "entrypoints"], "ui": False}
    assert F.par_classes(["backend/src/new_feature/"], wt) == everything
    (repo / "backend/src").mkdir(parents=True)
    (repo / "backend/src/linked").symlink_to(repo / "frontend/packages/ui")
    assert F.par_classes(["backend/src/linked/"]) == everything
    monkeypatch.setattr(F, "PAR_FOLDER_SCAN_MAX", 3)
    assert F.par_classes(["frontend/apps/web/"]) == everything
    monkeypatch.setattr(F, "PAR_FOLDER_SCAN_MAX", 5000)
    locked = repo / "frontend/packages/ui/src"
    locked.chmod(0)                                                      # a part it cannot read
    monkeypatch.setattr(F, "_FOLDER_FILES", {})                          # read once per command
    try:
        assert F.par_classes(["frontend/packages/ui/"]) == everything
    finally:
        locked.chmod(0o755)
    # claim_of reads a held claim's folders in the job's own worktree
    make_job(jobs, "h", phase="build", worktree=str(wt),
             files={**CLAIMED, "predicted": ["frontend/packages/ui/"], "single": [], "wide": []})
    c = F.claim_of(F.load("h"), {"local_only": True})
    assert (c["source"], c["single"], c["wide"]) == ("claim", [], ["entrypoints"])


def test_ui_flag_follows_ui_path_also_for_folders():
    assert F.par_classes(["frontend/src/components/chat/Composer.tsx"])["ui"] is True
    assert F.par_classes(["frontend/src/components/new/"])["ui"] is True
    for p in ("frontend/src/test/setup.ts", "frontend/src/a/__tests__/x.tsx", "frontend/src/a.test.ts",
              "frontend/src/types/generated/api.d.ts", "frontend/src/test/", "backend/src/ui.py"):
        assert F.par_classes([p])["ui"] is False, p


def test_files_mode_off_touches_nothing(jobs, monkeypatch, tmp_path, capsys):
    """Mode absent and `off`: no Linear call, no file read but the mode
    file, nothing written; exit 0, {"mode": "off"}, on a missing, a
    malformed and a good spec."""
    monkeypatch.setattr(F, "STORE", NoLinear())
    real = Path.read_text

    def read_text(self, *a, **k):
        if self != Path(F.PAR_MODE_FILE):
            raise AssertionError(f"read {self}")
        return real(self, *a, **k)
    monkeypatch.setattr(Path, "read_text", read_text)
    monkeypatch.setattr(F, "_git_run", lambda *a, **k: pytest.fail("a git call"))
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: pytest.fail("a subprocess"))
    (jobs / "bad").mkdir()
    (jobs / "bad" / "spec.md").write_text("## Files\n- `/Users/x/y`\n")
    (jobs / "good").mkdir()
    (jobs / "good" / "spec.md").write_text("## Files\n- `a/b.py`\n")
    before = sorted(str(p) for p in Path(F.FACTORY).rglob("*"))
    for mode in (None, "off"):
        set_par_mode(mode)
        for job in ("missing", "bad", "good"):
            assert call(F.cmd_files, job) == 0
            assert capsys.readouterr().out == '{"mode": "off"}\n'
    after = sorted(str(p) for p in Path(F.FACTORY).rglob("*"))
    assert set(after) - set(before) <= {str(F.PAR_MODE_FILE)}


def test_files_in_shadow_and_on_prints_the_claim_and_writes_it(jobs, monkeypatch, tmp_path, capsys):
    """Steps 1 to 6 in shadow and on: the predicted and implied paths, the
    classes, the UI flag and spec_sha. Build step 6: mode on writes the
    claim in one save under parallel.lock (no relation: a `claim` row)."""
    files_job(jobs, monkeypatch, tmp_path, FILES_SPEC)
    rev = F.STORE.docs["j"]["rev"]
    want = {"id": "j", "spec_sha": F.files_parse(FILES_SPEC)[1],
            "predicted": ["backend/src/api/threads/threads.py", "backend/tests/api/threads/",
                          "backend/openapi.json", "frontend/src/components/chat/Composer.tsx"],
            "implied": [*NODE_FILES, "frontend/src/types/generated/api.d.ts"],
            # GOO-878: backend/tests/api/threads/ is a new folder, on no disk:
            # it may hold a package.json, a conftest.py, a Makefile, ...
            # GOO-890: so it brings pnpm-lock.yaml too (GOO-900: and
            # pnpm-workspace.yaml and .npmrc).
            "single": ["node-deps", "api-contract"], "wide": ["test-infra", "entrypoints"], "ui": True,
            "exclusive": False, "problems": []}
    set_par_mode(ON)
    assert call(F.cmd_files, "j") == 0
    out = json.loads(capsys.readouterr().out)
    assert out == {"mode": "on", **want, "claimed_at": out["claimed_at"], "relations": []}
    assert F.STORE.docs["j"]["rev"] == rev + 1 and F.STORE.docs["j"]["files"]["claimed_at"] == out["claimed_at"]
    assert Path(F.PAR_LOCK).exists() and [r["kind"] for r in log_rows()] == ["claim"]
    set_par_mode("shadow")
    assert call(F.cmd_files, "j") == 0
    out = json.loads(capsys.readouterr().out)
    assert {k: out[k] for k in want} == want and out["mode"] == "shadow"
    assert out["relations"] == [] and out["as_if"] is None and isinstance(out["claimed_at"], int)
    assert F.STORE.docs["j"]["files"]["claimed_at"] == out["claimed_at"]


def test_files_is_dispatched_and_documented(jobs, monkeypatch, capsys):
    monkeypatch.setattr(F, "STORE", NoLinear())
    monkeypatch.setattr(F.sys, "argv", ["factory", "files", "j"])
    assert call(F.run) == 0 and json.loads(capsys.readouterr().out) == {"mode": "off"}
    monkeypatch.setattr(F.sys, "argv", ["factory", "files"])
    assert call(F.run) == 2
    assert "files <job>" in F.__doc__


def test_no_absolute_path_reaches_the_output(jobs, monkeypatch, tmp_path, capsys):
    """47 (static part): a home or absolute path in ## Files is refused by
    its number, so it never reaches the printed claim (nor, later, the
    shared document)."""
    files_job(jobs, monkeypatch, tmp_path, "## Files\n- `/Users/jane/dev/a.py`\n"
              "- `backend/src/-Users-jane-x/a.py`\n- `/private/tmp/x.py`\n- `backend/openapi.json`\n")
    set_par_mode("shadow")
    assert call(F.cmd_files, "j") == 0
    text = capsys.readouterr().out
    out = json.loads(text)
    assert out["predicted"] == ["backend/openapi.json"] and len(out["problems"]) == 3
    assert not F.HOME_PATH.search(text) and "/private/" not in text and "jane" not in text


# ------------------------------------------------ step 3: the relation --

T = 1_800_000_000.0


def claim(paths, **kw) -> dict:
    """A claim as F files would hold it: the paths, their implied files and
    their classes."""
    c = F._claim(F._dedupe(list(paths) + F.files_expand(list(paths))), "test")
    c.update(kw)
    return c


def holder(state: str, jid: str = "h", **kw) -> dict:
    """A holder document in one of the states of spec 4.3."""
    d = {"id": jid, "phase": "build", "home": "mini", "lease": None, "updated_at": T - 60,
         "worktree": "/nonexistent"}
    if state == "running":
        d["lease"] = {"session": "other", "host": "mini", "beat": T - 60, "expires": T + 3600}
    elif state == "running-away":
        d.update(home="mbp", updated_at=T - 3600)
    elif state == "queued-away":
        d.update(home="mbp", updated_at=T - 7 * 3600)
    elif state == "parked":
        d.update(phase="pr-open", pr=7)
    elif state == "waiting":
        d.update(phase="blocked", waits_on=[{"job": "x", "kind": "file", "paths": []}])
    elif state == "done":
        d.update(phase="merged")
    d.update(kw)
    return d


KINDS = {
    "file": (["backend/src/a.py"], ["backend/src/a.py"]),
    "single": (["backend/openapi.json"], ["frontend/src/types/generated/client.ts"]),
    "migration": (["backend/alembic/versions/"], ["backend/alembic/env.py"]),
    "wide": ([".github/workflows/a.yml"], [".github/workflows/b.yml"]),
    "ui": (["frontend/src/components/A.tsx"], ["frontend/app/page.tsx"]),
    "exclusive": (["docs/engineering/a.md"], ["docs/plans/b.md"]),
}
KIND_NAME = {"file": "file", "single": "api-contract", "migration": "alembic", "wide": "ci", "ui": "ui",
             "exclusive": "exclusive"}
H, S = "hard", "soft"
# Spec 4.3 at the claim gate: holder state -> kind -> strength (None: no relation).
CLAIM_TABLE = {
    "running":      {"file": H, "single": H, "migration": H, "wide": H, "ui": H, "exclusive": H},
    "queued-here":  {"file": H, "single": H, "migration": H, "wide": H, "ui": H, "exclusive": H},
    "running-away": {"file": H, "single": H, "migration": H, "wide": H, "ui": None, "exclusive": H},
    "queued-away":  {"file": S, "single": S, "migration": H, "wide": S, "ui": None, "exclusive": S},
    "parked":       {"file": S, "single": S, "migration": H, "wide": None, "ui": None, "exclusive": None},
    "waiting":      {k: None for k in KINDS},
    "done":         {k: None for k in KINDS},
}
CELLS = [(st, k, gate) for st in CLAIM_TABLE for k in KINDS for gate in ("claim", "admit")]


@pytest.mark.parametrize("state,kind,gate", CELLS, ids=[f"{s}-{k}-{g}" for s, k, g in CELLS])
def test_relation_table(jobs, state, kind, gate):
    """11: every cell of spec 4.3, at the claim and at admission (running
    holders only). Two UI jobs overlap only on the same Mac."""
    mine_p, theirs_p = KINDS[kind]
    mine = claim(mine_p, id="me")
    theirs = claim(theirs_p, exclusive=(kind == "exclusive"))
    want = CLAIM_TABLE[state][kind]
    if gate == "admit" and state not in ("running", "running-away"):
        want = None
    got = F.relation(mine, holder(state), theirs, gate, T)
    paths = {"exclusive": [], "single": mine["paths"]}.get(kind, mine_p)   # single: with the implied file
    if want is None:
        assert got is None
    else:
        assert got == {"job": "h", "strength": want, "kind": KIND_NAME[kind], "paths": paths}


@pytest.mark.parametrize("state", ["running", "queued-here", "running-away", "queued-away", "parked"])
def test_unknown_set_is_soft_for_claims(jobs, state):
    """18 (relation part): a holder whose set is unknown (rule U) is a
    relation of strength `unknown`, which gates nothing; at admission only
    while it runs. `files.actual` in its document makes its set known.
    Step 3 fix round, item 7 (spec 4.1): for a job homed on another Mac,
    rule U ends PAR_STALE_HOLDER_H after its lease lapsed or its last
    write, so a queued-away holder with an unknown set holds nothing."""
    mine = claim(["backend/src/a.py"], id="me")
    want = {"job": "h", "strength": "unknown", "kind": "unknown", "paths": []}
    assert F.relation(mine, holder(state), "unknown", "claim", T) == (None if state == "queued-away" else want)
    admit = F.relation(mine, holder(state), "unknown", "admit", T)
    assert admit == (want if state in ("running", "running-away") else None)
    h = holder(state, files={"actual": ["backend/src/b.py"]})
    if state != "parked":
        h["phase"] = "review"
    assert F.claim_of(h, {"local_only": True})["source"] == "actual"
    assert F.relation(mine, h, F.claim_of(h, {"local_only": True}), "claim", T) is None


def test_same_directory_is_not_an_overlap(jobs):
    """12"""
    mine = claim(["backend/src/api/threads/a.py"], id="me")
    for st in ("running", "queued-here"):
        assert F.relation(mine, holder(st), claim(["backend/src/api/threads/b.py"]), "claim", T) is None


def test_folder_entry_covers_a_file_and_case_is_ignored(jobs):
    """13"""
    mine = claim(["Backend/Tests/API/"], id="me")
    r = F.relation(mine, holder("running"), claim(["backend/tests/api/test_x.py"]), "claim", T)
    assert r == {"job": "h", "strength": "hard", "kind": "file", "paths": ["Backend/Tests/API/"]}
    r = F.relation(claim(["backend/tests/api/test_x.py"], id="me"), holder("running"),
                   claim(["Backend/Tests/API/"]), "claim", T)
    assert r["kind"] == "file" and r["strength"] == "hard"
    assert F.covers("Backend/SRC/A.py", "backend/src/a.py") and not F.covers("backend/src", "backend/src/a.py")
    assert not F.covers("backend/src/a.py", "backend/src/a.pyc")


def test_migration_is_hard_against_every_unmerged_holder(jobs, monkeypatch):
    """14: running, queued, pr-open and escalated with commits; a merged PR
    on GitHub holds nothing. api-contract against a parked job is soft."""
    mine = claim(["backend/alembic/versions/", "backend/openapi.json"], id="me")
    mig = claim(["backend/alembic/versions/b2_x.py", "frontend/src/types/generated/api.d.ts"])
    for st, extra in (("running", {}), ("queued-here", {}), ("queued-away", {}), ("parked", {}),
                      ("parked", {"phase": "escalated", "pr": None})):
        r = F.relation(mine, holder(st, **extra), mig, "claim", T)
        assert r["strength"] == "hard" and r["kind"] == "alembic", (st, extra)
    r = F.relation(mine, holder("parked"), claim(["frontend/src/types/generated/api.d.ts"]), "claim", T)
    assert (r["strength"], r["kind"]) == ("soft", "file")      # the implied contract file
    r = F.relation(claim(["backend/openapi.json"], id="me"), holder("parked"),
                   claim(["frontend/src/types/generated/zz.ts"]), "claim", T)
    assert (r["strength"], r["kind"]) == ("soft", "api-contract")
    states = {"7": "MERGED"}
    monkeypatch.setattr(F, "gh", lambda *a, **k: subprocess.CompletedProcess(
        a, 0, json.dumps({"state": states.get(a[2], "OPEN")}), ""))
    js = [holder("parked", "p7", pr=7, files={"actual": ["backend/alembic/versions/b2_x.py"]}),
          holder("parked", "p8", pr=8, files={"actual": ["backend/alembic/versions/c3_x.py"]})]
    assert [r["job"] for r in F.relations(mine, js, "claim", {}, T)] == ["p8"]


def test_plain_file_against_an_open_pr_is_soft(jobs):
    """15"""
    r = F.relation(claim(["backend/src/a.py"], id="me"), holder("parked"), claim(["backend/src/a.py"]),
                   "claim", T)
    assert r == {"job": "h", "strength": "soft", "kind": "file", "paths": ["backend/src/a.py"]}


def test_overlap_ok_from_the_owner_makes_it_soft(jobs, monkeypatch, capsys):
    """16 (relation part, and the key): overlap_ok names holders whose hard
    relation is soft. Only the owner sets it, as a list; null clears it. A
    session is refused, and nobody sets the helper's parallel keys."""
    mine = claim(["backend/alembic/versions/"], id="me", overlap_ok=["h"])
    mig = claim(["backend/alembic/env.py"])
    assert F.relation(mine, holder("running"), mig, "claim", T)["strength"] == "soft"
    assert F.relation(mine, holder("running", "h2"), mig, "claim", T)["strength"] == "hard"
    make_job(jobs, "j", phase="spec")
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "loop")
    assert call(F.cmd_set, "j", ["overlap_ok=h"]) == 1
    assert "overlap_ok is the owner's to set, from their own terminal" in capsys.readouterr().err
    as_owner(monkeypatch)
    assert call(F.cmd_set, "j", ["overlap_ok=h,h2, h"]) == 0
    assert F.STORE.docs["j"]["overlap_ok"] == ["h", "h2"]
    for bad in ("overlap_ok=", "overlap_ok=a b", "overlap_ok=../x", "overlap_ok=,"):
        assert call(F.cmd_set, "j", [bad]) == 2, bad
    capsys.readouterr()
    assert call(F.cmd_set, "j", ["overlap_ok=null"]) == 0 and F.STORE.docs["j"]["overlap_ok"] is None
    for k in ("files", "waits_on", "waiting_since", "overlaps"):
        assert call(F.cmd_set, "j", [f"{k}=x"]) == 2
        assert f"{k} is kept by the helper" in capsys.readouterr().err


def test_queued_job_here_is_hard_at_the_claim_and_one_on_another_host_goes_soft_after_6h(jobs):
    """17: a queued job homed here is hard at the claim (never at
    admission). One homed on another Mac counts as running until 6 h after
    its lease lapsed or its last write, whichever is later; then soft."""
    mine = claim(["backend/src/a.py"], id="me")
    theirs = claim(["backend/src/a.py"])
    assert F.relation(mine, holder("queued-here"), theirs, "claim", T)["strength"] == "hard"
    assert F.relation(mine, holder("queued-here"), theirs, "admit", T) is None
    lapsed = {"session": "s", "host": "mbp", "beat": T - 9 * 3600, "expires": T - 5 * 3600}
    for upd, lease, want in ((T - 5.9 * 3600, None, "hard"), (T - 6.1 * 3600, None, "soft"),
                             (T - 9 * 3600, lapsed, "hard"),
                             (T - 9 * 3600, dict(lapsed, expires=T - 6.1 * 3600), "soft")):
        h = holder("queued-away", updated_at=upd, lease=lease)
        assert F.relation(mine, h, theirs, "claim", T)["strength"] == want, (upd, lease)
        assert F.job_state(h, T) == ("running" if want == "hard" else "queued-away")


def test_relation_on_a_fixture_of_past_job_sets(jobs):
    """The past sets of tests/fixtures/parallel/past-sets.json give the
    expected hard pairs while both run, and only the contract pair is soft
    when the holder is parked with those files."""
    sets = json.loads((TESTS / "fixtures" / "parallel" / "past-sets.json").read_text())["sets"]
    hard, soft = {}, set()
    for a, pa in sets.items():
        for b, pb in sets.items():
            if a == b:
                continue
            r = F.relation(claim(pa, id=a), holder("running", b), claim(pb), "claim", T)
            if r:
                assert r["strength"] == "hard"
                hard[frozenset((a, b))] = r["kind"]
            r = F.relation(claim(pa, id=a), holder("parked", b), F._claim(pb, "actual"), "claim", T)
            if r:
                soft.add(frozenset((a, b)))
                assert r["strength"] == "soft"
    # GOO-878: contract-api's new folder backend/tests/api/threads/ is on no
    # disk here, so it may hold a Makefile or tsconfig: entrypoints, as main.py.
    assert hard == {frozenset(("contract-api", "contract-client")): "file",
                    frozenset(("contract-api", "main-py")): "entrypoints",
                    frozenset(("contract-client", "ui-composer")): "ui",
                    frozenset(("contract-client", "ui-sidebar")): "ui",
                    frozenset(("ui-composer", "ui-sidebar")): "ui",
                    frozenset(("workflow-ci", "workflow-deploy")): "ci"}
    assert soft == {frozenset(("contract-api", "contract-client"))}


# ------------------------------------------- step 3: what a job holds --

def holder_repo(tmp_path: Path) -> Path:
    """factory/j: a rename, a new file and the ignored next-env.d.ts on top
    of develop; factory/e: no commit of its own."""
    repo = git_repo(tmp_path)
    sh("git", "mv", "README", "README.md", cwd=repo)
    (repo / "a.py").write_text("x = 1\n")
    (repo / "frontend").mkdir()
    (repo / "frontend" / "next-env.d.ts").write_text("// x\n")
    sh("git", "add", "-A", cwd=repo)
    sh("git", "commit", "-qm", "work", cwd=repo)
    sh("git", "branch", "factory/e", "origin/develop", cwd=repo)
    return repo


def test_claim_of_falls_back_to_branch_then_pr_files_then_unknown(jobs, tmp_path, monkeypatch):
    """Appendix 7: files.actual, else the local branch (renames on both
    paths, PAR_IGNORE out), else the PR's file list (one read per command),
    else unknown. A held claim is predicted + implied + actual."""
    repo = holder_repo(tmp_path)
    monkeypatch.setattr(F, "REPO", repo)
    calls = []

    def gh(*a, **kw):
        calls.append(a)
        if a[2] == "9":
            return subprocess.CompletedProcess(a, 1, "", "HTTP 502")
        return subprocess.CompletedProcess(a, 0, json.dumps({"files": [{"path": "b/c.py"}]}), "")
    monkeypatch.setattr(F, "gh", gh)
    cache: dict = {}
    t = time.time()
    c = F.claim_of({"id": "k", "phase": "review", "files": {"actual": ["x.py"]}, "branch": "factory/j"},
                   cache)
    assert (c["paths"], c["source"]) == (["x.py"], "actual") and cache == {}
    c = F.claim_of({"id": "k", "phase": "escalated", "branch": "factory/j"}, cache)
    assert (c["paths"], c["source"]) == (["README", "README.md", "a.py"], "branch")
    assert F.claim_of({"id": "k", "phase": "escalated", "branch": "factory/e"}, cache) is None
    assert F.claim_of({"id": "k", "phase": "build", "branch": "factory/e"}, cache) == "unknown"
    for _ in range(2):
        c = F.claim_of({"id": "k", "phase": "pr-open", "pr": 7, "branch": "factory/gone"}, cache)
        assert (c["paths"], c["source"]) == (["b/c.py"], "pr")
    assert F.claim_of({"id": "k", "phase": "pr-open", "pr": 9, "branch": "factory/gone"}, cache) == "unknown"
    assert [a[2] for a in calls] == ["7", "9"]
    assert F.claim_of({"id": "k", "phase": "build", "branch": "factory/gone"}, cache) == "unknown"
    assert F.claim_of({"id": "k", "phase": "escalated", "branch": "factory/gone"}, cache) == "unknown"
    held = {"id": "k", "phase": "build", "files": {
        "claimed_at": t, "predicted": ["backend/openapi.json", "Docs/A.md"], "implied": ["frontend/src/types/generated/api.d.ts"],
        "actual": ["docs/a.md", "backend/alembic/versions/z.py"], "single": ["api-contract"]}}
    c = F.claim_of(held, cache)
    assert c["source"] == "claim" and c["paths"] == [
        "backend/openapi.json", "Docs/A.md", "frontend/src/types/generated/api.d.ts",
        "backend/alembic/versions/z.py"]
    assert c["single"] == ["alembic", "api-contract"]
    for d in ({"id": "k", "phase": "spec", "files": {"predicted": ["a.py"]}},          # woken
              {"id": "k", "phase": "blocked", "waits_on": [{"job": "x"}], "files": {"actual": ["a.py"]}},
              {"id": "k", "phase": "merged", "files": {"actual": ["a.py"]}},
              {"id": "k", "phase": "abandoned"}):
        assert F.claim_of(d, cache) is None, d
    assert F.claim_of({"id": "k", "phase": "spec", "files": {"claimed_at": t, "predicted": ["a.py"]}},
                      cache)["paths"] == ["a.py"]
    c = F.claim_of({"id": "k", "phase": "pr-open", "files": {"exclusive": True, "actual_head": "abc",
                                                            "single": ["alembic"]}}, cache)
    assert c["exclusive"] is True and c["single"] == ["alembic"] and c["paths"] == []
    lo = {"local_only": True}
    monkeypatch.setattr(F, "_git_run", lambda *a, **k: pytest.fail("git in local_only"))
    assert F.claim_of({"id": "k", "phase": "escalated", "branch": "factory/j", "pr": 7}, lo) == "unknown"
    assert len(calls) == 2


def test_unmerged_reads_github_once_and_a_failed_read_is_unmerged(jobs, monkeypatch):
    """Appendix 1: the Linear phase; for a parked job with a PR, the PR
    state on GitHub once per command. MERGED or CLOSED is merged; a failed
    or odd read is unmerged. Fix round m56: a failed read (exit 4 here)
    marks GitHub down for the rest of the command, so PR 7 is never read
    and reads as unmerged."""
    answers = {"1": (0, '{"state": "MERGED"}'), "2": (0, '{"state": "CLOSED"}'),
               "3": (0, '{"state": "OPEN"}'), "4": (1, ""), "5": (0, "not json"),
               "7": (0, '{"state": "MERGED"}')}
    calls = []

    def gh(*a, **kw):
        calls.append(a[2])
        code, out = answers[a[2]]
        return subprocess.CompletedProcess(a, code, out, "")
    monkeypatch.setattr(F, "gh", gh)
    cache: dict = {}
    want = {"1": False, "2": False, "3": True, "5": True, "4": True, "7": True}
    for _ in range(2):
        for n, w in want.items():
            assert F.unmerged({"id": "x", "phase": "pr-open", "pr": int(n)}, cache) is w, n
    assert calls == ["1", "2", "3", "5", "4"]
    assert F.unmerged({"id": "x", "phase": "escalated", "pr": 1}, cache) is False
    for d, w in (({"phase": "build", "pr": 1}, True), ({"phase": "merged"}, False),
                 ({"phase": "closed", "pr": 3}, False), ({"phase": "escalated"}, True),
                 ({"phase": "pr-open", "pr": 6}, True)):
        assert F.unmerged(d, {"local_only": True} if d.get("pr") == 6 else cache) is w, d
    assert calls == ["1", "2", "3", "5", "4"]


def test_relations_reads_only_holders_that_can_relate(jobs, monkeypatch):
    """Review fix: claim_of (git, GitHub) runs only for a holder that can
    relate at the gate: never for a waiting or done job, and at `admit`
    only for a running one."""
    seen = []
    real = F.claim_of
    monkeypatch.setattr(F, "claim_of", lambda d, cache=None: seen.append(d["id"]) or real(d, cache))
    monkeypatch.setattr(F, "gh", lambda *a, **k: pytest.fail(f"a GitHub call: {a}"))
    js = [holder("parked", "p", files={"actual": ["z.py"]}), holder("waiting", "w"), holder("done", "d"),
          holder("queued-here", "q", files={"actual": ["a.py"]}),
          holder("running", "r", files={"actual": ["a.py"]})]
    mine = claim(["a.py"], id="me")
    assert [r["job"] for r in F.relations(mine, js, "admit", {}, T)] == ["r"] and seen == ["r"]
    seen.clear()
    assert [r["job"] for r in F.relations(mine, js, "claim", {}, T)] == ["q", "r"]
    assert seen == ["p", "q", "r"]


REAL_GH = F.gh            # before any test patches it


@pytest.mark.parametrize("err", [subprocess.TimeoutExpired(["gh"], 20), FileNotFoundError(2, "gh")],
                         ids=["timeout", "no-gh"])
def test_github_reads_have_a_timeout_and_a_failure_is_a_failed_read(jobs, monkeypatch, err):
    """Review fix: the two GitHub reads pass PAR_GH_TIMEOUT; a timeout or a
    missing gh is a failed read (files unknown, the PR unmerged), never a
    hang or exit 6. gh() without a timeout calls subprocess.run as before."""
    kws = []

    def gh(*a, **k):
        kws.append(k)
        raise err
    monkeypatch.setattr(F, "gh", gh)
    assert F._pr_files({"id": "k", "phase": "pr-open", "pr": 7}, {}) == "unknown"
    assert F.unmerged({"id": "k", "phase": "pr-open", "pr": 7}, {}) is True
    assert kws == [{"timeout": F.PAR_GH_TIMEOUT}] * 2 and 0 < F.PAR_GH_TIMEOUT <= 30
    monkeypatch.setattr(F, "gh", REAL_GH)
    runs = []
    monkeypatch.setattr(F.subprocess, "run", lambda *a, **k: runs.append((a, k)))
    F.gh("pr", "list")
    F.gh("pr", "view", "7", timeout=20)
    assert runs == [((["gh", "pr", "list"],), {"capture_output": True, "text": True}),
                    ((["gh", "pr", "view", "7"],), {"capture_output": True, "text": True, "timeout": 20})]

def test_is_running_and_job_state(jobs):
    """The holder states: a job homed here runs while its lease has a holder
    and has not lapsed; one homed on another Mac for 6 h after its lease
    lapsed or its last write."""
    assert F.job_state(holder("running"), T) == "running"
    assert F.job_state(holder("queued-here"), T) == "queued-here"
    assert F.job_state(holder("running", lease={"session": "s", "host": "mini", "beat": T - 9000,
                                                 "expires": T - 1}), T) == "queued-here"
    assert F.job_state(holder("running-away"), T) == "running"
    assert F.job_state(holder("queued-away"), T) == "queued-away"
    assert F.job_state(holder("parked"), T) == "parked-commits"
    assert F.job_state(holder("parked", phase="blocked"), T) == "parked-commits"   # today's blocked
    assert F.job_state(holder("waiting"), T) == "waiting"
    assert F.job_state(holder("done"), T) == "none"
    assert F.job_state(holder("queued-away", updated_at="garbled", lease={"session": "s", "expires": "x"}),
                       T) == "queued-away"


# ------------------------------------- step 4: the real set in F commit --

from test_factory import commit_file, gitleaks_ok, respec_job  # noqa: E402

CLAIMED = {"spec_sha": "s" * 40, "predicted": ["a.py"], "implied": [], "single": [], "wide": [],
           "ui": False, "exclusive": False, "claimed_at": 1_700_000_000}


def commit_job(jobs: Path, tmp_path: Path, monkeypatch, files: dict | None = None, **kw) -> Path:
    """A build job j on a real clone (origin/develop, branch factory/j),
    with gitleaks passing and REPO pointed at the clone. Its lease is the
    caller's (build step 6: mode on refuses a free lease at F commit)."""
    kw.setdefault("lease", live(F.session_id() or "owner"))
    wt = git_repo(tmp_path)
    gitleaks_ok(monkeypatch)
    monkeypatch.setattr(F, "REPO", wt)
    if files is not None:
        kw["files"] = json.loads(json.dumps(files))
    make_job(jobs, "j", phase="build", worktree=str(wt), branch="factory/j",
             base_sha=sh("git", "rev-parse", "develop", cwd=wt), **kw)
    return wt


def log_rows(every: bool = False) -> list[dict]:
    """The parallel log's rows. Build step 5 adds a `slot` sample and, in
    shadow, `would` rows of the commit gate to every F commit: the step 4
    tests read the rows without them; `every` keeps them."""
    p = Path(F.PAR_LOG)
    rows = [json.loads(x) for x in p.read_text().splitlines()] if p.exists() else []
    return rows if every else [r for r in rows if r["kind"] != "slot"
                               and not (r["kind"] == "would" and r.get("gate") == "commit")]


@pytest.mark.parametrize("mode", ["shadow", ON])
def test_commit_records_the_real_set_without_renames_and_without_ignored(jobs, tmp_path, monkeypatch,
                                                                         capsys, mode):
    """19: modes shadow and on. A rename counts on both paths; the ignored
    next-env.d.ts is left out; actual_head is the new head; the drift is
    what the spec's list does not cover, logged as one `drift` row."""
    wt = commit_job(jobs, tmp_path, monkeypatch, CLAIMED)
    sh("git", "mv", "README", "README.md", cwd=wt)
    (wt / "a.py").write_text("x = 1\n")
    (wt / "frontend").mkdir()
    (wt / "frontend" / "next-env.d.ts").write_text("// x\n")
    set_par_mode(mode)
    assert call(F.cmd_commit, "j", ["-m", "feat: a"]) == 0
    assert capsys.readouterr().err == ""
    f = F.STORE.docs["j"]["files"]
    assert f["actual"] == ["README", "README.md", "a.py"]
    assert f["actual_head"] == sh("git", "rev-parse", "HEAD", cwd=wt)
    assert f["drift"] == ["README", "README.md"]
    assert (f["spec_sha"], f["claimed_at"], f["predicted"]) == (CLAIMED["spec_sha"], CLAIMED["claimed_at"],
                                                                ["a.py"])
    assert [(r["kind"], r["job"], r["paths"], r["n"], r["mode"]) for r in log_rows()] == [
        ("drift", "j", ["README", "README.md"], 2, mode.split()[0])]
    assert "overlaps" not in F.STORE.docs["j"]


@pytest.mark.parametrize("mode", [None, "off"])
def test_commit_records_nothing_when_off(jobs, tmp_path, monkeypatch, capsys, mode):
    wt = commit_job(jobs, tmp_path, monkeypatch, CLAIMED)
    (wt / "b.py").write_text("x = 1\n")
    set_par_mode(mode)
    assert call(F.cmd_commit, "j", ["-m", "feat: b"]) == 0
    assert F.STORE.docs["j"]["files"] == CLAIMED and not Path(F.PAR_LOG).exists()


def test_real_set_after_a_develop_merge_holds_only_the_jobs_files(jobs, tmp_path, monkeypatch, capsys):
    """20: after a conflict rework merged develop, the merge-base is taken
    fresh: develop's new file is not the job's, though base_sha would count it."""
    wt = commit_job(jobs, tmp_path, monkeypatch, CLAIMED)
    set_par_mode("shadow")
    (wt / "a.py").write_text("x = 1\n")
    assert call(F.cmd_commit, "j", ["-m", "feat: a"]) == 0
    other = tmp_path / "other"
    sh("git", "clone", "-q", str(tmp_path / "origin.git"), str(other), cwd=tmp_path)
    sh("git", "config", "user.email", "o@example.com", cwd=other)
    sh("git", "config", "user.name", "o", cwd=other)
    commit_file(other, "dev.py", "y = 1\n", "feat: dev")
    sh("git", "push", "-q", "origin", "develop", cwd=other)
    sh("git", "fetch", "-q", "origin", cwd=wt)
    sh("git", "merge", "-q", "--no-commit", "--no-ff", "origin/develop", cwd=wt)
    assert call(F.cmd_commit, "j", ["-m", "chore: merge develop"]) == 0
    f = F.STORE.docs["j"]["files"]
    assert f["actual"] == ["a.py"] and f["drift"] == []
    assert f["actual_head"] == sh("git", "rev-parse", "HEAD", cwd=wt)
    base = F.STORE.docs["j"]["base_sha"]
    assert "dev.py" in sh("git", "diff", "--name-only", base, "HEAD", cwd=wt)


def test_drift_onto_a_free_file_extends_the_claim(jobs, tmp_path, monkeypatch, capsys):
    """23: a file outside the list that nobody holds is drift only: the claim
    grows to hold it (claim_of), the classes follow it, and no overlap is
    recorded; the next commit logs only the new drift."""
    wt = commit_job(jobs, tmp_path, monkeypatch, CLAIMED)
    make_job(jobs, "h", phase="build", home="mini", files={**CLAIMED, "predicted": ["z.py"]},
             lease={"session": "other", "host": "mini", "beat": time.time(), "expires": time.time() + 3600})
    set_par_mode("shadow")
    (wt / "a.py").write_text("x = 1\n")
    (wt / "backend").mkdir()
    (wt / "backend" / "openapi.json").write_text("{}\n")
    assert call(F.cmd_commit, "j", ["-m", "feat: a"]) == 0
    doc = F.STORE.docs["j"]
    f = doc["files"]
    assert f["drift"] == ["backend/openapi.json"] and f["single"] == ["api-contract"]
    assert "overlaps" not in doc
    held = F.claim_of(doc, {})
    assert held["source"] == "claim" and "backend/openapi.json" in held["paths"]
    assert held["single"] == ["api-contract"]
    (wt / "c.py").write_text("x = 1\n")
    assert call(F.cmd_commit, "j", ["-m", "feat: c"]) == 0
    assert F.STORE.docs["j"]["files"]["drift"] == ["backend/openapi.json", "c.py"]
    assert [(r["kind"], r["paths"], r["n"]) for r in log_rows()] == [
        ("drift", ["backend/openapi.json"], 1), ("drift", ["c.py"], 2)]


def test_late_overlap_is_recorded_and_logged_once(jobs, tmp_path, monkeypatch, capsys):
    """4.5 (recorded part; the printed lines are mode on, step 6): a drift
    file that a running job holds is a late overlap under `overlaps` and a
    `late` row, once; a parked holder of the same file is not; the exit
    and stdout are unchanged."""
    wt = commit_job(jobs, tmp_path, monkeypatch, CLAIMED)
    live = {"session": "other", "host": "mini", "beat": time.time(), "expires": time.time() + 3600}
    make_job(jobs, "h", phase="build", files={**CLAIMED, "predicted": ["b.py"]}, lease=live)
    make_job(jobs, "p", phase="pr-open", pr=None, files={"actual": ["b.py"]}, branch="factory/p")
    set_par_mode("shadow")
    (wt / "a.py").write_text("x = 1\n")
    (wt / "b.py").write_text("x = 1\n")
    assert call(F.cmd_commit, "j", ["-m", "feat: a"]) == 0
    out = capsys.readouterr().out
    assert out.startswith("COMMITTED ") and "FILES:" not in out and "OVERLAP:" not in out
    rows = F.STORE.docs["j"]["overlaps"]
    assert [{k: r[k] for k in ("job", "kind", "paths", "strength")} for r in rows] == [
        {"job": "h", "kind": "file", "paths": ["b.py"], "strength": "late"}]
    (wt / "a.py").write_text("x = 2\n")
    assert call(F.cmd_commit, "j", ["-m", "feat: a2"]) == 0
    assert len(F.STORE.docs["j"]["overlaps"]) == 1
    # b.py leaves the branch, then comes back: new drift again, the same
    # late overlap is not recorded or logged twice.
    sh("git", "rm", "-q", "b.py", cwd=wt)
    assert call(F.cmd_commit, "j", ["-m", "chore: drop b"]) == 0
    assert F.STORE.docs["j"]["files"]["drift"] == []
    (wt / "b.py").write_text("x = 3\n")
    assert call(F.cmd_commit, "j", ["-m", "feat: b again"]) == 0
    assert len(F.STORE.docs["j"]["overlaps"]) == 1
    assert [(r["kind"], r.get("on"), r.get("why")) for r in log_rows()] == [
        ("drift", None, None), ("late", "h", "file"), ("drift", None, None)]
    assert F.STORE.docs["j"]["phase"] == "build"


def test_a_failed_record_after_the_commit_keeps_exit_0(jobs, tmp_path, monkeypatch, capsys):
    """24: Linear down after `git commit`: a warning, exit 0, a
    `record-error` row; the next commit records the whole set, computed
    fresh from git."""
    wt = commit_job(jobs, tmp_path, monkeypatch, CLAIMED)
    set_par_mode("shadow")
    real_git = F.git
    once = [True]

    def git(*a, **k):
        out = real_git(*a, **k)
        if a[:1] == ("commit",) and once:
            F.STORE.offline = bool(once.pop())   # Linear goes down right after this commit
        return out
    monkeypatch.setattr(F, "git", git)
    (wt / "a.py").write_text("x = 1\n")
    (wt / "b.py").write_text("x = 1\n")
    assert call(F.cmd_commit, "j", ["-m", "feat: a"]) == 0
    cap = capsys.readouterr()
    assert cap.out.startswith("COMMITTED ")
    assert cap.err.strip().splitlines()[-1] == (
        "factory: the real file set was not recorded (exit 4); the next F commit records it")
    assert "refusing" not in cap.err and "run the command again" not in cap.err
    assert sh("git", "log", "-1", "--format=%s", cwd=wt) == "feat: a"
    assert F.STORE.docs["j"]["files"] == CLAIMED
    assert [(r["kind"], r["why"]) for r in log_rows()] == [("record-error", "exit 4")]
    assert "Linear" in log_rows()[0]["text"]   # the inner text goes to the log only
    F.STORE.offline = False
    (wt / "c.py").write_text("x = 1\n")
    assert call(F.cmd_commit, "j", ["-m", "feat: c"]) == 0
    f = F.STORE.docs["j"]["files"]
    assert f["actual"] == ["a.py", "b.py", "c.py"] and f["drift"] == ["b.py", "c.py"]


def test_a_failing_record_never_raises_out_of_commit(jobs, tmp_path, monkeypatch, capsys):
    wt = commit_job(jobs, tmp_path, monkeypatch, CLAIMED)
    set_par_mode("shadow")
    monkeypatch.setattr(F, "real_set", lambda wt, d=None: 1 / 0)
    (wt / "a.py").write_text("x = 1\n")
    assert call(F.cmd_commit, "j", ["-m", "feat: a"]) == 0
    assert "not recorded (ZeroDivisionError: division by zero)" in capsys.readouterr().err
    assert log_rows()[-1]["kind"] == "record-error"


def test_record_runs_when_the_head_is_ahead_and_nothing_is_staged(jobs, tmp_path, monkeypatch, capsys):
    """N1's `already committed` exit records too: whatever the exit of the
    first call (here a failed record), the next `F commit` records the set."""
    wt = respec_job(jobs, tmp_path)
    gitleaks_ok(monkeypatch)
    monkeypatch.setattr(F, "REPO", wt)
    d = F.load("j")
    d["files"] = dict(CLAIMED)
    F.save(d)
    set_par_mode("shadow")
    real_save = F.save
    fail = {"n": 1}

    def save(data):
        if data.get("files", {}).get("actual") is not None and fail["n"]:
            fail["n"] -= 1
            F.die("a concurrent write won; run the command again", 5)
        return real_save(data)
    monkeypatch.setattr(F, "save", save)
    capsys.readouterr()
    assert call(F.cmd_commit, "j", []) == 0
    cap = capsys.readouterr()
    assert cap.out.startswith("already committed ") and "not recorded (exit 5)" in cap.err
    # Fix round 1 minor: the inner die() text (`run the command again`)
    # is not printed: a second F commit would answer `nothing to commit`.
    assert "run the command again" not in cap.err and "concurrent write" not in cap.err
    assert "run the command again" in log_rows()[-1]["text"]
    assert "actual" not in F.STORE.docs["j"]["files"]
    assert call(F.cmd_commit, "j", []) == 0
    f = F.STORE.docs["j"]["files"]
    assert f["actual"] == ["a.py"] and f["actual_head"] == sh("git", "rev-parse", "HEAD", cwd=wt)
    assert f["drift"] == []


def test_claim_goes_exclusive_past_14_kb(jobs, tmp_path, monkeypatch, capsys):
    """Plan 2.2: past PAR_DOC_MAX the claim is exclusive and drops its four
    lists; spec_sha, claimed_at and the classes stay. Under it nothing
    changes. Through F commit: the real set is still recorded by its head,
    and claim_of reads the exclusive claim."""
    small = {"id": "j", "files": {**CLAIMED, "actual": ["a.py"], "drift": []}}
    assert F.par_fit(small) is False and small["files"]["actual"] == ["a.py"]
    big = {"id": "j", "notes": "x" * F.PAR_DOC_MAX, "worktree": "/w",
           "files": {**CLAIMED, "single": ["alembic"], "actual": ["a.py"], "drift": ["a.py"]}}
    assert F.par_fit(big) is True
    assert big["files"] == {"spec_sha": CLAIMED["spec_sha"], "single": ["alembic"], "wide": [], "ui": False,
                            "exclusive": True, "claimed_at": CLAIMED["claimed_at"]}
    # Step 3 fix round: the real set's own classes (actual_classes) stay too.
    big["files"] = {**CLAIMED, "actual": ["a.py"], "actual_classes": {"single": [], "wide": [], "ui": False}}
    big["files"]["predicted"] = ["p.py"] * 3000
    assert F.par_fit(big) is True and big["files"]["actual_classes"] == {"single": [], "wide": [], "ui": False}
    local = {"id": "j", "worktree": "/" + "w" * F.PAR_DOC_MAX, "files": dict(CLAIMED)}
    assert F.par_fit(local) is False    # local fields are not in the shared document
    wt = commit_job(jobs, tmp_path, monkeypatch, CLAIMED, notes="x" * F.PAR_DOC_MAX)
    set_par_mode("shadow")
    (wt / "a.py").write_text("x = 1\n")
    (wt / "b.py").write_text("x = 1\n")
    assert call(F.cmd_commit, "j", ["-m", "feat: a"]) == 0
    f = F.STORE.docs["j"]["files"]
    assert f["exclusive"] is True and f["actual_head"] == sh("git", "rev-parse", "HEAD", cwd=wt)
    assert not {"predicted", "implied", "actual", "drift"} & set(f)
    assert (f["spec_sha"], f["claimed_at"]) == (CLAIMED["spec_sha"], CLAIMED["claimed_at"])
    c = F.claim_of(F.STORE.docs["j"], {})
    assert c["exclusive"] is True and c["paths"] == []
    # The next commit keeps it exclusive: no drift of an exclusive claim.
    (wt / "c.py").write_text("x = 1\n")
    assert call(F.cmd_commit, "j", ["-m", "feat: c"]) == 0
    f = F.STORE.docs["j"]["files"]
    assert f["exclusive"] is True and "drift" not in f
    assert [r["kind"] for r in log_rows()] == ["drift"]   # the first commit's, before the guard


def test_a_real_set_over_40_paths_is_exclusive(jobs, tmp_path, monkeypatch, capsys):
    wt = commit_job(jobs, tmp_path, monkeypatch, CLAIMED)
    set_par_mode("shadow")
    for i in range(F.PAR_MAX_PATHS + 1):
        (wt / f"f{i:02}.py").write_text("x = 1\n")
    assert call(F.cmd_commit, "j", ["-m", "feat: many"]) == 0
    f = F.STORE.docs["j"]["files"]
    # Step 4 fix round (m1): the commit that cuts the set still records its drift.
    assert f["exclusive"] is True and len(f["actual"]) == F.PAR_MAX_PATHS and len(f["drift"]) == F.PAR_MAX_PATHS
    assert [(r["kind"], r["n"]) for r in log_rows()] == [("drift", F.PAR_MAX_PATHS + 1)]
    # The next commit: the claim is exclusive now and covers everything.
    (wt / "g.py").write_text("x = 1\n")
    assert call(F.cmd_commit, "j", ["-m", "feat: g"]) == 0
    assert len(F.STORE.docs["j"]["files"]["drift"]) == F.PAR_MAX_PATHS and len(log_rows()) == 1


@pytest.mark.parametrize("files", [None, CLAIMED], ids=["unclaimed", "claimed"])
def test_a_cut_real_set_keeps_its_classes_in_claim_of(jobs, tmp_path, monkeypatch, files):
    """Fix round 1 major: a real set over 40 paths keeps only 40 in
    files.actual. claim_of must still read the exclusive flag (active) and
    the classes of the paths past the 40th, for an active job with no
    claim and for a parked job with or without one; a migration past the
    40th still gives the hard migration relation against a parked holder
    (spec 4.3: any state)."""
    wt = commit_job(jobs, tmp_path, monkeypatch, files)
    set_par_mode("shadow")
    head_sha = sh("git", "rev-parse", "HEAD", cwd=wt)
    paths = [f"a{i:02}.py" for i in range(45)] + ["supabase/migrations/20261126_x.sql"]
    monkeypatch.setattr(F, "real_set", lambda w, d=None: (paths, head_sha))
    F.par_record_commit(F.load("j"), wt)
    f = F.STORE.docs["j"]["files"]
    assert f["exclusive"] is True and len(f["actual"]) == F.PAR_MAX_PATHS
    assert not any(p.startswith("supabase/") for p in f["actual"])
    assert f["single"] == ["supabase-migrations"]
    d = F.load("j")
    if files is None:                       # active with no claim: the real set
        c = F.claim_of(d, {})
        assert (c["source"], c["exclusive"], c["single"]) == ("actual", True, ["supabase-migrations"])
    d["phase"] = "escalated"
    c = F.claim_of(d, {})
    assert c["source"] == "actual" and "supabase-migrations" in c["single"]
    mine = F._claim(["supabase/migrations/20261127_y.sql"], "claim")
    mine["id"] = "k"
    r = F.relation(mine, d, c, "claim")
    assert r is not None and (r["strength"], r["kind"]) == ("hard", "supabase-migrations")
    # Exclusive changes nothing for a parked holder (spec 4.3).
    assert F.relation(F._claim(["z.py"], "claim"), d, c, "claim") is None


def test_no_absolute_path_reaches_the_shared_document(jobs, tmp_path, monkeypatch, capsys):
    """47 (document part): a real-set path that looks like a home path is
    withheld from the document (the claim goes exclusive instead) and from
    the log."""
    wt = commit_job(jobs, tmp_path, monkeypatch, CLAIMED)
    set_par_mode("shadow")
    head_sha = sh("git", "rev-parse", "HEAD", cwd=wt)
    monkeypatch.setattr(F, "real_set", lambda w, d=None: (["a.py", "backend/-Users-jane-x/b.py", "c.py"], head_sha))
    d = F.load("j")
    F.par_record_commit(d, wt)
    text = json.dumps(F.STORE.docs["j"])
    assert "jane" not in text and not F.HOME_PATH.search(text)
    f = F.STORE.docs["j"]["files"]
    assert f["actual"] == ["a.py", "c.py"] and f["exclusive"] is True
    # Step 4 fix round (m1): the drift of the commit that cut the set is
    # recorded; the withheld path is in neither the drift nor the log.
    assert f["drift"] == ["c.py"] and [r["paths"] for r in log_rows()] == [["c.py"]]
    assert "jane" not in Path(F.PAR_LOG).read_text()


def test_log_rows_are_single_lines_with_repo_relative_paths(jobs, monkeypatch):
    """Plan 2.5: one JSON object per line, at most PAR_LOG_ROW_MAX bytes,
    no absolute or home path, no port; the base keys; nothing in mode off;
    a broken log never raises."""
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "sess-1")
    F.par_log("drift", job="j", paths=["a.py"])
    assert not Path(F.PAR_LOG).exists()
    set_par_mode("shadow")
    F.par_log("drift", job="j", paths=["a.py", "/Users/jane/dev/x.py", "-Users-jane-y/z.py"], n=3)
    F.par_log("record-error", job="j", why="OSError: [Errno 2] No such file: '/private/tmp/q/job.json'")
    F.par_log("drift", job="j", paths=[f"backend/src/module_{i:04}/file.py" for i in range(400)], n=400)
    F.par_log("would", job="j", why="x" * 5000)
    routes = ["frontend/app/(auth)/login/page.tsx", "frontend/app/projects/[id]/page.tsx"]
    F.par_log("drift", job="j", paths=routes, n=2,
              why="see (/private/tmp/x), ~/y and /private/tmp/q/app/[id]/page.tsx")
    text = Path(F.PAR_LOG).read_text()
    lines = text.splitlines()
    assert len(lines) == 5 and text.endswith("\n")
    rows = [json.loads(x) for x in lines]
    for line, r in zip(lines, rows):
        assert len(line.encode()) + 1 <= F.PAR_LOG_ROW_MAX
        assert list(r)[:6] == ["at", "host", "mode", "kind", "job", "sid"]
        assert r["sid"] == F.hashlib.sha1(b"sess-1").hexdigest()[:8] and r["host"] == "mini"
    assert "/Users/" not in text and "jane" not in text and "/private/" not in text
    assert "port" not in text
    assert rows[0]["paths"][0] == "a.py" and rows[1]["why"].startswith("OSError")
    assert rows[2]["cut"] is True and len(rows[2]["paths"]) == 5 and rows[2]["n"] == 400
    assert rows[3]["cut"] is True and "why" not in rows[3]
    assert rows[4]["paths"] == routes and rows[4]["why"] == "see (<path>), <path> and <path>"
    Path(F.PAR_LOG).replace(Path(F.PAR_LOG).with_name("moved.jsonl"))
    Path(F.PAR_LOG).mkdir()
    F.par_log("drift", job="j")   # an OSError is swallowed


def test_two_processes_append_log_rows_without_interleaving(tmp_path):
    """Race: two helper processes append 500 rows each, of about 3 KB, at
    once: 1000 lines, every one a whole JSON object."""
    root = tmp_path / "fac"
    root.mkdir()
    (root / "parallel.mode").write_text("shadow\n")
    code = ("pad = 'p' * 3000\n"
            "for i in range(500):\n    F.par_log('slot', job='x', i=i, pad=pad)\n")
    procs = [subprocess.Popen([sys.executable, str(DRIVER), "--exec", code], cwd=str(TESTS),
                              env=child_env(root), stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
             for _ in range(2)]
    for p in procs:
        out, err = p.communicate(timeout=120)
        assert p.returncode == 0, err
    lines = (root / "parallel-log.jsonl").read_text().splitlines()
    assert len(lines) == 1000
    rows = [json.loads(x) for x in lines]
    assert sorted(r["i"] for r in rows) == sorted(list(range(500)) * 2)


def test_lock_busy_is_logged_for_the_hygiene_count(jobs, tmp_path):
    """Step 1-2 minor 4: a busy lock (exit 5, gc's kept worktree, the
    verifier's timed add) leaves one `lock-busy` row. Fix round 1: the
    exit-5 path names itself (`where`), so the hygiene count can tell it
    from gc's and the verifier's give-ups; a bare acquire names nothing."""
    set_par_mode("shadow")
    p = hold(tmp_path, "git_lock")
    q = hold(tmp_path, "par_lock")
    try:
        F.PAR_LOCK_WAIT, keep = 0.3, F.PAR_LOCK_WAIT
        try:
            assert F.git_lock().acquire() is False

            def take(lk):
                with lk:
                    pass
            assert call(take, F.git_lock()) == 5
            assert call(take, F.par_lock()) == 5
        finally:
            F.PAR_LOCK_WAIT = keep
    finally:
        let_go(q)
        let_go(p)
    assert [(r["kind"], r["lock"], r.get("where")) for r in log_rows()] == [
        ("lock-busy", "git.lock", None), ("lock-busy", "git.lock", "exit-5"),
        ("lock-busy", "parallel.lock", "exit-5")]


def test_commit_output_is_unchanged_in_shadow(tmp_path, monkeypatch, capsys):
    """The scripted pass of test 1 in mode shadow through the new helper
    against the old helper with no mode file: every exit code is the same,
    and `F commit` prints the same stdout and stderr (shadow prints nothing
    new); its job document now has files.actual."""
    for k in ("CLAUDECODE", "CLAUDE_CODE_ENTRYPOINT", "CLAUDE_PID", "FACTORY_BUDGET_LIMITS"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "sess-diff")
    monkeypatch.setenv("FACTORY_HOST", "mini")
    for k in ("GIT_AUTHOR_DATE", "GIT_COMMITTER_DATE"):
        monkeypatch.setenv(k, ENV_DATE)
    # The old helper commits as git's config says: so does the new one here, or
    # the commit ids would differ (GOO-825 has its own tests).
    monkeypatch.setattr(F, "COMMIT_EMAIL", "")
    old = scenario(F0, tmp_path / "old", monkeypatch, capsys, [], None)
    new = scenario(F, tmp_path / "new", monkeypatch, capsys, [], "shadow")
    assert [r["code"] for r in old] == [r["code"] for r in new]
    commits = [(a, b) for a, b in zip(old, new) if a["argv"].startswith("commit")]
    assert len(commits) == 2
    for a, b in commits:
        assert (a["out"], a["err"]) == (b["out"], b["err"])
    docs = json.loads(new[[r["argv"] for r in new].index(commits[0][1]["argv"])]["docs"])
    (job,) = docs
    assert docs[job]["files"]["actual"] == ["a.py"]
    assert "files" not in json.loads(commits[0][0]["docs"])[job]
    # Build step 5 (plan 6.3, shadow): the log has the claim row and a slot
    # sample at the slot, the files and the commit that commits (the second
    # F commit, `nothing to commit`, exits before the record and logs
    # nothing). Fix round 1: this pass's job has no spec.md, a problem, so
    # shadow F files writes no claim (claim_of keeps its real set).
    assert "claimed_at" not in docs[job]["files"]
    rows = [json.loads(x) for x in (tmp_path / "new" / "factory" / "parallel-log.jsonl").read_text().splitlines()]
    assert [r.get("where") for r in rows if r["kind"] == "slot"] == ["slot", "files", "commit"], rows
    (claim,) = [r for r in rows if r["kind"] == "claim"]
    assert claim["written"] is False and claim["problems"] >= 1


def test_stats_has_no_parallel_block_when_off(jobs, tmp_path, monkeypatch, capsys):
    """Goal 3: with the mode absent or off, `F stats` is byte-equal to the
    old helper's, even with a log and claims present; shadow adds the key."""
    par_driver.point(F0, tmp_path, setter=monkeypatch.setattr, ref=F0)
    for name, val in (("STORE", F.STORE), ("SETTLE", 0)):
        monkeypatch.setattr(F0, name, val)
    # Fix round 1 minor: shadow's pair truth runs git in REPO; never the
    # primary checkout. A clone that holds factory/j.
    repo = git_repo(tmp_path)
    for M in (F0, F):
        monkeypatch.setattr(M, "REPO", repo)
    make_job(jobs, "j", files={**CLAIMED, "actual": ["a.py"]}, xmodel_skipped={"1": "x"})
    Path(F.PAR_LOG).write_text('{"kind": "slot", "at": 1}\n')
    outs = {}
    for mode in (None, "off", "shadow"):
        set_par_mode(mode)
        for M in (F0, F):
            assert call(M.cmd_stats) == 0
            outs[(mode, M.__name__)] = capsys.readouterr().out
    assert outs[(None, F.__name__)] == outs[(None, F0.__name__)]
    assert outs[("off", F.__name__)] == outs[("off", F0.__name__)]
    shadow = json.loads(outs[("shadow", F.__name__)])
    assert list(shadow)[-1] == "parallel" and shadow["parallel"]["mode"] == "shadow"
    shadow.pop("parallel")
    assert json.dumps(shadow, indent=2) + "\n" == outs[("shadow", F0.__name__)]


def stats_branch(wt: Path, name: str, files: dict, start: str = "develop") -> None:
    sh("git", "checkout", "-qb", name, start, cwd=wt)
    for p, text in files.items():
        (wt / p).write_text(text)
        sh("git", "add", p, cwd=wt)
    sh("git", "commit", "-qm", f"work {name}", cwd=wt)


def test_stats_reports_recall_drift_waits_and_the_pair_truth(jobs, tmp_path, monkeypatch, capsys):
    """46: recall and over-claim of the spec lists against the real sets,
    the drift, the log metrics (claims, would-wait, slot samples, usage,
    waits, late rows), and the pair truth against the develop tip: a pair
    is skipped when A conflicts with develop on its own and when only B
    does; a conflict between two allowed jobs is a missed conflict."""
    wt = git_repo(tmp_path)
    monkeypatch.setattr(F, "REPO", wt)
    sh("git", "checkout", "-q", "develop", cwd=wt)
    commit_file(wt, "shared.txt", "base\n", "base shared")
    sh("git", "push", "-q", "origin", "develop", cwd=wt)
    stats_branch(wt, "factory/a", {"a.py": "a\n", "x.py": "x\n"})
    stats_branch(wt, "factory/b", {"README": "b\n"})
    stats_branch(wt, "factory/c", {"README": "c\n"})
    stats_branch(wt, "factory/k", {"shared.txt": "k\n"})
    stats_branch(wt, "factory/z", {"z.py": "z\n"})
    stats_branch(wt, "factory/done", {"README": "d\n"})
    sh("git", "checkout", "-q", "develop", cwd=wt)
    commit_file(wt, "shared.txt", "dev\n", "develop moves")
    sh("git", "push", "-q", "origin", "develop", cwd=wt)

    def claimed(pred, actual, drift):
        return {**CLAIMED, "predicted": pred, "actual": actual, "drift": drift}
    # Step 4 fix round (m6): recall reads final real sets, so the jobs have
    # an open PR (still unfinished for the pair truth).
    make_job(jobs, "a", phase="pr-open", branch="factory/a", files=claimed(["a.py"], ["a.py", "x.py"], ["x.py"]))
    make_job(jobs, "b", phase="pr-open", branch="factory/b", files=claimed(["b.py"], ["README"], ["README"]),
             overlaps=[{"job": "a", "kind": "file", "paths": ["README"], "strength": "late", "at": 1}])
    make_job(jobs, "c", phase="pr-open", branch="factory/c", files=claimed(["README", "a.py"], ["README"], []))
    make_job(jobs, "k", phase="pr-open", branch="factory/k", files=claimed(["shared.txt"], ["shared.txt"], []))
    make_job(jobs, "z", phase="pr-open", branch="factory/z", files=claimed(["z.py"], ["z.py"], []))
    make_job(jobs, "done", phase="merged", branch="factory/done")
    make_job(jobs, "gone", branch="factory/gone")
    now_ = time.time()
    rows = [
        {"kind": "claim", "job": "a", "problems": 0, "at": 10}, {"kind": "claim", "job": "a", "problems": 3, "at": 11},
        {"kind": "claim", "job": "b", "problems": 2, "at": 12}, {"kind": "claim", "job": "c", "problems": 0, "at": 13},
        {"kind": "would", "job": "a", "gate": "files", "strength": "hard", "why": "file", "on": "c", "at": 14},
        {"kind": "would", "job": "b", "gate": "commit", "strength": "hard", "why": "file", "on": "c", "at": 15},
        {"kind": "slot", "job": "a", "second": True, "free_gb": 30.0, "at": now_ - 60,
         "usage": {"fresh": True, "five_hour": 10, "seven_day": 40}, "running": ["a", "c"]},
        {"kind": "slot", "job": "a", "second": False, "free_gb": 25.5, "at": now_ - 30,
         "usage": {"fresh": True, "five_hour": 22, "seven_day": 41}},
        {"kind": "slot", "job": "b", "second": False, "free_gb": 5.0, "at": now_ - 8 * 86400,
         "usage": {"fresh": False, "five_hour": 1}},
        {"kind": "wait", "job": "a", "why": "file", "on": "c", "at": 1000},
        {"kind": "wake", "job": "a", "at": 1000 + 7200},
        {"kind": "wait", "job": "b", "why": "alembic", "on": "k", "at": 0},
        {"kind": "wake", "job": "b", "at": 5 * 3600},
        *[{"kind": "wait", "job": "q", "why": "file", "at": 100 + i} for i in range(4)],
        {"kind": "late", "job": "b", "on": "a", "why": "file", "at": 20},
        {"kind": "invariant", "job": None, "at": 21}, {"kind": "record-error", "job": "z", "why": "exit 4", "at": 22},
        {"kind": "lock-busy", "lock": "git.lock", "at": 23},
        {"kind": "lock-busy", "lock": "git.lock", "where": "verify-add", "at": 24},
    ]
    Path(F.PAR_LOG).write_text("".join(json.dumps(r) + "\n" for r in rows) + "not json\n")
    set_par_mode("shadow")
    assert call(F.cmd_stats) == 0
    p = json.loads(capsys.readouterr().out)["parallel"]
    assert (p["mode"], p["slots"], p["since"], p["version"]) == ("shadow", None, None, F.PAR_VERSION)
    assert p["log"]["rows"] == len(rows) and p["log"]["bad"] == 1 and p["log"]["kinds"]["wait"] == 6
    assert p["claims"] == {"jobs": 3, "clean_first": 2, "rate": 0.667}
    assert p["would_wait"] == {"jobs": 1, "of": 3, "rate": 0.333}
    assert p["slot"] == {"samples": 3, "second": 1, "yield": 0.333, "fresh": 2, "fresh_rate": 0.667,
                         "min_free_gb_7d": 25.5, "min_free_gb": 5.0}
    assert p["usage_per_job"]["five_hour"] == {"n": 1, "median": 12.0, "p90": 12.0}
    assert p["usage_per_job"]["seven_day"]["median"] == 1.0
    w = p["waits"]
    # Step 4 fix round (M4): per job, and q's wait is still open (up to now).
    assert (w["jobs"], w["repeated"], w["hours"]["n"], w["open"], w["migration_hours"]["median"]) == (
        3, ["q"], 2, 1, 5.0)
    assert w["hours"]["p90"] > 1000
    assert w["share"] == 0.667
    assert p["late"] == {"rows": 1, "commits": 1, "jobs": 1, "max_per_job": 1, "in_documents": 1}
    assert p["invariant"] == 1
    assert p["hygiene"] == {"record_errors": 1, "lock_busy": 2, "refuse_migration": 0,
                            "lock_busy_where": {"other": 1, "verify-add": 1}}
    assert p["beside"] == ["a", "c"]
    assert p["recall_pct"]["n"] == 5 and p["recall_pct"]["under_60"] == 2   # a 50, b 0
    assert p["recall_pct"]["median"] == 100.0
    assert p["over_claim_pct"]["n"] == 5 and p["over_claim_pct"]["p90"] == 100.0   # b listed b.py only
    assert p["drift"] == {"jobs": 2, "paths": 2}
    pairs = p["pairs"]
    assert pairs["jobs"] == 5 and pairs["pairs"] == 10
    assert pairs["skipped"] == {"develop": 4, "error": 0, "cap": 0}
    assert pairs["measured"] == 6 and pairs["conflicts"] == 1
    assert pairs["allowed"] == 5        # a and c share a.py
    assert (pairs["missed"], pairs["missed_pairs"]) == (1, [["b", "c"]])
    assert p["not_measured"] and "since_on" not in p
    # The pair cap: the rest are counted as skipped.
    monkeypatch.setattr(F, "PAR_STATS_PAIRS", 2)
    assert F.par_pairs(F.all_jobs())["skipped"]["cap"] == 8
    # Mode on: the same, plus the window since the `on` date.
    set_par_mode("on 2 2026-11-26")
    assert call(F.cmd_stats) == 0
    p = json.loads(capsys.readouterr().out)["parallel"]
    assert (p["mode"], p["slots"], p["since"]) == ("on", 2, "2026-11-26")
    assert p["since_on"]["claims"]["jobs"] == 0 and p["since_on"]["invariant"] == 0


def test_stats_pair_truth_counts_a_git_failure_as_skipped(jobs, tmp_path, monkeypatch):
    wt = git_repo(tmp_path)
    monkeypatch.setattr(F, "REPO", wt)
    stats_branch(wt, "factory/a", {"a.py": "a\n"})
    stats_branch(wt, "factory/b", {"b.py": "b\n"}, start="develop")
    make_job(jobs, "a", branch="factory/a")
    make_job(jobs, "b", branch="factory/b")
    real = F._stats_git
    monkeypatch.setattr(F, "_stats_git", lambda *a, **k: None if a[0] == "commit-tree" else real(*a, **k))
    out = F.par_pairs(F.all_jobs())
    assert (out["measured"], out["skipped"]["error"]) == (0, 1)
    monkeypatch.setattr(F, "_stats_git", real)
    out = F.par_pairs(F.all_jobs())
    assert (out["measured"], out["conflicts"], out["allowed"]) == (1, 0, 0)   # no claims: not judged
    monkeypatch.setattr(F, "BASE", "origin/nosuch")
    assert F.par_pairs(F.all_jobs())["error"]


# ----------------------------------- Step 3 fix round (after Step 4) --
# Items 1-13 of the independent Step 3 review (parallel-minors-b.md), the
# own review's Step 3 minors and the Step 4 minors and nits.

def test_files_reads_a_spec_with_a_byte_that_is_not_utf8(jobs, monkeypatch, tmp_path, capsys):
    """Item 1: a byte that is not UTF-8 is read as U+FFFD, never exit 6. In
    prose it changes nothing; in a parent segment of an entry the path is
    unknown (exit 2 in mode on, 0 in shadow)."""
    files_job(jobs, monkeypatch, tmp_path, None)
    spec = jobs / "j" / "spec.md"
    spec.write_bytes(b"# t \xff\n\n## Files\n- `docs/engineering/runbook.md` caf\xe9\n")
    for mode in ("shadow", ON):
        set_par_mode(mode)
        assert call(F.cmd_files, "j") == 0, mode
        out = json.loads(capsys.readouterr().out)
        assert out["predicted"] == ["docs/engineering/runbook.md"] and out["problems"] == []
    spec.write_bytes(b"## Files\n- `docs/engin\xffeering/runbook.md`\n")
    for mode, code in (("shadow", 0), (ON, 2)):
        set_par_mode(mode)
        assert call(F.cmd_files, "j") == code, mode
        out = json.loads(capsys.readouterr().out)
        # Step 4 fix round (Step 3 fix review minor): the entry is refused by
        # its number before the base check reads it as an unknown path.
        assert out["problems"] == ["entry 1: a byte that is not UTF-8 in the path"]


def test_files_without_spec_md_is_a_problem(jobs, monkeypatch, tmp_path, capsys):
    """Item 10: no spec.md is a problem: exit 2 in mode on with an empty
    claim, 0 in shadow."""
    files_job(jobs, monkeypatch, tmp_path, None)
    for mode, code in ((ON, 2), ("shadow", 0)):
        set_par_mode(mode)
        assert call(F.cmd_files, "j") == code, mode
        out = json.loads(capsys.readouterr().out)
        assert out["problems"] == ["spec.md missing"] and out["predicted"] == [] and out["spec_sha"] is None


def test_files_indent_is_read_the_same_on_the_first_line(jobs):
    """Item 13: an indented line is prose, on the first line of the section
    as on any later one; the hash of a section whose first line is not
    indented is unchanged."""
    assert F.files_parse("## Files\n  - `a.py`\n- `b.py`\n  - `c.py`\n")[0] == ["b.py"]
    assert F.files_parse("## Files\n\t- `a.py`\n")[0] == []
    assert F.files_parse("## Files\n   \n\n- `a.py`\n")[0] == ["a.py"]
    assert F.files_crowded("## Files\n  - `a.py` and `b.py`\n- `c.py`\n") == []
    body = F.section(FILES_SPEC, "Files")
    norm = "\n".join(x.rstrip() for x in body.splitlines())
    assert F.files_parse(FILES_SPEC)[1] == __import__("hashlib").sha1(norm.encode()).hexdigest()


def test_relations_are_sorted_strongest_first(jobs, monkeypatch):
    """Item 11: hard, then unknown, then soft, whatever the order of the
    jobs."""
    monkeypatch.setattr(F, "gh", lambda *a, **k: pytest.fail(f"a GitHub call: {a}"))
    js = [holder("parked", "s", files={"actual": ["a.py"]}), holder("running", "u"),
          holder("queued-here", "h", files={"actual": ["a.py"]})]
    got = F.relations(claim(["a.py"], id="me"), js, "claim", {"local_only": True}, T)
    assert [(r["job"], r["strength"]) for r in got] == [("h", "hard"), ("u", "unknown"), ("s", "soft")]


def test_relations_computes_each_holder_state_once(jobs, monkeypatch):
    """Own review (Step 3): relations() passes the holder state it computed
    to relation(), so job_state (lease, activity, git status) runs once per
    holder."""
    seen = []
    real = F.job_state
    monkeypatch.setattr(F, "job_state", lambda d, t=None: seen.append(d["id"]) or real(d, t))
    js = [holder("running", "r", files={"actual": ["a.py"]}),
          holder("queued-here", "q", files={"actual": ["b.py"]})]
    got = F.relations(claim(["a.py"], id="me"), js, "claim", {"local_only": True}, T)
    assert [r["job"] for r in got] == ["r"] and sorted(seen) == ["q", "r"]
    assert F.relation(claim(["a.py"], id="me"), js[0], F.claim_of(js[0], {}), "claim", T)["job"] == "r"


def test_is_running_with_no_home_and_a_dropped_claim_keeps_ui(jobs):
    """Item 12: a job with no `home` is homed here (lease only), and a claim
    whose lists the 14 KB guard dropped keeps its stored `ui: true`."""
    for st, want in (("running", "running"), ("queued-here", "queued-here")):
        d = holder(st, home=None)
        assert F.is_running(d, T) is (want == "running") and F.job_state(d, T) == want
    lapsed = holder("running", home=None, lease={"session": "s", "host": "mini", "beat": T - 9000,
                                                 "expires": T - 1})
    assert F.is_running(lapsed, T) is False and F.job_state(lapsed, T) == "queued-here"
    for d in ({"id": "k", "phase": "pr-open", "files": {"exclusive": True, "actual_head": "abc", "ui": True}},
              {"id": "k", "phase": "build", "files": {"claimed_at": 1, "spec_sha": "s", "exclusive": True,
                                                      "ui": True}}):
        c = F.claim_of(d, {"local_only": True})
        assert (c["ui"], c["exclusive"], c["paths"]) == (True, True, []), d


def test_pr_file_list_at_the_gh_cap_is_unknown(jobs, monkeypatch):
    """Item 5 and own review: `gh pr view --json files` lists at most 100
    files, so a list of 100 or more may be cut: the set is unknown (rule
    U), never a smaller real set. 99 files are the real set."""
    def gh(*a, **kw):
        n = int(a[2])
        return subprocess.CompletedProcess(a, 0, json.dumps({"files": [{"path": f"f{i}.py"} for i in range(n)]}), "")
    monkeypatch.setattr(F, "gh", gh)
    assert F._pr_files({"id": "k", "pr": 100}, {}) == "unknown"
    assert F._pr_files({"id": "k", "pr": 101}, {}) == "unknown"
    assert len(F._pr_files({"id": "k", "pr": 99}, {})) == 99


def test_usage_text_keeps_every_old_entry(jobs):
    """Preserve command signatures as help descriptions evolve."""
    def signatures(doc):
        return set(re.findall(r"^  (\S.*?)(?= {2,}|$)", doc.split("Commands:\n", 1)[1], re.M))

    old = signatures(F0.__doc__)
    current = signatures(F.__doc__)
    assert old
    assert old <= current
    assert {
        "files <job>", "parallel [off | shadow | on [--slots N]]", "active --slot K",
        "slot [--slot K]", "ci-stale [off | shadow | on]", "ci-refresh <pr-number>",
    } <= current - old


def test_a_parked_cut_set_holds_only_its_real_classes(jobs, tmp_path, monkeypatch):
    """Step 4 minor (spec 4.1): a parked job holds its real set with the
    classes of those files. A cut set stores its own classes
    (`actual_classes`), so a parked holder whose spec listed a migration
    folder but whose real set has none holds no migration. While active the
    claim keeps the classes of its list. A record without actual_classes
    keeps the union (the safe side)."""
    files = {**CLAIMED, "predicted": ["backend/alembic/versions/"], "single": ["alembic"]}
    wt = commit_job(jobs, tmp_path, monkeypatch, files)
    (wt / "backend" / "alembic" / "versions").mkdir(parents=True)   # GOO-878: on disk, no name-only file
    set_par_mode("shadow")
    head_sha = sh("git", "rev-parse", "HEAD", cwd=wt)
    monkeypatch.setattr(F, "real_set", lambda w, d=None: ([f"a{i:02}.py" for i in range(45)], head_sha))
    F.par_record_commit(F.load("j"), wt)
    f = F.STORE.docs["j"]["files"]
    assert f["exclusive"] is True and f["single"] == ["alembic"]
    assert f["actual_classes"] == {"single": [], "wide": [], "ui": False}
    mig = F._claim(["backend/alembic/versions/b2.py"], "claim")
    mig["id"] = "k"
    d = F.load("j")
    assert F.claim_of(d, {})["single"] == ["alembic"]
    d["phase"] = "escalated"
    c = F.claim_of(d, {})
    assert (c["source"], c["single"], c["exclusive"]) == ("actual", [], True)
    assert F.relation(mig, d, c, "claim") is None
    dropped = {**d, "files": {k: v for k, v in f.items() if k not in ("predicted", "implied", "actual", "drift")}}
    assert F.claim_of(dropped, {})["single"] == []
    older = {**d, "files": {k: v for k, v in f.items() if k != "actual_classes"}}
    assert F.claim_of(older, {})["single"] == ["alembic"]


def test_par_log_contract_names_the_soft_file_rows(jobs):
    """Step 4 minor: open_pr_overlaps counts `would` rows of strength soft
    and why `file`, so the log contract asks step 5 to write them."""
    doc = " ".join(F.par_log.__doc__.split())
    assert "one per hard relation and one per soft `file` relation" in doc


def test_stats_names_exit_5_beside_against_alone_as_not_measured(jobs):
    """Step 4 minor (spec 10.3): exit 5 split by beside and alone is not
    measured (lock-busy rows mostly carry no job), and the block says so."""
    assert "exit 5 beside against alone" in F.PAR_NOT_MEASURED


def test_stats_counts_a_log_row_with_an_odd_job_as_bad(jobs, tmp_path, monkeypatch, capsys):
    """Step 4 nit: a row whose `job` is not a string or null is bad, and
    `F stats` does not crash on it."""
    monkeypatch.setattr(F, "REPO", git_repo(tmp_path))
    Path(F.PAR_LOG).write_text('{"kind":"claim","job":["x"],"at":1}\n{"kind":"claim","job":{"a":1},"at":2}\n'
                               '{"kind":"claim","job":"ok","problems":0,"at":3}\n{"kind":"invariant","at":4}\n')
    rows, bad = F.par_log_rows()
    assert bad == 2 and [r.get("job") for r in rows] == ["ok", None]
    set_par_mode("shadow")
    assert call(F.cmd_stats) == 0
    p = json.loads(capsys.readouterr().out)["parallel"]
    assert p["log"]["bad"] == 2 and p["claims"]["jobs"] == 1


def _loose_objects(repo: Path) -> int:
    out = sh("git", "count-objects", "-v", cwd=repo)
    return int(re.search(r"^count: (\d+)$", out, re.M).group(1))


def test_stats_pair_truth_makes_one_commit_per_job_and_reuses_it(jobs, tmp_path, monkeypatch):
    """Step 4 nit: the pair truth commits each job's merged tree once per
    run (not once per pair and order), with fixed dates, so a second run
    adds no object to the shared .git."""
    wt = git_repo(tmp_path)
    monkeypatch.setattr(F, "REPO", wt)
    for n in "abc":
        stats_branch(wt, f"factory/{n}", {f"{n}.py": f"{n}\n"})
        make_job(jobs, n, branch=f"factory/{n}")
    calls = []
    real = F._stats_git
    monkeypatch.setattr(F, "_stats_git", lambda *a, **k: calls.append(a[0]) or real(*a, **k))
    for k in ("GIT_AUTHOR_DATE", "GIT_COMMITTER_DATE"):
        monkeypatch.setenv(k, "2026-11-26T10:00:00+00:00")
    out = F.par_pairs(F.all_jobs())
    assert (out["pairs"], out["measured"], out["conflicts"]) == (3, 3, 0)
    assert calls.count("commit-tree") == 3
    n = _loose_objects(wt)
    for k in ("GIT_AUTHOR_DATE", "GIT_COMMITTER_DATE"):
        monkeypatch.setenv(k, "2026-11-27T11:00:00+00:00")
    assert F.par_pairs(F.all_jobs()) == out
    assert _loose_objects(wt) == n


# ------------------------ Step 4 fix round (independent review) --
# The 5 majors (M1 to M5) and 16 minors (m1 to m7, t1 to t8) of the
# independent Step 4 review (parallel-minors-c.md), and the 4 minors the
# Step 3 fix review left (wfdpsn2i8).

def _lease() -> dict:
    return {"session": "other", "host": "mini", "beat": time.time(), "expires": time.time() + 3600}


def _clone(tmp_path: Path, name: str) -> Path:
    """Another Mac: a second clone of the test origin."""
    other = tmp_path / name
    sh("git", "clone", "-q", str(tmp_path / "origin.git"), str(other), cwd=tmp_path)
    sh("git", "config", "user.email", "o@example.com", cwd=other)
    sh("git", "config", "user.name", "o", cwd=other)
    return other


def _write(wt: Path, *paths: str, text: str = "x = 1\n") -> None:
    for p in paths:
        (wt / p).parent.mkdir(parents=True, exist_ok=True)
        (wt / p).write_text(text)


def test_real_set_after_a_develop_merge_made_on_another_mac(jobs, tmp_path, monkeypatch, capsys):
    """M1, the two-clone probe (origin is a local bare repo): Mac B merges
    new develop commits into the job branch and pushes. Mac A, whose
    origin/develop is older, fetches only the job branch and fast-forwards
    (as reopen and the worktree setup do), then commits. The real set is the
    job's files only: the merged develop commit is the base, not the stale
    origin/develop. The branch set of a holder (claim_of, source branch)
    reads the same base."""
    wt = commit_job(jobs, tmp_path, monkeypatch, CLAIMED)
    set_par_mode("shadow")
    _write(wt, "a.py")
    assert call(F.cmd_commit, "j", ["-m", "feat: a"]) == 0
    sh("git", "push", "-q", "origin", "factory/j", cwd=wt)
    b = _clone(tmp_path, "macb")
    for n in (1, 2, 3):
        commit_file(b, f"dev{n}.py", "y = 1\n", f"feat: dev{n}")
    sh("git", "push", "-q", "origin", "develop", cwd=b)
    sh("git", "checkout", "-q", "factory/j", cwd=b)
    sh("git", "merge", "-q", "--no-ff", "-m", "chore: merge develop", "origin/develop", cwd=b)
    # Fix round 1 of the Step 4 fix round: a second develop merge, in one
    # line with the first (dev4 after dev1-3). The newest merged develop
    # commit is the base, else dev4.py would count as the job's.
    sh("git", "checkout", "-q", "develop", cwd=b)
    commit_file(b, "dev4.py", "y = 4\n", "feat: dev4")
    sh("git", "push", "-q", "origin", "develop", cwd=b)
    sh("git", "checkout", "-q", "factory/j", cwd=b)
    sh("git", "merge", "-q", "--no-ff", "-m", "chore: merge develop again", "origin/develop", cwd=b)
    sh("git", "push", "-q", "origin", "factory/j", cwd=b)
    sh("git", "fetch", "-q", "origin", "+refs/heads/factory/j:refs/remotes/origin/factory/j", cwd=wt)
    sh("git", "merge", "-q", "--ff-only", "origin/factory/j", cwd=wt)
    assert "dev1.py" not in sh("git", "ls-tree", "-r", "--name-only", "origin/develop", cwd=wt)
    _write(wt, "b.py")
    assert call(F.cmd_commit, "j", ["-m", "feat: b"]) == 0
    f = F.STORE.docs["j"]["files"]
    assert f["actual"] == ["a.py", "b.py"] and f["drift"] == ["b.py"] and f.get("exclusive") is False
    assert F.real_set(wt)[0] == ["a.py", "b.py"]
    hold = {"id": "h", "phase": "build", "branch": "factory/j", "files": {}}
    assert F.claim_of(hold, {})["paths"] == ["a.py", "b.py"]
    # After a fetch the plain merge-base gives the same set.
    sh("git", "fetch", "-q", "origin", cwd=wt)
    assert F.real_set(wt)[0] == ["a.py", "b.py"]


def test_real_set_ignores_a_merge_of_a_branch_not_on_develop(jobs, tmp_path, monkeypatch, capsys):
    """M1 guard: a merged commit that does not descend from this Mac's
    origin/develop is not a newer develop (develop only moves forward), so
    the base stays the merge-base and its files count, as before. Two newer
    develop parents that are not in one line leave the base unknown: the
    record is skipped and logged, and the branch set of a holder keeps the
    merge-base (the safe side)."""
    wt = commit_job(jobs, tmp_path, monkeypatch, CLAIMED)
    set_par_mode("shadow")
    root = sh("git", "rev-parse", "develop", cwd=wt)
    sh("git", "checkout", "-q", "--orphan", "side", cwd=wt)
    sh("git", "rm", "-rq", "--cached", ".", cwd=wt)
    commit_file(wt, "side.py", "s = 1\n", "feat: side")
    sh("git", "checkout", "-qf", "factory/j", cwd=wt)
    sh("git", "merge", "-q", "--no-ff", "--allow-unrelated-histories", "-m", "chore: merge side", "side", cwd=wt)
    assert F.real_set(wt)[0] == ["side.py"]
    # Two newer develop commits from two Macs, merged one after the other.
    sh("git", "checkout", "-qb", "d1", root, cwd=wt)
    commit_file(wt, "d1.py", "1\n", "feat: d1")
    sh("git", "checkout", "-qb", "d2", root, cwd=wt)
    commit_file(wt, "d2.py", "2\n", "feat: d2")
    sh("git", "checkout", "-q", "factory/j", cwd=wt)
    for br in ("d1", "d2"):
        sh("git", "merge", "-q", "--no-ff", "-m", f"chore: merge {br}", br, cwd=wt)
    _write(wt, "a.py")
    assert call(F.cmd_commit, "j", ["-m", "feat: a"]) == 0
    assert "not recorded" in capsys.readouterr().err
    assert "actual" not in F.STORE.docs["j"]["files"]
    row = log_rows()[-1]
    assert row["kind"] == "record-error" and "not in one line" in row["text"]
    hold = {"id": "h", "phase": "build", "branch": "factory/j", "files": {}}
    assert set(F.claim_of(hold, {})["paths"]) == {"a.py", "d1.py", "d2.py", "side.py"}


@pytest.mark.parametrize("case", ["pull", "update_branch", "empty_branch"])
def test_real_set_keeps_the_jobs_files_after_a_hand_merge_of_its_own_branch(jobs, tmp_path, monkeypatch,
                                                                            capsys, case):
    """Fix round 1 of the Step 4 fix round (the M1 regression): the job
    branch diverged (another Mac, or GitHub's Update branch, moved it while
    this Mac held an unpushed commit) and is settled by hand with a merge of
    origin/factory/j (`git pull --no-rebase`). That merged parent descends
    from origin/develop but holds the job's own commits, so it is not a
    newer develop: every job file stays in files.actual and in the branch
    set. `pull`: Mac B pushed x.py. `update_branch`: Update branch merged
    dev1.py, which is develop's, so it stays out. `empty_branch`: the job
    branch was pushed before any commit, so only the remote job branch
    shows that x.py is the job's."""
    wt = commit_job(jobs, tmp_path, monkeypatch, CLAIMED)
    set_par_mode("shadow")
    if case == "empty_branch":
        sh("git", "push", "-q", "origin", "factory/j", cwd=wt)
    else:
        _write(wt, "a.py", "c.py")
        assert call(F.cmd_commit, "j", ["-m", "feat: a"]) == 0
        sh("git", "push", "-q", "origin", "factory/j", cwd=wt)
    b = _clone(tmp_path, "macb")
    if case == "update_branch":
        commit_file(b, "dev1.py", "y = 1\n", "feat: dev1")
        sh("git", "push", "-q", "origin", "develop", cwd=b)
        sh("git", "checkout", "-q", "factory/j", cwd=b)
        sh("git", "merge", "-q", "--no-ff", "-m", "Merge branch 'develop' into factory/j", "origin/develop", cwd=b)
    else:
        sh("git", "checkout", "-q", "factory/j", cwd=b)
        commit_file(b, "x.py", "x = 1\n", "feat: x")
    sh("git", "push", "-q", "origin", "factory/j", cwd=b)
    _write(wt, "y.py")
    assert call(F.cmd_commit, "j", ["-m", "feat: y"]) == 0      # the unpushed commit
    sh("git", "fetch", "-q", "origin", "+refs/heads/factory/j:refs/remotes/origin/factory/j", cwd=wt)
    sh("git", "merge", "-q", "--no-ff", "-m", "merge origin/factory/j", "origin/factory/j", cwd=wt)
    _write(wt, "z.py")
    assert call(F.cmd_commit, "j", ["-m", "feat: z"]) == 0
    want = {"pull": ["a.py", "c.py", "x.py", "y.py", "z.py"], "update_branch": ["a.py", "c.py", "y.py", "z.py"],
            "empty_branch": ["x.py", "y.py", "z.py"]}[case]
    assert F.STORE.docs["j"]["files"]["actual"] == want
    assert F.real_set(wt)[0] == want
    head_sha = sh("git", "rev-parse", "HEAD", cwd=wt)
    assert F.develop_base(head_sha, wt, "factory/j")[1] is None
    hold = {"id": "h", "phase": "build", "branch": "factory/j", "files": {}}
    assert F.claim_of(hold, {})["paths"] == want
    if case != "empty_branch":
        # Without the remote job branch (pruned, or merged from another
        # ref), the merged parent still holds the job's first commits.
        base, why = F.develop_base(head_sha, wt)
        assert why is None and sh("git", "diff", "--name-only", base, "HEAD", cwd=wt).split() == want


def test_a_late_overlap_the_claim_already_had_is_not_recorded_again(jobs, tmp_path, monkeypatch, capsys):
    """M2: the late filter starts from the claim as it stood before this
    commit (the stored classes and UI flag), not from the spec list alone:
    a second drift file in a UI area or a class the first drift already
    gave the claim is not a new late overlap."""
    wt = commit_job(jobs, tmp_path, monkeypatch, CLAIMED)
    make_job(jobs, "h", phase="build", lease=_lease(),
             files={**CLAIMED, "predicted": ["frontend/src/x.tsx", "frontend/package.json"],
                    "single": ["node-deps"], "ui": True})
    set_par_mode("shadow")
    _write(wt, "frontend/src/a.tsx", "package.json")
    assert call(F.cmd_commit, "j", ["-m", "feat: a"]) == 0
    _write(wt, "frontend/src/b.tsx", "pnpm-workspace.yaml")
    assert call(F.cmd_commit, "j", ["-m", "feat: b"]) == 0
    rows = F.STORE.docs["j"]["overlaps"]
    assert len(rows) == 1 and rows[0]["job"] == "h", rows
    assert [r["kind"] for r in log_rows()] == ["drift", "late", "drift"]


def test_a_set_that_goes_exclusive_records_its_drift_and_late_overlaps_first(jobs, tmp_path, monkeypatch,
                                                                           capsys):
    """m1: a real set over 40 paths makes the claim exclusive, but the
    drift and the late overlaps of that commit are still recorded, against
    the claim as it stood before the commit."""
    wt = commit_job(jobs, tmp_path, monkeypatch, CLAIMED)
    make_job(jobs, "h", phase="build", lease=_lease(), files={**CLAIMED, "predicted": ["b.py"]})
    set_par_mode("shadow")
    _write(wt, "b.py", *[f"n{i:02}.py" for i in range(F.PAR_MAX_PATHS + 1)])
    assert call(F.cmd_commit, "j", ["-m", "feat: many"]) == 0
    f = F.STORE.docs["j"]["files"]
    assert f["exclusive"] is True and len(f["drift"]) == F.PAR_MAX_PATHS and f["drift"][0] == "b.py"
    assert [(r["job"], r["kind"], r["paths"]) for r in F.STORE.docs["j"]["overlaps"]] == [("h", "file", ["b.py"])]
    assert [(r["kind"], r.get("n")) for r in log_rows()] == [("drift", F.PAR_MAX_PATHS + 2), ("late", None)]


@pytest.mark.parametrize("path", ["frontend/src/app/home/components/Hero.tsx", "backend/app/api/Users/routes.py"])
def test_a_repo_path_with_a_home_or_users_segment_is_kept(jobs, tmp_path, monkeypatch, capsys, path):
    """m2: the home-path test of a repo-relative path is anchored at its
    start: a route folder `home/` or a package `Users/` is a repo path, so it
    stays in files.actual, the claim stays shared, the log keeps it whole,
    and F files accepts it as an entry. `-Users-<x>-`, and `Users/<x>` or
    `home/<x>/` at the repo root, are still withheld."""
    wt = commit_job(jobs, tmp_path, monkeypatch, CLAIMED)
    set_par_mode("shadow")
    head_sha = sh("git", "rev-parse", "HEAD", cwd=wt)
    monkeypatch.setattr(F, "real_set", lambda w, d=None: (["a.py", path], head_sha))
    F.par_record_commit(F.load("j"), wt)
    f = F.STORE.docs["j"]["files"]
    assert f["actual"] == ["a.py", path] and f["exclusive"] is False and f["drift"] == [path]
    assert log_rows()[-1]["paths"] == [path]
    assert F.files_normalize([path]) == ([path], [])
    for bad in ("Users/jane/x.py", "home/jane/x.py", "backend/-Users-jane-x/b.py"):
        assert F.files_normalize([bad])[0] == [], bad
        assert F.REPO_HOME_PATH.search(bad), bad
    # Review 3 minor: the home test reads the entry with its leading `./`
    # stripped, so `./Users/<x>/` and `./home/<x>/` are refused too, and
    # named by number only.
    for bad in ("./Users/jane/x.py", "./home/jane/x.py", "././Users/jane/x.py"):
        got = F.files_normalize([bad])
        assert got[0] == [] and got[1] == ["entry 1: an absolute or home path; list paths relative to "
                                           "the repo root"], (bad, got)


def test_log_paths_keep_repo_relative_segments_and_text_is_still_scrubbed(jobs, monkeypatch):
    """m3: a repo-relative path in a row's `paths` is logged as it is, also
    with a segment that ends in `+`, `}`, `$`, `@`, `=` or `,` or starts
    with `~`; a home-like repo path is withheld whole. In free text an
    absolute or home path is still replaced."""
    set_par_mode("shadow")
    keep = ["lib/c++/x.h", "src/{id}/x.ts", "docs/~$report.docx", "a=b/x.py", "x,y/z.py", "a$/b.py",
            "a@b/c.py", "frontend/src/app/home/components/Hero.tsx"]
    F.par_log("drift", job="j", paths=keep + ["backend/-Users-jane-x/b.py", "Users/jane/x.py"], n=10,
              text="see /private/var/x.log and ~/y and --root=/tmp/z and c++/q /Users/jane/w")
    row = log_rows()[-1]
    assert row["paths"] == keep + ["<home>", "<home>"]
    assert "/private" not in row["text"] and "~/y" not in row["text"] and "/tmp/z" not in row["text"]
    assert "jane" not in json.dumps(row) and "c++/q" in row["text"]
    assert F._par_scrub("lib/c++/x.h src/{id}/x.ts @/store") == "lib/c++/x.h src/{id}/x.ts @/store"


def test_pair_truth_measures_the_judged_pairs_newest_first(jobs, tmp_path, monkeypatch):
    """M3: the pair cap is spent on pairs of two jobs with a spec list first,
    newest first, so the pairs that can be allowed are measured even when
    old jobs without a claim fill the cap."""
    wt = git_repo(tmp_path)
    monkeypatch.setattr(F, "REPO", wt)
    for i in range(6):
        stats_branch(wt, f"factory/j0{i}", {f"old{i}.py": "o\n"})
        make_job(jobs, f"j0{i}", phase="escalated", branch=f"factory/j0{i}")
    for i, text in ((6, "one\n"), (7, "two\n")):
        stats_branch(wt, f"factory/j0{i}", {"shared.py": text})
        make_job(jobs, f"j0{i}", branch=f"factory/j0{i}", files={**CLAIMED, "predicted": [f"p{i}.py"]})
    monkeypatch.setattr(F, "PAR_STATS_PAIRS", 3)
    out = F.par_pairs(F.all_jobs())
    assert (out["pairs"], out["measured"], out["skipped"]["cap"]) == (28, 3, 25)
    assert (out["allowed"], out["missed"], out["missed_pairs"]) == (1, 1, [["j06", "j07"]])


def test_pair_truth_measures_old_judged_pairs_before_new_unjudged_ones(jobs, tmp_path, monkeypatch):
    """M3, fix round 1: "judged pairs first" holds on its own. The two jobs
    with a spec list are the oldest and six newer jobs have none; with a
    cap of 3 the judged pair is still measured (newest first alone would
    spend the cap on the newest unjudged pairs)."""
    wt = git_repo(tmp_path)
    monkeypatch.setattr(F, "REPO", wt)
    for i, text in ((0, "one\n"), (1, "two\n")):
        stats_branch(wt, f"factory/j0{i}", {"shared.py": text})
        make_job(jobs, f"j0{i}", branch=f"factory/j0{i}", files={**CLAIMED, "predicted": [f"p{i}.py"]})
    for i in range(2, 8):
        stats_branch(wt, f"factory/j0{i}", {f"new{i}.py": "n\n"})
        make_job(jobs, f"j0{i}", phase="escalated", branch=f"factory/j0{i}")
    monkeypatch.setattr(F, "PAR_STATS_PAIRS", 3)
    out = F.par_pairs(F.all_jobs())
    assert (out["pairs"], out["measured"], out["skipped"]["cap"]) == (28, 3, 25)
    assert (out["allowed"], out["missed"], out["missed_pairs"]) == (1, 1, [["j00", "j01"]])


def test_wait_hours_are_summed_per_job_with_open_waits(jobs, monkeypatch):
    """M4 (spec 10.3, wait time per job): every wait of a job is summed,
    and a wait with no wake yet counts up to now; migration waits apart."""
    t = time.time()
    rows = []
    for k in range(3):
        rows += [{"kind": "wait", "job": "a", "why": "file", "at": t - 100000 + k * 20000},
                 {"kind": "wake", "job": "a", "at": t - 100000 + k * 20000 + 3 * 3600}]
    rows.append({"kind": "wait", "job": "b", "why": "file", "at": t - 30 * 3600})
    for i in range(8):
        rows += [{"kind": "wait", "job": f"c{i}", "why": "file", "at": t - 50000},
                 {"kind": "wake", "job": f"c{i}", "at": t - 50000 + 3600}]
    rows += [{"kind": "wait", "job": "m", "why": "alembic", "at": t - 9000},
             {"kind": "wake", "job": "m", "at": t - 5400}, {"kind": "wait", "job": "m", "why": "alembic",
                                                             "at": t - 3600}]
    w = F._par_log_metrics(rows)["waits"]
    assert w["hours"]["n"] == 10 and w["hours"]["p90"] == 9.0 and w["hours"]["median"] == 1.0
    assert w["open"] == 2
    assert w["migration_hours"]["n"] == 1 and 1.9 <= w["migration_hours"]["median"] <= 2.1


def test_late_overlaps_are_counted_per_commit(jobs, tmp_path, monkeypatch, capsys):
    """m4 (spec 10.2): one commit whose drift hits two holders is one late
    commit; the late rows carry the head they were found at."""
    wt = commit_job(jobs, tmp_path, monkeypatch, CLAIMED)
    for h in ("h1", "h2"):
        make_job(jobs, h, phase="build", lease=_lease(), files={**CLAIMED, "predicted": ["b.py"]})
    set_par_mode("shadow")
    _write(wt, "b.py")
    assert call(F.cmd_commit, "j", ["-m", "feat: b"]) == 0
    head_sha = sh("git", "rev-parse", "HEAD", cwd=wt)
    late = [r for r in log_rows() if r["kind"] == "late"]
    assert [(r["on"], r["head"]) for r in late] == [("h1", head_sha), ("h2", head_sha)]
    m = F._par_log_metrics(log_rows())["late"]
    assert (m["rows"], m["commits"], m["jobs"], m["max_per_job"]) == (2, 1, 1, 2)   # rows per job (10.3)
    old = [{"kind": "late", "job": "k", "on": "x", "at": 5}, {"kind": "late", "job": "k", "on": "y", "at": 5},
           {"kind": "late", "job": "k", "on": "x", "at": 9}]
    assert F._par_log_metrics(old)["late"]["commits"] == 2   # rows without a head: by time


def _stats(capsys) -> dict:
    assert call(F.cmd_stats) == 0
    return json.loads(capsys.readouterr().out)["parallel"]


def test_stats_document_metrics_count_reworks_soft_overlaps_and_both_groups(jobs, tmp_path, monkeypatch,
                                                                          capsys):
    """t5 and m5: conflict reworks per opened PR, open-PR overlaps, and
    DEFECTs and cross-model skips beside against alone, the skips of a
    re-spec's archived rounds included. The groups have the same number of
    jobs, the newest of each, and report how many there were."""
    monkeypatch.setattr(F, "REPO", git_repo(tmp_path))
    make_job(jobs, "e", phase="escalated", kind="DEFECT", pr=7, xmodel_skipped={"1": "x"},
             pre_respec={"1": {"xmodel_skipped": {"1": "y", "2": "z"}}},
             reopens=[{"from": "pr-open", "to": "build", "note": "rework-1.md", "at": "2026-11-20T10:00:00"},
                      {"from": "pr-open", "to": "build", "note": "rework-2.md", "at": "2026-11-21T10:00:00"}])
    (jobs / "e" / "rework-1.md").write_text("Merge conflict with develop in a.py\n")
    (jobs / "e" / "rework-2.md").write_text("CI failed\n")
    make_job(jobs, "a", pr=8)
    make_job(jobs, "c", phase="pr-open", pr=9)
    make_job(jobs, "d")
    make_job(jobs, "o")
    rows = [{"kind": "slot", "job": "e", "running": ["e", "a"], "at": 50},
            {"kind": "claim", "job": "c", "problems": 0, "at": 40}, {"kind": "claim", "job": "d", "problems": 0,
                                                                     "at": 60},
            {"kind": "claim", "job": "o", "problems": 0, "at": 10},
            {"kind": "would", "job": "e", "gate": "files", "strength": "soft", "why": "file", "on": "c", "at": 51}]
    Path(F.PAR_LOG).write_text("".join(json.dumps(r) + "\n" for r in rows))
    set_par_mode("shadow")
    p = _stats(capsys)
    assert p["conflict_reworks"] == {"reworks": 1, "prs": 3}
    assert p["open_pr_overlaps"] == {"jobs": 1, "conflict_reworks": 1}
    ba = p["beside_against_alone"]
    assert ba["beside"] == {"jobs": 2, "pool": 2, "defect": 1, "xmodel_skipped": 3}
    assert ba["alone"] == {"jobs": 2, "pool": 3, "defect": 0, "xmodel_skipped": 0}
    assert ba["alone_ids"] == ["d", "c"]


def test_stats_since_on_holds_only_mode_on_rows_after_the_date(jobs, tmp_path, monkeypatch, capsys):
    """t6, M5 and m7: since_on keeps only rows with mode on AND at or after
    the on date; beside against alone and the conflict reworks are given
    for that window too; the disk figure has the window's minimum, not
    only the last 7 days'."""
    monkeypatch.setattr(F, "REPO", git_repo(tmp_path))
    day = _dt.date.today() - _dt.timedelta(days=20)
    t0 = _dt.datetime.combine(day, _dt.time()).timestamp()
    now_ = time.time()
    since = day.isoformat()
    make_job(jobs, "s", pr=1, reopens=[{"note": "r.md", "at": (_dt.datetime.fromtimestamp(t0) - _dt.timedelta(
        days=2)).isoformat(timespec="seconds")}])
    (jobs / "s" / "r.md").write_text("Merge conflict with develop\n")
    # Review 2 minor (M5): v's second reopen has no `at`, so since_on skips
    # it; u is not in the window (no row), so its rework after the date
    # does not count there. Both count in the totals.
    make_job(jobs, "v", pr=2, reopens=[{"note": "r.md", "at": _dt.datetime.fromtimestamp(now_ - 60).isoformat(
        timespec="seconds")}, {"note": "r2.md"}])
    (jobs / "v" / "r.md").write_text("Merge conflict with develop\n")
    (jobs / "v" / "r2.md").write_text("Merge conflict with develop\n")
    make_job(jobs, "u", pr=5, reopens=[{"note": "r.md", "at": _dt.datetime.fromtimestamp(now_ - 180).isoformat(
        timespec="seconds")}])
    (jobs / "u" / "r.md").write_text("Merge conflict with develop\n")
    # Fix round 1: z (a row in the window) has a rework before the date,
    # which since_on does not count; w is in the window only as beside
    # (no row of its own), and its PR and rework after the date count.
    make_job(jobs, "z", pr=3, reopens=[{"note": "r.md", "at": (_dt.datetime.fromtimestamp(t0) - _dt.timedelta(
        days=2)).isoformat(timespec="seconds")}])
    (jobs / "z" / "r.md").write_text("Merge conflict with develop\n")
    make_job(jobs, "w", pr=4, reopens=[{"note": "r.md", "at": _dt.datetime.fromtimestamp(now_ - 120).isoformat(
        timespec="seconds")}])
    (jobs / "w" / "r.md").write_text("Merge conflict with develop\n")
    for j in ("x", "y"):
        make_job(jobs, j)
    rows = [{"kind": "claim", "job": "x", "mode": "on", "problems": 0, "at": t0 - 100},
            {"kind": "claim", "job": "y", "mode": "shadow", "problems": 0, "at": now_},
            {"kind": "claim", "job": "z", "mode": "on", "problems": 0, "at": now_},
            {"kind": "claim", "job": "v", "mode": "on", "problems": 0, "at": now_ - 30},
            {"kind": "claim", "job": "s", "mode": "shadow", "problems": 0, "at": t0 - 3 * 86400},
            {"kind": "slot", "job": "s", "mode": "shadow", "running": ["s", "x"], "free_gb": 4.0, "at": t0 - 86400},
            {"kind": "slot", "job": "z", "mode": "on", "running": ["z", "w"], "free_gb": 9.0, "at": t0 + 3600},
            {"kind": "slot", "job": "z", "mode": "on", "free_gb": 30.0, "at": now_ - 10}]
    Path(F.PAR_LOG).write_text("".join(json.dumps(r) + "\n" for r in rows))
    set_par_mode(f"on 2 {since}")
    p = _stats(capsys)
    on = p["since_on"]
    assert on["claims"]["jobs"] == 2 and p["claims"]["jobs"] == 5
    assert on["slot"]["min_free_gb_7d"] == 30.0 and on["slot"]["min_free_gb"] == 9.0
    assert p["slot"]["min_free_gb"] == 4.0
    assert on["beside"] == ["w", "z"] and p["beside"] == ["s", "w", "x", "z"]
    assert on["beside_against_alone"]["alone"]["pool"] == 1      # v only: s and y are not in the window
    assert on["beside_against_alone"]["beside"]["pool"] == 2
    # v's and w's reworks; z's is before the date; s and u are not in the
    # window; v's reopen without `at` is skipped.
    assert on["conflict_reworks"] == {"reworks": 2, "prs": 3}
    assert p["conflict_reworks"] == {"reworks": 6, "prs": 5}


def test_recall_reads_final_jobs_and_counts_implied_coverage(jobs, tmp_path, monkeypatch, capsys):
    """m6 and t7: recall and over-claim read only jobs whose real set is
    final (a PR opened, or merged or closed); a real path covered only by
    an implied entry (the lockfile) is covered. A fresh reading needs both
    usage windows."""
    monkeypatch.setattr(F, "REPO", git_repo(tmp_path))
    make_job(jobs, "p", phase="pr-open", files={**CLAIMED, "predicted": ["frontend/package.json"],
                                               "implied": ["pnpm-lock.yaml"],
                                               "actual": ["frontend/package.json", "pnpm-lock.yaml"]})
    make_job(jobs, "q", phase="build", files={**CLAIMED, "predicted": ["a.py", "b.py"], "actual": ["a.py"]})
    make_job(jobs, "m", phase="merged", files={**CLAIMED, "predicted": ["a.py"], "actual": ["a.py", "z.py"]})
    Path(F.PAR_LOG).write_text(json.dumps({"kind": "slot", "job": "p", "at": 1,
                                           "usage": {"fresh": True, "five_hour": 3}}) + "\n")
    set_par_mode("shadow")
    p = _stats(capsys)
    assert p["recall_pct"]["n"] == 2 and p["recall_pct"]["median"] == 75.0 and p["recall_pct"]["p90"] == 100.0
    assert p["over_claim_pct"]["n"] == 2
    assert (p["slot"]["fresh"], p["slot"]["samples"]) == (0, 1)


def test_pair_truth_never_allows_an_exclusive_spec_list(jobs, tmp_path, monkeypatch):
    """t7: a pair is not allowed when either spec list is exclusive (a
    broad folder entry), so its conflict is not a missed one."""
    wt = git_repo(tmp_path)
    monkeypatch.setattr(F, "REPO", wt)
    sh("git", "checkout", "-q", "develop", cwd=wt)
    commit_file(wt, "shared.txt", "base\n", "base shared")
    sh("git", "push", "-q", "origin", "develop", cwd=wt)
    stats_branch(wt, "factory/a", {"shared.txt": "a\n"})
    stats_branch(wt, "factory/b", {"shared.txt": "b\n"})
    make_job(jobs, "a", branch="factory/a", files={**CLAIMED, "predicted": ["docs/"]})
    make_job(jobs, "b", branch="factory/b", files={**CLAIMED, "predicted": ["y.py"]})
    out = F.par_pairs(F.all_jobs())
    assert (out["measured"], out["conflicts"], out["allowed"], out["missed"]) == (1, 1, 0, 0)


def test_pair_truth_reads_a_folder_entry_in_the_job_worktree(jobs, tmp_path, monkeypatch, capsys):
    """GOO-900 (GOO-890's pair truth): job a listed apps/web/ui/ while it held
    no package.json, so its claim stored no node-deps class. Its builder
    then added one in a's worktree. The main checkout still has none. The
    pair truth reads a's folder in a's worktree, as claim_of does: a and b
    (which lists a package.json) share node-deps, so the pair is not
    allowed."""
    wt = git_repo(tmp_path)
    monkeypatch.setattr(F, "REPO", wt)
    monkeypatch.setattr(F, "_FOLDER_FILES", {})
    sh("git", "checkout", "-q", "develop", cwd=wt)
    _write(wt, "apps/web/ui/index.ts")
    sh("git", "add", "-A", cwd=wt)
    sh("git", "commit", "-qm", "base web", cwd=wt)
    sh("git", "push", "-q", "origin", "develop", cwd=wt)
    stats_branch(wt, "factory/a", {"apps/web/ui/package.json": "{}\n"})
    stats_branch(wt, "factory/b", {"package.json": "{}\n"})
    sh("git", "checkout", "-q", "develop", cwd=wt)
    awt = tmp_path / "wt-a"
    sh("git", "worktree", "add", "-q", str(awt), "factory/a", cwd=wt)
    make_job(jobs, "a", phase="pr-open", branch="factory/a", worktree=str(awt),
             files={**CLAIMED, "predicted": ["apps/web/ui/"]})
    make_job(jobs, "b", phase="pr-open", branch="factory/b",
             files={**CLAIMED, "predicted": ["package.json"], "implied": ["pnpm-lock.yaml"], "single": ["node-deps"]})
    kinds = []
    real = F.claim_overlaps

    def spy(mine, theirs, same_mac):
        got = real(mine, theirs, same_mac)
        kinds.append([k for k, _ in got])
        return got
    monkeypatch.setattr(F, "claim_overlaps", spy)
    set_par_mode("shadow")
    pairs = _stats(capsys)["pairs"]
    assert (pairs["measured"], pairs["conflicts"], pairs["allowed"], pairs["missed"]) == (1, 0, 0, 0)
    assert kinds == [["node-deps"]]


def test_late_overlap_against_a_queued_holder(jobs, tmp_path, monkeypatch, capsys):
    """t1 (spec 4.5): a holder queued here (in build, no lease) holds its
    files too: the drift onto one is a late overlap."""
    wt = commit_job(jobs, tmp_path, monkeypatch, CLAIMED)
    make_job(jobs, "h", phase="build", files={**CLAIMED, "predicted": ["b.py"]})
    assert F.job_state(F.load("h")) == "queued-here"
    set_par_mode("shadow")
    _write(wt, "b.py")
    assert call(F.cmd_commit, "j", ["-m", "feat: b"]) == 0
    assert [(r["job"], r["kind"]) for r in F.STORE.docs["j"]["overlaps"]] == [("h", "file")]


@pytest.mark.parametrize("predicted,drift,want", [
    (["a.py"], "supabase/migrations/2_b.sql", [("h", "supabase-migrations")]),
    (["a.py", "supabase/migrations/3_c.sql"], "supabase/migrations/2_b.sql", []),
    (["a.py"], "frontend/src/b.tsx", [("h", "ui")]),
    (["a.py", "frontend/src/c.tsx"], "frontend/src/b.tsx", []),
], ids=["class", "class-already-claimed", "ui", "ui-already-claimed"])
def test_class_and_ui_late_overlaps(jobs, tmp_path, monkeypatch, capsys, predicted, drift, want):
    """t2: a class or the UI flag that the drift adds and a running holder
    holds is a late overlap; one the claim already had is not."""
    cls = F.par_classes(predicted)
    wt = commit_job(jobs, tmp_path, monkeypatch, {**CLAIMED, "predicted": predicted, **cls})
    make_job(jobs, "h", phase="build", lease=_lease(),
             files={**CLAIMED, "predicted": ["supabase/migrations/1_a.sql", "frontend/src/x.tsx"],
                    **F.par_classes(["supabase/migrations/1_a.sql", "frontend/src/x.tsx"])})
    set_par_mode("shadow")
    _write(wt, drift)
    assert call(F.cmd_commit, "j", ["-m", "feat: x"]) == 0
    assert [(r["job"], r["kind"]) for r in F.STORE.docs["j"].get("overlaps") or []] == want


def test_overlaps_keep_the_newest_20(jobs, tmp_path, monkeypatch, capsys):
    """t3: at most PAR_OVERLAPS_MAX rows under `overlaps`, the newest."""
    old = [{"job": f"o{i}", "kind": "file", "paths": ["z.py"], "strength": "soft", "at": i} for i in range(20)]
    wt = commit_job(jobs, tmp_path, monkeypatch, CLAIMED, overlaps=old)
    make_job(jobs, "h", phase="build", lease=_lease(), files={**CLAIMED, "predicted": ["b.py"]})
    set_par_mode("shadow")
    _write(wt, "b.py")
    assert call(F.cmd_commit, "j", ["-m", "feat: b"]) == 0
    rows = F.STORE.docs["j"]["overlaps"]
    assert len(rows) == F.PAR_OVERLAPS_MAX and rows[0]["job"] == "o1" and rows[-1]["job"] == "h"


def test_a_dropped_claim_keeps_its_stored_classes_through_a_commit(jobs, tmp_path, monkeypatch, capsys):
    """t4: a claim whose lists the 14 KB guard dropped keeps its stored
    classes through a later commit, so it still holds its migration."""
    dropped = {"spec_sha": "s" * 40, "single": ["alembic"], "wide": [], "ui": False, "exclusive": True,
               "claimed_at": 1_700_000_000}
    wt = commit_job(jobs, tmp_path, monkeypatch, dropped)
    set_par_mode("shadow")
    _write(wt, "a.py")
    assert call(F.cmd_commit, "j", ["-m", "feat: a"]) == 0
    f = F.STORE.docs["j"]["files"]
    assert f["single"] == ["alembic"] and f["exclusive"] is True
    assert "alembic" in F.claim_of(F.load("j"), {})["single"]


def test_a_successful_record_passes_its_stderr_through(jobs, tmp_path, monkeypatch, capsys):
    """t8: what the record prints on success (a publish warning of save)
    is written to stderr as before."""
    set_par_mode("shadow")
    monkeypatch.setattr(F, "par_record_commit",
                        lambda d, wt: print("factory: could not publish the spec document", file=sys.stderr))
    F.par_after_commit({"id": "j"}, tmp_path)
    assert capsys.readouterr().err == "factory: could not publish the spec document\n"
    assert log_rows() == []


def test_a_parked_set_of_exactly_40_paths_holds_only_its_real_classes(jobs, tmp_path, monkeypatch):
    """Step 3 fix review minor: claim_of reads a set of 40 stored paths as
    cut, so F commit stores actual_classes on every commit, not only on an
    exclusive claim: a parked holder of exactly 40 real files holds their
    classes, not its spec list's migration."""
    files = {**CLAIMED, "predicted": ["backend/alembic/versions/"], "single": ["alembic"]}
    wt = commit_job(jobs, tmp_path, monkeypatch, files)
    set_par_mode("shadow")
    head_sha = sh("git", "rev-parse", "HEAD", cwd=wt)
    monkeypatch.setattr(F, "real_set", lambda w, d=None: ([f"backend/src/a{i:02}.py" for i in range(40)], head_sha))
    F.par_record_commit(F.load("j"), wt)
    f = F.STORE.docs["j"]["files"]
    assert f["exclusive"] is False and f["actual_classes"] == {"single": [], "wide": [], "ui": False}
    d = F.load("j")
    d["phase"] = "pr-open"
    assert F.claim_of(d, {})["single"] == []


@pytest.mark.parametrize("token,flagged", [
    ("@/components/ui/button.tsx", True),
    ("/backend/src/x.py", True),
    ("/api/{id}.json", False),
    ("frontend/src/{feature}/index.ts", False),
    ("backend/src/core/database.py:188:5", True),
    ("@/store/chat-store", False),
    ("/api/v1/threads", False),
    ("a=b.py", False),
])
def test_files_pathlike_follows_spec_3_2(token, flagged):
    """Step 3 fix review minor (spec 3.2 step 3): a token with `{`, `}`,
    `:`, `=`, `<` or `>` (after a `:NN` or `:NN:CC` suffix is dropped) is
    free text; a token that starts with `/` or `@` is a path only with a
    listed extension."""
    assert F.files_pathlike(token, set()) is flagged


@pytest.mark.parametrize("raw", [b"- `backend/src/caf\xe9.py`\n", "- `backend/src/a​.py`\n".encode(),
                                 "- `backend/src/‮x.py`\n".encode()], ids=["fffd", "zwsp", "rlo"])
def test_files_refuses_a_bad_byte_or_a_format_character_in_an_entry(jobs, monkeypatch, tmp_path, capsys, raw):
    """Step 3 fix review minor: a byte that is not UTF-8 in an entry's path
    (read as U+FFFD), or an invisible format character (Unicode Cf, such as
    U+200B or U+202E), is refused, named by the entry's number: exit 2 in
    mode on, 0 in shadow. In prose it changes nothing (as before)."""
    files_job(jobs, monkeypatch, tmp_path, None)
    (jobs / "j" / "spec.md").write_bytes(b"## Files\n- `docs/engineering/runbook.md`\n" + raw)
    for mode, code in ((ON, 2), ("shadow", 0)):
        set_par_mode(mode)
        assert call(F.cmd_files, "j") == code, mode
        out = json.loads(capsys.readouterr().out)
        assert len(out["problems"]) == 1 and out["problems"][0].startswith("entry 2: "), out["problems"]
        assert "�" not in json.dumps(out, ensure_ascii=False)


# ----------- Step 4 fix round (independent review): review 2 --
# The major (M1 by adopt) and the two minors of review 2 (review-par4b-2).

def test_real_set_after_an_adopt_of_a_job_made_on_a_newer_develop(jobs, tmp_path, monkeypatch, capsys):
    """Review 2 major (M1, the adopt route): Mac B makes the job from a
    develop newer than Mac A's origin/develop and pushes a.py. The owner
    adopts it on Mac A, which fetches only the job branch (ensure_worktree)
    and commits b.py. The branch holds no merge, so the job's base_sha (a
    develop commit: F new and F diffbase write it after a develop fetch) is
    the base: the real set is a.py and b.py, not develop's files too. Then
    Mac B merges a newer develop (dev4) into the branch: the merge is read
    from base_sha up, so dev4 is the base."""
    wt = commit_job(jobs, tmp_path, monkeypatch, CLAIMED)
    set_par_mode("shadow")
    b = _clone(tmp_path, "macb")
    for n in (1, 2, 3):
        commit_file(b, f"dev{n}.py", "y = 1\n", f"feat: dev{n}")
    sh("git", "push", "-q", "origin", "develop", cwd=b)
    base_sha = sh("git", "rev-parse", "origin/develop", cwd=b)
    sh("git", "checkout", "-qB", "factory/j", "origin/develop", cwd=b)
    commit_file(b, "a.py", "a = 1\n", "feat: a")
    sh("git", "push", "-q", "-f", "origin", "factory/j", cwd=b)
    F.STORE.docs["j"]["base_sha"] = base_sha       # F new on Mac B wrote it
    sh("git", "fetch", "-q", "origin", "+refs/heads/factory/j:refs/remotes/origin/factory/j", cwd=wt)
    sh("git", "reset", "-q", "--hard", "origin/factory/j", cwd=wt)
    assert "dev1.py" not in sh("git", "ls-tree", "-r", "--name-only", "origin/develop", cwd=wt)
    _write(wt, "b.py")
    assert call(F.cmd_commit, "j", ["-m", "feat: b"]) == 0
    f = F.STORE.docs["j"]["files"]
    assert f["actual"] == ["a.py", "b.py"] and f["drift"] == ["b.py"], f
    assert [r["paths"] for r in log_rows() if r["kind"] == "drift"] == [["b.py"]]
    hold = {"id": "h", "phase": "build", "branch": "factory/j", "files": {}, "base_sha": base_sha}
    assert F.claim_of(hold, {})["paths"] == ["a.py", "b.py"]
    # A base_sha that is not a newer develop commit, not in the branch, or
    # not a commit at all, changes nothing: the merge-base stays the base.
    head_sha = sh("git", "rev-parse", "HEAD", cwd=wt)
    old = F.develop_base(head_sha, wt, "factory/j")
    off = sh("git", "commit-tree", "HEAD^{tree}", "-p", "origin/develop", "-m", "not in the branch", cwd=wt)
    for bad in (sh("git", "rev-parse", "origin/develop", cwd=wt), off, "--all", "HEAD", "f" * 40, None):
        assert F.develop_base(head_sha, wt, "factory/j", bad) == old, bad
    # Adopt, then a develop merge on Mac B: read from base_sha up.
    sh("git", "push", "-q", "origin", "factory/j", cwd=wt)
    sh("git", "checkout", "-q", "develop", cwd=b)
    commit_file(b, "dev4.py", "y = 4\n", "feat: dev4")
    sh("git", "push", "-q", "origin", "develop", cwd=b)
    sh("git", "checkout", "-q", "factory/j", cwd=b)
    sh("git", "fetch", "-q", "origin", cwd=b)
    sh("git", "reset", "-q", "--hard", "origin/factory/j", cwd=b)
    sh("git", "merge", "-q", "--no-ff", "-m", "chore: merge develop", "origin/develop", cwd=b)
    sh("git", "push", "-q", "origin", "factory/j", cwd=b)
    sh("git", "fetch", "-q", "origin", "+refs/heads/factory/j:refs/remotes/origin/factory/j", cwd=wt)
    sh("git", "merge", "-q", "--ff-only", "origin/factory/j", cwd=wt)
    _write(wt, "c.py")
    assert call(F.cmd_commit, "j", ["-m", "feat: c"]) == 0
    assert F.STORE.docs["j"]["files"]["actual"] == ["a.py", "b.py", "c.py"]
    # A base_sha older than origin/develop (a rebase onto develop before F
    # diffbase moved it) is not the base: origin/develop is.
    sh("git", "fetch", "-q", "origin", cwd=wt)
    dev = sh("git", "rev-parse", "origin/develop", cwd=wt)
    q = sh("git", "commit-tree", "origin/develop^{tree}", "-p", "origin/develop", "-m", "rebased", cwd=wt)
    assert F.develop_base(q, wt, None, base_sha) == (dev, None)


def test_real_set_keeps_the_jobs_files_after_a_merge_with_develop_as_first_parent(jobs, tmp_path, monkeypatch,
                                                                                 capsys):
    """Review 2 minor (P7): Mac B merges the job branch into a develop
    checkout and pushes the result as the job branch, so the first-parent
    line runs through develop and the merged parent is the job's head. The
    head F commit recorded last (files.actual_head) is the job's: its
    first-parent line counts as the job's commits too, so that parent is not
    taken for a newer develop and a.py stays (the merge-base: the safe
    side). The branch set of a holder reads the same."""
    wt = commit_job(jobs, tmp_path, monkeypatch, CLAIMED)
    set_par_mode("shadow")
    _write(wt, "a.py")
    assert call(F.cmd_commit, "j", ["-m", "feat: a"]) == 0
    a_sha = sh("git", "rev-parse", "HEAD", cwd=wt)
    assert F.STORE.docs["j"]["files"]["actual_head"] == a_sha
    sh("git", "push", "-q", "origin", "factory/j", cwd=wt)
    b = _clone(tmp_path, "macb")
    commit_file(b, "dev1.py", "y = 1\n", "feat: dev1")
    sh("git", "push", "-q", "origin", "develop", cwd=b)
    sh("git", "checkout", "-qb", "tmp", "origin/develop", cwd=b)
    sh("git", "merge", "-q", "--no-ff", "-m", "merge job into develop", "origin/factory/j", cwd=b)
    sh("git", "push", "-q", "origin", "tmp:factory/j", cwd=b)
    sh("git", "fetch", "-q", "origin", "+refs/heads/factory/j:refs/remotes/origin/factory/j", cwd=wt)
    sh("git", "merge", "-q", "--ff-only", "origin/factory/j", cwd=wt)
    _write(wt, "b.py")
    assert call(F.cmd_commit, "j", ["-m", "feat: b"]) == 0
    want = ["a.py", "b.py", "dev1.py"]
    assert F.STORE.docs["j"]["files"]["actual"] == want
    assert F._branch_set({"branch": "factory/j", "files": {"actual_head": a_sha}}, {}) == want


def test_a_late_overlap_on_a_wide_class_the_claim_already_had_is_not_recorded_again(jobs, tmp_path, monkeypatch,
                                                                                   capsys):
    """Review 2 minor (M2): a wide class the first drift gave the claim (the
    stored `wide`) is not a new late overlap at the next commit."""
    wt = commit_job(jobs, tmp_path, monkeypatch, CLAIMED)
    make_job(jobs, "h", phase="build", lease=_lease(),
             files={**CLAIMED, "predicted": [".github/workflows/x.yml"], "wide": ["ci"]})
    set_par_mode("shadow")
    _write(wt, ".github/workflows/a.yml")
    assert call(F.cmd_commit, "j", ["-m", "ci: a"]) == 0
    assert F.STORE.docs["j"]["files"]["wide"] == ["ci"]
    _write(wt, ".github/workflows/b.yml")
    assert call(F.cmd_commit, "j", ["-m", "ci: b"]) == 0
    assert [(r["job"], r["kind"]) for r in F.STORE.docs["j"]["overlaps"]] == [("h", "ci")]
    assert [r["kind"] for r in log_rows()] == ["drift", "late", "drift"]


# ----------- Step 4 fix round (independent review): review 3 --
# The proposed test of review 3 (review-par4b-3/mstage/.../test_review3_proposed.py).

def test_m1_with_f_commit_on_mac_b_records_the_merge_as_actual_head(jobs, tmp_path, monkeypatch, capsys):
    """Review 3 minor: the independent review's M1 scenario as written. The
    conflict rework on Mac B merges develop and runs F commit there, so the
    shared document's files.actual_head is that merge. Mac A (stale
    origin/develop) fetches only the job branch, fast-forwards and commits
    b.py. The recorded head's first-parent line is the job's; its full line
    would hold dev1-3 and hide the develop merge (mutant FR2_rec_full_line)."""
    wt = commit_job(jobs, tmp_path, monkeypatch, CLAIMED)
    set_par_mode("shadow")
    _write(wt, "a.py")
    assert call(F.cmd_commit, "j", ["-m", "feat: a"]) == 0
    sh("git", "push", "-q", "origin", "factory/j", cwd=wt)
    b = _clone(tmp_path, "macb")
    for n in (1, 2, 3):
        commit_file(b, f"dev{n}.py", "y = 1\n", f"feat: dev{n}")
    sh("git", "push", "-q", "origin", "develop", cwd=b)
    sh("git", "checkout", "-q", "factory/j", cwd=b)
    sh("git", "merge", "-q", "--no-ff", "-m", "chore: merge develop", "origin/develop", cwd=b)
    sh("git", "push", "-q", "origin", "factory/j", cwd=b)
    # What F commit on Mac B stores in the shared document.
    F.STORE.docs["j"]["files"]["actual_head"] = sh("git", "rev-parse", "HEAD", cwd=b)
    sh("git", "fetch", "-q", "origin", "+refs/heads/factory/j:refs/remotes/origin/factory/j", cwd=wt)
    sh("git", "merge", "-q", "--ff-only", "origin/factory/j", cwd=wt)
    _write(wt, "b.py")
    assert call(F.cmd_commit, "j", ["-m", "feat: b"]) == 0
    assert F.STORE.docs["j"]["files"]["actual"] == ["a.py", "b.py"]


# ------------------------------------------------------------------------------
# Build step 5: shadow wiring (plan step 5; spec 5.1-5.3, 5.7, 8.2, 9.2;
# appendices 2, 3) and the D-d stale-CI gate in its own mode.

SID = "s5"


def usage_file(sid: str = SID, five=10.0, seven=10.0, age: int = 0, reset: int = 3600) -> None:
    """This session's status-line reading: FACTORY/usage/<sid>.json."""
    folder = Path(F.FACTORY) / F.USAGE_DIR
    folder.mkdir(exist_ok=True)
    t = time.time()
    rl = {}
    for w, pct in (("five_hour", five), ("seven_day", seven)):
        if pct is not None:
            rl[w] = {"used_percentage": pct, "resets_at": int(t + reset)}
    (folder / f"{sid}.json").write_text(json.dumps({"seen_at": int(t - age), "rate_limits": rl}))


def live(sid: str = "other", host: str = "mini") -> dict:
    t = time.time()
    return {"session": sid, "host": host, "since": int(t), "beat": int(t), "expires": int(t + 3600)}


def s5_env(monkeypatch, gb: float = 50.0) -> None:
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", SID)
    monkeypatch.setattr(F.sys, "stdin", io.StringIO(""))
    monkeypatch.setattr(F, "free_gb", lambda: gb)
    monkeypatch.setattr(F, "par_mem", lambda: {"free_pct": 40, "swap_used_mb": 0, "swap_total_mb": 0})


def running_job(jobs: Path, jid: str, paths: list[str], **kw) -> dict:
    files = {**CLAIMED, "predicted": paths, "single": F.par_classes(paths)["single"],
             "wide": F.par_classes(paths)["wide"]}
    kw.setdefault("lease", live())
    return make_job(jobs, jid, phase="build", files=files, **kw)


def test_par_usage_reads_this_sessions_reading_with_the_lower_limit(jobs, monkeypatch):
    """Spec 5.3, D9, Q5: one window present is enough; over the second-job
    limit (the lower of PAR_LIMITS_EXTRA and the first-job limit in force)
    is no, with wake_at; an old, missing or unreadable reading is no; a
    window whose reset is past does not count."""
    s5_env(monkeypatch)
    u = F.par_usage()
    assert u["ok"] is False and "no usage reading" in u["why"]
    usage_file()
    u = F.par_usage()
    assert u["ok"] is True and u["fresh"] is True and u["limits"] == F.PAR_LIMITS_EXTRA
    usage_file(five=None)
    assert F.par_usage()["ok"] is True                       # D9: one window is enough
    monkeypatch.setattr(F, "PAR_USAGE_BOTH", True)
    assert "lacks five_hour" in F.par_usage()["why"]
    monkeypatch.setattr(F, "PAR_USAGE_BOTH", False)
    usage_file(five=55)
    u = F.par_usage()
    assert u["ok"] is False and "five_hour 55% >= 50%" in u["why"] and u["wake_at"] > time.time()
    usage_file(five=35)
    monkeypatch.setenv("FACTORY_BUDGET_LIMITS", "five_hour=30")
    u = F.par_usage()
    assert u["limits"]["five_hour"] == 30 and u["ok"] is False and u["limits_source"] == "env"
    monkeypatch.setenv("FACTORY_BUDGET_LIMITS", "five_hour=95")
    assert F.par_usage()["limits"]["five_hour"] == 50 and F.par_usage()["ok"] is True   # Q5
    monkeypatch.delenv("FACTORY_BUDGET_LIMITS")
    usage_file(age=F.USAGE_MAX_AGE + 60)
    assert F.par_usage()["ok"] is False and F.par_usage()["fresh"] is False
    usage_file(five=99, seven=None, reset=-10)                 # the only window has reset
    assert "no window with a future reset" in F.par_usage()["why"]
    (Path(F.FACTORY) / F.USAGE_DIR / f"{SID}.json").write_text("{not json")
    assert "unreadable" in F.par_usage()["why"]
    assert "no usage reading" in F.par_usage("../x")["why"]    # never a path outside usage/


def test_admit_steps_1_to_3(jobs, monkeypatch):
    """Spec 5.1-5.3, Q6, Q7: the slot cap, the disk, the global cap, rule U,
    the usage rule, the waiting cap, a queued job first, and a hard
    overlap. Pure: no store write."""
    s5_env(monkeypatch, gb=15)
    usage_file()
    jl = lambda: F.all_jobs()  # noqa: E731
    assert F.admit(None, [], True, 2, SID) == (True, "room")
    assert F.admit(None, [], True, 0, SID)[1].startswith("slot: this Mac starts no new job")
    monkeypatch.setattr(F, "free_gb", lambda: 5.0)
    assert F.admit(None, [], True, 2, SID)[1].startswith("disk: 5.0 GB free; a new job needs 10")
    monkeypatch.setattr(F, "free_gb", lambda: None)
    assert F.admit(None, [], True, 2, SID)[0] is False       # an unreadable disk is no
    monkeypatch.setattr(F, "free_gb", lambda: 15.0)
    running_job(jobs, "a", ["a.py"])
    ok, why = F.admit(None, jl(), True, 2, SID)
    assert not ok and why.startswith("disk: 15.0 GB free; a second job needs 20")
    monkeypatch.setattr(F, "free_gb", lambda: 25.0)
    assert F.admit(None, jl(), True, 2, SID) == (True, "room")
    assert F.admit(None, jl(), True, 1, SID)[1].startswith("slot: 1 job(s) run on this Mac (a)")
    usage_file(five=60)
    assert F.admit(None, jl(), True, 2, SID)[1].startswith("usage: five_hour 60%")
    usage_file()
    running_job(jobs, "b", ["b.py"], home="mbp", lease=live(host="mbp"))
    assert F.admit(None, jl(), True, 2, SID)[1].startswith("global: 3 jobs would run on all Macs")
    F.STORE.docs.pop("b")
    make_job(jobs, "u", phase="review")                       # active past spec, no claim: unknown
    monkeypatch.setattr(F, "_branch_set", lambda d, c: None)
    monkeypatch.setattr(F, "_pr_files", lambda d, c: None)
    assert F.admit(None, jl(), True, 2, SID)[1] == "rule U: u has an unknown file set"
    F.STORE.docs.pop("u")
    for i in range(F.PAR_MAX_WAITING):
        make_job(jobs, f"w{i}", phase="blocked", waits_on=[{"job": "a"}], waiting_since=i)
    assert F.admit(None, jl(), True, 2, SID)[1].startswith("waiting: 4 jobs wait on this Mac")
    for i in range(F.PAR_MAX_WAITING):
        F.STORE.docs.pop(f"w{i}")
    make_job(jobs, "q", phase="build", files={**CLAIMED, "predicted": ["q.py"]})   # queued here
    assert F.admit(None, jl(), True, 2, SID)[1] == "drive q first: /swe-factory resume q"
    # A hard overlap with a running job refuses that job (step 3 only).
    q = next(d for d in jl() if d["id"] == "q")
    q["files"]["predicted"] = ["a.py"]
    ok, why = F.admit(q, jl(), False, 2, SID)
    assert not ok and why.startswith("overlap: file with a"), why
    assert F.admit(q, jl(), False, 2, SID, steps=2) == (True, "room")
    assert all(F.STORE.docs[j]["rev"] == 0 for j in F.STORE.docs)


def test_invariant_lists_overlapping_running_pairs_unless_released(jobs, monkeypatch):
    """Spec 9.2: two running jobs whose spec lists overlap; overlap_ok on
    either releases the pair; a job not running is not in it."""
    s5_env(monkeypatch)
    running_job(jobs, "a", ["x.py"])
    running_job(jobs, "b", ["x.py", "y.py"], lease=live("third"))
    running_job(jobs, "c", ["x.py"], lease=None)              # queued, not running
    inv = F.invariant(F.all_jobs())
    assert [v["jobs"] for v in inv] == [["a", "b"]] and inv[0]["paths"] == ["x.py"]
    F.STORE.docs["b"]["overlap_ok"] = ["a"]
    assert F.invariant(F.all_jobs()) == []


def test_slot_mode_off_reads_only_the_caches_and_writes_nothing(jobs, monkeypatch, capsys):
    """Spec 8.2 step 1, goal 3 row g: no Linear call, no lock, no lease, no
    log row; go for slot 1, no for slot 2 (exit 1); one wake id when a
    waiting job is homed here and no active job is. Usage error exit 2."""
    s5_env(monkeypatch)
    make_job(jobs, "w", phase="blocked", waits_on=[{"job": "z"}], waiting_since=5)
    make_job(jobs, "v", phase="blocked", waits_on=[{"job": "z"}], waiting_since=9)
    for jid in ("w", "v"):
        F.load(jid)                                         # this Mac's caches
    monkeypatch.setattr(F, "STORE", NoLinear())
    before = sorted(str(p) for p in Path(F.FACTORY).rglob("*"))
    for mode in (None, "off"):
        set_par_mode(mode)
        assert call(F.cmd_slot, []) == 0
        assert json.loads(capsys.readouterr().out) == {"mode": "off", "go": True, "new": True,
                                                       "resume": True, "wake": ["w"]}
        assert call(F.cmd_slot, ["--slot", "2"]) == 1
        assert json.loads(capsys.readouterr().out) == {"mode": "off", "go": False,
                                                       "why": "parallel is off", "retry_s": 1800}
        for bad in (["--slot"], ["--slot", "0"], ["--slot", "x"], ["2"]):
            assert call(F.cmd_slot, bad) == 2
    capsys.readouterr()
    after = sorted(str(p) for p in Path(F.FACTORY).rglob("*"))
    assert set(after) - set(before) <= {str(F.PAR_MODE_FILE)}


def test_slot_shadow_answers_as_off_and_logs_the_would_answer(jobs, monkeypatch, capsys):
    """Plan step 5: shadow prints mode off's answer (with mode shadow) and
    logs one slot row (second, free_gb, usage, running, mem, would) and an
    invariant row per overlapping pair. No lock, no lease, no store write."""
    s5_env(monkeypatch, gb=25)
    usage_file()
    running_job(jobs, "a", ["x.py"])
    running_job(jobs, "b", ["x.py"], lease=live("third"))
    revs = {j: d["rev"] for j, d in F.STORE.docs.items()}
    set_par_mode("shadow")
    assert call(F.cmd_slot, []) == 0
    assert json.loads(capsys.readouterr().out) == {"mode": "shadow", "go": True, "new": True, "resume": True}
    rows = log_rows(every=True)
    assert [r["kind"] for r in rows] == ["invariant", "slot"]
    inv, slot = rows
    assert (inv["job"], inv["on"], inv["paths"]) == ("a", "b", ["x.py"])
    assert slot["running"] == ["a", "b"] and slot["free_gb"] == 25 and slot["second"] is False
    assert slot["usage"]["ok"] is True and slot["usage"]["fresh"] is True and "mem" in slot
    assert slot["would"]["go"] is False and slot["would"]["new"] is False
    assert {j: d["rev"] for j, d in F.STORE.docs.items()} == revs
    assert not Path(F.PAR_LOCK).exists() and not Path(F.PAR_GIT_LOCK).exists()
    assert call(F.cmd_slot, ["--slot", "2"]) == 1
    assert json.loads(capsys.readouterr().out)["why"] == "parallel is off"


def test_slot_on_gives_the_full_answer(jobs, monkeypatch, capsys):
    """Spec 8.2 in mode on: the keys, the wake list, a slot past the count."""
    s5_env(monkeypatch, gb=25)
    usage_file()
    running_job(jobs, "a", ["x.py"])
    make_job(jobs, "w", phase="blocked", waits_on=[{"job": "a"}], waiting_since=3,
             files={**CLAIMED, "predicted": ["w.py"]})
    set_par_mode(ON)
    assert call(F.cmd_slot, ["--slot", "2"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert set(out) == {"mode", "slots", "go", "new", "resume", "why", "running", "waiting", "wake",
                        "free_gb", "usage", "warnings", "retry_s", "wake_at"}
    assert out["running"] == ["a"] and out["wake"] == ["w"] and out["new"] is True and out["go"] is True
    assert out["waiting"] == [{"id": "w", "on": ["a"], "since": 3}]
    assert call(F.cmd_slot, ["--slot", "3"]) == 1
    assert json.loads(capsys.readouterr().out)["why"] == "no such slot"
    usage_file(five=70, seven=None)
    F.STORE.docs.pop("w")
    assert call(F.cmd_slot, []) == 1
    out = json.loads(capsys.readouterr().out)
    assert out["why"].startswith("usage:") and 60 <= out["retry_s"] <= 3600 and out["wake_at"]


def test_slot_with_pending_reuses_one_live_scan_only_on_clear_admission(jobs, monkeypatch, capsys):
    s5_env(monkeypatch, gb=50)
    usage_file()
    set_par_mode(ON)
    make_job(jobs, "q", phase="escalated", kind="POLICY", escalated_at=100)
    make_job(jobs, "done", phase="merged", answer_cleanup={"token": "a" * 32, "linear": "GOO-1"})
    (jobs / "done" / (".answer-label-" + "a" * 32)).touch()
    monkeypatch.setattr(F, "pending_chat_times", lambda d: [110])
    assert call(F.cmd_chat_pending) == 0
    pending = json.loads(capsys.readouterr().out)["pending"]
    assert pending[0]["cleanup"] and pending[1]["records"] == 1
    listing, calls = F.STORE.list, []
    monkeypatch.setattr(F.STORE, "list", lambda: calls.append(1) or listing())
    args = ["slot", "--slot", "2", "--with-pending"]
    assert call(F.dispatch, args) == 0
    assert json.loads(capsys.readouterr().out)["pending"] == pending
    assert calls == [1]
    F.STORE.docs.pop("q")
    F.STORE.docs.pop("done")
    assert call(F.dispatch, args) == 0
    assert json.loads(capsys.readouterr().out)["pending"] == []
    make_job(jobs, "w", phase="blocked", waits_on=[{"job": "gone"}], waiting_since=5)
    assert call(F.dispatch, args) == 0
    wake = json.loads(capsys.readouterr().out)
    assert wake["wake"] and "pending" not in wake
    assert call(F.dispatch, ["slot", "--slot", "3", "--with-pending"]) == 1
    assert "pending" not in json.loads(capsys.readouterr().out)
    F.STORE.offline = True
    assert call(F.dispatch, args) == 4
    capsys.readouterr()
    for mode in ("off", "shadow"):
        set_par_mode(mode)
        assert call(F.dispatch, ["slot", "--with-pending"]) == 0
        assert "pending" not in json.loads(capsys.readouterr().out)


def test_shadow_files_writes_the_claim_and_logs_the_relations(jobs, monkeypatch, tmp_path, capsys):
    """Plan step 5, F files step 7 in shadow: under parallel.lock the claim
    is written with claimed_at whatever the relations say (keeping actual
    and drift); a would row per hard relation, and one against the job
    that ran just before as if it still ran; one slot sample."""
    s5_env(monkeypatch, gb=25)
    usage_file()
    files_job(jobs, monkeypatch, tmp_path, FILES_SPEC)
    F.STORE.docs["j"]["files"] = {"actual": ["old.py"], "drift": ["old.py"], "actual_head": "a" * 40}
    running_job(jobs, "a", ["backend/src/api/threads/threads.py"])
    make_job(jobs, "p", phase="merged", updated_at=5, files={"actual": ["frontend/src/components/chat/Composer.tsx"]})
    set_par_mode("shadow")
    assert call(F.cmd_files, "j") == 0
    out = json.loads(capsys.readouterr().out)
    f = F.STORE.docs["j"]["files"]
    assert f["claimed_at"] == out["claimed_at"] and f["actual"] == ["old.py"] and f["drift"] == ["old.py"]
    assert f["predicted"][0] == "backend/src/api/threads/threads.py" and f["ui"] is True
    assert F.STORE.docs["j"]["lease"]["session"] == SID
    rows = log_rows(every=True)
    kinds = [r["kind"] for r in rows]
    assert kinds.count("claim") == 1 and kinds.count("slot") == 1
    would = [r for r in rows if r["kind"] == "would"]
    assert any(r["on"] == "a" and r["strength"] == "hard" and not r.get("as_if") for r in would)
    (asif,) = [r for r in would if r.get("as_if")]
    assert asif["on"] == "p" and asif["paths"] == ["frontend/src/components/chat/Composer.tsx"]
    assert out["as_if"]["job"] == "p"
    assert not Path(F.PAR_GIT_LOCK).exists()


def test_shadow_files_exits_3_only_for_another_sessions_lease(jobs, monkeypatch, tmp_path, capsys):
    """Appendix 3: another live session's lease exits 3 before any write; a
    free lease is taken as today; the owner (no session) passes."""
    s5_env(monkeypatch)
    files_job(jobs, monkeypatch, tmp_path, FILES_SPEC, lease=live("someone"))
    set_par_mode("shadow")
    rev = F.STORE.docs["j"]["rev"]
    assert call(F.cmd_files, "j") == 3
    assert F.STORE.docs["j"]["rev"] == rev and log_rows(every=True) == []
    F.STORE.docs["j"]["lease"] = None
    assert call(F.cmd_files, "j") == 0
    capsys.readouterr()
    assert F.STORE.docs["j"]["lease"]["session"] == SID


def test_shadow_commit_logs_a_sample_and_would_rows(jobs, tmp_path, monkeypatch, capsys):
    """Plan step 5: F commit in shadow adds one slot sample and, for a late
    overlap, a would row of the commit gate; a new migration path whose
    class the list does not hold, beside another holder of it, a would row
    `refuse: migration`. Mode on logs no would row."""
    s5_env(monkeypatch)
    wt = commit_job(jobs, tmp_path, monkeypatch, CLAIMED, lease=live(SID))
    running_job(jobs, "h", ["b.py", "backend/alembic/versions/"])
    set_par_mode("shadow")
    _write(wt, "b.py")
    _write(wt, "backend/alembic/versions/x1.py")
    assert call(F.cmd_commit, "j", ["-m", "feat: b"]) == 0
    capsys.readouterr()
    rows = log_rows(every=True)
    assert [r["where"] for r in rows if r["kind"] == "slot"] == ["commit"]
    would = [r for r in rows if r["kind"] == "would"]
    assert any(r["gate"] == "commit" and r["on"] == "h" and r["strength"] == "late" for r in would)
    (mig,) = [r for r in would if r.get("refuse") == "migration"]
    assert mig["on"] == "h" and mig["why"] == "alembic" and mig["paths"] == ["backend/alembic/versions/x1.py"]


def test_active_slot_2_hands_back_this_sessions_job(jobs, monkeypatch, capsys):
    """Appendix 2: `F active --slot 2` hands back the job whose lease is
    mine, refreshing it, in every mode; else idle, exit 1. `--slot 1` and
    no flag are today's `F active`."""
    # Both forms of active report idle_s and refresh the lease. Compare them at the same instant.
    now = int(time.time())
    monkeypatch.setattr(F.time, "time", lambda: now)
    s5_env(monkeypatch)
    make_job(jobs, "a", phase="build", lease=live("other"))
    for mode in (None, "shadow"):
        set_par_mode(mode)
        assert call(F.cmd_active, ["--slot", "2"]) == 1
        assert json.loads(capsys.readouterr().out) == {"idle": "parallel off", "next": "none"}
    # Build step 6: mode on drives slot 2; with only another session's job
    # here and one slot free, nothing passes: exit 1, `running` names it.
    set_par_mode(ON)
    assert call(F.cmd_active, ["--slot", "2"]) == 1
    out = json.loads(capsys.readouterr().out)
    assert out["running"] == ["a"] and out["deferred"] == [] and out["id"] == "a"
    assert call(F.cmd_active, ["--slot", "3"]) == 1
    assert json.loads(capsys.readouterr().out) == {"idle": "no such slot", "next": "none"}
    make_job(jobs, "b", phase="build", lease={**live(SID), "beat": 1})
    set_par_mode(None)
    assert call(F.cmd_active, ["--slot", "2"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["id"] == "b" and out["lease"] == "mine"
    assert F.STORE.docs["b"]["lease"]["beat"] == now
    assert call(F.cmd_active, ["--slot", "x"]) == 2
    # --slot 1 is today's answer, as is no flag.
    a = call(F.cmd_active, ["--slot", "1"]), capsys.readouterr().out
    b = call(F.cmd_active, []), capsys.readouterr().out
    assert a == b


def test_slot_and_active_slot_are_dispatched(jobs, monkeypatch, capsys):
    s5_env(monkeypatch)
    for argv, code in ((["factory", "slot"], 0), (["factory", "slot", "--slot", "2"], 1),
                       (["factory", "active", "--slot", "2"], 1), (["factory", "ci-stale"], 0)):
        monkeypatch.setattr(F.sys, "argv", argv)
        assert call(F.run) == code, argv
    capsys.readouterr()


# --------------------------------------------------- ci-stale (D-d) --

HEAD = "e" * 40
TIP = "1" * 40
T_RUN = "2026-11-26T10:00:00Z"
T_RUN_EPOCH = 1795687200


class FakeGH:
    """gh for the ci-stale tests: the runs, develop's commits since an
    anchor, each commit's files, and the PR (view, close, reopen). Every
    call is kept with its timeout."""

    def __init__(self):
        self.runs = [self.run()]
        self.commits: list[dict] = []          # {"sha", "at", "files"}
        self.pr = {"state": "OPEN", "headRefOid": HEAD, "headRefName": "factory/j"}
        self.calls: list[tuple] = []
        self.fail: set = set()
        self.close_takes = True
        self.reopen_fails = 0
        self.dates = False                     # list items carry commit.committer.date
        self.new_run_on_reopen = False         # a reopen starts a new pull_request run, created now

    @staticmethod
    def run(**kw) -> dict:
        r = {"id": 11, "event": "pull_request", "head_sha": HEAD, "status": "completed",
             "conclusion": "success", "created_at": T_RUN,
             "path": ".github/workflows/test-pipeline.yml@refs/pull/7/merge"}
        r.update(kw)
        return r

    def __call__(self, *a, timeout=None, **kw):
        self.calls.append((a, timeout))
        ok = lambda body: subprocess.CompletedProcess(a, 0, json.dumps(body), "")  # noqa: E731
        if a[0] in self.fail or (len(a) > 1 and a[1] in self.fail):
            return subprocess.CompletedProcess(a, 1, "", "HTTP 502")
        if a[0] == "api":
            url = a[1]
            if "/actions/runs?" in url:
                return ok({"workflow_runs": self.runs})
            if "/commits?" in url:
                since = _dt.datetime.strptime(url.split("since=")[1], "%Y-%m-%dT%H:%M:%SZ").replace(
                    tzinfo=_dt.timezone.utc).timestamp()
                return ok([{"sha": c["sha"], **({"commit": {"committer": {"date": iso(c["at"])}}}
                                                 if self.dates else {})}
                           for c in sorted(self.commits, key=lambda c: -c["at"]) if c["at"] >= since])
            sha = url.rsplit("/", 1)[1]
            c = next(c for c in self.commits if c["sha"] == sha)
            return ok({"sha": sha, "files": [{"filename": f} for f in c["files"]]})
        if a[:2] == ("pr", "view"):
            return ok(self.pr)
        if a[:2] == ("pr", "close"):
            if self.close_takes:
                self.pr["state"] = "CLOSED"
                self.pr["closedAt"] = iso(time.time())
            return ok({})
        if a[:2] == ("pr", "reopen"):
            if self.reopen_fails:
                self.reopen_fails -= 1
                return subprocess.CompletedProcess(a, 1, "", "HTTP 502")
            self.pr["state"] = "OPEN"
            if self.new_run_on_reopen:
                self.runs.append(self.run(id=max(r["id"] for r in self.runs) + 1, created_at=iso(time.time()),
                                          status="completed", conclusion="success"))
            return ok({})
        raise AssertionError(f"unexpected gh {a}")


def iso(epoch: float) -> str:
    return _dt.datetime.fromtimestamp(epoch, _dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def commit(g: FakeGH, sha: str, at: float, *files: str) -> None:
    g.commits.append({"sha": sha, "at": at, "files": list(files) or ["backend/x.py"]})


def set_ci_mode(text: str | None) -> None:
    p = Path(F.CI_STALE_MODE_FILE)
    if text is None:
        if p.exists():
            p.replace(p.with_name("ci-stale.mode.gone"))
        return
    p.write_text(text + "\n")


def ci_rows() -> list[dict]:
    p = Path(F.CI_STALE_LOG)
    return [json.loads(x) for x in p.read_text().splitlines()] if p.exists() else []


def test_ci_freshness_verdicts(jobs, monkeypatch):
    """D-d fixes 1, 2, 3, 5: anchored on the run's createdAt (minus the
    margin), a gitops-only commit is exempt, only pull_request runs of the
    Test Pipeline count and a cancelled one is skipped; running, stale,
    fresh, unknown. Every gh call has a timeout."""
    g = FakeGH()
    monkeypatch.setattr(F, "gh", g)
    fr = F.ci_freshness("7", HEAD)
    assert fr["verdict"] == "fresh" and fr["run_id"] == 11
    commit(g, "c" * 40, T_RUN_EPOCH - F.CI_STALE_MARGIN - 60)        # before the anchor
    assert F.ci_freshness("7", HEAD)["verdict"] == "fresh"
    commit(g, "g" * 40, T_RUN_EPOCH + 30, *F.CI_STALE_EXEMPT)          # the gitops bump only
    fr = F.ci_freshness("7", HEAD)
    assert fr["verdict"] == "fresh" and fr["exempt"] == 1
    commit(g, "d" * 40, T_RUN_EPOCH - 60)                              # inside the margin: counted
    fr = F.ci_freshness("7", HEAD)
    assert fr["verdict"] == "stale" and fr["n"] == 1 and fr["counted"] == ["d" * 9]
    assert fr["tip"] == "g" * 40
    g.runs = [FakeGH.run(status="in_progress", conclusion=None)]
    assert F.ci_freshness("7", HEAD)["verdict"] == "stale"                  # running but develop moved
    g.commits = []
    assert F.ci_freshness("7", HEAD)["verdict"] == "running"
    # A cancelled newer run (a reopen cancels the old one) is skipped; a
    # dispatch run or another workflow is not this PR's test.
    g.runs = [FakeGH.run(), FakeGH.run(id=12, created_at="2026-11-26T11:00:00Z", conclusion="cancelled"),
              FakeGH.run(id=13, created_at="2026-11-26T12:00:00Z", event="workflow_dispatch"),
              FakeGH.run(id=14, created_at="2026-11-26T12:00:00Z", path=".github/workflows/x.yml")]
    assert F.ci_freshness("7", HEAD)["run_id"] == 11
    g.runs = [FakeGH.run(event="workflow_dispatch")]
    assert F.ci_freshness("7", HEAD)["verdict"] == "unknown"
    g.runs = []
    assert "no pull_request run" in F.ci_freshness("7", HEAD)["why"]
    g.runs = [FakeGH.run()]
    for what in ("api",):
        g.fail = {what}
        assert F.ci_freshness("7", HEAD)["verdict"] == "unknown"
    g.fail = set()
    assert F.ci_freshness("7", "HEAD")["verdict"] == "unknown"
    assert all(t == F.CI_GH_TIMEOUT for _, t in g.calls)


def test_ci_freshness_anchors_on_the_runs_created_at_not_release_gates_start(jobs, monkeypatch):
    """D-d fix 1: a commit that landed after the run was created but before
    a late Release Gate job started is stale: the anchor is createdAt."""
    g = FakeGH()
    monkeypatch.setattr(F, "gh", g)
    g.runs = [FakeGH.run(run_started_at="2026-11-26T10:30:00Z")]
    commit(g, "d" * 40, T_RUN_EPOCH + 600)                             # between create and start
    assert F.ci_freshness("7", HEAD)["verdict"] == "stale"


def test_ci_freshness_caps_the_commits_it_reads(jobs, monkeypatch):
    g = FakeGH()
    monkeypatch.setattr(F, "gh", g)
    for i in range(F.CI_STALE_MAX_COMMITS + 5):
        commit(g, f"{i:040x}", T_RUN_EPOCH + i, *F.CI_STALE_EXEMPT)
    fr = F.ci_freshness("7", HEAD)
    assert fr["verdict"] == "stale" and fr["capped"] is True and fr["n"] == 5     # never fresh past the cap
    assert sum(1 for a, _ in g.calls if a[0] == "api" and "/commits/" in a[1]) == F.CI_STALE_MAX_COMMITS


def evidence_job(jobs: Path, **kw) -> None:
    make_job(jobs, "j", phase="pr-open", pr=7, round=1, lenses_round={"1": ["code", "security"]}, **kw)
    (jobs / "j" / "decision.md").write_text("APPROVE\n")
    (jobs / "j" / "round-1").mkdir()
    for lens in ("code", "security"):
        (jobs / "j" / "round-1" / f"review-{lens}.md").write_text(
            f"VERDICT: PASS\nHEAD: {HEAD}\nBASE: {'b' * 40}\n")
    d = F.load("j")
    d["pr_review"] = HEAD
    F.save(d)


def test_evidence_in_ci_stale_off_is_todays(jobs, tmp_path, monkeypatch, capsys):
    """Goal 3: ci-stale mode absent or off: F evidence prints and exits as
    the old helper, with no other gh call and no log, even on stale CI."""
    par_driver.point(F0, tmp_path, setter=monkeypatch.setattr, ref=F0)
    # GOO-876: the old helper names NOUS by the old spelling; GH_REPO is
    # spelled as GitHub returns it now.
    for name, val in (("STORE", F.STORE), ("SETTLE", 0), ("GH_REPO", F.GH_REPO)):
        monkeypatch.setattr(F0, name, val)
    evidence_job(jobs)
    g = FakeGH()
    commit(g, "d" * 40, T_RUN_EPOCH + 60)
    for mode in (None, "off", "bogus"):
        set_ci_mode(mode)
        outs = []
        for M in (F0, F):
            g.calls = []
            monkeypatch.setattr(M, "gh", g)
            outs.append((call(M.cmd_evidence, "7"), capsys.readouterr().out, [a for a, _ in g.calls]))
        assert outs[0] == outs[1] and outs[0][0] == 0, (mode, outs)
        assert not Path(F.CI_STALE_LOG).exists()


def test_evidence_in_ci_stale_shadow_logs_and_changes_nothing(jobs, monkeypatch, capsys):
    """D-d fix 7, shadow measurement first: the answer is unchanged and one
    `would` row (reason stale-ci) holds the verdict."""
    evidence_job(jobs)
    g = FakeGH()
    commit(g, "d" * 40, T_RUN_EPOCH + 60)
    monkeypatch.setattr(F, "gh", g)
    set_ci_mode("shadow")
    assert call(F.cmd_evidence, "7") == 0
    assert capsys.readouterr().out.startswith("EVIDENCE: OK")
    (row,) = ci_rows()
    assert row["kind"] == "would" and row["reason"] == "stale-ci" and row["verdict"] == "stale"
    assert row["mode"] == "shadow" and row["pr"] == "7" and row["n"] == 1
    g.fail = {"api"}
    assert call(F.cmd_evidence, "7") == 0
    capsys.readouterr()
    assert ci_rows()[-1]["verdict"] == "unknown"


def test_evidence_in_ci_stale_on_holds_a_stale_running_or_unknown_ci(jobs, monkeypatch, capsys):
    evidence_job(jobs)
    g = FakeGH()
    monkeypatch.setattr(F, "gh", g)
    set_ci_mode("on")
    assert call(F.cmd_evidence, "7") == 0
    assert capsys.readouterr().out.startswith("EVIDENCE: OK")
    commit(g, "d" * 40, T_RUN_EPOCH + 60)
    assert call(F.cmd_evidence, "7") == 1
    out = capsys.readouterr().out
    assert out.startswith("EVIDENCE: NONE stale CI: develop moved 1 commit(s)") and "F ci-refresh 7" in out
    g.commits = []
    g.runs = [FakeGH.run(status="queued", conclusion=None)]
    assert call(F.cmd_evidence, "7") == 1
    assert capsys.readouterr().out.startswith("EVIDENCE: NONE CI running:")
    g.runs = []
    assert call(F.cmd_evidence, "7") == 1
    assert capsys.readouterr().out.startswith("EVIDENCE: NONE CI freshness unknown:")
    assert [r["kind"] for r in ci_rows()] == ["pass", "hold", "hold", "hold"]


def test_ci_stale_mode_is_set_only_by_the_owner(jobs, monkeypatch, capsys):
    monkeypatch.setattr(F, "STORE", NoLinear())
    assert call(F.cmd_ci_stale, []) == 0
    assert json.loads(capsys.readouterr().out)["mode"] == "off"
    as_session(monkeypatch, tty=True)
    assert call(F.cmd_ci_stale, ["on"]) == 1 and not Path(F.CI_STALE_MODE_FILE).exists()
    as_owner(monkeypatch)
    for m in ("shadow", "on", "off"):
        assert call(F.cmd_ci_stale, [m]) == 0
        assert json.loads(capsys.readouterr().out)["mode"] == m == F.ci_stale_mode()
    for bad in (["maybe"], ["on", "x"]):
        assert call(F.cmd_ci_stale, bad) == 2
    Path(F.CI_STALE_MODE_FILE).write_text("on please\n")
    assert F.ci_stale_mode() == "off"


@pytest.mark.parametrize(("host_env", "session"), [
    ("CLAUDE_CODE_SESSION_ID", "claude-ci"),
    ("CODEX_THREAD_ID", "12345678-1234-1234-1234-123456789abc"),
])
def test_ci_evidence_and_refresh_use_only_the_requested_pr(jobs, monkeypatch, capsys, host_env, session):
    monkeypatch.setenv(host_env, session)
    evidence_job(jobs)
    g = FakeGH()
    monkeypatch.setattr(F, "gh", g)
    set_ci_mode("on")
    workflow = ".github/workflows/test-pipeline.yml"
    ours = {"number": 7, "base": {"ref": "develop"}}
    other = {"number": 8, "base": {"ref": "develop"}}
    commit(g, "d" * 40, T_RUN_EPOCH + 600)
    newer = FakeGH.run(id=12, created_at=iso(T_RUN_EPOCH + 3600), path=workflow, pull_requests=[other])
    g.runs = [FakeGH.run(path=workflow, pull_requests=[ours]), newer]
    assert call(F.cmd_evidence, "7") == 1
    assert "stale CI" in capsys.readouterr().out
    assert ci_rows()[-1]["run_id"] == 11

    for metadata in (
        {"path": workflow, "pull_requests": [other]},
        {"path": workflow, "pull_requests": []},
        {"path": workflow, "pull_requests": [ours, other]},
        {"path": workflow, "pull_requests": [{"number": 7, "base": {"ref": "release"}}]},
        {"path": workflow + "@refs/pull/8/merge", "pull_requests": [ours]},
    ):
        g.runs = [FakeGH.run(**metadata)]
        assert call(F.cmd_evidence, "7") == 1
        assert "CI freshness unknown" in capsys.readouterr().out
        assert call(F.cmd_ci_refresh, "7") == 1
        assert "CI is unknown" in capsys.readouterr().out
    assert "ci_refresh" not in F.STORE.docs["j"]
    assert not any(a[:2] in (("pr", "close"), ("pr", "reopen")) for a, _ in g.calls)

    g.commits = []
    for metadata in (
        {"path": workflow, "pull_requests": [ours]},
        {"path": workflow + "@refs/pull/7/merge", "pull_requests": []},
        {"path": workflow + "@refs/pull/7/merge", "pull_requests": [ours, other]},
    ):
        g.runs = [FakeGH.run(**metadata)]
        assert call(F.cmd_evidence, "7") == 0
        assert capsys.readouterr().out.startswith("EVIDENCE: OK")


def refresh_job(jobs: Path, **kw) -> None:
    make_job(jobs, "j", phase="pr-open", pr=7, **kw)


def test_ci_refresh_closes_and_reopens_once_per_tip(jobs, monkeypatch, capsys):
    """D-d fix 4 and 6: mode on only; stale only; the state is written
    before the close; once per develop tip; the PR head never moves."""
    refresh_job(jobs)
    g = FakeGH()
    monkeypatch.setattr(F, "gh", g)
    monkeypatch.setattr(F, "CI_REOPEN_PAUSE", 0)
    for mode in (None, "shadow"):
        set_ci_mode(mode)
        assert call(F.cmd_ci_refresh, "7") == 1
        assert "ci-stale mode is" in capsys.readouterr().out
    set_ci_mode("on")
    assert call(F.cmd_ci_refresh, "7") == 1
    assert "CI is fresh" in capsys.readouterr().out
    commit(g, "d" * 40, T_RUN_EPOCH + 60)
    seen = {}

    def on_close(*a, **kw):
        if a[:2] == ("pr", "close"):
            seen["state"] = json.loads(json.dumps(F.STORE.docs["j"].get("ci_refresh")))
        return FakeGH.__call__(g, *a, **kw)
    monkeypatch.setattr(F, "gh", on_close)
    assert call(F.cmd_ci_refresh, "7") == 0
    assert capsys.readouterr().out.startswith("CI-REFRESH: OK PR #7")
    assert seen["state"]["reopened"] is False and seen["state"]["tip"] == "d" * 40
    r = F.STORE.docs["j"]["ci_refresh"]
    assert r["reopened"] is True and r["n"] == 1 and r["head"] == HEAD and g.pr["state"] == "OPEN"
    assert call(F.cmd_ci_refresh, "7") == 1
    assert "refreshed for develop ddddddddd already" in capsys.readouterr().out
    assert [x["result"] for x in ci_rows() if x["kind"] == "refresh"] == ["ok"]
    assert not [a for a, _ in g.calls if a[0] in ("push",) or "update-branch" in a]


def test_ci_refresh_refusals_cap_and_one_at_a_time(jobs, monkeypatch, capsys):
    refresh_job(jobs)
    g = FakeGH()
    commit(g, "d" * 40, T_RUN_EPOCH + 60)
    monkeypatch.setattr(F, "gh", g)
    set_ci_mode("on")
    assert call(F.cmd_ci_refresh, "8") == 1
    assert "no factory job for PR #8" in capsys.readouterr().out
    F.STORE.docs["j"]["hold"] = "x"
    assert call(F.cmd_ci_refresh, "7") == 1 and "on hold" in capsys.readouterr().out
    F.STORE.docs["j"].pop("hold")
    g.pr["headRefName"] = "factory/other"
    assert call(F.cmd_ci_refresh, "7") == 1 and "not the open job branch" in capsys.readouterr().out
    g.pr["headRefName"] = "factory/j"
    make_job(jobs, "k", phase="pr-open", pr=9, ci_refresh={"at": int(time.time()) - 60, "tip": "x"})
    assert call(F.cmd_ci_refresh, "7") == 1 and "PR #9 is being re-tested" in capsys.readouterr().out
    F.STORE.docs.pop("k")
    F.STORE.docs["j"]["ci_refresh"] = {"head": HEAD, "n": F.CI_REFRESH_MAX, "tip": "z", "at": 1,
                                       "reopened": True}
    assert call(F.cmd_ci_refresh, "7") == 1
    assert "the job is on hold" in capsys.readouterr().out
    assert F.STORE.docs["j"]["hold"].startswith("ci refresh: 3 refreshes") and F.STORE.docs["j"]["hold_by"] == "session"
    assert g.pr["state"] == "OPEN"
    g.fail = {"pr"}
    F.STORE.docs["j"].pop("hold")
    assert call(F.cmd_ci_refresh, "7") == 5


def test_ci_refresh_failures_and_recovery(jobs, monkeypatch, capsys):
    """A close that does not take restores the state (exit 2); a reopen that
    fails is retried, then exit 2 with the state kept; the next call in
    any mode reopens a PR this command closed."""
    refresh_job(jobs)
    g = FakeGH()
    commit(g, "d" * 40, T_RUN_EPOCH + 60)
    monkeypatch.setattr(F, "gh", g)
    monkeypatch.setattr(F, "CI_REOPEN_PAUSE", 0)
    set_ci_mode("on")
    g.close_takes = False
    assert call(F.cmd_ci_refresh, "7") == 2
    assert "nothing changed" in capsys.readouterr().out and "ci_refresh" not in F.STORE.docs["j"]
    g.close_takes = True
    g.reopen_fails = F.CI_REOPEN_TRIES
    assert call(F.cmd_ci_refresh, "7") == 2
    assert "run F ci-refresh 7 again now" in capsys.readouterr().out
    assert g.pr["state"] == "CLOSED" and F.STORE.docs["j"]["ci_refresh"]["reopened"] is False
    assert F.STORE.docs["j"]["ci_refresh"]["closed"] is True      # fix round 2: the close was seen
    assert F.ci_refresh_pending(F.load("j"))
    set_ci_mode("off")                                       # recovery works in any mode
    g.reopen_fails = 1
    assert call(F.cmd_ci_refresh, "7") == 0
    assert g.pr["state"] == "OPEN" and F.STORE.docs["j"]["ci_refresh"]["reopened"] is True
    capsys.readouterr()


def test_a_pr_closed_for_a_refresh_reads_as_open_to_gc_and_unmerged(jobs, monkeypatch):
    """D-d fix 4: a CLOSED PR whose job's refresh is pending reads as open to
    unmerged() at any age; gc keeps such a job when the PR's closedAt shows
    F ci-refresh's close. A job with no refresh is closed as today."""
    at = int(time.time())
    make_job(jobs, "j", phase="pr-open", pr=7,
             ci_refresh={"at": at, "reopened": False, "tip": "d", "head": HEAD, "n": 1})
    make_job(jobs, "k", phase="pr-open", pr=8)
    monkeypatch.setattr(F, "WORKTREES", Path(F.FACTORY) / "wt")
    monkeypatch.setattr(F, "gh", lambda *a, **k: subprocess.CompletedProcess(
        a, 0, json.dumps({"state": "CLOSED", "closedAt": iso(at + 2)}), ""))
    assert call(F.cmd_gc, False) == 0
    assert F.load("j")["phase"] == "pr-open" and F.load("k")["phase"] == "pr-open"   # a dry run
    assert F.unmerged(F.load("j"), {}) is True and F.unmerged(F.load("k"), {}) is False
    d = F.load("j")
    d["ci_refresh"]["at"] = at - 30 * 86400                     # no age limit: still pending
    assert F.ci_refresh_pending(d) is True and F.unmerged(d, {}) is True
    d["ci_refresh"]["reopened"] = True
    assert F.ci_refresh_pending(d) is False and F.unmerged(d, {}) is False


def test_stats_ci_stale_block_only_when_the_mode_is_not_off(jobs, monkeypatch, capsys):
    set_ci_mode(None)
    assert call(F.cmd_stats) == 0
    assert "ci_stale" not in json.loads(capsys.readouterr().out)
    Path(F.CI_STALE_LOG).write_text(
        '{"kind": "would", "pr": "7", "head": "e", "run_id": 1, "verdict": "stale", "exempt": 2}\n'
        '{"kind": "would", "pr": "7", "head": "e", "run_id": 1, "verdict": "stale", "exempt": 2}\n'
        '{"kind": "refresh", "result": "ok"}\nnot json\n')
    set_ci_mode("shadow")
    assert call(F.cmd_stats) == 0
    st = json.loads(capsys.readouterr().out)["ci_stale"]
    assert st["checks"] == 1 and st["by_verdict"] == {"stale": 1} and st["stale_prs"] == ["7"]
    assert st["bad"] == 1 and st["refreshes"]["ok"] == 1 and st["exempt_commits"] == 2


def test_slot_takes_no_lock_and_no_lease(jobs, tmp_path, monkeypatch, capsys):
    """Plan step 5: while a child holds parallel.lock, `F slot` still
    answers at once in every mode; no lease changes."""
    s5_env(monkeypatch)
    usage_file()
    running_job(jobs, "a", ["x.py"])
    leases = json.dumps({j: d.get("lease") for j, d in F.STORE.docs.items()}, sort_keys=True)
    monkeypatch.setattr(F, "PAR_LOCK_WAIT", 0.2)
    h = hold(tmp_path, "par_lock")
    try:
        for mode in (None, "shadow", ON):
            set_par_mode(mode)
            t0 = time.monotonic()
            assert call(F.cmd_slot, []) == 0, mode
            assert time.monotonic() - t0 < 5
            assert json.loads(capsys.readouterr().out)["go"] is True
    finally:
        let_go(h)
    assert json.dumps({j: d.get("lease") for j, d in F.STORE.docs.items()}, sort_keys=True) == leases


# ------------------------------- step 5 fix round 1 (review par5-1) --


def test_ci_refresh_waits_until_the_newest_commit_is_past_the_margin(jobs, monkeypatch, capsys):
    """Major 1: PR A merged 30 s ago, so PR B reads stale. A refresh now
    would make a run inside A's margin: it reads stale again even when
    green, and the tip was refreshed already (the livelock). F ci-refresh
    says WAIT (exit 1, nothing written, no close) until the commit is
    older than CI_STALE_MARGIN + CI_REFRESH_SETTLE; then the new run reads
    fresh and the merge goes on. The clock is frozen at `base` and moved by
    hand (final minors round: on the wall clock a loaded Mac read 31 s)."""
    base = float(int(time.time()))
    monkeypatch.setattr(F.time, "time", lambda: base)
    evidence_job(jobs)
    g = FakeGH()
    g.dates, g.new_run_on_reopen = True, True
    g.runs = [FakeGH.run(created_at=iso(base - 3600))]
    commit(g, "c" * 40, base - 900)                             # an older merge, also unseen
    commit(g, "d" * 40, base - 30)                              # PR A's squash merge
    monkeypatch.setattr(F, "gh", g)
    monkeypatch.setattr(F, "CI_REOPEN_PAUSE", 0)
    set_ci_mode("on")
    assert call(F.cmd_evidence, "7") == 1 and "stale CI" in capsys.readouterr().out
    assert call(F.cmd_ci_refresh, "7") == 1
    out = capsys.readouterr().out
    wait = F.CI_STALE_MARGIN + F.CI_REFRESH_SETTLE - 30 + 1     # the helper rounds up
    assert out.startswith("CI-REFRESH: WAIT develop moved 30 s ago"), out
    assert f"again in {wait} s (next tick)" in out, out
    assert "ci_refresh" not in F.STORE.docs["j"] and not [a for a, _ in g.calls if a[:2] == ("pr", "close")]
    monkeypatch.setattr(F.time, "time", lambda: base + F.CI_STALE_MARGIN)
    assert call(F.cmd_ci_refresh, "7") == 1 and "WAIT" in capsys.readouterr().out   # 150 s old: not yet
    monkeypatch.setattr(F.time, "time", lambda: base + 200)
    assert call(F.cmd_ci_refresh, "7") == 0
    assert capsys.readouterr().out.startswith("CI-REFRESH: OK")
    assert call(F.cmd_evidence, "7") == 0
    assert capsys.readouterr().out.startswith("EVIDENCE: OK")
    fr = F.ci_freshness("7", HEAD)
    assert fr["verdict"] == "fresh" and fr["run_id"] == 12


def test_ci_freshness_counts_a_mixed_or_empty_commit_and_a_full_page(jobs, monkeypatch):
    """R01/R02/R03: a commit that changes the gitops file and code counts
    (exempt only when every file is in CI_STALE_EXEMPT); a commit with no
    file list counts; a full page of 100 is stale (capped) with no
    per-commit read. The newest counted commit's date is `newest_at`."""
    g = FakeGH()
    monkeypatch.setattr(F, "gh", g)
    commit(g, "m" * 40, T_RUN_EPOCH + 30, F.CI_STALE_EXEMPT[0], "backend/x.py")
    fr = F.ci_freshness("7", HEAD)
    assert fr["verdict"] == "stale" and fr["n"] == 1 and fr["exempt"] == 0
    assert fr["newest_at"] is None                              # the list has no dates
    g.dates = True
    assert F.ci_freshness("7", HEAD)["newest_at"] == T_RUN_EPOCH + 30
    g.commits = [{"sha": "0" * 40, "at": T_RUN_EPOCH + 30, "files": []}]
    fr = F.ci_freshness("7", HEAD)
    assert fr["verdict"] == "stale" and fr["exempt"] == 0
    g.commits, g.calls = [], []
    for i in range(100):
        commit(g, f"{i:040x}", T_RUN_EPOCH + i, *F.CI_STALE_EXEMPT)
    fr = F.ci_freshness("7", HEAD)
    assert fr["verdict"] == "stale" and fr["capped"] is True and fr["n"] == 100 and fr["exempt"] == 0
    assert not [a for a, _ in g.calls if a[0] == "api" and "/commits/" in a[1]]


def test_ci_freshness_has_one_budget_for_the_whole_check(jobs, monkeypatch):
    """Minor: a slow GitHub (each call takes its full 20 s) makes the check
    unknown after CI_CHECK_BUDGET, never fresh; each call's timeout is at
    most what is left of the budget."""
    clock = [0.0]
    inner = FakeGH()
    for i in range(5):
        commit(inner, f"{i:040x}", T_RUN_EPOCH + i, *F.CI_STALE_EXEMPT)
    seen = []

    def slow(*a, timeout=None, **kw):
        seen.append(timeout)
        clock[0] += 25                                          # each answer comes after 25 s
        return inner(*a, timeout=timeout, **kw)
    monkeypatch.setattr(F, "gh", slow)
    monkeypatch.setattr(F, "CI_CLOCK", lambda: clock[0])
    fr = F.ci_freshness("7", HEAD)
    assert fr["verdict"] == "unknown" and "budget" in fr["why"], fr
    assert seen == [F.CI_GH_TIMEOUT, F.CI_GH_TIMEOUT, 10]       # the last call gets what is left
    clock[0], seen[:] = 0.0, []
    monkeypatch.setattr(F, "gh", lambda *a, timeout=None, **kw: (seen.append(timeout), inner(*a, **kw))[1])
    assert F.ci_freshness("7", HEAD)["verdict"] == "fresh" and seen == [F.CI_GH_TIMEOUT] * 7


def test_ci_refresh_more_refusals_and_what_they_do_not_refuse(jobs, monkeypatch, capsys):
    """R05 a job not pr-open; R06 the cap counts one head only; R07 this
    job's own younger refresh (another tip) is not "another PR"; R18 a
    closed PR with no pending refresh is not reopened."""
    make_job(jobs, "j", phase="pushed", pr=7)
    g = FakeGH()
    commit(g, "d" * 40, T_RUN_EPOCH + 60)
    monkeypatch.setattr(F, "gh", g)
    monkeypatch.setattr(F, "CI_REOPEN_PAUSE", 0)
    set_ci_mode("on")
    assert call(F.cmd_ci_refresh, "7") == 1 and "job is pushed, not pr-open" in capsys.readouterr().out
    F.STORE.docs["j"]["phase"] = "pr-open"
    F.STORE.docs["j"]["ci_refresh"] = {"head": "f" * 40, "n": F.CI_REFRESH_MAX, "tip": "z" * 40,
                                       "at": int(time.time()) - 60, "reopened": True}
    assert call(F.cmd_ci_refresh, "7") == 0, capsys.readouterr().out
    capsys.readouterr()
    r = F.STORE.docs["j"]["ci_refresh"]
    assert r["n"] == 1 and r["head"] == HEAD and not F.STORE.docs["j"].get("hold")
    g.pr.update(state="CLOSED", closedAt=iso(time.time()))
    n = len(g.calls)
    assert call(F.cmd_ci_refresh, "7") == 1 and "is CLOSED" in capsys.readouterr().out
    assert not [a for a, _ in g.calls[n:] if a[:2] == ("pr", "reopen")]


def test_ci_refresh_goes_to_the_oldest_stale_approved_pr(jobs, monkeypatch, capsys):
    """D-d fix 6: an older approved PR whose newest check (mode on, the
    last CI_REFRESH_BUSY s) held it for stale CI is re-tested first; a
    newer pass row, a hold on it, or an old row frees the younger PR."""
    refresh_job(jobs)
    make_job(jobs, "k", phase="pr-open", pr=5, decision={"verdict": "APPROVE"})
    make_job(jobs, "y", phase="pr-open", pr=9, decision={"verdict": "APPROVE"})   # younger: never first
    g = FakeGH()
    commit(g, "d" * 40, T_RUN_EPOCH + 60)
    monkeypatch.setattr(F, "gh", g)
    monkeypatch.setattr(F, "CI_REOPEN_PAUSE", 0)
    set_ci_mode("on")
    t = int(time.time())
    log = Path(F.CI_STALE_LOG)
    log.write_text(json.dumps({"at": t - 60, "kind": "hold", "pr": "5", "verdict": "stale"}) + "\n")
    assert call(F.cmd_ci_refresh, "7") == 1
    assert "PR #5 is older and its CI is stale too" in capsys.readouterr().out
    assert F._ci_stale_prs(t) == {"5"}
    with log.open("a") as fh:
        fh.write(json.dumps({"at": t - 30, "kind": "pass", "pr": "5", "verdict": "fresh"}) + "\n")
    assert F._ci_stale_prs(t) == set()                         # its newest check passed
    log.write_text(json.dumps({"at": t - F.CI_REFRESH_BUSY - 1, "kind": "hold", "pr": "5",
                               "verdict": "stale"}) + "\nnot json\n")
    assert F._ci_stale_prs(t) == set()                         # too old
    log.write_text(json.dumps({"at": t - 60, "kind": "hold", "pr": "5", "verdict": "stale"}) + "\n"
                   + json.dumps({"at": t - 60, "kind": "hold", "pr": "9", "verdict": "stale"}) + "\n")
    F.STORE.docs["k"]["decision"] = {"verdict": "ESCALATE"}      # not approved: not in the queue
    assert call(F.cmd_ci_refresh, "7") == 0
    assert capsys.readouterr().out.startswith("CI-REFRESH: OK")
    F.STORE.docs["j"].pop("ci_refresh")
    F.STORE.docs["k"]["decision"] = {"verdict": "APPROVE"}
    F.STORE.docs["k"]["hold"] = "x"                             # a held older PR does not go first
    assert call(F.cmd_ci_refresh, "7") == 0
    assert capsys.readouterr().out.startswith("CI-REFRESH: OK")


def test_ci_refresh_backs_off_when_another_session_refreshed_at_the_same_time(jobs, monkeypatch, capsys):
    """Minor (D-d fix 6): both sessions passed the busy check; the read-back
    after the write sees the other refresh, restores this job's state,
    and refuses before any close."""
    refresh_job(jobs)
    make_job(jobs, "k", phase="pr-open", pr=9)
    g = FakeGH()
    commit(g, "d" * 40, T_RUN_EPOCH + 60)
    monkeypatch.setattr(F, "gh", g)
    set_ci_mode("on")
    real = F.all_jobs
    n = [0]

    def racing():
        n[0] += 1
        if n[0] == 2:
            F.STORE.docs["k"]["ci_refresh"] = {"at": int(time.time()), "tip": "d" * 40, "reopened": False}
        return real()
    monkeypatch.setattr(F, "all_jobs", racing)
    assert call(F.cmd_ci_refresh, "7") == 1
    assert "PR #9 started a refresh at the same time" in capsys.readouterr().out
    assert "ci_refresh" not in F.STORE.docs["j"]
    assert not [a for a, _ in g.calls if a[:2] in (("pr", "close"), ("pr", "reopen"))]
    assert [r["result"] for r in ci_rows() if r["kind"] == "refresh"] == ["race"]


def test_gc_reopens_a_pr_ci_refresh_closed_and_never_closes_its_job(jobs, monkeypatch, capsys):
    """Major 2: the close took, the reopen failed three times and the merge
    loop's one retry failed too. gc (its next run is past any grace) lists
    it in a dry run, reopens it with --apply, keeps the job when the
    reopen fails again (the owner's command named), whatever its age; once
    reopened, a later close by hand closes the job as today."""
    refresh_job(jobs)
    g = FakeGH()
    commit(g, "d" * 40, T_RUN_EPOCH + 60)
    monkeypatch.setattr(F, "gh", g)
    monkeypatch.setattr(F, "CI_REOPEN_PAUSE", 0)
    monkeypatch.setattr(F, "WORKTREES", Path(F.FACTORY) / "wt")
    set_ci_mode("on")
    g.reopen_fails = 2 * F.CI_REOPEN_TRIES
    assert call(F.cmd_ci_refresh, "7") == 2
    assert call(F.cmd_ci_refresh, "7") == 2
    capsys.readouterr()
    real = time.time
    monkeypatch.setattr(F.time, "time", lambda: real() + 20 * 60)
    n = len(g.calls)
    assert call(F.cmd_gc, False) == 0
    assert "PR #7 closed by F ci-refresh -> reopen it; kept" in capsys.readouterr().out
    assert not [a for a, _ in g.calls[n:] if a[:2] == ("pr", "reopen")] and g.pr["state"] == "CLOSED"
    g.reopen_fails = F.CI_REOPEN_TRIES
    assert call(F.cmd_gc, True) == 0
    out = capsys.readouterr().out
    assert "the reopen failed" in out and "gh pr reopen 7" in out, out
    assert F.STORE.docs["j"]["phase"] == "pr-open"
    monkeypatch.setattr(F.time, "time", lambda: real() + 3 * 86400)   # days later: still kept
    assert call(F.cmd_gc, True) == 0
    assert "PR #7 closed by F ci-refresh -> reopened; kept" in capsys.readouterr().out
    assert g.pr["state"] == "OPEN" and F.STORE.docs["j"]["ci_refresh"]["reopened"] is True
    assert F.STORE.docs["j"]["phase"] == "pr-open"
    g.pr.update(state="CLOSED", closedAt=iso(real() + 3 * 86400))     # someone closes it by hand
    assert call(F.cmd_gc, True) == 0
    assert "PR #7 closed -> phase closed" in capsys.readouterr().out
    assert F.STORE.docs["j"]["phase"] == "closed"


def test_gc_with_a_pending_refresh_reads_merged_a_later_close_and_no_closed_at(jobs, monkeypatch, capsys):
    """R19: a MERGED PR is merged whatever the refresh says. A close well
    after the refresh (by hand, after someone reopened it) closes the job;
    an unreadable closedAt keeps it and reopens nothing."""
    at = int(time.time()) - 3600
    pend = {"at": at, "reopened": False, "tip": "d" * 40, "head": HEAD, "n": 1}
    refresh_job(jobs, ci_refresh=dict(pend))
    g = FakeGH()
    monkeypatch.setattr(F, "gh", g)
    monkeypatch.setattr(F, "WORKTREES", Path(F.FACTORY) / "wt")
    g.pr["state"] = "MERGED"
    assert call(F.cmd_gc, True) == 0
    assert F.STORE.docs["j"]["phase"] == "merged"
    capsys.readouterr()
    F.STORE.docs["j"].update(phase="pr-open", ci_refresh=dict(pend))
    g.pr["state"] = "CLOSED"
    assert call(F.cmd_gc, True) == 0
    assert "closedAt unread" in capsys.readouterr().out and F.STORE.docs["j"]["phase"] == "pr-open"
    g.pr["closedAt"] = iso(at + F.CI_REFRESH_GRACE + 60)
    assert call(F.cmd_gc, True) == 0
    assert "PR #7 closed -> phase closed" in capsys.readouterr().out
    assert not [a for a, _ in g.calls if a[:2] == ("pr", "reopen")]


# The gh calls that predate build step 5 (F evidence's PR read, gc's state
# read): left as they are, so mode off is byte for byte today's.
OLD_GH = (("pr", "view", "7", "--repo", F.GH_REPO, "--json", "headRefOid,headRefName,files"),
          ("pr", "view", "7", "--repo", F.GH_REPO, "--json", "state"))


def test_every_new_gh_call_of_evidence_ci_refresh_and_gc_has_a_timeout(jobs, monkeypatch, capsys):
    """R24-R26 and the invariant: every gh call F evidence (ci-stale on),
    F ci-refresh (the view, close, reopen and read-back) and gc's refresh
    path make passes a timeout; only the calls older than build step 5 do
    not (gc's own state read of every PR, F evidence's PR read)."""
    evidence_job(jobs)
    g = FakeGH()
    commit(g, "d" * 40, T_RUN_EPOCH + 60)
    monkeypatch.setattr(F, "gh", g)
    monkeypatch.setattr(F, "CI_REOPEN_PAUSE", 0)
    monkeypatch.setattr(F, "WORKTREES", Path(F.FACTORY) / "wt")
    set_ci_mode("on")
    assert call(F.cmd_evidence, "7") == 1
    g.reopen_fails = F.CI_REOPEN_TRIES
    assert call(F.cmd_ci_refresh, "7") == 2
    assert call(F.cmd_gc, True) == 0
    capsys.readouterr()
    kinds = {a[:2] for a, _ in g.calls}
    assert {("pr", "close"), ("pr", "reopen"), ("pr", "view")} <= kinds and any(a[0] == "api" for a, _ in g.calls)
    bad = [a for a, t in g.calls if t is None]
    assert bad == [], bad
    # GOO-868: the older PR reads now carry the PR writes' timeout too.
    assert all(0 < t <= (F.PR_GH_TIMEOUT if tuple(a) in OLD_GH else F.CI_GH_TIMEOUT) for a, t in g.calls)


def test_shadow_slot_answers_from_the_caches_when_linear_fails(jobs, monkeypatch, capsys):
    """Minor: shadow prints mode off's answer from this Mac's caches, so a
    Linear failure (or a bug in the measurement) is one `error` row, the
    same exit and output as off, and no stderr."""
    s5_env(monkeypatch)
    make_job(jobs, "w", phase="blocked", waits_on=[{"job": "z"}], waiting_since=5)
    F.load("w")
    F.STORE.offline = True
    outs = {}
    for mode in ("off", "shadow"):
        set_par_mode(mode)
        code = call(F.cmd_slot, [])
        out, err = capsys.readouterr()
        outs[mode] = (code, json.loads(out), err)
    assert outs["off"][0] == outs["shadow"][0] == 0 and outs["shadow"][2] == ""
    assert {**outs["off"][1], "mode": "shadow"} == outs["shadow"][1] and outs["shadow"][1]["wake"] == ["w"]
    (err,) = [r for r in log_rows(every=True) if r["kind"] == "error"]
    assert err["where"] == "slot" and "StoreError" in err["why"] or "SystemExit" in err["why"]
    F.STORE.offline = False
    monkeypatch.setattr(F, "slot_answer", lambda *a, **k: 1 / 0)
    assert call(F.cmd_slot, []) == 0
    capsys.readouterr()
    assert "ZeroDivisionError" in log_rows(every=True)[-1]["why"]


def test_shadow_files_claims_nothing_for_a_spec_with_a_problem(jobs, monkeypatch, tmp_path, capsys):
    """Minor (owner point): a spec with no `## Files` section (a problem)
    is not claimed in shadow: no claimed_at, so claim_of reads the job by
    its real set (unknown: rule U), as mode on would. The lease is still
    taken and saved. A bug in the relations is an `error` row, exit 0."""
    s5_env(monkeypatch, gb=25)
    usage_file()
    files_job(jobs, monkeypatch, tmp_path, "# A title\n\n## Goal\nx\n")
    set_par_mode("shadow")
    assert call(F.cmd_files, "j") == 0
    out = json.loads(capsys.readouterr().out)
    assert out["problems"] and out["claimed_at"] is None
    assert "claimed_at" not in (F.STORE.docs["j"].get("files") or {})
    assert F.STORE.docs["j"]["lease"]["session"] == SID
    (claim,) = [r for r in log_rows(every=True) if r["kind"] == "claim"]
    assert claim["written"] is False
    d = F.load("j")
    d["phase"] = "build"
    monkeypatch.setattr(F, "_branch_set", lambda d, c: None)
    monkeypatch.setattr(F, "_pr_files", lambda d, c: None)
    assert F.claim_of(d, {}) == "unknown"
    (jobs / "j" / "spec.md").write_text(FILES_SPEC)
    monkeypatch.setattr(F, "relations", lambda *a, **k: [][1])
    assert call(F.cmd_files, "j") == 0
    out = json.loads(capsys.readouterr().out)
    assert out["claimed_at"] and F.STORE.docs["j"]["files"]["claimed_at"] == out["claimed_at"]
    assert any(r["kind"] == "error" and r["where"] == "files" for r in log_rows(every=True))


def test_shadow_files_takes_parallel_lock(jobs, monkeypatch, tmp_path, capsys):
    """R14: the claim is written under parallel.lock: while another process
    holds it, shadow F files writes no claim (fix round 2: exit 0, as mode
    off; test_shadow_files_skips_the_claim_on_a_busy_lock has the rows)."""
    s5_env(monkeypatch)
    files_job(jobs, monkeypatch, tmp_path, FILES_SPEC)
    set_par_mode("shadow")
    monkeypatch.setattr(F, "PAR_LOCK_WAIT", 0.2)
    h = hold(tmp_path, "par_lock")
    try:
        assert call(F.cmd_files, "j") == 0
    finally:
        let_go(h)
    capsys.readouterr()
    assert "files" not in F.STORE.docs["j"]


def test_par_usage_edges(jobs, monkeypatch):
    """R09 the wake is the latest reset of the windows over; R10 a window
    at its limit is over; minor: a window over its limit with no resets_at
    is over, waking after PAR_RETRY_S."""
    s5_env(monkeypatch)
    folder = Path(F.FACTORY) / F.USAGE_DIR
    folder.mkdir(exist_ok=True)
    t = int(time.time())

    def reading(**rl):
        (folder / f"{SID}.json").write_text(json.dumps({"seen_at": t, "rate_limits": rl}))
    reading(five_hour={"used_percentage": 60, "resets_at": t + 1000},
            seven_day={"used_percentage": 80, "resets_at": t + 5000})
    u = F.par_usage()
    assert u["ok"] is False and u["wake_at"] == t + 5000
    reading(five_hour={"used_percentage": 50, "resets_at": t + 1000})
    u = F.par_usage()
    assert u["ok"] is False and "five_hour 50% >= 50%" in u["why"]
    reading(five_hour={"used_percentage": 49.9, "resets_at": t + 1000})
    assert F.par_usage()["ok"] is True
    reading(five_hour={"used_percentage": 60}, seven_day={"used_percentage": 10, "resets_at": t + 900})
    u = F.par_usage()
    assert u["ok"] is False and "no resets_at" in u["why"] and t + F.PAR_RETRY_S <= u["wake_at"] <= t + F.PAR_RETRY_S + 5
    reading(five_hour={"used_percentage": 60}, seven_day={"used_percentage": 80, "resets_at": t + 9000})
    assert F.par_usage()["wake_at"] == t + 9000
    reading(five_hour={"used_percentage": 10}, seven_day={"used_percentage": 10, "resets_at": t + 900})
    assert F.par_usage()["ok"] is True                           # under the limit: as before


def test_admit_and_off_wake_edges(jobs, monkeypatch):
    """R11 `--slots 0` refuses a new job only, never a resume; R33 rule U
    reads the job itself; R34 a held queued job is not driven first; R12
    and R13 mode off's wake skips a held job and wakes nothing while an
    active job is homed here."""
    s5_env(monkeypatch, gb=25)
    usage_file()
    assert F.admit(None, [], False, 0, SID) == (True, "room")
    running_job(jobs, "a", ["a.py"])
    make_job(jobs, "u", phase="review")
    monkeypatch.setattr(F, "_branch_set", lambda d, c: None)
    monkeypatch.setattr(F, "_pr_files", lambda d, c: None)
    u = next(d for d in F.all_jobs() if d["id"] == "u")
    assert F.admit(u, F.all_jobs(), False, 2, SID) == (False, "rule U: u has an unknown file set")
    F.STORE.docs.pop("u")
    F.STORE.docs.pop("a")
    make_job(jobs, "q", phase="build", hold="owner hold", files={**CLAIMED, "predicted": ["q.py"]})
    assert F.admit(None, F.all_jobs(), True, 2, SID) == (True, "room")
    w = lambda jid, since, **kw: {"id": jid, "phase": "blocked", "waits_on": [{"job": "z"}],  # noqa: E731
                                  "waiting_since": since, "home": "mini", **kw}
    assert F._off_wake([w("w", 1, hold="x"), w("v", 2)]) == ["v"]
    assert F._off_wake([w("v", 2), {"id": "b", "phase": "build", "home": "mini"}]) == []
    assert F._off_wake([w("v", 2), {"id": "b", "phase": "build", "home": "mbp"}]) == ["v"]


def test_active_slot_2_never_hands_out_a_free_job(jobs, monkeypatch, capsys):
    """R16: an extra slot hands back this session's own job only; a free
    one (no lease) stays for slot 1."""
    s5_env(monkeypatch)
    make_job(jobs, "a", phase="build", lease=None)
    assert call(F.cmd_active, ["--slot", "2"]) == 1
    assert json.loads(capsys.readouterr().out) == {"idle": "parallel off", "next": "none"}
    assert F.STORE.docs["a"]["lease"] is None


def test_slot_answer_refuses_new_work_while_two_running_jobs_overlap(jobs, monkeypatch):
    """R17 (spec 9.2): with a job running here and an overlapping one on
    the other Mac (global cap raised so that admission alone says yes),
    `new` is no with the invariant as the reason; without the overlap it
    is yes."""
    s5_env(monkeypatch, gb=25)
    usage_file()
    monkeypatch.setattr(F, "PAR_GLOBAL_MAX", 3)
    running_job(jobs, "a", ["x.py"], lease=live(SID))
    running_job(jobs, "b", ["x.py"], home="mbp", lease=live(host="mbp"))
    ans = F.slot_answer(F.all_jobs(), 2, SID)
    assert ans["new"] is False and ans["why"].startswith("invariant: a and b overlap"), ans["why"]
    F.STORE.docs["b"]["files"]["predicted"] = ["y.py"]
    assert F.slot_answer(F.all_jobs(), 2, SID)["new"] is True


def test_shadow_commit_migration_rows_skip_a_merged_or_released_holder(jobs, tmp_path, monkeypatch, capsys):
    """R20 a holder whose PR merged holds nothing; R21 overlap_ok on the
    committing job releases the holder. Control: an open holder's row."""
    s5_env(monkeypatch)
    wt = commit_job(jobs, tmp_path, monkeypatch, CLAIMED, lease=live(SID))
    make_job(jobs, "h", phase="pr-open", pr=9, files={"actual": ["backend/alembic/versions/a1.py"]})
    state = {"s": "MERGED"}
    monkeypatch.setattr(F, "gh", lambda *a, **k: subprocess.CompletedProcess(
        a, 0, json.dumps({"state": state["s"]}), ""))
    set_par_mode("shadow")
    rows = []
    for i, (s, ok) in enumerate((("MERGED", None), ("OPEN", ["h"]), ("OPEN", None))):
        state["s"] = s
        if i == 2:
            F.STORE.docs["j"]["overlap_ok"] = ["h"]
        _write(wt, f"backend/alembic/versions/x{i}.py")
        assert call(F.cmd_commit, "j", ["-m", f"feat: m{i}"]) == 0
        capsys.readouterr()
        mig = [r for r in log_rows(every=True)[len(rows):] if r.get("refuse") == "migration"]
        rows = log_rows(every=True)
        assert [r["on"] for r in mig] == (ok or []), (s, i, mig)


# ------------------------------- step 5 fix round 2 (review par5-2) --


def test_ci_refresh_refuses_a_running_or_unknown_ci_and_closes_nothing(jobs, monkeypatch, capsys):
    """V07 (D-d fix 5): F ci-refresh re-tests stale CI only. A run in
    progress with nothing counted waits; no run, or a gh failure, is
    unknown. Either is refused with no write and no close."""
    refresh_job(jobs)
    g = FakeGH()
    monkeypatch.setattr(F, "gh", g)
    set_ci_mode("on")
    g.runs = [FakeGH.run(status="in_progress", conclusion=None)]
    assert call(F.cmd_ci_refresh, "7") == 1
    assert "REFUSED CI is running" in capsys.readouterr().out
    g.runs = []
    assert call(F.cmd_ci_refresh, "7") == 1
    assert "REFUSED CI is unknown" in capsys.readouterr().out
    g.runs, g.fail = [FakeGH.run()], {"api"}
    commit(g, "d" * 40, T_RUN_EPOCH + 60)
    assert call(F.cmd_ci_refresh, "7") == 1
    assert "REFUSED CI is unknown" in capsys.readouterr().out
    assert "ci_refresh" not in F.STORE.docs["j"]
    assert not [a for a, _ in g.calls if a[:2] in (("pr", "close"), ("pr", "reopen"))]


def test_ci_freshness_reads_only_runs_of_the_prs_head(jobs, monkeypatch):
    """V02: a run of another head (a newer one, as the API may list it) is
    not this head's test."""
    g = FakeGH()
    monkeypatch.setattr(F, "gh", g)
    g.runs = [FakeGH.run(), FakeGH.run(id=30, head_sha="f" * 40, created_at="2026-11-26T12:00:00Z")]
    assert F.ci_freshness("7", HEAD)["run_id"] == 11
    g.runs = [FakeGH.run(id=30, head_sha="f" * 40)]
    assert F.ci_freshness("7", HEAD)["verdict"] == "unknown"


@pytest.mark.parametrize(("scenario", "verdict"), [
    ("current", "fresh"), ("base moved", "stale"), ("wrong branch", "unknown"),
    ("mismatched issuer", "unknown"), ("newer queued", "pending"),
    ("newer failed", "failed"), ("wrong workflow", "unknown"),
    ("missing token", "unknown"), ("wrong base ref", "unknown"), ("moved during lookup", "stale"),
    ("older late start", "failed"), ("approved same revision", "fresh"), ("approved stale base", "fresh"),
    ("approved different PR same head", "fresh"), ("Linear unavailable", "fresh"),
    ("rerun queued during lookup", "pending"), ("profile names an old login", "fresh"),
    ("CircleCI names the old login", "fresh"), ("CircleCI names another owner", "unknown"),
    ("CircleCI names a look-alike login", "unknown"),
    ("payload missing", "unknown"), ("payload skipped", "unknown"), ("payload failed", "unknown"),
    ("payload duplicated", "unknown"),
])
def test_circleci_report_binds_the_github_pr_and_latest_workflow(jobs, monkeypatch, scenario, verdict):
    head, base, tree = "a" * 40, "b" * 40, "c" * 40

    # GOO-889: GitHub answers under the owner's login today; a profile may
    # still name the old login, which redirects.
    def github_name():
        return (f"{F.GH_OWNER}/{F.GH_REPO.split('/')[1]}" if scenario == "profile names an old login"
                else F.GH_REPO)
    if scenario == "profile names an old login":
        monkeypatch.setattr(F, "GH_REPO", "OldLogin/" + F.GH_REPO.split("/")[1])

    # GOO-898: CircleCI names the project (its slug, CIRCLE_PROJECT_USERNAME)
    # by the login it knows, not by the profile: GitHub's login today, or an
    # OAuth project's old login (NOUS: GH_REPO_OLD).
    def circleci_name():
        if scenario == "CircleCI names the old login":
            return F.GH_REPO_OLD
        if scenario == "CircleCI names another owner":
            return "someone-else/" + F.GH_REPO.split("/")[1]
        if scenario == "CircleCI names a look-alike login":   # `ſ` (U+017F) casefolds to `s`
            owner, name = F.GH_REPO.split("/")
            return owner.replace("s", "\u017f") + "/" + name
        return github_name()
    workflow = "1b1de939-d219-41bc-b164-5e93750315d6"
    url = f"https://app.circleci.com/workflow/{workflow}"
    download = "https://dl.circleci.com/private/output/checkout-evidence.json"
    app_id = 18001
    run = {
        "name": "linux", "id": 20, "head_sha": head, "status": "completed",
        "conclusion": "success", "app": {"id": app_id}, "details_url": url,
        "started_at": "2026-12-06T10:00:00Z",
    }
    if scenario == "mismatched issuer":
        run["app"] = {"id": 99}
    runs = [run]
    if scenario == "newer queued":
        runs.append({**run, "id": 21, "status": "queued", "conclusion": None, "started_at": None})
    if scenario == "newer failed":
        runs.append({**run, "id": 21, "conclusion": "failure"})
    if scenario == "older late start":
        runs.append({**run, "id": 19, "conclusion": "failure", "started_at": "2026-12-06T10:01:00Z"})
    if scenario.startswith("approved"):
        make_job(jobs, "linked", pr=(78 if "different PR" in scenario else 77), branch="topic",
                 base_sha=("d" * 40 if "stale base" in scenario else base),
                 decision={"verdict": "APPROVE", "head": head}, pr_review=head)

    pr_reads = []
    check_reads = []

    def github(*args, **kwargs):
        path = args[1].split(f"repos/{F.GH_REPO}/", 1)[1]
        if path == "pulls/77":
            pr_reads.append(path)
            current_base = "d" * 40 if scenario == "moved during lookup" and len(pr_reads) > 1 else base
            return {
                "state": "open",
                "head": {"repo": {"full_name": github_name()}, "sha": head, "ref": "topic"},
                "base": {"repo": {"full_name": github_name()}, "sha": current_base, "ref": "main"},
            }, None
        if path.startswith(f"commits/{head}/check-runs?"):
            check_reads.append(path)
            returned_runs = runs
            if scenario == "rerun queued during lookup" and len(check_reads) > 1:
                returned_runs = [*runs, {**run, "id": 21, "status": "queued", "started_at": None}]
            return {"check_runs": returned_runs, "total_count": len(returned_runs)}, None
        assert path == f"git/commits/{head}"
        return {"tree": {"sha": tree}}, None

    def circle(url, token, timeout):
        assert token == "fixture" and timeout > 0
        if url.endswith(f"/workflow/{workflow}/job"):
            items = [
                {"name": "packaging-python39", "status": "success"},
                {"name": F.CIRCLECI_JOB, "status": "success", "job_number": 12,
                 "project_slug": f"gh/{circleci_name()}"},
            ]
            status = {"payload skipped": "not_run", "payload failed": "failed"}.get(scenario, "success")
            if scenario != "payload missing":
                items.append({"name": "factory-payload-linux", "status": status})
            if scenario == "payload duplicated":
                items.append({"name": "factory-payload-linux", "status": "success"})
            return {"items": items}
        if url.endswith("/12/artifacts"):
            return {"items": [{"path": "checkout-evidence.json", "url": download}]}
        assert url == download
        return {
            "schema": 1, "repository": circleci_name(), "head_sha": head, "tree_sha": tree,
            "base_sha": ("d" * 40 if scenario == "base moved" else base),
            "base_ref": ("develop" if scenario == "wrong base ref" else "main"),
            "workflow_id": ("wrong" if scenario == "wrong workflow" else workflow),
            "branch": ("different-topic" if scenario == "wrong branch" else "topic"),
            "job_number": "12", "macos_required": True,
        }

    monkeypatch.setattr(F, "BASE_BRANCH", "main")
    monkeypatch.setattr(F, "_gh_json", github)
    monkeypatch.setattr(F, "circleci_json", circle)
    observed = []
    monkeypatch.setattr(F, "timing_event", lambda *args, **kwargs: observed.append((args, kwargs)))
    if scenario == "Linear unavailable":
        def linear_unavailable():
            raise F.StoreError("Linear failed")
        monkeypatch.setattr(F.STORE, "list", linear_unavailable)
    if scenario == "missing token":
        monkeypatch.delenv("FACTORY_CIRCLECI_TOKEN", raising=False)
    else:
        monkeypatch.setenv("FACTORY_CIRCLECI_TOKEN", "fixture")
    report = F.circleci_report("77", app_id, record_timing=scenario.startswith("approved"))
    assert report["verdict"] == verdict, report
    assert (report["repository"], report["pr"], report["head_sha"], report["base_sha"]) == (
        F.GH_REPO, "77", head, base)
    if verdict == "fresh":
        assert report["tree_sha"] == tree and report["macos_required"]
        expected = {"approved same revision": "matched", "approved stale base": "mismatched",
                    "Linear unavailable": "unknown"}
        assert report["review_revision"] == expected.get(scenario, "unrecorded")
    if scenario in ("approved same revision", "approved stale base"):
        assert [(args[0], kwargs["head_sha"]) for args, kwargs in observed] == [("ci-completed", head)]
    else:
        assert not observed


def test_attempt_metrics_pair_retries_and_keep_private_job_fields_local(jobs, monkeypatch):
    key = F.PAR_LOG.with_name("attempt-metrics.key")
    log = key.with_name("attempt-metrics.jsonl")
    key.write_bytes(b"k" * 32)
    key.chmod(0o600)
    job = make_job(jobs, "private-job-value", request="Private Linear title", branch="private-branch",
                   worktree="/Users/private/worktree", lease_generation=1)
    first, second = "a" * 40, "b" * 40
    F.timing_event("eligible", job, admitted_from=0, at=100)
    F.timing_event("claimed", job, admitted_from=0, at=105)
    F.timing_event("build-completed", job, head_sha=first, at=110)
    F.timing_event("build-completed", job, head_sha=first, at=111)
    F.timing_event("owner-escalated", job, at=112)
    # The first build has no CI sample. A handover takes the next generation.
    job["lease_generation"] = 3
    F.timing_event("eligible", job, admitted_from=2, at=120)
    F.timing_event("claimed", job, admitted_from=2, at=129)
    F.timing_event("build-completed", job, head_sha=second, at=135)
    job["lease_generation"] = 4  # parking the PR clears the lease
    F.timing_event("ci-completed", job, head_sha=second, at=145)
    F.timing_event("ci-completed", job, head_sha="c" * 40, at=149)
    with log.open("a") as stream:
        stream.write('{"kind":"eligible","at":17}\n')

    report = F.timing_stats()
    assert report["duplicates"] == 1 and report["bad"] == 1
    group, = report["groups"]
    assert (group["claimed_jobs"], group["attempts"], group["retries"], group["escalations"]) == (1, 2, 1, 1)
    assert group["owner_intervention_rate"] == 1
    assert group["eligible_to_claim"] == {
        "complete": 2, "incomplete": 0, "p50_seconds": 5, "p90_seconds": 9}
    assert group["claimed_to_build"] == {
        "complete": 2, "incomplete": 0, "p50_seconds": 5, "p90_seconds": 6}
    assert group["build_to_ci_observed"] == {
        "complete": 1, "incomplete": 2, "p50_seconds": 10, "p90_seconds": 10}
    assert group["ci_unattributed"] == 1
    content = log.read_text()
    assert not any(raw in content for raw in (job["id"], job["branch"], job["worktree"], job["request"], first, second))
    assert log.stat().st_mode & 0o777 == 0o600

    monkeypatch.setattr(F, "host", lambda: "different-private-clock")
    F.timing_event("eligible", job, admitted_from=4, at=150)
    groups = F.timing_stats()["groups"]
    other, = [r for r in groups if r["clock"] != group["clock"]]
    assert other["eligible_to_claim"] == {"complete": 0, "incomplete": 1}
    assert "different-private-clock" not in log.read_text()
    # GOO-887: make the folder before READ_ONLY is set. An in-process
    # `--read-only` test earlier in the run (test_next.py) leaves the helper's
    # audit hook installed, and with READ_ONLY set it refuses the mkdir.
    isolated = jobs.parent / "isolated-eval"
    isolated.mkdir()
    monkeypatch.setattr(F, "READ_ONLY", True)
    previous = log.read_bytes()
    F.timing_event("claimed", job, admitted_from=4, at=151)
    assert log.read_bytes() == previous
    monkeypatch.setattr(F, "FACTORY", isolated)
    monkeypatch.setattr(F, "READ_ONLY", False)
    assert F.timing_key() is None
    F.timing_event("owner-escalated", job, at=152)
    assert log.read_bytes() == previous and not list(isolated.iterdir())


@pytest.mark.parametrize("entry_point", ["claim", "active"])
def test_attempt_metrics_claim_logs_confirmed_new_writer_once(jobs, monkeypatch, entry_point):
    key = F.PAR_LOG.with_name("attempt-metrics.key")
    key.write_bytes(b"k" * 32)
    key.chmod(0o600)
    set_par_mode(ON)
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "writer-a")
    make_job(jobs, "waiting", lease_generation=1)
    monkeypatch.setattr(F, "admit", lambda *args, **kwargs: (True, ""))
    for _ in range(2):
        if entry_point == "claim":
            F.cmd_claim("waiting")
        else:
            assert call(F.cmd_active, []) == 0
    rows, bad = F.timing_rows()
    assert bad == 0 and [row["kind"] for row in rows] == ["eligible", "claimed"]
    assert rows[0]["admission"] == rows[1]["admission"]
    assert F.STORE.docs["waiting"]["lease_generation"] == 2


def test_attempt_metrics_slot_and_wake_share_an_admission_episode(jobs, tmp_path, monkeypatch):
    key = F.PAR_LOG.with_name("attempt-metrics.key")
    key.write_bytes(b"k" * 32)
    key.chmod(0o600)
    wake_job(jobs, tmp_path, monkeypatch)
    F.STORE.docs["j"]["lease_generation"] = 2
    on_env(monkeypatch)
    assert call(F.cmd_slot, []) == 0
    assert call(F.cmd_wake, "j") == 0
    rows, bad = F.timing_rows()
    assert not bad and [r["kind"] for r in rows] == ["eligible", "eligible", "claimed"]
    assert len({r["admission"] for r in rows}) == 1
    assert F.STORE.docs["j"]["lease_generation"] == 3


def test_attempt_metrics_init_pairs_generation_zero_with_the_first_lease(jobs, tmp_path, monkeypatch, capsys):
    key = F.PAR_LOG.with_name("attempt-metrics.key")
    key.write_bytes(b"k" * 32)
    key.chmod(0o600)
    init_env(monkeypatch, tmp_path)
    original_feature = F.feature
    monkeypatch.setattr(F, "feature", lambda name: name == "draft_recovery" or original_feature(name))
    on_env(monkeypatch)
    assert call(F.cmd_init, ["fix", "it"]) == 0
    data = json.loads(capsys.readouterr().out)
    rows, bad = F.timing_rows()
    assert not bad and [r["kind"] for r in rows] == ["claimed", "eligible"]
    assert len({r["admission"] for r in rows}) == 1
    assert F.STORE.docs[data["id"]]["lease_generation"] == 1


def test_ci_refresh_queue_and_busy_rules(jobs, monkeypatch, capsys):
    """V12: an older approved PR held for running or unknown CI does not go
    first (only stale CI is re-tested). V13: a refresh on a job that is no
    longer pr-open blocks no one. Minor 1: a refresh whose close was never
    seen blocks the others for CI_REFRESH_GRACE only; one seen closed for
    CI_REFRESH_BUSY."""
    refresh_job(jobs)
    make_job(jobs, "k", phase="pr-open", pr=5, decision={"verdict": "APPROVE"})
    g = FakeGH()
    commit(g, "d" * 40, T_RUN_EPOCH + 60)
    monkeypatch.setattr(F, "gh", g)
    monkeypatch.setattr(F, "CI_REOPEN_PAUSE", 0)
    set_ci_mode("on")
    t = int(time.time())
    for verdict in ("running", "unknown"):
        Path(F.CI_STALE_LOG).write_text(json.dumps({"at": t - 60, "kind": "hold", "pr": "5",
                                                    "verdict": verdict}) + "\n")
        assert F._ci_stale_prs(t) == set(), verdict
    assert call(F.cmd_ci_refresh, "7") == 0
    assert capsys.readouterr().out.startswith("CI-REFRESH: OK")
    F.STORE.docs["j"].pop("ci_refresh")
    g.pr["state"] = "OPEN"
    F.STORE.docs["k"].update(phase="merged", ci_refresh={"at": t - 60, "tip": "x", "closed": True,
                                                          "reopened": True})
    assert call(F.cmd_ci_refresh, "7") == 0, capsys.readouterr().out
    capsys.readouterr()
    F.STORE.docs["j"].pop("ci_refresh")
    cases = (({"at": t - F.CI_REFRESH_GRACE - 30, "reopened": False}, False),   # never seen closed, old
             ({"at": t - 60, "reopened": False}, True),                         # in flight
             ({"at": t - F.CI_REFRESH_GRACE - 30, "closed": True, "reopened": False}, True),
             ({"at": t - F.CI_REFRESH_GRACE - 30, "reopened": True}, True),
             ({"at": t - F.CI_REFRESH_BUSY - 30, "closed": True, "reopened": True}, False))
    for r, busy in cases:
        F.STORE.docs["k"].update(phase="pr-open", ci_refresh=dict(r, tip="x"))
        assert bool(F._ci_refreshing(F.all_jobs(), "j", t)) is busy, r


def test_a_refresh_that_never_closed_the_pr_is_not_counted(jobs, monkeypatch, capsys):
    """Minor 1 (probe 1): Linear fails right after the ci_refresh write, so
    nothing was closed. The next call refreshes this tip again (it is not
    "refreshed already"), and the count of refreshes is not raised."""
    refresh_job(jobs)
    g = FakeGH()
    commit(g, "d" * 40, T_RUN_EPOCH + 60)
    monkeypatch.setattr(F, "gh", g)
    monkeypatch.setattr(F, "CI_REOPEN_PAUSE", 0)
    set_ci_mode("on")
    real = F.all_jobs
    n = [0]

    def linear_dies():
        n[0] += 1
        if n[0] == 2:
            F.die("Linear unreachable", 4)
        return real()
    monkeypatch.setattr(F, "all_jobs", linear_dies)
    assert call(F.cmd_ci_refresh, "7") == 4
    capsys.readouterr()
    r = F.STORE.docs["j"]["ci_refresh"]
    assert r["reopened"] is False and not r.get("closed") and g.pr["state"] == "OPEN"
    monkeypatch.setattr(F, "all_jobs", real)
    assert call(F.cmd_ci_refresh, "7") == 0
    assert capsys.readouterr().out.startswith("CI-REFRESH: OK")
    r = F.STORE.docs["j"]["ci_refresh"]
    assert r["n"] == 1 and r["closed"] is True and r["reopened"] is True


def test_a_close_whose_result_cannot_be_read_never_reopens(jobs, monkeypatch, capsys):
    """Minor 1 (probe 2), V15: the close did not take and its read-back
    fails twice: exit 2 with the state kept and no reopen of an open PR
    (no `OK`). The next call sees the PR open and refreshes it; the
    unseen close is not counted."""
    refresh_job(jobs)
    g = FakeGH()
    commit(g, "d" * 40, T_RUN_EPOCH + 60)
    g.close_takes = False
    monkeypatch.setattr(F, "CI_REOPEN_PAUSE", 0)
    set_ci_mode("on")
    after_close, armed = [0], [True]

    def flaky(*a, **kw):
        if a[:2] == ("pr", "close") and armed[0]:
            after_close[0], armed[0] = 2, False
        elif a[:2] == ("pr", "view") and after_close[0]:
            after_close[0] -= 1
            return subprocess.CompletedProcess(a, 1, "", "HTTP 502")
        return g(*a, **kw)
    monkeypatch.setattr(F, "gh", flaky)
    assert call(F.cmd_ci_refresh, "7") == 2
    out = capsys.readouterr().out
    assert "CI-REFRESH: FAILED" in out and "could not be read" in out and "OK" not in out, out
    assert not [a for a, _ in g.calls if a[:2] == ("pr", "reopen")]
    r = F.STORE.docs["j"]["ci_refresh"]
    assert r["reopened"] is False and not r.get("closed")
    assert [x["result"] for x in ci_rows() if x["kind"] == "refresh"] == ["close-unknown"]
    g.close_takes = True
    assert call(F.cmd_ci_refresh, "7") == 0
    assert capsys.readouterr().out.startswith("CI-REFRESH: OK")
    assert F.STORE.docs["j"]["ci_refresh"]["n"] == 1


def test_ci_refresh_and_gc_survive_a_gh_timeout(jobs, monkeypatch, capsys):
    """V54, V55: a TimeoutExpired from the close is caught (the read-back
    decides: still open, nothing changed, exit 2); one from a gh read is
    `GitHub unreachable` (exit 5) in ci-refresh, and `closedAt unread`
    (job kept) in gc. Never exit 6."""
    refresh_job(jobs)
    g = FakeGH()
    commit(g, "d" * 40, T_RUN_EPOCH + 60)
    monkeypatch.setattr(F, "CI_REOPEN_PAUSE", 0)
    monkeypatch.setattr(F, "WORKTREES", Path(F.FACTORY) / "wt")
    set_ci_mode("on")
    slow = set()

    def timing_out(*a, timeout=None, **kw):
        if a[:2] in slow or (a[:2] == ("pr", "view") and "view-closedAt" in slow and a[-1] == "state,closedAt"):
            g.calls.append((a, timeout))
            raise subprocess.TimeoutExpired(["gh", *a], timeout or 0)
        return g(*a, timeout=timeout, **kw)
    monkeypatch.setattr(F, "gh", timing_out)
    slow.add(("pr", "close"))
    assert call(F.cmd_ci_refresh, "7") == 2
    assert "did not take; nothing changed" in capsys.readouterr().out
    assert "ci_refresh" not in F.STORE.docs["j"]
    slow.clear()
    slow.add(("pr", "view"))
    assert call(F.cmd_ci_refresh, "7") == 5
    assert "GitHub unreachable" in capsys.readouterr().err
    slow.clear()
    at = int(time.time())
    F.STORE.docs["j"]["ci_refresh"] = {"at": at, "reopened": False, "tip": "d" * 40, "head": HEAD, "n": 1,
                                       "closed": True}
    g.pr.update(state="CLOSED", closedAt=iso(at + 2))
    slow.add("view-closedAt")
    assert call(F.cmd_gc, True) == 0
    assert "closedAt unread" in capsys.readouterr().out and F.STORE.docs["j"]["phase"] == "pr-open"


def test_gc_keeps_a_job_whose_pr_reads_open_on_the_second_read(jobs, monkeypatch, capsys):
    """V18: gc's state read says CLOSED, its closedAt read (a moment later)
    says OPEN again (the reopen landed meanwhile): the job is kept and
    nothing is reopened."""
    at = int(time.time())
    refresh_job(jobs, ci_refresh={"at": at, "reopened": False, "tip": "d" * 40, "head": HEAD, "n": 1,
                                  "closed": True})
    monkeypatch.setattr(F, "WORKTREES", Path(F.FACTORY) / "wt")
    calls = []

    def gh(*a, **kw):
        calls.append(a)
        state = "CLOSED" if a[-1] == "state" else "OPEN"
        return subprocess.CompletedProcess(a, 0, json.dumps({"state": state, "closedAt": iso(at + 2)}), "")
    monkeypatch.setattr(F, "gh", gh)
    assert call(F.cmd_gc, True) == 0
    assert "PR #7 is OPEN again -> kept" in capsys.readouterr().out
    assert F.STORE.docs["j"]["phase"] == "pr-open" and not [a for a in calls if a[:2] == ("pr", "reopen")]


def test_unmerged_reads_a_merged_pr_as_merged_whatever_the_refresh_says(jobs, monkeypatch):
    """V20: only a CLOSED PR with a pending refresh reads as open."""
    make_job(jobs, "j", phase="pr-open", pr=7, ci_refresh={"at": int(time.time()), "reopened": False})
    monkeypatch.setattr(F, "gh", lambda *a, **k: subprocess.CompletedProcess(
        a, 0, json.dumps({"state": "MERGED"}), ""))
    assert F.unmerged(F.load("j"), {}) is False


def test_gc_ends_a_pending_refresh_when_it_closes_the_job(jobs, monkeypatch, capsys):
    """Minor 4: a pending refresh whose PR was closed later by hand (or
    merged): gc closes the job as today and marks the refresh ended, so no
    reader (unmerged, the review loop's closed row) takes the PR as open."""
    at = int(time.time()) - 3600
    refresh_job(jobs, ci_refresh={"at": at, "reopened": False, "tip": "d" * 40, "head": HEAD, "n": 1})
    g = FakeGH()
    g.pr.update(state="CLOSED", closedAt=iso(at + F.CI_REFRESH_GRACE + 60))
    monkeypatch.setattr(F, "gh", g)
    monkeypatch.setattr(F, "WORKTREES", Path(F.FACTORY) / "wt")
    assert call(F.cmd_gc, False) == 0                          # a dry run writes nothing
    capsys.readouterr()
    assert "ended" not in F.STORE.docs["j"]["ci_refresh"]
    assert call(F.cmd_gc, True) == 0
    capsys.readouterr()
    d = F.STORE.docs["j"]
    assert d["phase"] == "closed" and d["ci_refresh"]["ended"] == "closed"
    assert F.ci_refresh_pending(d) is False
    d.update(phase="pr-open")
    assert F.unmerged(F.load("j"), {}) is False


def test_shadow_files_claims_nothing_on_a_git_error(jobs, monkeypatch, tmp_path, capsys):
    """V61 (spec 3.2, shadow): git failing (`check_error`) is no claim:
    exit 0, no claimed_at, the claim row says written false."""
    s5_env(monkeypatch)
    usage_file()
    files_job(jobs, monkeypatch, tmp_path, FILES_SPEC)
    norepo = tmp_path / "norepo"
    norepo.mkdir()
    monkeypatch.setattr(F, "REPO", norepo)
    set_par_mode("shadow")
    assert call(F.cmd_files, "j") == 0
    out = json.loads(capsys.readouterr().out)
    assert out["check_error"] and out["problems"] == [] and out["claimed_at"] is None
    assert "claimed_at" not in (F.STORE.docs["j"].get("files") or {})
    (claim,) = [r for r in log_rows(every=True) if r["kind"] == "claim"]
    assert claim["written"] is False


def test_shadow_files_logs_soft_file_relations_only(jobs, monkeypatch, tmp_path, capsys):
    """V62: a would row per hard relation and per soft `file` relation;
    a soft relation of another kind is not logged."""
    s5_env(monkeypatch)
    usage_file()
    files_job(jobs, monkeypatch, tmp_path, FILES_SPEC)
    monkeypatch.setattr(F, "relations", lambda *a, **k: [
        {"job": "h", "strength": "hard", "kind": "file", "paths": ["a.py"]},
        {"job": "s", "strength": "soft", "kind": "file", "paths": ["b.py"]},
        {"job": "w", "strength": "soft", "kind": "wide", "paths": ["c.py"]}])
    set_par_mode("shadow")
    assert call(F.cmd_files, "j") == 0
    capsys.readouterr()
    assert [r["on"] for r in log_rows(every=True) if r["kind"] == "would" and not r.get("as_if")] == ["h", "s"]


def test_shadow_measurement_edges(jobs, monkeypatch):
    """V33 the invariant gates `new` only while a job runs here; V34 the
    usage retry is clamped to 60..3600 s; V40 the as-if job has a files
    object; V41 two UI jobs overlap on one Mac only; V42 the invariant
    reads the spec lists, not the real sets; V44 a session id that is not
    a plain name reads no file."""
    s5_env(monkeypatch, gb=25)
    usage_file()
    monkeypatch.setattr(F, "PAR_GLOBAL_MAX", 3)
    running_job(jobs, "a", ["x.py"], home="mbp", lease=live(host="mbp"))
    running_job(jobs, "b", ["x.py"], home="mbp", lease=live("o2", host="mbp"))
    assert F.invariant(F.all_jobs())
    assert F.slot_answer(F.all_jobs(), 2, SID)["new"] is True             # nothing runs here
    F.STORE.docs.pop("a")
    F.STORE.docs.pop("b")
    ui = ["frontend/src/components/chat/A.tsx"], ["frontend/src/components/chat/B.tsx"]
    running_job(jobs, "c", ui[0], lease=live(SID))
    running_job(jobs, "d", ui[1], home="mbp", lease=live(host="mbp"))
    assert F.invariant(F.all_jobs()) == []                               # UI on two Macs
    F.STORE.docs["d"].update(home=F.host(), lease=live("o3"))
    assert [i["why"] for i in F.invariant(F.all_jobs())] == ["ui"]
    F.STORE.docs.pop("c")
    F.STORE.docs.pop("d")
    running_job(jobs, "e", ["x.py"], lease=live(SID))
    running_job(jobs, "f", ["y.py"], lease=live("o4"))
    F.STORE.docs["f"]["files"]["actual"] = ["x.py"]
    assert F.invariant(F.all_jobs()) == []                               # the spec lists only
    me = {"id": "j"}
    here = F.host()
    js = [{"id": "p", "home": here, "updated_at": 5, "files": {"actual": ["x"]}},
          {"id": "q", "home": here, "updated_at": 9}, {"id": "r", "home": here, "updated_at": 9, "files": {}}]
    assert F._prev_job(me, js)["id"] == "p"
    (Path(F.FACTORY) / "x.json").write_text(json.dumps({"seen_at": int(time.time()), "rate_limits": {
        "five_hour": {"used_percentage": 1, "resets_at": int(time.time()) + 900}}}))
    assert "no usage reading" in F.par_usage(sid="../x")["why"]
    t = time.time()
    monkeypatch.setattr(F, "admit", lambda *a, **k: (False, "usage: over"))
    monkeypatch.setattr(F, "invariant", lambda *a, **k: [])
    for wake, want in ((t + 50_000, 3600), (t + 5, 60), (t + 900, 900)):
        monkeypatch.setattr(F, "par_usage", lambda sid=None, w=wake: {"wake_at": w, "ok": False})
        got = F.slot_answer([], 2, SID, t)["retry_s"]
        assert abs(got - want) <= 1, (wake, got)


def test_shadow_files_skips_the_claim_on_a_busy_lock(jobs, monkeypatch, tmp_path, capsys):
    """Minor 5: mode off never exits in F files; shadow must not either. A
    busy parallel.lock skips the claim: exit 0, nothing claimed, the lease
    saved, a lock-busy row (where files-shadow) and a claim row with
    lock_busy."""
    s5_env(monkeypatch)
    files_job(jobs, monkeypatch, tmp_path, FILES_SPEC)
    set_par_mode("shadow")
    monkeypatch.setattr(F, "PAR_LOCK_WAIT", 0.2)
    h = hold(tmp_path, "par_lock")
    try:
        assert call(F.cmd_files, "j") == 0
    finally:
        let_go(h)
    out = json.loads(capsys.readouterr().out)
    assert out["claimed_at"] is None and out["lock_busy"] is True
    assert "files" not in F.STORE.docs["j"] and F.STORE.docs["j"]["lease"]["session"] == SID
    rows = log_rows(every=True)
    assert any(r["kind"] == "lock-busy" and r.get("where") == "files-shadow" for r in rows)
    (claim,) = [r for r in rows if r["kind"] == "claim"]
    assert claim["written"] is False and claim["lock_busy"] is True


def test_a_mode_file_that_says_on_reads_as_shadow_in_this_build(jobs, monkeypatch, tmp_path, capsys):
    """Minor 2 (D-c R1): while PAR_ON_READY is False, a mode file that says
    `on` (by hand, or left by a later build) reads as shadow, and doctor
    says so. `F parallel on` is `not in this build`, exit 2. (Build step 5
    alone; build step 6 sets PAR_ON_READY True.)"""
    monkeypatch.setattr(F, "PAR_ON_READY", False)
    set_par_mode(ON)
    assert F.par_mode() == ("shadow", 1, None)
    doctor_setup(monkeypatch, tmp_path)
    code, out = run_doctor(capsys)
    assert code == 0 and out["parallel"]["mode"] == "shadow"
    assert "parallel.mode says on: this build reads it as shadow (mode on comes with build step 6)" \
        in out["parallel"]["warnings"]
    monkeypatch.setattr(F, "PAR_ON_READY", True)
    assert F.par_mode() == ("on", 2, "2026-11-26")


def test_ci_skip_tokens_are_refused_in_ci_stale_on(jobs, tmp_path, monkeypatch, capsys):
    """Minor 3 (D-d, changes in order, bullet 3): a CI-skip token in a
    commit message or in pr-body.md would leave the PR with no
    pull_request run (freshness unknown for good). Mode on refuses it,
    shadow logs one `skip-token` row and passes, off is today's."""
    for text in ("fix: a [skip ci]", "fix: a [CI SKIP]", "x [no ci]", "[skip actions] x", "x [actions skip]",
                 "body\n\nskip-checks: true\n", "body\nSkip-Checks:true"):
        assert F.CI_SKIP_TOKEN.search(text), text
    for text in ("fix: skip ci in docs", "fix: [skip] ci", "skip-checks: false", "noskip-checks: true"):
        assert not F.CI_SKIP_TOKEN.search(text), text
    s5_env(monkeypatch)
    wt = commit_job(jobs, tmp_path, monkeypatch)
    _write(wt, "a.py")
    set_ci_mode("on")
    assert call(F.cmd_commit, "j", ["-m", "fix: a [skip ci]"]) == 1
    out = capsys.readouterr().out
    assert "COMMIT: REFUSED" in out and "CI-skip token `[skip ci]`" in out, out
    (row,) = [r for r in ci_rows() if r["kind"] == "skip-token"]
    assert row["refused"] is True and row["where"] == "the commit message"
    set_ci_mode("shadow")
    assert call(F.cmd_commit, "j", ["-m", "fix: a [skip ci]"]) == 0
    capsys.readouterr()
    assert [r["refused"] for r in ci_rows() if r["kind"] == "skip-token"] == [True, False]
    (jobs / "j" / "pr-body.md").write_text("A change.\n\n[skip ci]\n")
    assert not [p for p in F.scan_pr_body("j") if "CI-skip" in p]
    set_ci_mode("on")
    assert [p for p in F.scan_pr_body("j") if "CI-skip" in p] == [
        "pr-body.md holds the CI-skip token `[skip ci]`: GitHub would run no CI for it; remove it"]
    set_ci_mode(None)
    n = len(ci_rows())
    assert not [p for p in F.scan_pr_body("j") if "CI-skip" in p] and len(ci_rows()) == n
    _write(wt, "b.py")
    assert call(F.cmd_commit, "j", ["-m", "fix: b [skip ci]"]) == 0
    capsys.readouterr()
    assert len(ci_rows()) == n


# ------------------------------------------------------------------------------
# The second independent review of the Step 4 fix round (parallel-minors-d.md):
# N1 (major) and n1 to n9. Each test fails on the helper before its fix, or
# kills the reviewer's mutant.

@pytest.mark.parametrize("drift,key,want", [
    ("backend/alembic/versions/0002_x.py", "single", []),
    ("package.json", "single", []),
    ("frontend/src/components/X.tsx", "ui", False),
], ids=["migration", "node-deps", "ui"])
def test_a_reverted_drift_file_takes_its_class_out_of_the_claim(jobs, tmp_path, monkeypatch, capsys,
                                                               drift, key, want):
    """N1: the stored classes and the UI flag are the classes of the list
    plus the real set as it is now. A drift file that a later commit
    removes again takes its class out of the claim, so no phantom
    migration class stays hard against every unmerged job."""
    wt = commit_job(jobs, tmp_path, monkeypatch, CLAIMED)
    set_par_mode("shadow")
    _write(wt, "a.py", drift)
    assert call(F.cmd_commit, "j", ["-m", "feat: a"]) == 0
    assert F.STORE.docs["j"]["files"][key] not in ([], False)
    sh("git", "rm", "-q", drift, cwd=wt)
    assert call(F.cmd_commit, "j", ["-m", "revert the drift"]) == 0
    f = F.STORE.docs["j"]["files"]
    assert f["actual"] == ["a.py"] and f["drift"] == [] and f[key] == want, f
    assert F.claim_of(F.load("j"), {})[key] == want
    if key == "single" and drift.startswith("backend/alembic"):
        make_job(jobs, "k", phase="spec", files={**CLAIMED, "predicted": ["backend/alembic/versions/0003_k.py"],
                                                  "single": ["alembic"]})
        mine = F._claim(["backend/alembic/versions/0003_k.py"], "claim")
        assert F.relation(mine, F.load("j"), F.claim_of(F.load("j"), {}), "claim") is None


def test_a_drift_class_held_by_the_last_real_set_is_not_late_again(jobs, tmp_path, monkeypatch, capsys):
    """N1 keeps M2: a class that the previous real set already had (not
    only the stored one) is not a new late overlap at the next commit."""
    wt = commit_job(jobs, tmp_path, monkeypatch, CLAIMED)
    make_job(jobs, "h", phase="build", lease=_lease(),
             files={**CLAIMED, "predicted": ["frontend/package.json"], "single": ["node-deps"]})
    set_par_mode("shadow")
    _write(wt, "package.json")
    assert call(F.cmd_commit, "j", ["-m", "feat: a"]) == 0
    _write(wt, "pnpm-workspace.yaml")
    assert call(F.cmd_commit, "j", ["-m", "feat: b"]) == 0
    assert [r["job"] for r in F.STORE.docs["j"]["overlaps"]] == ["h"]
    assert F.STORE.docs["j"]["files"]["single"] == ["node-deps"]


def test_a_dropped_claim_keeps_its_stored_classes_and_a_cut_set_too(jobs, tmp_path, monkeypatch, capsys):
    """N1: the stored classes are kept only when the lists are gone (the
    14 KB guard dropped them) or the stored real set was cut."""
    wt = commit_job(jobs, tmp_path, monkeypatch, {"spec_sha": "s" * 40, "exclusive": True, "single": ["alembic"],
                                                  "wide": ["ci"], "ui": True, "claimed_at": 1})
    set_par_mode("shadow")
    _write(wt, "a.py")
    assert call(F.cmd_commit, "j", ["-m", "feat: a"]) == 0
    f = F.STORE.docs["j"]["files"]
    assert (f["single"], f["wide"], f["ui"]) == (["alembic"], ["ci"], True)
    # A cut stored real set (PAR_MAX_PATHS paths): its stored classes are
    # part of the claim before this commit, so a drift file of such a class
    # is not late; what is stored now is the class of the whole new set.
    cut = [f"n{i:02}.py" for i in range(F.PAR_MAX_PATHS)]
    make_job(jobs, "h", phase="build", lease=_lease(),
             files={**CLAIMED, "predicted": ["backend/requirements-dev.txt"], "single": ["py-deps"]})
    make_job(jobs, "c", phase="build", files={**CLAIMED, "actual": cut, "single": ["py-deps"]})
    monkeypatch.setattr(F, "real_set", lambda w, dd=None: (cut[:5] + ["backend/requirements.txt"], "e" * 40))
    F.par_record_commit(F.load("c"), wt)
    fc = F.STORE.docs["c"]["files"]
    assert fc["single"] == ["py-deps"] and not F.STORE.docs["c"].get("overlaps"), fc


def test_pair_truth_spends_the_cap_on_the_newest_judged_pairs(jobs, tmp_path, monkeypatch):
    """n1: with more judged pairs than the cap, the pairs of the newest
    judged jobs are measured and the oldest are skipped."""
    wt = git_repo(tmp_path)
    monkeypatch.setattr(F, "REPO", wt)
    for i, text in ((0, "a\n"), (1, "b\n")):
        stats_branch(wt, f"factory/j0{i}", {f"own{i}.py": text})
        make_job(jobs, f"j0{i}", branch=f"factory/j0{i}", files={**CLAIMED, "predicted": [f"p{i}.py"]})
    for i, text in ((2, "one\n"), (3, "two\n")):
        stats_branch(wt, f"factory/j0{i}", {"shared.py": text})
        make_job(jobs, f"j0{i}", branch=f"factory/j0{i}", files={**CLAIMED, "predicted": [f"p{i}.py"]})
    monkeypatch.setattr(F, "PAR_STATS_PAIRS", 3)
    out = F.par_pairs(F.all_jobs())
    assert (out["pairs"], out["measured"], out["skipped"]["cap"]) == (6, 3, 3)
    assert (out["missed"], out["missed_pairs"]) == (1, [["j02", "j03"]])


def test_since_on_closes_a_wait_whose_wake_was_logged_in_shadow_or_never(jobs, tmp_path, monkeypatch, capsys):
    """n2: in since_on a wake row of any mode closes a wait of the window;
    a wait whose job no longer waits (its wake row missing, as in mode off)
    is closed, not counted open up to now. A job that still waits is
    open."""
    monkeypatch.setattr(F, "REPO", git_repo(tmp_path))
    day = _dt.date.today() - _dt.timedelta(days=2)
    t0 = _dt.datetime.combine(day, _dt.time()).timestamp()
    make_job(jobs, "a", phase="merged", updated_at=t0 + 120 + 36000)
    make_job(jobs, "b", phase="spec", updated_at=t0 + 7200)
    make_job(jobs, "c", phase="blocked", waits_on=[{"job": "x", "kind": "file", "paths": []}],
             waiting_since=t0 + 600)
    rows = [{"kind": "wait", "job": "a", "mode": "on", "why": "file", "at": t0 + 120},
            {"kind": "wake", "job": "a", "mode": "shadow", "at": t0 + 120 + 7200},
            {"kind": "wait", "job": "b", "mode": "on", "why": "file", "at": t0 + 3600},
            {"kind": "wait", "job": "c", "mode": "on", "why": "file", "at": t0 + 600}]
    Path(F.PAR_LOG).write_text("".join(json.dumps(r) + "\n" for r in rows))
    set_par_mode(f"on 2 {day.isoformat()}")
    p = _stats(capsys)
    for w in (p["waits"], p["since_on"]["waits"]):
        assert w["open"] == 1, w
        assert w["hours"]["n"] == 3 and w["hours"]["median"] == 2.0, w   # a 2 h (its wake), b 1 h, c open


def test_files_pathlike_reads_a_repo_folder_named_users_or_home_as_a_repo_path():
    """n3: the home test of a free-text token is anchored (REPO_HOME_PATH,
    or an absolute home path at its start): a listed
    `backend/app/api/Users/routes.py` named again in prose is free text,
    and `/Users/<x>/...` or `Users/<x>/...` is still a second path."""
    spec = ("## Files\n- `backend/app/api/Users/routes.py`\n"
            "- `backend/app/api/Users/models.py` (imported by `backend/app/api/Users/routes.py`)\n"
            "- `frontend/src/app/home/components/Hero.tsx`\n"
            "- `frontend/src/app/home/page.tsx` beside `frontend/src/app/home/components/Hero.tsx`\n")
    assert F.files_crowded(spec) == []
    for t in ("/Users/jane/x.py", "Users/jane/x.py", "/home/jane/x.py", "home/jane/x.py", "/Users/jane/notes",
              "/home/jane/notes"):
        assert F.files_pathlike(t, set()) is True, t
    assert F.files_pathlike("backend/app/api/Users/routes.py", {"backend/app/api/users/routes.py"}) is False


def test_a_refused_entry_that_leaves_the_repo_into_a_home_is_named_by_number():
    """n4: an entry refused for `..` or an empty segment that holds a home
    path anywhere is named by its number only."""
    bad = ["../../Users/jane/notes.md", "src/../../../home/jane/.ssh/id", "./../Users/jane/b",
           "a//Users/jane/x.py"]
    paths, probs = F.files_normalize(bad)
    assert paths == [] and len(probs) == 4
    assert all(p.startswith(f"entry {i}: ") for i, p in enumerate(probs, 1)), probs
    assert "jane" not in json.dumps(probs)
    assert F.files_normalize(["a/../b.py"])[1] == ["`a/../b.py`: `..` in the path"]


def test_beside_and_alone_take_the_newest_jobs_by_their_last_row(jobs):
    """n5: each group is the newest jobs of its pool, ranked by each job's
    last log row; the beside group too."""
    by_id = {j: {"id": j} for j in ("b1", "b2", "a1", "ax", "ay")}
    by_id["b2"]["kind"] = "DEFECT"
    rows = [{"kind": "slot", "job": "b1", "running": ["b1", "z"], "at": 10},
            {"kind": "slot", "job": "b2", "running": ["b2", "z"], "at": 100},
            {"kind": "claim", "job": "a1", "at": 50}]
    m = F._par_log_metrics(rows)
    m["beside"] = ["b1", "b2"]
    ba = F._beside_alone(m, by_id)
    assert ba["beside_ids"] == ["b2"] and ba["beside"]["defect"] == 1, ba
    by_id["ax"]["kind"] = "DEFECT"
    rows = [{"kind": "claim", "job": "ax", "at": 10}, {"kind": "claim", "job": "ay", "at": 100},
            {"kind": "claim", "job": "ax", "at": 200}, {"kind": "slot", "job": "b1", "running": ["b1", "z"],
                                                         "at": 5}]
    m = F._par_log_metrics(rows)
    m["beside"] = ["b1"]
    ba = F._beside_alone(m, by_id)
    assert ba["alone_ids"] == ["ax"] and ba["alone"]["defect"] == 1, ba


def test_free_text_scrub_after_a_comma_or_colon_and_keeps_dollar_and_tilde_forms(jobs):
    """n6: in free text an absolute path after `,` or `:` is replaced; a
    `/` after `$` and a `~` after `/` start none."""
    set_par_mode("shadow")
    F.par_log("record-error", job="j", why="x",
              text="fatal: a,/private/var/folders/q/secret.log b:/private/tmp/k.txt a$/b.py docs/~$r.docx")
    assert log_rows()[-1]["text"] == "fatal: a,<path> b:<path> a$/b.py docs/~$r.docx"


def test_recall_reads_a_closed_job(jobs, tmp_path, monkeypatch, capsys):
    """n7: a closed job's final real set counts for recall and over-claim."""
    monkeypatch.setattr(F, "REPO", git_repo(tmp_path))
    make_job(jobs, "c", phase="closed", files={**CLAIMED, "predicted": ["a.py"], "actual": ["a.py", "z.py"]})
    set_par_mode("shadow")
    p = _stats(capsys)
    assert (p["recall_pct"]["n"], p["recall_pct"]["median"], p["recall_pct"]["under_60"]) == (1, 50.0, 1)
    assert p["over_claim_pct"]["n"] == 1


def test_a_repo_root_file_named_home_is_a_repo_path(jobs, tmp_path, monkeypatch, capsys):
    """n8: `home/<x>/` needs its trailing `/`: a root file `home/index.ts`
    is a repo path, kept in files.actual, and the claim stays shared."""
    wt = commit_job(jobs, tmp_path, monkeypatch, CLAIMED)
    set_par_mode("shadow")
    head_sha = sh("git", "rev-parse", "HEAD", cwd=wt)
    monkeypatch.setattr(F, "real_set", lambda w, d=None: (["a.py", "home/index.ts"], head_sha))
    F.par_record_commit(F.load("j"), wt)
    f = F.STORE.docs["j"]["files"]
    assert f["actual"] == ["a.py", "home/index.ts"] and f["exclusive"] is False
    assert F.REPO_HOME_PATH.search("home/index.ts") is None


def test_files_pathlike_drops_an_anchor_suffix_on_its_own():
    """n9: a `#L` anchor suffix is dropped before the path test, also on a
    token that nothing else flags."""
    assert [F.files_pathlike(t, set()) for t in ("setup.py#L10", "Makefile#L3", "config.yaml#L2-L9")] == [
        True, True, True]
    assert F.files_crowded("## Files\n- `docs/x.md` see `setup.py#L10`\n") != []


# ------------------------------------------------------------------------------
# The third review of build step 5 (review-par5-3): minors 1 to 3 and the nits.

def test_ci_refresh_reopens_before_any_save_after_the_close(jobs, monkeypatch, capsys):
    """Step 5 review 3, minor 1: nothing is saved between the close and the
    reopen. Linear going away right after the close leaves the PR open
    (exit 4: the result is not saved, so the refresh stays pending and
    unmerged() reads the PR as open)."""
    refresh_job(jobs)
    g = FakeGH()
    commit(g, "d" * 40, T_RUN_EPOCH + 60)
    monkeypatch.setattr(F, "CI_REOPEN_PAUSE", 0)
    order = []

    def gh(*a, **kw):
        res = FakeGH.__call__(g, *a, **kw)
        if a[:2] == ("pr", "close"):
            order.append("close")
            F.STORE.offline = True
        if a[:2] == ("pr", "reopen"):
            order.append("reopen")
        return res
    monkeypatch.setattr(F, "gh", gh)
    set_ci_mode("on")
    assert call(F.cmd_ci_refresh, "7") == 4
    capsys.readouterr()
    assert order == ["close", "reopen"] and g.pr["state"] == "OPEN"
    F.STORE.offline = False
    r = F.STORE.docs["j"]["ci_refresh"]
    assert r["reopened"] is False and F.ci_refresh_pending(F.load("j"))


def test_ci_refresh_saves_closed_and_reopened_in_one_save(jobs, monkeypatch, capsys):
    """Step 5 review 3, minor 1: one save after the close holds both
    `closed` and `reopened`; when the reopen fails, `closed: true` alone
    (exit 2)."""
    refresh_job(jobs)
    g = FakeGH()
    commit(g, "d" * 40, T_RUN_EPOCH + 60)
    monkeypatch.setattr(F, "CI_REOPEN_PAUSE", 0)
    monkeypatch.setattr(F, "gh", g)
    writes = []
    real = F.STORE.write

    def write(doc):
        writes.append(json.loads(json.dumps(doc.get("ci_refresh"))))
        return real(doc)
    monkeypatch.setattr(F.STORE, "write", write)
    set_ci_mode("on")
    assert call(F.cmd_ci_refresh, "7") == 0
    capsys.readouterr()
    after = [w for w in writes if w and w.get("closed")]
    assert len(after) == 1 and after[0]["reopened"] is True, writes
    assert [w.get("closed") for w in writes if w].count(True) == 1
    # A new tip and a reopen that never takes: closed alone, exit 2.
    commit(g, "e" * 40, time.time() - 5)
    g.reopen_fails = 99
    writes.clear()
    assert call(F.cmd_ci_refresh, "7") == 2
    capsys.readouterr()
    r = F.STORE.docs["j"]["ci_refresh"]
    assert r["closed"] is True and r["reopened"] is False and g.pr["state"] == "CLOSED"


def test_holder_reads_share_one_github_budget_per_command(jobs, monkeypatch, capsys):
    """Step 5 review 3, minor 2: the GitHub reads of holders share one
    PAR_GH_BUDGET per command, and the first read that gets no answer
    marks GitHub down for the rest of it: six parked holders on the other
    Mac cost one timed-out read, not six. Their sets are unknown (the safe
    side: an unknown relation is hard at a gate)."""
    set_par_mode("shadow")
    make_job(jobs, "me", phase="spec", lease={"session": "sess-r3", "host": "mini", "beat": time.time(),
                                              "expires": time.time() + 3600, "since": time.time()})
    (Path(jobs) / "me" / "spec.md").write_text("# s\n\n## Files\n- `backend/x.py`\n")
    for i in range(6):
        make_job(jobs, f"away{i}", phase="escalated", home="mbp", pr=100 + i, branch=f"factory/away{i}")
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "sess-r3")
    calls = []

    def gh(*a, timeout=None, **kw):
        calls.append((a, timeout))
        raise subprocess.TimeoutExpired(a, timeout or 0)
    monkeypatch.setattr(F, "gh", gh)
    monkeypatch.setattr(F, "files_exist", lambda paths, base: (paths, [], None))
    monkeypatch.setattr(F, "_base_trees", lambda names, base: set())
    monkeypatch.setattr(F, "_branch_set", lambda d, cache: None)
    monkeypatch.setattr(F, "par_mem", lambda: {})
    monkeypatch.setattr(F, "free_gb", lambda: 100.0)
    assert call(F.cmd_files, "me") == 0
    out = json.loads(capsys.readouterr().out)
    reads = [c for c in calls if c[0][:2] == ("pr", "view")]
    assert len(reads) == 1 and reads[0][1] == F.PAR_GH_TIMEOUT, reads
    assert [(r["job"], r["strength"]) for r in out["relations"]] == [(f"away{i}", "unknown") for i in range(6)]


def test_holder_reads_stop_when_the_budget_is_spent(jobs, monkeypatch):
    """Minor 2: slow answers spend the budget; a read never waits longer
    than what is left, and none starts once it is spent."""
    clock = [0.0]
    monkeypatch.setattr(F, "PAR_CLOCK", lambda: clock[0])
    timeouts = []

    def gh(*a, timeout=None, **kw):
        timeouts.append(timeout)
        clock[0] += 15
        return subprocess.CompletedProcess(a, 0, json.dumps({"files": [{"path": "a.py"}]}), "")
    monkeypatch.setattr(F, "gh", gh)
    cache: dict = {}
    got = [F._gh_read("pr", "view", str(n), cache=cache) for n in range(5)]
    assert timeouts == [20, 20, 10] and got[3] is None and got[4] is None and cache["gh_down"] is True
    assert F._gh_read("pr", "view", "1") is not None        # no cache: one read, as before


def test_admit_a_second_job_needs_a_readable_disk_too(jobs, monkeypatch):
    """Review par5-3 W13 (moved from the reviewer's file): with a job
    running here, an unreadable disk refuses the second job (resume of a
    queued job), not only a new one."""
    now = time.time()
    make_job(jobs, "run", phase="build", home="mini",
             lease={"session": "other-sess", "host": "mini", "since": now, "beat": now, "expires": now + 3600},
             files={"claimed_at": int(now), "predicted": ["backend/a.py"], "implied": []})
    make_job(jobs, "q", phase="build", home="mini", lease=None,
             files={"claimed_at": int(now), "predicted": ["frontend/b.ts"], "implied": []})
    monkeypatch.setattr(F, "par_usage", lambda sid=None: {"ok": True, "why": "under", "wake_at": None,
                                                          "fresh": True, "five_hour": None,
                                                          "seven_day": 10.0, "limits": {}})
    monkeypatch.setattr(F, "free_gb", lambda: None)
    jobs_ = F.all_jobs()
    q = next(j for j in jobs_ if j["id"] == "q")
    ok, why = F.admit(q, jobs_, False, 2, "me", time.time(), {}, steps=2)
    assert not ok and why.startswith("disk:") and "second job" in why


def test_admit_waiting_cap_counts_only_this_macs_waiting_jobs(jobs, monkeypatch):
    """Review par5-3 W14 (moved, plan Q6): jobs waiting on the other Mac do
    not shut this Mac's second slot; this Mac's own waits do."""
    now = time.time()
    make_job(jobs, "run", phase="build", home="mini",
             lease={"session": "other-sess", "host": "mini", "since": now, "beat": now, "expires": now + 3600},
             files={"claimed_at": int(now), "predicted": ["backend/a.py"], "implied": []})
    for i in range(F.PAR_MAX_WAITING):
        make_job(jobs, f"w{i}", phase="blocked", home="mbp", waits_on=[{"job": "x", "kind": "file"}],
                 waiting_since=1)
    monkeypatch.setattr(F, "par_usage", lambda sid=None: {"ok": True, "why": "under", "wake_at": None,
                                                          "fresh": True, "five_hour": None,
                                                          "seven_day": 10.0, "limits": {}})
    monkeypatch.setattr(F, "free_gb", lambda: 100.0)
    ok, why = F.admit(None, F.all_jobs(), True, 2, "me", time.time(), {})
    assert ok, why
    for i in range(F.PAR_MAX_WAITING):
        make_job(jobs, f"h{i}", phase="blocked", home="mini", waits_on=[{"job": "x", "kind": "file"}],
                 waiting_since=1)
    ok, why = F.admit(None, F.all_jobs(), True, 2, "me", time.time(), {})
    assert not ok and why.startswith("waiting:")


def test_active_slot_reads_only_slot_k_and_ignores_other_arguments(jobs, monkeypatch, capsys):
    """Step 5 review 3, nit 1: `F active --slot 1 --json` is today's
    `F active` (extra arguments ignored, as today), and `--slot 2 --json`
    reads slot 2."""
    make_job(jobs, "a", phase="build")
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "sess-r3")
    set_par_mode(None)
    assert call(F.cmd_active, ["--json"]) == 0
    plain = json.loads(capsys.readouterr().out)
    assert call(F.cmd_active, ["--slot", "1", "--json"]) == 0
    again = json.loads(capsys.readouterr().out)
    assert {k: v for k, v in again.items() if k != "idle_s"} == {k: v for k, v in plain.items() if k != "idle_s"}
    a = call(F.cmd_active, ["--json", "--slot", "2"])
    out_a = capsys.readouterr().out
    assert call(F.cmd_active, ["--slot", "2", "--json"]) == a != 2
    assert capsys.readouterr().out.split('"idle_s"')[0] == out_a.split('"idle_s"')[0]
    assert call(F.cmd_active, ["--slot"]) == 2
    capsys.readouterr()


def test_a_rename_into_the_exempt_gitops_file_counts(jobs, monkeypatch):
    """Step 5 review 3, nit 3: a commit that renames a file into the exempt
    path changes the old path too, so it counts; a rename inside the exempt
    list stays exempt."""
    g = FakeGH()
    monkeypatch.setattr(F, "gh", g)
    commit(g, "r" * 40, T_RUN_EPOCH + 30, F.CI_STALE_EXEMPT[0])
    real = g.__call__

    def gh(*a, **kw):
        res = FakeGH.__call__(g, *a, **kw)
        if a[0] == "api" and a[1].endswith("/" + "r" * 40):
            body = json.loads(res.stdout)
            body["files"][0]["previous_filename"] = "backend/old.py"
            res = subprocess.CompletedProcess(a, 0, json.dumps(body), "")
        return res
    monkeypatch.setattr(F, "gh", gh)
    fr = F.ci_freshness("7", HEAD)
    assert fr["verdict"] == "stale" and fr["exempt"] == 0, fr
    monkeypatch.setattr(F, "gh", g)
    assert F.ci_freshness("7", HEAD)["verdict"] == "fresh"


def test_files_docstring_and_spec_name_the_shadow_exits():
    """Step 5 review 3, nit 2: the shadow exits are 0, 3 (another
    session's lease) and the store's 4 and 5; a busy lock exits 0."""
    assert "and the lock's 5" not in F.cmd_files.__doc__
    spec = doc_path("PARALLEL-SPEC.md").read_text()
    assert "the exit code is always 0" not in spec


# ==============================================================================
# Build step 6: mode on (PARALLEL-PLAN.md step 6; spec 4.4 to 4.6, 5.1, 5.4).
# Unless a test names a mode, it runs in mode on with 2 slots.

def on_env(monkeypatch, slots: int = 2, gb: float = 50.0, sid: str = SID) -> None:
    s5_env(monkeypatch, gb)
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", sid)
    usage_file(sid)
    set_par_mode(f"on {slots} 2026-11-26")


def queued_job(jobs: Path, jid: str, paths: list[str], **kw) -> dict:
    files = {**CLAIMED, "predicted": paths, "single": F.par_classes(paths)["single"],
             "wide": F.par_classes(paths)["wide"]}
    kw.setdefault("lease", None)
    kw.setdefault("phase", "build")
    return make_job(jobs, jid, files=files, **kw)


def test_on_ready_is_true_in_this_build(jobs):
    """Build step 6 sets PAR_ON_READY: `on` in the mode file is mode on."""
    assert "\nPAR_ON_READY = True\n" in helper_text()
    set_par_mode(ON)
    assert F.par_mode() == ("on", 2, "2026-11-26")


def test_only_four_commands_acquire_a_lease_in_mode_on(jobs, monkeypatch, capsys):
    """33 and spec 5.1: any other helper call on a free or stale lease
    exits 3 in mode on; `acquire` takes it; modes off and shadow take it as
    today; `mine` is refreshed."""
    on_env(monkeypatch)
    queued_job(jobs, "q", ["a.py"])
    d = F.load("q")
    assert call(F.take_lease, d) == 3
    assert "job q has no live lease: F claim q takes it when there is room" in capsys.readouterr().err
    stale = queued_job(jobs, "s", ["b.py"], lease={**live("gone"), "beat": 1, "expires": 2})
    assert call(F.take_lease, F.load("s")) == 3
    capsys.readouterr()
    F.take_lease(d, acquire=True)
    assert d["lease"]["session"] == SID
    F.take_lease(d)                                    # mine: refreshed, no exit
    for mode in (None, "off", "shadow"):
        set_par_mode(mode)
        e = F.load("q")
        F.take_lease(e)
        assert e["lease"]["session"] == SID
    assert stale


def test_owner_is_never_refused_by_a_lease_in_mode_on(jobs, monkeypatch, capsys):
    """The owner (no session id) holds no lease: `set` on a queued job works."""
    on_env(monkeypatch)
    queued_job(jobs, "q", ["a.py"])
    as_owner(monkeypatch)
    assert call(F.cmd_set, "q", ["max_rounds=4"]) == 0
    capsys.readouterr()
    assert F.STORE.docs["q"]["max_rounds"] == 4 and F.STORE.docs["q"]["lease"] is None


def test_set_on_a_free_lease_exits_3_in_mode_on(jobs, monkeypatch, capsys):
    on_env(monkeypatch)
    queued_job(jobs, "q", ["a.py"])
    rev = F.STORE.docs["q"]["rev"]
    assert call(F.cmd_set, "q", ["round=2"]) == 3
    assert "has no live lease" in capsys.readouterr().err and F.STORE.docs["q"]["rev"] == rev


def test_claim_admits_under_the_lock(jobs, monkeypatch, capsys):
    """35, 36, 38: F claim in mode on runs admit for a free or stale lease
    (exit 3 `no room to drive <job> now: <reason>`); a lease that is mine
    is never refused, also with --slots 0; another session's is exit 3."""
    on_env(monkeypatch, slots=1)
    running_job(jobs, "r", ["r.py"])
    queued_job(jobs, "q", ["a.py"])
    assert call(F.cmd_claim, "q") == 3
    assert "no room to drive q now: slot: 1 job(s) run on this Mac (r)" in capsys.readouterr().err
    assert F.STORE.docs["q"]["lease"] is None
    set_par_mode("on 2 2026-11-26")
    assert call(F.cmd_claim, "q") == 0
    assert json.loads(capsys.readouterr().out) == {"id": "q", "lease": "mine"}
    set_par_mode("on 0 2026-11-26")
    assert call(F.cmd_claim, "q") == 0                  # mine: no admit
    capsys.readouterr()
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "third")
    assert call(F.cmd_claim, "q") == 3
    capsys.readouterr()


def test_second_job_needs_disk_fresh_usage_and_strict_limits_at_claim(jobs, monkeypatch, capsys):
    """36: a second job is refused under 20 GB, without a fresh reading or
    over the strict limits; a first job needs none of them."""
    on_env(monkeypatch, gb=15)
    queued_job(jobs, "q", ["a.py"])
    usage_file(five=99)
    assert call(F.cmd_claim, "q") == 0                  # the first job
    capsys.readouterr()
    F.STORE.docs["q"]["lease"] = live()
    queued_job(jobs, "p", ["b.py"])
    assert call(F.cmd_claim, "p") == 3
    assert "a second job needs 20" in capsys.readouterr().err
    monkeypatch.setattr(F, "free_gb", lambda: 50.0)
    assert call(F.cmd_claim, "p") == 3
    assert "usage: five_hour 99%" in capsys.readouterr().err
    usage_file()
    assert call(F.cmd_claim, "p") == 0
    capsys.readouterr()


def test_admit_runs_only_when_a_lease_is_acquired(jobs, monkeypatch, capsys):
    """32: with 2 running jobs, slots lowered to 0: their own sessions'
    claims still exit 0, a third session's claim of a queued job exits 3."""
    on_env(monkeypatch)
    running_job(jobs, "a", ["a.py"], lease=live(SID))
    running_job(jobs, "b", ["b.py"], lease=live("s-b"))
    queued_job(jobs, "c", ["c.py"])
    set_par_mode("on 0 2026-11-26")
    assert call(F.cmd_claim, "a") == 0
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "s-b")
    assert call(F.cmd_claim, "b") == 0
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "s-c")
    assert call(F.cmd_claim, "c") == 3
    assert "no room to drive c now: slot: 2 job(s) run" in capsys.readouterr().err


def test_active_hands_a_queued_job_only_when_admit_passes(jobs, monkeypatch, capsys):
    """35 and 41: active hands out the first queued job that passes admit,
    and lists the others under `deferred`; exit 1 when a slot is free and
    nothing passes, 3 when the slots are full. No invariant row."""
    on_env(monkeypatch)
    queued_job(jobs, "a", ["x.py"])
    queued_job(jobs, "b", ["x.py"])
    assert call(F.cmd_active) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["id"] == "a" and out["lease"] == "mine" and out["running"] == []
    assert F.STORE.docs["a"]["lease"]["session"] == SID
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "s2")
    usage_file("s2")
    assert call(F.cmd_active) == 1
    out = json.loads(capsys.readouterr().out)
    assert out["running"] == ["a"] and [x["id"] for x in out["deferred"]] == ["b"]
    assert out["deferred"][0]["why"].startswith("overlap: file with a")
    assert F.STORE.docs["b"]["lease"] is None
    F.STORE.docs["a"].update(phase="escalated", lease=None)       # a parks
    assert call(F.cmd_active) == 0
    assert json.loads(capsys.readouterr().out)["id"] == "b"
    assert not [r for r in log_rows(True) if r["kind"] == "invariant"]
    set_par_mode("on 1 2026-11-26")
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "s3")
    queued_job(jobs, "c", ["c.py"])
    assert call(F.cmd_active) == 3
    out = json.loads(capsys.readouterr().out)
    assert out["running"] == ["b"] and [x["id"] for x in out["deferred"]] == ["c"]


def gone_profile(jobs: Path, monkeypatch) -> str:
    """GOO-899: the shipped profiles plus `gone`, an autonomous profile
    whose repo folder is not on this Mac. Returns why the loop skips its
    jobs here."""
    repos = jobs.parent / "repos"
    repos.mkdir()
    for f in (BIN.parent / "repos").glob("*.json"):
        (repos / f.name).write_text(f.read_text())
    prof = json.loads((repos / "swe-factory.json").read_text())
    (repos / "gone.json").write_text(json.dumps(
        {**prof, "name": "gone", "path": "~/development/gone-goo-899", "autonomous": True}))
    monkeypatch.setattr(F, "REPOS_DIR", repos)
    why = "repo folder not on this Mac: ~/development/gone-goo-899"
    assert F.repo_folder_missing("gone") == why
    return why


def test_mode_on_active_skips_a_job_whose_repo_folder_is_missing(jobs, monkeypatch, capsys):
    """GOO-899: this session's own job ranks first in mode on, but not one
    whose repo folder is not on this Mac (factory-job-session refuses to
    open its session): its lease is let go, so it fills no slot, and the
    next queued job is handed out. The answer lists it under `skipped`."""
    on_env(monkeypatch, slots=1)
    why = gone_profile(jobs, monkeypatch)
    queued_job(jobs, "a", ["a.py"], repo="gone", lease=live(SID))
    queued_job(jobs, "b", ["b.py"])
    assert F.lease_state(F.load("a")) == "mine"
    assert call(F.cmd_active) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["id"] == "b" and out["skipped"] == [{"id": "a", "why": why}]
    assert out["running"] == [] and "a" not in out["others"]
    assert F.STORE.docs["a"]["lease"] is None and F.STORE.docs["b"]["lease"]["session"] == SID


def test_mode_on_active_never_skips_a_job_another_session_drives(jobs, monkeypatch, capsys):
    """GOO-899 (folder_skip): a job of a profile whose repo folder is not on
    this Mac, but that another live session holds, is driven by that
    session: `F active` does not list it under `skipped`, and it fills its
    slot as any running job does."""
    on_env(monkeypatch, slots=1)
    gone_profile(jobs, monkeypatch)
    queued_job(jobs, "a", ["a.py"], repo="gone", lease=live("s-a"))
    queued_job(jobs, "b", ["b.py"])
    assert F.lease_state(F.load("a")) == "other"
    assert call(F.cmd_active) == 3
    out = json.loads(capsys.readouterr().out)
    assert out["running"] == ["a"] and "skipped" not in out
    assert F.STORE.docs["a"]["lease"]["session"] == "s-a" and F.STORE.docs["b"]["lease"] is None


def test_mode_off_wake_takes_the_wake_slot_proposes_past_a_skipped_job(jobs, tmp_path, monkeypatch,
                                                                        capsys):
    """GOO-899: in mode off one test, folder_skip, says whether a job whose
    repo folder is not on this Mac occupies it, for F slot and F wake both.
    Held by another live session it does: F slot proposes no wake and F
    wake refuses it (exit 3). Its lease gone, it does not: F slot proposes
    the waiting job's wake past it, and F wake on that job exits 0."""
    wake_job(jobs, tmp_path, monkeypatch)
    s5_env(monkeypatch)
    set_par_mode(None)
    why = gone_profile(jobs, monkeypatch)
    make_job(jobs, "a", repo="gone", phase="build", lease=live("s-a"))
    for x in ("a", "j"):
        F.load(x)  # this Mac's caches: F slot reads them in mode off
    assert call(F.cmd_slot, []) == 0
    out = json.loads(capsys.readouterr().out)
    assert "wake" not in out and "skipped" not in out
    assert call(F.cmd_wake, "j") == 3
    assert "no room to drive j now: a is active on this Mac" in capsys.readouterr().err
    F.STORE.docs["a"]["lease"] = None
    F.load("a")
    assert call(F.cmd_slot, []) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["wake"] == ["j"] and out["skipped"] == [{"id": "a", "why": why}]
    assert call(F.cmd_wake, "j") == 0
    assert json.loads(capsys.readouterr().out)["phase"] == "spec"
    assert F.STORE.docs["j"]["lease"]["session"] == SID


def hand_profile(jobs: Path, monkeypatch, autonomous: bool = False) -> None:
    """GOO-904: the shipped profiles plus `hand`, a profile whose repo
    folder is on this Mac, manual-only (`autonomous: false`) unless
    `autonomous`. HOME is a temp folder that holds NOUS's folder too."""
    home = jobs.parent / "home"
    for repo in ("RAG_system", "hand-goo-904"):
        (home / "development" / repo).mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(F, "HOME", home)
    repos = jobs.parent / "repos"
    repos.mkdir(exist_ok=True)
    for f in (BIN.parent / "repos").glob("*.json"):
        (repos / f.name).write_text(f.read_text())
    prof = json.loads((repos / "swe-factory.json").read_text())
    (repos / "hand.json").write_text(json.dumps(
        {**prof, "name": "hand", "path": "~/development/hand-goo-904", "autonomous": autonomous}))
    monkeypatch.setattr(F, "REPOS_DIR", repos)
    assert F.repo_folder_missing("hand") is None and F.autonomous_ok("hand") is autonomous
    assert F.repo_folder_missing("nous") is None and F.autonomous_ok("nous")


@pytest.mark.parametrize("mode", ["off", "on"])
def test_unverified_answer_skips_only_that_job(jobs, monkeypatch, capsys, mode):
    on_env(monkeypatch)
    if mode == "off":
        set_par_mode(None)
    queued_job(jobs, "a", ["a.py"], reopens=[{"answer_sha": "a" * 64}])
    assert call(F.cmd_claim, "a") == 1
    assert "saved owner answer" in capsys.readouterr().err
    assert call(F.cmd_active) == 1
    out = json.loads(capsys.readouterr().out)
    assert out["skipped"][0]["id"] == "a" and "saved owner answer" in out["skipped"][0]["why"]
    if mode == "on":
        assert call(F.cmd_slot, []) == 0
        assert json.loads(capsys.readouterr().out)["new"] is True
    queued_job(jobs, "b", ["b.py"])
    assert call(F.cmd_active) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["id"] == "b" and out["skipped"][0]["id"] == "a"
    assert F.STORE.docs["a"]["lease"] is None
    assert F.STORE.docs["b"]["lease"]["session"] == SID


def test_unverified_answer_preserves_another_sessions_lease(jobs, monkeypatch, capsys):
    on_env(monkeypatch, slots=1)
    running_job(jobs, "a", ["a.py"], reopens=[{"answered": True}], lease=live("someone-else"))
    queued_job(jobs, "b", ["b.py"])
    assert call(F.cmd_active) == 3
    assert json.loads(capsys.readouterr().out)["running"] == ["a"]
    assert F.STORE.docs["a"]["lease"]["session"] == "someone-else"
    assert F.STORE.docs["b"]["lease"] is None


@pytest.mark.parametrize("mode", ["off", "on"])
def test_unverified_answer_releases_only_own_extra_slot(jobs, monkeypatch, capsys, mode):
    on_env(monkeypatch)
    if mode == "off":
        set_par_mode(None)
    running_job(jobs, "a", ["a.py"], reopens=[{"answered": True}], lease=live(SID))
    assert call(F.cmd_active, ["--slot", "2"]) == 1
    out = json.loads(capsys.readouterr().out)
    assert out["skipped"][0]["id"] == "a" and "saved owner answer" in out["skipped"][0]["why"]
    assert F.STORE.docs["a"]["lease"] is None
    assert call(F.cmd_claim, "a") == 1


@pytest.mark.parametrize("mode", ["off", "on"])
def test_unverified_answer_never_offers_wake(jobs, tmp_path, monkeypatch, capsys, mode):
    wake_job(jobs, tmp_path, monkeypatch, reopens=[{"answered": True}])
    on_env(monkeypatch)
    if mode == "off":
        set_par_mode(None)
    before = F.load("j")
    assert call(F.cmd_slot, []) == 0
    out = json.loads(capsys.readouterr().out)
    assert not out.get("wake") and out["skipped"][0]["id"] == "j"
    assert "saved owner answer" in out["skipped"][0]["why"]
    assert call(F.cmd_wake, "j") == 1
    assert F.load("j") == before


def test_mode_on_a_queued_manual_only_job_holds_back_no_new_job(jobs, tmp_path, monkeypatch, capsys):
    """GOO-904: `F active` never hands out a queued job of a manual-only
    profile, so admit's `drive <job> first` must not wait on it either:
    else F slot answers `drive m first` and F init refuses on every pass,
    and new work stops on this Mac. F slot admits a new job and F init
    starts it. The same job in an autonomous profile is still driven first."""
    init_env(monkeypatch, tmp_path)
    on_env(monkeypatch)
    hand_profile(jobs, monkeypatch)
    queued_job(jobs, "m", ["m.py"], repo="hand")
    assert call(F.cmd_active) == 1
    out = json.loads(capsys.readouterr().out)
    assert "id" not in out and out["running"] == [] and out["deferred"] == []
    assert F.STORE.docs["m"]["lease"] is None
    assert call(F.cmd_slot, []) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["new"] is True and out["why"] == "" and out["running"] == []
    # An autonomous profile: F active hands the job out, so it comes first.
    hand_profile(jobs, monkeypatch, autonomous=True)
    assert call(F.cmd_slot, []) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["new"] is False and out["why"] == "drive m first: /swe-factory resume m"
    assert call(F.cmd_init, ["fix", "it"]) == 1
    assert capsys.readouterr().out == "INIT: REFUSED drive m first: /swe-factory resume m\n"
    hand_profile(jobs, monkeypatch)
    assert call(F.cmd_init, ["fix", "it"]) == 0
    assert json.loads(capsys.readouterr().out)["lease"]["session"] == SID
    assert F.STORE.docs["m"]["lease"] is None


def test_mode_on_a_manual_only_job_another_session_drives_still_fills_its_slot(jobs, monkeypatch, capsys):
    """GOO-904: no change for a manual-only job that another live session
    drives (lease `other`): it runs, so it fills its slot. With one slot,
    F slot admits nothing and F active hands out nothing (exit 3); with
    two, F active hands out the next job and lists it as running."""
    on_env(monkeypatch, slots=1)
    hand_profile(jobs, monkeypatch)
    queued_job(jobs, "m", ["m.py"], repo="hand", lease=live("s-m"))
    queued_job(jobs, "b", ["b.py"])
    assert F.lease_state(F.load("m")) == "other"
    assert call(F.cmd_slot, []) == 1
    out = json.loads(capsys.readouterr().out)
    assert out["new"] is False and out["resume"] is False and out["running"] == ["m"]
    assert out["why"] == "slot: 1 job(s) run on this Mac (m); the cap is 1"
    assert call(F.cmd_active) == 3
    out = json.loads(capsys.readouterr().out)
    assert out["running"] == ["m"] and [x["id"] for x in out["deferred"]] == ["b"]
    assert F.STORE.docs["b"]["lease"] is None
    set_par_mode(ON)
    assert call(F.cmd_active) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["id"] == "b" and out["running"] == ["m"] and out["others"] == []
    assert F.STORE.docs["m"]["lease"]["session"] == "s-m"


def test_mode_off_a_queued_manual_only_job_still_occupies_this_mac(jobs, tmp_path, monkeypatch, capsys):
    """GOO-904: mode off is unchanged. A queued job of a manual-only
    profile occupies this Mac there, and F active, F slot, F wake and
    F init agree: F active hands it to no session, F slot proposes no
    wake, F wake refuses (exit 3) and F init refuses a new job."""
    wake_job(jobs, tmp_path, monkeypatch)
    s5_env(monkeypatch)
    set_par_mode(None)
    hand_profile(jobs, monkeypatch)
    make_job(jobs, "m", repo="hand", phase="build")
    for x in ("j", "m"):
        F.load(x)  # this Mac's caches: F slot reads them in mode off
    assert call(F.cmd_active, []) == 1
    assert json.loads(capsys.readouterr().out) == {"manual": ["m"], "next": "none"}
    assert call(F.cmd_slot, []) == 0
    assert json.loads(capsys.readouterr().out) == {"mode": "off", "go": True, "new": True, "resume": True}
    assert call(F.cmd_wake, "j") == 3
    assert "no room to drive j now: m is active on this Mac" in capsys.readouterr().err
    assert call(F.cmd_init, ["x"]) == 1
    assert "unfinished job(s): m (build, lease free)" in capsys.readouterr().err
    assert F.STORE.docs["m"]["lease"] is None and F.STORE.docs["j"]["phase"] == "blocked"


def test_an_own_lapsed_lease_goes_through_admit_in_mode_on(jobs, monkeypatch, capsys):
    """GOO-867 (6): a session's own lease that lapsed read `mine`: F claim and
    F active refreshed it with no admission while is_running already counted
    the job out, so a second job could take the only slot and mode on ran
    two. The lapsed lease is `stale` now: claim and active admit it."""
    on_env(monkeypatch, slots=1)
    old = int(time.time()) - F.LEASE_STALE - 60
    queued_job(jobs, "a", ["a.py"], lease={**live(SID), "beat": old, "since": old, "expires": old})
    running_job(jobs, "b", ["b.py"], lease=live("s-b"))
    assert F.lease_state(F.load("a")) == "stale" and [r["id"] for r in F.running_here(F.all_jobs())] == ["b"]
    assert call(F.cmd_claim, "a") == 3
    assert "no room to drive a now" in capsys.readouterr().err
    assert call(F.cmd_active) == 3
    assert json.loads(capsys.readouterr().out)["running"] == ["b"]
    assert F.STORE.docs["a"]["lease"]["beat"] == old
    F.STORE.docs["b"].update(phase="escalated", lease=None)       # b parks: room again
    assert call(F.cmd_claim, "a") == 0
    assert F.STORE.docs["a"]["lease"]["beat"] > old


def test_a_handed_over_job_keeps_its_slot_and_is_claimed_without_admission(jobs, monkeypatch, capsys):
    """Mode on: between the loop's F handoff and the job session's F claim
    the job still runs (it holds a slot), so another session's F active
    gets no room for a second job; the claim takes it with no admit, even
    with the slots full."""
    on_env(monkeypatch, slots=1)
    queued_job(jobs, "a", ["x.py"])
    queued_job(jobs, "b", ["y.py"])
    assert call(F.cmd_active) == 0
    assert json.loads(capsys.readouterr().out)["id"] == "a"
    assert call(F.cmd_handoff, "a") == 0
    capsys.readouterr()
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "s2")
    usage_file("s2")
    assert call(F.cmd_active) == 3                                # the slot is a's
    out = json.loads(capsys.readouterr().out)
    assert out["running"] == ["a"] and F.STORE.docs["b"]["lease"] is None
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "job-a")
    monkeypatch.setattr(F, "admit", lambda *a, **k: pytest.fail("a handed-over claim admits nothing"))
    assert call(F.cmd_claim, "a") == 0
    assert F.STORE.docs["a"]["lease"]["session"] == "job-a"


def test_active_slot_2_hands_back_my_job_after_the_kill_switch(jobs, monkeypatch, capsys):
    """Appendix 2: a slot-2 session keeps its job after `off` and after
    --slots 1; with nothing of its own it is idle."""
    on_env(monkeypatch)
    running_job(jobs, "a", ["a.py"])
    queued_job(jobs, "b", ["b.py"])
    assert call(F.cmd_active, ["--slot", "2"]) == 0
    assert json.loads(capsys.readouterr().out)["id"] == "b"
    for mode in ("off", "on 1 2026-11-26", None):
        set_par_mode(mode)
        assert call(F.cmd_active, ["--slot", "2"]) == 0, mode
        assert json.loads(capsys.readouterr().out)["id"] == "b"
    set_par_mode("on 1 2026-11-26")
    F.STORE.docs["b"].update(phase="escalated", lease=None)
    queued_job(jobs, "c", ["c.py"])
    assert call(F.cmd_active, ["--slot", "2"]) == 1
    assert json.loads(capsys.readouterr().out) == {"idle": "no such slot", "next": "none"}


def test_reopened_job_that_overlaps_a_running_job_stays_queued(jobs, monkeypatch, capsys, tmp_path):
    """34: B runs and holds x.py; A (escalated, holds x.py) is reopened:
    claim A exits 3, active lists A under deferred; after B parks, active
    hands A out."""
    on_env(monkeypatch)
    running_job(jobs, "b", ["x.py"], lease=live("s-b"))
    queued_job(jobs, "a", ["x.py"])
    assert call(F.cmd_claim, "a") == 3
    assert "no room to drive a now: overlap: file with b (x.py)" in capsys.readouterr().err
    assert call(F.cmd_active) == 1
    assert [x["id"] for x in json.loads(capsys.readouterr().out)["deferred"]] == ["a"]
    F.STORE.docs["b"].update(phase="pr-open", pr=None, lease=None)
    F.STORE.docs["b"]["files"]["actual"] = []
    assert call(F.cmd_active) == 0
    assert json.loads(capsys.readouterr().out)["id"] == "a"


def test_global_cap_and_waiting_cap_stop_only_a_second_job(jobs, monkeypatch, capsys):
    """37: the global cap counts the other Mac's running job; the waiting
    cap counts this Mac's waits. A first job passes both."""
    on_env(monkeypatch)
    running_job(jobs, "away", ["z.py"], home="mbp", lease=live("x", "mbp"))
    queued_job(jobs, "q", ["a.py"])
    assert call(F.cmd_claim, "q") == 0                  # a first job here
    capsys.readouterr()
    F.STORE.docs["q"]["lease"] = live()
    queued_job(jobs, "p", ["b.py"])
    assert call(F.cmd_claim, "p") == 3
    assert "global: 3 jobs would run" in capsys.readouterr().err


def test_waiting_cap_counts_this_macs_waits(jobs, monkeypatch):
    """Q6: four waits on the other Mac do not shut this Mac's second slot."""
    on_env(monkeypatch)
    running_job(jobs, "r", ["r.py"])
    for i in range(F.PAR_MAX_WAITING):
        make_job(jobs, f"w{i}", phase="blocked", home="mbp", waits_on=[{"job": "r", "kind": "file"}],
                 waiting_since=1)
    assert F.admit(None, F.all_jobs(), True, 2, SID)[0] is True
    for i in range(F.PAR_MAX_WAITING):
        make_job(jobs, f"h{i}", phase="blocked", waits_on=[{"job": "r", "kind": "file"}], waiting_since=1)
    assert F.admit(None, F.all_jobs(), True, 2, SID)[1].startswith("waiting:")


def init_env(monkeypatch, tmp_path: Path) -> Path:
    wt = git_repo(tmp_path)
    sh("git", "checkout", "-q", "develop", cwd=wt)
    monkeypatch.setattr(F, "REPO", wt)
    monkeypatch.setattr(F, "WORKTREES", tmp_path / "wts")
    monkeypatch.setattr(F, "gh", lambda *a, **k: subprocess.CompletedProcess(a, 0, "[]", ""))
    return wt


def test_init_parallel_flag(jobs, monkeypatch, tmp_path, capsys):
    """40: --parallel bypasses the refusal in mode off and has no effect in
    mode on, which admits the job or prints INIT: REFUSED (exit 1) and
    creates nothing."""
    init_env(monkeypatch, tmp_path)
    on_env(monkeypatch, slots=0)
    issues = len(F.STORE.issues)
    assert call(F.cmd_init, ["fix", "it", "--parallel"]) == 1
    cap = capsys.readouterr()
    assert cap.out == "INIT: REFUSED slot: this Mac starts no new job (--slots 0)\n"
    assert "--parallel has no effect while parallel mode is on" in cap.err
    assert len(F.STORE.issues) == issues and not list((tmp_path / "wts").glob("*"))
    set_par_mode(ON)
    assert call(F.cmd_init, ["fix", "it"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["lease"]["session"] == SID
    # A second new job: Q7 does not apply (the first runs); a third session
    # with both slots taken is refused.
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "s2")
    usage_file("s2")
    assert call(F.cmd_init, ["fix", "two"]) == 0
    capsys.readouterr()
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "s3")
    assert call(F.cmd_init, ["fix", "three", "--parallel"]) == 1
    assert capsys.readouterr().out.startswith("INIT: REFUSED slot: 2 job(s) run on this Mac")
    set_par_mode("off")
    assert call(F.cmd_init, ["fix", "four"]) == 1
    assert "unfinished job(s)" in capsys.readouterr().err
    assert call(F.cmd_init, ["fix", "four", "--parallel"]) == 0
    capsys.readouterr()


@pytest.mark.parametrize(("host_var", "host_id"), [
    ("CLAUDE_CODE_SESSION_ID", "desktop"),
    ("CODEX_THREAD_ID", "12345678-1234-1234-1234-123456789abc"),
])
def test_init_with_no_host_usage_reading(jobs, monkeypatch, tmp_path, capsys, host_var, host_id):
    init_env(monkeypatch, tmp_path)
    on_env(monkeypatch)  # Another session has its own under-limit sample.
    monkeypatch.delenv("CLAUDE_CODE_SESSION_ID")
    monkeypatch.setenv(host_var, host_id)
    assert call(F.cmd_init, ["first"]) == 0
    capsys.readouterr()
    assert call(F.cmd_init, ["second"]) == 1
    output = capsys.readouterr().out
    assert "INIT: REFUSED usage: no usage reading from this session" in output
    assert "wait for the running job" in output

    monkeypatch.delenv(host_var)
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", SID)
    usage_file(seven=70)
    assert call(F.cmd_init, ["second"]) == 1
    assert "seven_day 70% >= 70%" in capsys.readouterr().out
    usage_file(seven=69)
    assert call(F.cmd_init, ["second"]) == 0


def test_init_drives_a_queued_job_first(jobs, monkeypatch, tmp_path, capsys):
    """Q7: a new job is refused while a queued job homed here passes admission."""
    init_env(monkeypatch, tmp_path)
    on_env(monkeypatch)
    queued_job(jobs, "q", ["a.py"])
    assert call(F.cmd_init, ["fix", "it"]) == 1
    assert capsys.readouterr().out == "INIT: REFUSED drive q first: /swe-factory resume q\n"


def claim_spec(jobs: Path, jid: str, *paths: str) -> str:
    text = "# T\n\n## Files\n" + "".join(f"- `{p}`\n" for p in paths)
    (jobs / jid / "spec.md").write_text(text)
    return F.files_parse(text)[1]


def test_set_phase_build_needs_a_current_claim(jobs, monkeypatch, tmp_path, capsys):
    """10 and appendix 8: spec to build needs files.claimed_at and a
    spec_sha that matches the current section; shadow and off need none."""
    files_job(jobs, monkeypatch, tmp_path, None, jid="w")
    on_env(monkeypatch)
    F.STORE.docs["w"]["lease"] = live(SID)
    sha = claim_spec(jobs, "w", "backend/openapi.json")
    F.STORE.docs["w"]["files"] = {"spec_sha": sha, "predicted": ["backend/openapi.json"]}
    assert call(F.cmd_set, "w", ["phase=build", "round=1"]) == 1
    assert "job w has no current claim: run F files w" in capsys.readouterr().err
    F.STORE.docs["w"]["files"]["claimed_at"] = 1
    claim_spec(jobs, "w", "backend/openapi.json", "Makefile")       # the section changed
    assert call(F.cmd_set, "w", ["phase=build", "round=1"]) == 1
    capsys.readouterr()
    claim_spec(jobs, "w", "backend/openapi.json")
    assert call(F.cmd_set, "w", ["phase=build", "round=1"]) == 0
    capsys.readouterr()
    for mode in ("shadow", "off"):
        set_par_mode(mode)
        F.STORE.docs["w"].update(phase="spec", files={})
        assert call(F.cmd_set, "w", ["phase=build", "round=1"]) == 0, mode
        capsys.readouterr()


def test_build_guard_needs_claimed_at_not_only_a_matching_sha(jobs, monkeypatch, tmp_path, capsys):
    """Appendix 8: a parked job keeps its files without claimed_at; a
    matching spec_sha alone does not let it build."""
    files_job(jobs, monkeypatch, tmp_path, None, jid="w")
    on_env(monkeypatch)
    F.STORE.docs["w"]["lease"] = live(SID)
    sha = claim_spec(jobs, "w", "backend/openapi.json")
    F.STORE.docs["w"]["files"] = {**CLAIMED, "spec_sha": sha, "predicted": ["backend/openapi.json"]}
    F.STORE.docs["w"]["files"].pop("claimed_at")
    assert call(F.cmd_set, "w", ["phase=build", "round=1"]) == 1
    capsys.readouterr()


def files_on(jobs, monkeypatch, tmp_path, *paths, jid="w", lease=True):
    files_job(jobs, monkeypatch, tmp_path, None, jid=jid)
    on_env(monkeypatch)
    if lease:
        F.STORE.docs[jid]["lease"] = live(SID)
    return claim_spec(jobs, jid, *paths)


def test_files_relates_the_claim_the_size_guard_makes_exclusive(jobs, monkeypatch, tmp_path, capsys):
    """GOO-867 (11): F files checked the relations, then the 14 KB guard
    (par_fit) made the claim exclusive in the same save: an exclusive claim
    written beside a running job it relates to hard. The guard runs first
    now: the claim is related as it is saved, and here it parks."""
    paths = [f"backend/src/api/threads/mod_{i:02d}.py" for i in range(30)]
    files_on(jobs, monkeypatch, tmp_path, *paths)
    running_job(jobs, "h", ["docs/engineering/runbook.md"])
    doc = {k: v for k, v in F.STORE.docs["w"].items() if k not in F.LOCAL_FIELDS}
    monkeypatch.setattr(F, "PAR_DOC_MAX", len(json.dumps(doc).encode()) + 600)
    assert call(F.cmd_files, "w") == 1
    out = json.loads(capsys.readouterr().out)
    assert out["wait"] == {"on": ["h"], "why": ["exclusive"]}
    f = F.STORE.docs["w"]["files"]
    assert F.STORE.docs["w"]["phase"] == "blocked" and f["exclusive"] is True
    assert "predicted" not in f and "claimed_at" not in f
    # With no running job the same claim is written, exclusive.
    F.STORE.docs["w"].update(phase="spec", lease=live(SID), waits_on=None, files=None)
    F.STORE.docs["h"].update(phase="merged", lease=None)
    assert call(F.cmd_files, "w") == 0
    f = F.STORE.docs["w"]["files"]
    assert f["exclusive"] is True and f["claimed_at"] and "predicted" not in f


def test_files_with_a_hard_relation_parks_as_blocked_and_frees_the_lease(jobs, monkeypatch, tmp_path, capsys):
    """25 and spec 4.6: one save, phase blocked, lease null, waits_on and
    waiting_since, files without claimed_at, a `wait` row; the waiting job
    is no holder for a third job."""
    files_on(jobs, monkeypatch, tmp_path, "backend/openapi.json")
    running_job(jobs, "h", ["backend/openapi.json"], linear="GOO-7")
    rev = F.STORE.docs["w"]["rev"]
    assert call(F.cmd_files, "w") == 1
    out = json.loads(capsys.readouterr().out)
    assert out["wait"] == {"on": ["h"], "why": ["file"]}
    assert out["comment"] == ("Factory: job w waits for GOO-7 (build): both change backend/openapi.json. "
                              "To unblock: let GOO-7 reach a PR and merge it; or the owner runs "
                              "F set w overlap_ok=h.")
    d = F.STORE.docs["w"]
    assert d["rev"] == rev + 1 and d["phase"] == "blocked" and d["lease"] is None
    assert d["waits_on"] == [{"job": "h", "kind": "file", "paths": ["backend/openapi.json"]}]
    assert isinstance(d["waiting_since"], int) and "claimed_at" not in d["files"]
    assert d["files"]["predicted"] == ["backend/openapi.json"]
    assert [r["kind"] for r in log_rows()] == ["wait"] and log_rows()[0]["on"] == "h"
    third = {**F._claim(["backend/openapi.json"], "claim"), "id": "t", "overlap_ok": None}
    assert [r["job"] for r in F.relations(third, F.all_jobs(), "claim", {})] == ["h"]


def test_files_claims_when_nothing_is_hard(jobs, monkeypatch, tmp_path, capsys):
    """Step 7 with no hard relation: claimed_at and the soft overlaps are
    written in one save, a `claim` row, exit 0."""
    files_on(jobs, monkeypatch, tmp_path, "backend/openapi.json")
    make_job(jobs, "p", phase="pr-open", pr=9, files={**CLAIMED, "predicted": ["backend/openapi.json"],
                                                      "actual": ["backend/openapi.json"]})
    monkeypatch.setattr(F, "gh", lambda *a, **k: subprocess.CompletedProcess(a, 0, '{"state": "OPEN"}', ""))
    assert call(F.cmd_files, "w") == 0
    out = json.loads(capsys.readouterr().out)
    d = F.STORE.docs["w"]
    assert d["phase"] == "spec" and d["files"]["claimed_at"] == out["claimed_at"]
    assert [(r["job"], r["strength"]) for r in d["overlaps"]] == [("p", "soft")]
    assert [r["kind"] for r in log_rows()] == ["claim"]


def test_files_exits_3_without_my_lease(jobs, monkeypatch, tmp_path, capsys):
    """Appendix 3: a job whose lease is free, or another session's, is
    neither claimed nor parked."""
    files_on(jobs, monkeypatch, tmp_path, "backend/openapi.json", lease=False)
    running_job(jobs, "h", ["backend/openapi.json"])
    rev = F.STORE.docs["w"]["rev"]
    monkeypatch.setattr(F, "files_check", lambda d: pytest.fail("read before the lease check"))
    assert call(F.cmd_files, "w") == 3
    F.STORE.docs["w"]["lease"] = live("other-s")
    assert call(F.cmd_files, "w") == 3
    capsys.readouterr()
    assert F.STORE.docs["w"]["rev"] == rev and F.STORE.docs["w"]["phase"] == "spec"
    assert not log_rows()


def test_files_outside_the_spec_stage_keeps_a_current_claim(jobs, monkeypatch, tmp_path, capsys):
    """Q2: outside phase spec, a current claim prints {"claim": "kept"},
    exit 0; without one exit 2. It never parks there."""
    sha = files_on(jobs, monkeypatch, tmp_path, "backend/openapi.json")
    running_job(jobs, "h", ["backend/openapi.json"])
    F.STORE.docs["w"].update(phase="build", files={**CLAIMED, "spec_sha": sha,
                                                   "predicted": ["backend/openapi.json"]})
    assert call(F.cmd_files, "w") == 0
    assert json.loads(capsys.readouterr().out) == {"claim": "kept"}
    F.STORE.docs["w"]["files"].pop("claimed_at")
    assert call(F.cmd_files, "w") == 2
    assert "job is build: F files runs in the spec stage" in capsys.readouterr().err
    assert F.STORE.docs["w"]["phase"] == "build"


def wake_job(jobs, tmp_path, monkeypatch, **kw) -> Path:
    """A waiting job j on a real clone; origin/develop one commit ahead."""
    wt = git_repo(tmp_path)
    monkeypatch.setattr(F, "REPO", wt)
    base = sh("git", "rev-parse", "develop", cwd=wt)
    make_job(jobs, "j", phase="blocked", worktree=str(wt), branch="factory/j", base_sha=base, round=2,
             waits_on=[{"job": "h", "kind": "file", "paths": ["a.py"]}], waiting_since=int(time.time()) - 60,
             verify_pin={"proof": "pytest"}, files={**CLAIMED}, **kw)
    other = _clone(tmp_path, "other")
    sh("git", "checkout", "-q", "develop", cwd=other)
    (other / "new.txt").write_text("n\n")
    sh("git", "add", "new.txt", cwd=other)
    sh("git", "commit", "-qm", "develop moves", cwd=other)
    sh("git", "push", "-q", "origin", "develop", cwd=other)
    return wt


def test_wake_fast_forwards_and_returns_to_spec(jobs, tmp_path, monkeypatch, capsys):
    """27: phase spec, round 0, base_sha at origin/develop, lease mine, no
    waits_on, waiting_since, verify_pin; reopens untouched; a `wake` row."""
    wt = wake_job(jobs, tmp_path, monkeypatch)
    on_env(monkeypatch)
    assert call(F.cmd_wake, "j") == 0
    out = json.loads(capsys.readouterr().out)
    tip = sh("git", "rev-parse", "origin/develop", cwd=wt)
    assert out == {"id": "j", "phase": "spec", "base_sha": tip, "ff": True, "lease": "mine",
                   "respec": True, "respec_why": "no spec.md"}
    d = F.STORE.docs["j"]
    assert d["phase"] == "spec" and d["round"] == 0 and d["base_sha"] == tip
    assert d["lease"]["session"] == SID and "reopens" not in d
    assert not {"waits_on", "waiting_since", "verify_pin"} & set(d)
    assert sh("git", "rev-parse", "HEAD", cwd=wt) == tip
    assert [r["kind"] for r in log_rows()] == ["wake"]


def test_wake_with_a_dirty_worktree_skips_the_fast_forward(jobs, tmp_path, monkeypatch, capsys):
    """28: the job still wakes; the log has `wake-no-ff`."""
    wt = wake_job(jobs, tmp_path, monkeypatch)
    on_env(monkeypatch)
    (wt / "scratch.txt").write_text("s\n")
    before = sh("git", "rev-parse", "HEAD", cwd=wt)
    assert call(F.cmd_wake, "j") == 0
    out = json.loads(capsys.readouterr().out)
    assert out["ff"] is False and out["base_sha"] == before == sh("git", "rev-parse", "HEAD", cwd=wt)
    assert [r["kind"] for r in log_rows()] == ["wake-no-ff", "wake"]


def test_two_sessions_wake_one_job(jobs, tmp_path, monkeypatch, capsys):
    """29: the second exits 1 and changes nothing."""
    wake_job(jobs, tmp_path, monkeypatch)
    on_env(monkeypatch)
    assert call(F.cmd_wake, "j") == 0
    capsys.readouterr()
    rev = F.STORE.docs["j"]["rev"]
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "s2")
    assert call(F.cmd_wake, "j") == 1
    assert "job j is spec, not waiting" in capsys.readouterr().err
    assert F.STORE.docs["j"]["rev"] == rev


def test_wake_without_room_exits_3_and_changes_nothing(jobs, tmp_path, monkeypatch, capsys):
    """30 and 4 (the wake part): mode on, the slot is full; mode off or
    shadow, another job homed here is active (today's one-job rule)."""
    wake_job(jobs, tmp_path, monkeypatch)
    on_env(monkeypatch, slots=1)
    running_job(jobs, "r", ["r.py"])
    rev = F.STORE.docs["j"]["rev"]
    assert call(F.cmd_wake, "j") == 3
    assert "no room to drive j now: slot: 1 job(s) run" in capsys.readouterr().err
    for mode in ("off", None, "shadow"):
        set_par_mode(mode)
        assert call(F.cmd_wake, "j") == 3, mode
        assert "no room to drive j now: r is active on this Mac" in capsys.readouterr().err
    assert F.STORE.docs["j"]["rev"] == rev and F.STORE.docs["j"]["phase"] == "blocked"
    F.STORE.docs["r"]["phase"] = "escalated"
    set_par_mode(None)
    assert call(F.cmd_wake, "j") == 0                     # mode off: the caller's lease
    capsys.readouterr()
    assert F.STORE.docs["j"]["lease"]["session"] == SID and not log_rows()


def test_wake_refuses_a_job_on_hold_or_away_or_not_waiting(jobs, monkeypatch, capsys):
    on_env(monkeypatch)
    make_job(jobs, "h1", phase="blocked", waits_on=[{"job": "x", "kind": "file"}], hold="owner")
    make_job(jobs, "a1", phase="blocked", waits_on=[{"job": "x", "kind": "file"}], home="mbp")
    make_job(jobs, "b1", phase="blocked")
    for j in ("h1", "a1", "b1"):
        assert call(F.cmd_wake, j) == 1, j
        assert f"job {j} is blocked, not waiting" in capsys.readouterr().err


def test_wake_then_files_claims_when_the_holder_merged_on_github_but_linear_says_pr_open(
        jobs, tmp_path, monkeypatch, capsys):
    """Appendix 1: the holder of the migration is merged on GitHub while
    Linear still says pr-open: the woken job claims (no park-wake loop) and
    no new waiting_since is set."""
    files_on(jobs, monkeypatch, tmp_path, "backend/alembic/versions/a1.py")
    make_job(jobs, "h", phase="pr-open", pr=5,
             files={**CLAIMED, "predicted": ["backend/alembic/versions/b2.py"], "single": ["alembic"],
                    "actual": ["backend/alembic/versions/b2.py"]})
    monkeypatch.setattr(F, "gh", lambda *a, **k: subprocess.CompletedProcess(a, 0, '{"state": "MERGED"}', ""))
    assert call(F.cmd_files, "w") == 0
    capsys.readouterr()
    d = F.STORE.docs["w"]
    assert d["phase"] == "spec" and d["files"].get("claimed_at") and "waiting_since" not in d
    monkeypatch.setattr(F, "gh", lambda *a, **k: subprocess.CompletedProcess(a, 0, '{"state": "OPEN"}', ""))
    d["files"].pop("claimed_at")
    assert call(F.cmd_files, "w") == 1                  # unmerged: hard, parks
    assert json.loads(capsys.readouterr().out)["wait"] == {"on": ["h"], "why": ["alembic"]}


ALEMBIC = "backend/alembic/versions/a1.py"


def _escalated_alembic_holder(jobs, **kw):
    make_job(jobs, "h", phase="escalated", linear="GOO-439",
             files={**CLAIMED, "predicted": [ALEMBIC], "single": ["alembic"], "actual": [ALEMBIC]}, **kw)


def test_wake_refuses_while_an_escalated_holder_keeps_the_migration(jobs, tmp_path, monkeypatch, capsys):
    """Wait/wake polish (GOO-747, 2026-12-01): the holder is escalated and
    still holds the alembic lock, so a wake would only park again after a
    spec run. Exit 7 (GOO-867 (12): it was 4, which is also Linear being
    unreachable), nothing changed, the unblock action named."""
    wake_job(jobs, tmp_path, monkeypatch)
    on_env(monkeypatch)
    F.STORE.docs["j"]["files"] = {**CLAIMED, "predicted": [ALEMBIC]}
    F.STORE.docs["j"]["waits_on"] = [{"job": "h", "kind": "alembic", "paths": [ALEMBIC]}]
    _escalated_alembic_holder(jobs)
    rev = F.STORE.docs["j"]["rev"]
    assert call(F.cmd_wake, "j") == 7
    cap = capsys.readouterr()
    out = json.loads(cap.out)
    assert out["woke"] is False and out["blocked_by"][0]["job"] == "h"
    assert out["blocked_by"][0]["kind"] == "alembic" and out["blocked_by"][0]["phase"] == "escalated"
    assert "answer GOO-439's question (F waiting)" in cap.err and "overlap_ok=h" in cap.err
    d = F.STORE.docs["j"]
    assert d["rev"] == rev and d["phase"] == "blocked" and d.get("lease") is None
    assert [r["kind"] for r in log_rows()] == ["wake-refused"]


def test_wake_passes_once_the_holder_is_gone_or_released(jobs, tmp_path, monkeypatch, capsys):
    """The same holder abandoned, or the owner's overlap_ok on the waiter:
    the wake goes on."""
    wake_job(jobs, tmp_path, monkeypatch)
    on_env(monkeypatch)
    F.STORE.docs["j"]["files"] = {**CLAIMED, "predicted": [ALEMBIC]}
    _escalated_alembic_holder(jobs)
    F.STORE.docs["j"]["overlap_ok"] = ["h"]
    assert call(F.cmd_wake, "j") == 0
    capsys.readouterr()
    F.STORE.docs["j"].update(phase="blocked", waits_on=[{"job": "h", "kind": "alembic"}], overlap_ok=None,
                             lease=None)
    F.STORE.docs["h"]["phase"] = "abandoned"
    assert call(F.cmd_wake, "j") == 0


def test_wake_says_no_respec_when_the_spec_still_holds(jobs, tmp_path, monkeypatch, capsys):
    """After a wake the spec writer runs again only when spec.md's Files
    section changed or the base move touched a listed path."""
    wake_job(jobs, tmp_path, monkeypatch)
    on_env(monkeypatch)
    sha = claim_spec(jobs, "j", "a.py")
    F.STORE.docs["j"]["files"] = {**CLAIMED, "spec_sha": sha, "predicted": ["a.py"]}
    assert call(F.cmd_wake, "j") == 0
    out = json.loads(capsys.readouterr().out)
    assert out["ff"] is True and out["respec"] is False and "respec_why" not in out
    assert log_rows()[-1]["respec"] is False


def test_wake_says_respec_when_the_base_moved_under_the_spec(jobs, tmp_path, monkeypatch, capsys):
    wake_job(jobs, tmp_path, monkeypatch)      # develop adds new.txt
    on_env(monkeypatch)
    sha = claim_spec(jobs, "j", "new.txt")
    F.STORE.docs["j"]["files"] = {**CLAIMED, "spec_sha": sha, "predicted": ["new.txt"]}
    assert call(F.cmd_wake, "j") == 0
    out = json.loads(capsys.readouterr().out)
    assert out["respec"] is True and out["respec_why"] == "base moved under the spec: new.txt"


def test_wake_says_respec_when_the_spec_files_changed(jobs, tmp_path, monkeypatch, capsys):
    wake_job(jobs, tmp_path, monkeypatch)
    on_env(monkeypatch)
    claim_spec(jobs, "j", "b.py")              # CLAIMED's spec_sha is "sss...": no match
    assert call(F.cmd_wake, "j") == 0
    out = json.loads(capsys.readouterr().out)
    assert out["respec"] is True and out["respec_why"] == "spec Files changed since the park"


def test_wake_respec_reads_the_full_spec_list_not_the_cut_stored_one(jobs, tmp_path, monkeypatch, capsys):
    """PR #10 review: files.predicted is cut at PAR_MAX_PATHS (or dropped),
    so the base-move check reads the paths from spec.md itself."""
    wake_job(jobs, tmp_path, monkeypatch)      # develop adds new.txt
    on_env(monkeypatch)
    sha = claim_spec(jobs, "j", "a.py", "new.txt")
    F.STORE.docs["j"]["files"] = {**CLAIMED, "spec_sha": sha, "predicted": ["a.py"]}
    assert call(F.cmd_wake, "j") == 0
    out = json.loads(capsys.readouterr().out)
    assert out["respec"] is True and out["respec_why"] == "base moved under the spec: new.txt"


def test_wake_respec_ignores_the_node_files_that_only_a_new_folder_implies(jobs, tmp_path, monkeypatch):
    """GOO-900: a new folder entry may hold a package.json, so the parked
    claim stores the node-deps files (pnpm-lock.yaml, pnpm-workspace.yaml,
    .npmrc) among its implied files (GOO-890). A change to one on the base
    (a dependabot bump) is no reason to run the spec writer again for that
    job. A job that lists the file, or has a package.json that is there,
    still re-specs: also when no folder can be read whole, when the folder
    is named without the `/` after 40 other entries (the stored list is cut
    there), and when the package.json is only in the job's worktree."""
    repo = git_repo(tmp_path)
    monkeypatch.setattr(F, "REPO", repo)
    _write(repo, *F.PAR_NODE_FILES, "apps/web/package.json", "apps/web/index.ts", "apps/api/index.ts",
           "backend/tests/test_a.py")
    sh("git", "add", "-A", cwd=repo)
    sh("git", "commit", "-qm", "base", cwd=repo)
    old = sh("git", "rev-parse", "HEAD", cwd=repo)
    moves = {}
    for x in F.PAR_NODE_FILES:
        sh("git", "checkout", "-q", "--detach", old, cwd=repo)
        moves[x] = commit_file(repo, x, "bumped\n", f"bump {x}")
    wt = tmp_path / "wt-j"                     # the job's worktree: apps/api/ has a package.json here only
    sh("git", "worktree", "add", "-q", "--detach", str(wt), old, cwd=repo)
    _write(wt, "apps/api/package.json")
    make_job(jobs, "j", phase="blocked")
    every = set(F.PAR_NODE_FILES)
    many = [f"backend/tests/f{i}.py" for i in range(F.PAR_MAX_PATHS)]
    cases = [(["backend/tests/x/"], set()), (["backend/tests/x/", "README"], set()),
             (["apps/web/"], every), (["apps/web"], every), (["apps/web/package.json"], every),
             ([*many, "apps/web"], every), (["apps/api/"], every), *[([x], {x}) for x in F.PAR_NODE_FILES]]
    for scan_max in (F.PAR_FOLDER_SCAN_MAX, 1):      # 1: no folder on disk can be read whole
        monkeypatch.setattr(F, "PAR_FOLDER_SCAN_MAX", scan_max)
        for entries, respec in cases:
            monkeypatch.setattr(F, "_FOLDER_FILES", {})
            claim_spec(jobs, "j", *entries)
            # The claim as F files stored it at the park, on the old base.
            res = F.files_check({"id": "j", "base_sha": old, "worktree": str(wt)})
            assert res["problems"] == [] and "check_error" not in res, entries
            if entries[0] == "backend/tests/x/":
                assert res["implied"] == list(F.PAR_NODE_FILES) and "node-deps" in res["single"]
            files = {k: res[k] for k in ("spec_sha", "predicted", "implied", "single", "wide", "ui", "exclusive")}
            for x, new in moves.items():
                want = (True, f"base moved under the spec: {x}") if x in respec else (False, "")
                assert F.wake_respec({"id": "j", "files": files}, old, new, wt) == want, (entries[-2:], x, scan_max)


def test_wake_judges_a_revised_spec_not_the_stale_stored_list(jobs, tmp_path, monkeypatch, capsys):
    """PR #10 review: spec.md was edited to drop the held path, so the
    escalated holder no longer blocks the wake."""
    wake_job(jobs, tmp_path, monkeypatch)
    on_env(monkeypatch)
    F.STORE.docs["j"]["files"] = {**CLAIMED, "predicted": [ALEMBIC]}
    F.STORE.docs["j"]["waits_on"] = [{"job": "h", "kind": "alembic", "paths": [ALEMBIC]}]
    _escalated_alembic_holder(jobs)
    claim_spec(jobs, "j", "a.py")              # differs from CLAIMED's spec_sha
    assert call(F.cmd_wake, "j") == 0
    out = json.loads(capsys.readouterr().out)
    assert out["respec"] is True


def test_unblock_action_per_holder_phase(jobs):
    a = F.unblock_action
    assert a(None) == "the holder is gone: F wake will pass"
    assert a({"id": "h", "phase": "pr-open", "pr": 9, "linear": "GOO-1"}, "w") == \
        "merge or close GOO-1's PR #9; or the owner runs F set w overlap_ok=h"
    assert a({"id": "h", "phase": "build"}, "w").startswith("let h reach a PR")
    assert a({"id": "h", "phase": "blocked", "waits_on": [{"job": "x"}]}, "w").startswith("h waits too")
    assert a({"id": "h", "phase": "merged"}, "w") == "h is merged: F wake will pass"


def test_waiting_lists_jobs_that_wait_on_jobs(jobs, monkeypatch, capsys):
    _escalated_alembic_holder(jobs)
    make_job(jobs, "j", phase="blocked", linear="GOO-747", waits_on=[{"job": "h", "kind": "alembic"}],
             waiting_since=int(time.time()))
    assert call(F.cmd_waiting) == 0
    out = capsys.readouterr().out
    assert "WAITING ON JOB: 1" in out
    assert "j GOO-747 waits on GOO-439 (escalated, alembic): answer GOO-439's question (F waiting)" in out


def test_reopen_refuses_a_waiting_job_in_mode_on(jobs, monkeypatch, capsys):
    """31: mode on refuses; mode off reopens it as today."""
    on_env(monkeypatch)
    make_job(jobs, "w", phase="blocked", waits_on=[{"job": "x", "kind": "file"}], waiting_since=1)
    assert call(F.cmd_reopen, "w", ["--to", "spec"]) == 1
    assert "job w waits: only F wake sends it back" in capsys.readouterr().err


def migration_commit(jobs, tmp_path, monkeypatch, files=None, **kw):
    wt = commit_job(jobs, tmp_path, monkeypatch, files or CLAIMED, lease=live(SID), **kw)
    s5_env(monkeypatch)
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", SID)
    make_job(jobs, "h", phase="build", lease=live("s-h"), linear="GOO-8",
             files={**CLAIMED, "predicted": ["backend/alembic/versions/0001_h.py"], "single": ["alembic"]})
    return wt


def test_commit_refuses_an_unlisted_migration_beside_an_unmerged_one(jobs, tmp_path, monkeypatch, capsys):
    """22: nothing is committed and nothing stays staged; overlap_ok lets
    it pass; shadow commits (and logs what on would say)."""
    wt = migration_commit(jobs, tmp_path, monkeypatch)
    set_par_mode(ON)
    _write(wt, "a.py", "backend/alembic/versions/0002_j.py")
    head0 = sh("git", "rev-parse", "HEAD", cwd=wt)
    assert call(F.cmd_commit, "j", ["-m", "feat: a"]) == 1
    out = capsys.readouterr().out
    assert out == ("COMMIT: REFUSED\n- backend/alembic/versions/0002_j.py adds a migration that the spec's "
                   "Files did not list, while h (build) holds an unmerged one. Remove it, or write STATUS: "
                   "BLOCKED. After that job is merged: merge origin/develop and set down_revision to its "
                   "head.\n")
    assert sh("git", "rev-parse", "HEAD", cwd=wt) == head0
    assert sh("git", "diff", "--cached", "--name-only", cwd=wt) == ""
    assert [r["kind"] for r in log_rows()] == ["refuse-migration"]
    F.STORE.docs["j"]["overlap_ok"] = ["h"]
    assert call(F.cmd_commit, "j", ["-m", "feat: a"]) == 0
    capsys.readouterr()


def test_listed_migration_folder_is_never_refused_at_the_commit(jobs, tmp_path, monkeypatch, capsys):
    """Appendix 8: a claim that lists the folder `backend/alembic/versions/`
    holds the class: the commit is not refused."""
    files = {**CLAIMED, "predicted": ["a.py", "backend/alembic/versions/"], "single": ["alembic"]}
    wt = migration_commit(jobs, tmp_path, monkeypatch, files)
    set_par_mode(ON)
    _write(wt, "a.py", "backend/alembic/versions/0002_j.py")
    assert call(F.cmd_commit, "j", ["-m", "feat: a"]) == 0
    assert "COMMITTED" in capsys.readouterr().out


def test_a_migration_from_a_develop_merge_is_not_refused(jobs, tmp_path, monkeypatch, capsys):
    """22: the only migration paths come from a merge of develop."""
    wt = migration_commit(jobs, tmp_path, monkeypatch)
    other = _clone(tmp_path, "dev2")
    sh("git", "checkout", "-q", "develop", cwd=other)
    _write(other, "backend/alembic/versions/0001_h.py")
    sh("git", "add", "-A", cwd=other)
    sh("git", "commit", "-qm", "h merged", cwd=other)
    sh("git", "push", "-q", "origin", "develop", cwd=other)
    sh("git", "fetch", "-q", "origin", cwd=wt)
    _write(wt, "a.py")
    sh("git", "add", "a.py", cwd=wt)
    sh("git", "commit", "-qm", "feat: a", cwd=wt)
    sh("git", "merge", "-q", "--no-commit", "--no-ff", "origin/develop", cwd=wt)
    set_par_mode(ON)
    assert call(F.cmd_commit, "j", ["-m", "merge develop"]) == 0
    capsys.readouterr()


def test_late_overlap_is_recorded_printed_and_not_gated(jobs, tmp_path, monkeypatch, capsys):
    """21: exit 0, the job stays active, the FILES and OVERLAP lines after
    the stat, a `late` row; mode shadow prints neither line."""
    wt = commit_job(jobs, tmp_path, monkeypatch, CLAIMED, lease=live(SID))
    s5_env(monkeypatch)
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", SID)
    make_job(jobs, "h", phase="review", lease=live("s-h"), files={**CLAIMED, "predicted": ["b.py"]})
    set_par_mode(ON)
    _write(wt, "a.py", "b.py")
    assert call(F.cmd_commit, "j", ["-m", "feat: ab"]) == 0
    out = capsys.readouterr().out.splitlines()
    assert out[-2:] == ["FILES: 2 changed, 1 outside the spec's Files", "OVERLAP: h (review) also holds b.py"]
    assert F.STORE.docs["j"]["phase"] == "build"
    assert [r["kind"] for r in log_rows()] == ["drift", "late"]
    set_par_mode("shadow")
    _write(wt, "c.py")
    assert call(F.cmd_commit, "j", ["-m", "feat: c"]) == 0
    assert "FILES:" not in capsys.readouterr().out


def test_list_output_is_the_same_in_every_mode(jobs, monkeypatch, capsys):
    """F list is unchanged, a waiting job included."""
    make_job(jobs, "w", phase="blocked", waits_on=[{"job": "x", "kind": "file"}], waiting_since=1)
    make_job(jobs, "a", phase="build", lease=live())
    outs = []
    for mode in (None, "off", "shadow", ON):
        set_par_mode(mode)
        assert call(F.cmd_list) == 0
        outs.append(capsys.readouterr().out)
    assert len(set(outs)) == 1


def test_gc_leaves_a_waiting_job_and_its_worktree(jobs, tmp_path, monkeypatch, capsys):
    """A waiting job is not closed, and its worktree stays."""
    wt = wake_job(jobs, tmp_path, monkeypatch)
    on_env(monkeypatch)
    monkeypatch.setattr(F, "WORKTREES", tmp_path / "wts")
    monkeypatch.setattr(F, "gh", lambda *a, **k: subprocess.CompletedProcess(a, 0, "[]", ""))
    assert call(F.cmd_gc, True) == 0
    capsys.readouterr()
    assert F.STORE.docs["j"]["phase"] == "blocked" and wt.is_dir()


def test_parallel_off_wakes_waiting_jobs_and_drops_every_gate(jobs, tmp_path, monkeypatch, capsys):
    """43: with the mode off, F slot names a waiting job under wake when no
    job is active here, F wake sends it to spec with the caller's lease, F
    claim takes a free lease without admission, F files does nothing."""
    wake_job(jobs, tmp_path, monkeypatch)
    on_env(monkeypatch, slots=0)
    set_par_mode("off")
    F.load("j")                              # mode off reads this Mac's caches only
    assert call(F.cmd_slot, []) == 0
    assert json.loads(capsys.readouterr().out)["wake"] == ["j"]
    assert call(F.cmd_wake, "j") == 0
    capsys.readouterr()
    assert F.STORE.docs["j"]["phase"] == "spec"
    queued_job(jobs, "q", ["a.py"])
    assert call(F.cmd_claim, "q") == 0
    capsys.readouterr()
    assert call(F.cmd_files, "j") == 0 and capsys.readouterr().out == '{"mode": "off"}\n'


def test_invariant_violation_is_logged_and_stops_a_second_job(jobs, monkeypatch, capsys):
    """45: two running jobs whose spec lists overlap: an invariant row and
    no new job; it clears when one parks."""
    on_env(monkeypatch)
    running_job(jobs, "a", ["x.py"])
    running_job(jobs, "b", ["x.py"], home="mbp", lease=live("y", "mbp"))
    set_par_mode("on 2 2026-11-26")
    monkeypatch.setattr(F, "PAR_GLOBAL_MAX", 3)
    assert call(F.cmd_slot, []) in (0, 1)
    out = json.loads(capsys.readouterr().out)
    assert out["new"] is False and out["why"].startswith("invariant: a and b overlap")
    assert [r["kind"] for r in log_rows(True)].count("invariant") == 1
    F.STORE.docs["b"].update(phase="escalated", lease=None)
    assert call(F.cmd_slot, []) == 0
    assert not json.loads(capsys.readouterr().out)["why"].startswith("invariant")


def test_tiktoken_seed_is_an_atomic_rename(jobs, tmp_path, monkeypatch):
    """Spec 7: modes shadow and on seed into cache/tiktoken.<pid>.tmp/ and
    rename the file into place; the final file is never seen half
    written; the temp folder is gone."""
    set_par_mode(ON)
    cache = tmp_path / "tk"
    monkeypatch.setattr(F, "VERIFY_TIKTOKEN_CACHE", cache)
    monkeypatch.setattr(F, "prep_budget", lambda t, d=None: 60)
    seen = []

    def run(job, key, cmd, t, cwd, env):
        out = Path(env["TIKTOKEN_CACHE_DIR"])
        assert out != cache and out.parent == cache.parent and ".tmp" in out.name
        f = out / F.VERIFY_TIKTOKEN_FILE
        f.write_text("half")
        seen.append((cache / F.VERIFY_TIKTOKEN_FILE).exists())
        f.write_text("half and the rest")
        return subprocess.CompletedProcess(cmd, 0, "", ""), None, False
    monkeypatch.setattr(F, "run_recorded", run)
    assert F.seed_tiktoken("j", "1", tmp_path) is None
    assert (cache / F.VERIFY_TIKTOKEN_FILE).read_text() == "half and the rest" and seen == [False]
    assert not list(cache.parent.glob("*.tmp"))


def test_verify_env_picks_ports_under_the_parallel_lock(jobs, tmp_path, monkeypatch):
    """Spec 5.4: mode on, the port pick and the first record write run
    inside parallel.lock; a busy lock is a skip string, never an exit."""
    set_par_mode(ON)
    monkeypatch.setattr(F, "PAR_LOCK_WAIT", 0.3)
    # The disk check runs first on the real disk: stub it, or a host with
    # under VERIFY_MIN_FREE_GB free fails here with "disk: N GB free".
    monkeypatch.setattr(F, "VERIFY_MIN_FREE_GB", 0)
    held = []
    monkeypatch.setattr(F, "free_verify_ports", lambda: held.append(F._PAR_LOCK.fd is not None) or [])
    out = F.make_agent_env("j", "1", "h" * 40, "b" * 40, {}, "gate", None, 0, tmp_path / "spec.md", {})
    assert out == "no free verify port pair" and held == [True]
    p = hold(Path(F.FACTORY), "par_lock")
    try:
        out = F.make_agent_env("j", "1", "h" * 40, "b" * 40, {}, "gate", None, 0, tmp_path / "spec.md", {})
    finally:
        let_go(p)
    assert out.startswith("lock busy")
    set_par_mode("shadow")
    held.clear()
    F.make_agent_env("j", "1", "h" * 40, "b" * 40, {}, "gate", None, 0, tmp_path / "spec.md", {})
    assert held == [False]


def test_wake_is_dispatched_and_documented(jobs, monkeypatch, capsys):
    monkeypatch.setattr(F.sys, "argv", ["factory", "wake"])
    assert call(F.run) == 2
    make_job(jobs, "x", phase="build")
    monkeypatch.setattr(F.sys, "argv", ["factory", "wake", "x"])
    assert call(F.run) == 1 and "job x is build, not waiting" in capsys.readouterr().err
    for s in ("wake <job>", "active --slot K", "exit 3"):
        assert s in F.__doc__, s


# ------------------------------------------------------------------------------
# Build step 6: the races, with real processes (par_driver, FileLinear).

RACE_PATCH = (
    "F.free_gb = lambda: 100.0\n"
    "F.par_mem = lambda: {}\n"
    "F.par_usage = lambda sid=None: {'ok': True, 'why': 'under', 'wake_at': None, 'fresh': True,"
    " 'five_hour': None, 'seven_day': 10.0, 'limits': {}}\n"
    "F.gh = lambda *a, **k: __import__('subprocess').CompletedProcess(a, 0, '[]', '')\n"
)


def seed_store(root: Path) -> None:
    """The FakeLinear docs as the children's FileLinear store."""
    (root / "store.json").write_text(json.dumps({"docs": F.STORE.docs, "issues": []}))


def store_docs(root: Path) -> dict:
    return json.loads((root / "store.json").read_text())["docs"]


def race(root: Path, runs: list[tuple], extra: str = "", repo: Path | None = None, timeout: int = 120) -> list:
    """Start one child per (session, argv) behind a barrier file, then let
    them go at once. [(returncode, stdout, stderr)] in order."""
    barrier = root / "go.barrier"
    procs, ready = [], []
    for i, (sid, argv) in enumerate(runs):
        # GOO-1043: each child says it reached the barrier (a file), and the
        # barrier opens once all have; no fixed sleep.
        ready.append(root / f"go.ready.{i}")
        ready[-1].unlink(missing_ok=True)
        code = (RACE_PATCH + extra + f"open({str(ready[-1])!r}, 'w').close()\n"
                f"while not os.path.exists({str(barrier)!r}):\n    time.sleep(0.005)\n"
                f"sys.argv = ['factory'] + {list(argv)!r}\nF.run()\n")
        env = child_env(root, CLAUDE_CODE_SESSION_ID=sid, **({"PAR_REPO": str(repo)} if repo else {}))
        procs.append(subprocess.Popen([sys.executable, str(DRIVER), "--exec", code], cwd=str(TESTS), env=env,
                                      text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                      stdin=subprocess.DEVNULL))
    end = time.monotonic() + timeout
    while not all(r.exists() for r in ready):
        if time.monotonic() > end or any(p.poll() is not None for p in procs):
            break  # a child died before the barrier: its output says why
        time.sleep(0.01)
    barrier.write_text("go\n")
    out = []
    for p in procs:
        o, e = p.communicate(timeout=timeout)
        out.append((p.returncode, o, e))
    barrier.replace(root / "go.barrier.done")
    return out


def test_two_claims_for_the_last_slot_exactly_one_wins(jobs, monkeypatch):
    root = Path(F.FACTORY)
    set_par_mode("on 1 2026-11-26")
    queued_job(jobs, "q1", ["a.py"])
    queued_job(jobs, "q2", ["b.py"])
    seed_store(root)
    res = race(root, [("A", ["claim", "q1"]), ("B", ["claim", "q2"])])
    assert sorted(r[0] for r in res) == [0, 3], res
    docs = store_docs(root)
    held = [j for j in ("q1", "q2") if (docs[j].get("lease") or {}).get("session")]
    assert len(held) == 1
    assert any("no room to drive" in r[2] for r in res)


def test_two_inits_never_share_a_port_block_or_a_job_id(jobs, monkeypatch, tmp_path):
    root = Path(F.FACTORY)
    repo = git_repo(tmp_path)
    sh("git", "checkout", "-q", "develop", cwd=repo)
    set_par_mode(ON)
    seed_store(root)
    res = race(root, [("A", ["init", "fix", "the", "same", "thing"]), ("B", ["init", "fix", "the", "same", "thing"])],
               extra="F.admit = lambda *a, **k: (True, 'room')\n", repo=repo, timeout=180)
    assert [r[0] for r in res] == [0, 0], res
    docs = list(store_docs(root).values())
    assert len({d["id"] for d in docs}) == 2
    ports = sorted(json.loads((jobs / d["id"] / "job.json").read_text())["port"] for d in docs)  # local field
    assert ports[1] - ports[0] >= 3


def test_two_files_claims_on_one_file_one_parks(jobs, monkeypatch, tmp_path):
    root = Path(F.FACTORY)
    repo, sha = base_repo(tmp_path)
    set_par_mode(ON)
    for jid, sid in (("w1", "A"), ("w2", "B")):
        make_job(jobs, jid, phase="spec", base_sha=sha, lease=live(sid))
        claim_spec(jobs, jid, "backend/openapi.json")
    seed_store(root)
    res = race(root, [("A", ["files", "w1"]), ("B", ["files", "w2"])], repo=repo)
    assert sorted(r[0] for r in res) == [0, 1], res
    docs = store_docs(root)
    parked = [j for j in ("w1", "w2") if docs[j]["phase"] == "blocked"]
    assert len(parked) == 1
    p = docs[parked[0]]
    other = "w2" if parked[0] == "w1" else "w1"
    assert "claimed_at" not in p["files"] and [w["job"] for w in p["waits_on"]] == [other]
    assert docs[other]["files"]["claimed_at"]


def test_active_from_two_sessions_hands_each_job_once(jobs, monkeypatch):
    root = Path(F.FACTORY)
    set_par_mode(ON)
    queued_job(jobs, "q1", ["a.py"])
    queued_job(jobs, "q2", ["b.py"])
    seed_store(root)
    res = race(root, [("A", ["active"]), ("B", ["active"])])
    assert [r[0] for r in res] == [0, 0], res
    got = {json.loads(r[1])["id"] for r in res}
    assert got == {"q1", "q2"}
    docs = store_docs(root)
    assert {docs["q1"]["lease"]["session"], docs["q2"]["lease"]["session"]} == {"A", "B"}


def test_claim_after_reopen_against_active_one_driver(jobs, monkeypatch):
    """Session A claims the job it just reopened (the store as reopen left
    it: active, no lease) while session B runs active: exactly one holds
    the lease; the other exits 3 or gets no job."""
    root = Path(F.FACTORY)
    set_par_mode(ON)
    note = b"Proceed with the reviewed change.\n"
    queued_job(jobs, "e", ["a.py"], round=2, reopens=[{
        "from": "escalated", "to": "build", "note": "rework-2.md",
        "answered": False, "answer_sha": hashlib.sha256(note).hexdigest(),
    }])
    (jobs / "e" / "rework-2.md").write_bytes(note)
    (jobs / "e" / "answers-1.md").write_bytes(note)
    seed_store(root)
    res = race(root, [("A", ["claim", "e"]), ("B", ["active"])])
    assert store_docs(root)["e"]["lease"] is not None, res
    lease = store_docs(root)["e"]["lease"]["session"]
    a, b = res
    if lease == "A":
        assert a[0] == 0 and b[0] in (1, 3) and '"id": "e", "lease": "mine"' not in b[1], res
    else:
        assert lease == "B" and b[0] == 0 and json.loads(b[1])["id"] == "e" and a[0] == 3, res


def test_kill_switch_between_two_acquisitions(jobs, monkeypatch):
    """A holds parallel.lock in mode on; the mode file flips to off; B's
    claim returns at once by today's rules. No deadlock, no exit 6."""
    root = Path(F.FACTORY)
    set_par_mode(ON)
    queued_job(jobs, "q", ["a.py"])
    seed_store(root)
    p = hold(root, "par_lock")
    try:
        set_par_mode("off")
        t0 = time.monotonic()
        res = race(root, [("B", ["claim", "q"])])
        took = time.monotonic() - t0
    finally:
        let_go(p)
    assert res[0][0] == 0 and took < 30, res
    assert store_docs(root)["q"]["lease"]["session"] == "B"


def test_gc_beside_init_takes_turns_on_git_lock(jobs, monkeypatch, tmp_path):
    """gc --apply removes a finished job's worktree while init adds one:
    both end 0, or gc keeps the worktree (`lock busy`); never a git
    ref-lock error."""
    root = Path(F.FACTORY)
    repo = git_repo(tmp_path)
    sh("git", "checkout", "-q", "develop", cwd=repo)
    wts = repo / ".claude" / "worktrees"
    wts.mkdir(parents=True)
    sh("git", "worktree", "add", "-q", "-b", "factory/m", str(wts / "factory-m"), "develop", cwd=repo)
    set_par_mode(ON)
    make_job(jobs, "m", phase="merged", worktree=str(wts / "factory-m"), branch="factory/m")
    seed_store(root)
    res = race(root, [("A", ["gc", "--apply"]), ("B", ["init", "fix", "it"])],
               extra="F.admit = lambda *a, **k: (True, 'room')\n", repo=repo, timeout=240)
    assert [r[0] for r in res] == [0, 0], res
    assert "remove worktree factory-m" in res[0][1] or "keep worktree factory-m: lock busy" in res[0][1], res
    for r in res:
        assert ".lock': File exists" not in r[2] and "cannot lock ref" not in r[2], r


def test_wake_checks_again_under_the_lock(jobs, tmp_path, monkeypatch, capsys):
    """Spec 4.6 step 3: another session woke the job between the first
    load and the lock: exit 1, nothing changed."""
    wake_job(jobs, tmp_path, monkeypatch)
    on_env(monkeypatch)
    real = F.git

    def git(*a, **k):
        if a[:1] == ("fetch",):
            F.STORE.docs["j"].update(phase="spec", rev=F.STORE.docs["j"]["rev"] + 1, lease=live("s-other"),
                                     waits_on=[])
        return real(*a, **k)
    monkeypatch.setattr(F, "git", git)
    rev = F.STORE.docs["j"]["rev"] + 1
    assert call(F.cmd_wake, "j") == 1
    assert "job j is spec, not waiting" in capsys.readouterr().err
    assert F.STORE.docs["j"]["rev"] == rev


@pytest.mark.parametrize("cmd", ["init", "claim", "files", "wake"])
def test_locks_busy_exit_5(jobs, tmp_path, monkeypatch, capsys, cmd):
    """42: while another process holds parallel.lock, init, claim, files and
    wake exit 5 (PAR_LOCK_WAIT shortened)."""
    monkeypatch.setattr(F, "PAR_LOCK_WAIT", 0.5)
    if cmd == "init":
        init_env(monkeypatch, tmp_path)
        on_env(monkeypatch)
        args = (["fix", "it"],)
    elif cmd == "claim":
        on_env(monkeypatch)
        queued_job(jobs, "q", ["a.py"])
        args = ("q",)
    elif cmd == "files":
        files_on(jobs, monkeypatch, tmp_path, "backend/openapi.json")
        args = ("w",)
    else:
        wake_job(jobs, tmp_path, monkeypatch)
        on_env(monkeypatch)
        args = ("j",)
    fn = {"init": F.cmd_init, "claim": F.cmd_claim, "files": F.cmd_files, "wake": F.cmd_wake}[cmd]
    p = hold(Path(F.FACTORY), "par_lock")
    try:
        assert call(fn, *args) == 5
    finally:
        let_go(p)
    assert "lock busy" in capsys.readouterr().err


def test_a_deleted_migration_is_never_refused(jobs, tmp_path, monkeypatch, capsys):
    """Spec 4.5 and the plan: deletions are left out of the migration
    refusal, so removing an unlisted migration (as the refusal asks) commits."""
    wt = migration_commit(jobs, tmp_path, monkeypatch)
    set_par_mode("shadow")
    _write(wt, "backend/alembic/versions/0002_j.py")
    assert call(F.cmd_commit, "j", ["-m", "feat: m"]) == 0
    set_par_mode(ON)
    sh("git", "rm", "-q", "backend/alembic/versions/0002_j.py", cwd=wt)
    assert call(F.cmd_commit, "j", ["-m", "chore: drop m"]) == 0
    assert "COMMITTED" in capsys.readouterr().out


# Item 5, fix round m56: the minors and nits of the Step 5 review 3 and the
# Step 6 review 1. Each test fails on par-m56/before/factory.

from test_verify_s1 import vjobs  # noqa: E402,F401
from test_verify_s2 import JID as VJID, vt  # noqa: E402,F401

def _reopenable(jobs, tmp_path, monkeypatch, claimed: bool = True, **kw) -> Path:
    """A parked (pr-open) job j on a real clone, with a note file; its claim
    is current when `claimed`."""
    wt = wake_job(jobs, tmp_path, monkeypatch)
    d = F.STORE.docs["j"]
    for k in ("waits_on", "waiting_since"):
        d.pop(k, None)
    sha = claim_spec(jobs, "j", "a.py")
    d.update({"phase": "pr-open", "created": "2026-11-27T09:00:00",
              "files": {**CLAIMED, "spec_sha": sha} if claimed else {"spec_sha": sha, "predicted": ["a.py"]},
              **kw})
    (tmp_path / "n.md").write_text("rework\n")
    return wt


def test_m56_claim_gate_covers_spec_to_review_approve_and_pushed(jobs, monkeypatch, tmp_path, capsys):
    """Step 6 review 1, minor 2 (probe p2): in mode on, spec to review,
    approve or pushed needs the current claim too, so spec -> review ->
    build cannot reach the build without one."""
    files_on(jobs, monkeypatch, tmp_path, "backend/openapi.json")
    for ph in ("review", "approve", "pushed"):
        assert call(F.cmd_set, "w", [f"phase={ph}", "round=1"]) == 1, ph
        assert "job w has no current claim: run F files w" in capsys.readouterr().err
    assert F.STORE.docs["w"]["phase"] == "spec"
    assert call(F.cmd_files, "w") == 0
    capsys.readouterr()
    assert call(F.cmd_set, "w", ["phase=review", "round=1"]) == 0
    assert call(F.cmd_set, "w", ["phase=build"]) == 0
    capsys.readouterr()


def test_m56_claim_gate_on_entry_to_build_review_and_approve_from_any_phase(jobs, monkeypatch, tmp_path, capsys):
    """Item 5 (a): every move into build, review or approve in mode on needs
    a current claim. Past the spec, a job created before the mode-on date
    (spec 10.3: it needs no claim) and the owner pass; shadow and off are
    today's."""
    files_on(jobs, monkeypatch, tmp_path, "backend/openapi.json")
    d = F.STORE.docs["w"]
    d.update(phase="review", created="2026-11-27T09:00:00")
    for ph in ("build", "approve"):
        assert call(F.cmd_set, "w", [f"phase={ph}"]) == 1, ph
        assert "job w has no current claim" in capsys.readouterr().err
    d.update(phase="approve")
    assert call(F.cmd_set, "w", ["phase=review"]) == 1
    capsys.readouterr()
    assert F.STORE.docs["w"]["phase"] == "approve"
    F.STORE.docs["w"]["created"] = "2026-11-26T08:00:00"          # on the mode-on date: no pass
    assert call(F.cmd_set, "w", ["phase=review"]) == 1
    capsys.readouterr()
    F.STORE.docs["w"]["created"] = "2026-11-25T09:00:00"          # before the mode-on date
    assert call(F.cmd_set, "w", ["phase=review"]) == 0
    capsys.readouterr()
    F.STORE.docs["w"].update(created="2026-11-27T09:00:00", phase="review")
    for bad in (None, "garbage"):                                 # no readable date: no pass
        F.STORE.docs["w"]["created"] = bad
        assert call(F.cmd_set, "w", ["phase=build"]) == 1, bad
        capsys.readouterr()
    for mode in ("shadow", "off"):
        set_par_mode(mode)
        F.STORE.docs["w"]["phase"] = "review"
        assert call(F.cmd_set, "w", ["phase=build"]) == 0, mode
        capsys.readouterr()
    set_par_mode(ON)
    F.STORE.docs["w"]["phase"] = "review"
    as_owner(monkeypatch)
    assert call(F.cmd_set, "w", ["phase=build"]) == 0
    capsys.readouterr()


def test_the_claim_refusal_past_the_spec_names_the_way_back(jobs, monkeypatch, tmp_path, capsys):
    """GOO-867 (10): past the spec, a move into build, review or approve with
    no current claim said `run F files <id>`, and F files refuses outside the
    spec stage: a loop. The refusal names the way back to the spec, and that
    way works."""
    files_on(jobs, monkeypatch, tmp_path, "backend/openapi.json")
    assert call(F.cmd_files, "w") == 0
    assert call(F.cmd_set, "w", ["phase=build", "round=1"]) == 0
    claim_spec(jobs, "w", "backend/openapi.json", "Makefile")       # the spec changed
    capsys.readouterr()
    assert call(F.cmd_set, "w", ["phase=review"]) == 1
    assert "run F files w in the spec stage (F set w phase=spec first)" in capsys.readouterr().err
    assert call(F.cmd_files, "w") == 2                               # as the refusal says: not here
    assert call(F.cmd_set, "w", ["phase=spec"]) == 0
    assert call(F.cmd_files, "w") == 0
    assert call(F.cmd_set, "w", ["phase=review"]) == 0
    claim_spec(jobs, "w", "backend/openapi.json")                   # changed again, then parked
    assert call(F.cmd_set, "w", ["phase=blocked"]) == 0
    capsys.readouterr()
    (tmp_path / "n.md").write_text("rework\n")
    assert call(F.cmd_reopen, "w", ["--to", "build", "--note", str(tmp_path / "n.md")]) == 1
    assert "(F reopen w --to spec first)" in capsys.readouterr().err
    F.STORE.docs["w"]["pr"] = 7
    assert call(F.cmd_reopen, "w", ["--to", "build", "--note", str(tmp_path / "n.md")]) == 1
    assert "only the owner reopens it" in capsys.readouterr().err


def test_m56_a_held_claim_moves_through_every_phase(jobs, monkeypatch, tmp_path, capsys):
    """The gate stops nothing that holds its claim: spec, build, review,
    build, review, approve, build again."""
    files_on(jobs, monkeypatch, tmp_path, "backend/openapi.json")
    assert call(F.cmd_files, "w") == 0
    for ph in ("build", "review", "build", "review", "approve", "build"):
        assert call(F.cmd_set, "w", [f"phase={ph}"]) == 0, ph
    capsys.readouterr()


def test_m56_set_refuses_a_phase_change_of_a_waiting_job_in_mode_on(jobs, tmp_path, monkeypatch, capsys):
    """Step 6 review 1, minor 3 (probes p2b, p2c): in mode on no session
    moves a waiting job out of its wait with F set (only F wake does), so
    `F set phase=pr-open` then `F reopen --to build` cannot pass the claim.
    A key that is not the phase still sets; the owner, shadow and off are
    today's."""
    wake_job(jobs, tmp_path, monkeypatch)
    F.STORE.docs["j"]["files"].pop("claimed_at")
    F.STORE.docs["j"]["lease"] = None
    on_env(monkeypatch)
    rev = F.STORE.docs["j"]["rev"]
    for ph in ("pr-open", "escalated", "abandoned"):
        assert call(F.cmd_set, "j", [f"phase={ph}"]) == 1, ph
        assert "job j waits: only F wake sends it back" in capsys.readouterr().err
    d = F.STORE.docs["j"]
    assert d["phase"] == "blocked" and d["rev"] == rev and d["waits_on"]
    assert call(F.cmd_set, "j", ["hold=owner asked"]) == 0
    assert call(F.cmd_set, "j", ["hold=null"]) == 0
    capsys.readouterr()
    for mode in ("shadow", "off"):
        set_par_mode(mode)
        assert call(F.cmd_set, "j", ["phase=pr-open"]) == 0, mode
        capsys.readouterr()
        F.STORE.docs["j"]["phase"] = "blocked"
    set_par_mode(ON)
    as_owner(monkeypatch)
    assert call(F.cmd_set, "j", ["phase=pr-open"]) == 0
    capsys.readouterr()


def test_m56_reopen_into_build_review_or_approve_needs_the_claim_in_mode_on(jobs, tmp_path, monkeypatch, capsys):
    """Item 5 (a): F reopen --to build, review or approve is a way into the
    gated phases. In mode on, without a current claim it exits 1 before
    anything changes; with one it reopens; spec stays open (F files claims
    there). A job created before the mode-on date and the owner pass."""
    _reopenable(jobs, tmp_path, monkeypatch, claimed=False, pr=7)
    on_env(monkeypatch)
    rev = F.STORE.docs["j"]["rev"]
    note = str(tmp_path / "n.md")
    for to in ("build", "review", "approve"):
        assert call(F.cmd_reopen, "j", ["--to", to, "--note", note]) == 1, to
        assert "job j has no current claim" in capsys.readouterr().err
    assert F.STORE.docs["j"]["rev"] == rev and F.STORE.docs["j"]["phase"] == "pr-open"
    F.STORE.docs["j"]["created"] = "2026-11-20T09:00:00"
    assert call(F.cmd_reopen, "j", ["--to", "build", "--note", note]) == 0
    capsys.readouterr()
    F.STORE.docs["j"].update(phase="pr-open", created="2026-11-27T09:00:00", round=2)
    F.STORE.docs["j"]["files"]["claimed_at"] = 1
    assert call(F.cmd_reopen, "j", ["--to", "build", "--note", note]) == 0
    capsys.readouterr()
    assert F.STORE.docs["j"]["phase"] == "build"


def test_m56_reopen_from_a_spec_escalation_gets_no_date_pass(jobs, tmp_path, monkeypatch, capsys):
    """An escalation that stopped in the spec never claimed: its reopen
    into the build reads as a move out of spec, with no date pass."""
    _reopenable(jobs, tmp_path, monkeypatch, claimed=False, kind="DEFECT", escalated_stage="spec",
                created="2026-11-20T09:00:00")
    F.STORE.docs["j"]["phase"] = "escalated"
    on_env(monkeypatch)
    assert call(F.cmd_reopen, "j", ["--to", "build", "--note", str(tmp_path / "n.md")]) == 1
    assert "job j has no current claim" in capsys.readouterr().err


def test_m56_the_waiting_job_bypass_of_p2b_is_closed(jobs, tmp_path, monkeypatch, capsys):
    """Probe p2b reversed: the chain set pr-open, reopen --to build ends
    at the first step, and the job keeps waiting."""
    wake_job(jobs, tmp_path, monkeypatch)
    F.STORE.docs["j"]["files"].pop("claimed_at")
    on_env(monkeypatch)
    note = tmp_path / "n.md"
    note.write_text("rework\n")
    assert call(F.cmd_reopen, "j", ["--to", "spec"]) == 1
    assert call(F.cmd_set, "j", ["phase=pr-open"]) == 1
    assert call(F.cmd_reopen, "j", ["--to", "build", "--note", str(note)]) == 1
    capsys.readouterr()
    d = F.STORE.docs["j"]
    assert d["phase"] == "blocked" and d["waits_on"] and "claimed_at" not in d["files"]


def test_m56_a_failed_github_answer_marks_github_down_for_the_command(jobs, monkeypatch):
    """Item 5 (c): after the first failed holder read, a refusal from gh as
    well as no answer, GitHub is down for the rest of the command: no
    other read starts, and each holder reads as unmerged with an unknown
    set (the safe side)."""
    calls = []

    def gh(*a, timeout=None, **kw):
        calls.append(a)
        return subprocess.CompletedProcess(a, 1, "", "HTTP 502")
    monkeypatch.setattr(F, "gh", gh)
    cache: dict = {}
    assert F._gh_read("pr", "view", "1", cache=cache) is not None
    assert cache.get("gh_down") is True
    assert F._gh_read("pr", "view", "2", cache=cache) is None and len(calls) == 1
    h = {"id": "h", "phase": "pr-open", "pr": 3}
    assert F.unmerged(h, cache) is True and F._pr_files(h, cache) == "unknown" and len(calls) == 1


def test_m56_reopen_picks_its_port_under_the_parallel_lock_in_mode_on(jobs, tmp_path, monkeypatch, capsys):
    """Step 6 review 1, minor 6 (probe p4): in mode on the reopen's port
    repair and its save run inside parallel.lock (spec 5.4), as F init and
    F wake do; a busy lock exits 5 before anything is written. Off picks
    with no lock, as today."""
    _reopenable(jobs, tmp_path, monkeypatch)
    port = F.load("j")["port"]
    on_env(monkeypatch)
    running_job(jobs, "o", ["zzz.py"], port=port)
    seen = []
    real = F.allocate_port
    monkeypatch.setattr(F, "allocate_port", lambda job: seen.append(F._PAR_LOCK.fd is not None) or real(job))
    saves = []
    real_save = F.save
    monkeypatch.setattr(F, "save", lambda d: saves.append(F._PAR_LOCK.fd is not None) or real_save(d))
    note = str(tmp_path / "n.md")
    monkeypatch.setattr(F, "PAR_LOCK_WAIT", 0.3)
    rev = F.STORE.docs["j"]["rev"]
    p = hold(Path(F.FACTORY), "par_lock")
    try:
        assert call(F.cmd_reopen, "j", ["--to", "build", "--note", note]) == 5
    finally:
        let_go(p)
    assert "lock busy" in capsys.readouterr().err
    assert F.STORE.docs["j"]["rev"] == rev and not (F.JOBS / "j" / "rework-3.md").exists()
    assert call(F.cmd_reopen, "j", ["--to", "build", "--note", note]) == 0
    capsys.readouterr()
    assert seen == [True] and saves[-1] is True and F.load("j")["port"] != port
    F.STORE.docs["j"].update(phase="pr-open", round=2)
    set_par_mode("off")
    seen.clear()
    F.STORE.docs["o"]["phase"] = "build"
    (F.JOBS / "j" / "job.json").write_text(json.dumps({"worktree": F.load("j")["worktree"], "port": port}))
    assert call(F.cmd_reopen, "j", ["--to", "build", "--note", note]) == 0
    capsys.readouterr()
    assert seen == [False]
    set_par_mode("shadow")                                       # shadow: no lock, no new exit 5
    F.STORE.docs["j"].update(phase="pr-open", round=2)
    p = hold(Path(F.FACTORY), "par_lock")
    try:
        assert call(F.cmd_reopen, "j", ["--to", "build", "--note", note]) == 0
    finally:
        let_go(p)
    capsys.readouterr()


def test_m56_wake_without_a_fast_forward_keeps_base_sha(jobs, tmp_path, monkeypatch, capsys):
    """Step 6 review 1, minor 1 (probe p1): base_sha moves only with the
    fast-forward (spec 4.6 step 5); a branch with its own commit keeps its
    develop base, so its change stays in base...HEAD."""
    wt = wake_job(jobs, tmp_path, monkeypatch)
    old = F.STORE.docs["j"]["base_sha"]
    (wt / "own.py").write_text("x = 1\n")
    sh("git", "add", "own.py", cwd=wt)
    sh("git", "commit", "-qm", "the first spec's build", cwd=wt)
    on_env(monkeypatch)
    assert call(F.cmd_wake, "j") == 0
    out = json.loads(capsys.readouterr().out)
    assert out["ff"] is False and out["base_sha"] == old
    d = F.STORE.docs["j"]
    assert d["base_sha"] == old
    assert F.changed_files({**d, "worktree": str(wt)}) == ["own.py"]


def test_m56_after_a_no_ff_wake_an_unchanged_rebuild_reads_already_committed(jobs, tmp_path, monkeypatch, capsys):
    """Probe p1b reversed: round 1 after the re-spec with nothing new is
    `already committed` (exit 0), not `nothing to commit` (exit 1)."""
    wt = wake_job(jobs, tmp_path, monkeypatch, reopens=[{"from": "escalated", "to": "spec"}])
    gitleaks_ok(monkeypatch)
    (wt / "own.py").write_text("x = 1\n")
    sh("git", "add", "own.py", cwd=wt)
    sh("git", "commit", "-qm", "the first spec's build", cwd=wt)
    on_env(monkeypatch)
    assert call(F.cmd_wake, "j") == 0
    capsys.readouterr()
    F.STORE.docs["j"].update(phase="build", round=1)
    (F.JOBS / "j" / "build.md").write_text("STATUS: READY\nCOMMIT: feat: own\n")
    assert call(F.cmd_commit, "j", []) == 0
    assert "already committed" in capsys.readouterr().out


def test_m56_wake_fetch_has_the_timeout_in_every_mode(jobs, tmp_path, monkeypatch, capsys):
    """Step 6 review 1, nit 7: F wake is a new command, so its fetch gets
    PAR_GIT_TIMEOUT in mode off too (through _git_call); no other mode-off
    git call changes."""
    wake_job(jobs, tmp_path, monkeypatch)
    s5_env(monkeypatch)
    as_owner(monkeypatch)
    set_par_mode("off")
    seen = []
    real = F._git_call
    monkeypatch.setattr(F, "_git_call", lambda args, cwd, kw: seen.append(list(args)[:1]) or real(args, cwd, kw))
    assert call(F.cmd_wake, "j") == 0
    capsys.readouterr()
    assert seen == [["fetch"]]


def test_m56_wake_fetch_that_hangs_in_mode_off_exits_5(jobs, tmp_path, monkeypatch, capsys):
    """Nit 7: a hung fetch in mode off is killed after PAR_GIT_TIMEOUT and
    exits 5 with nothing changed."""
    wake_job(jobs, tmp_path, monkeypatch)
    s5_env(monkeypatch)
    as_owner(monkeypatch)
    set_par_mode("off")
    monkeypatch.setattr(F, "PAR_GIT_TIMEOUT", 0.5)
    hang = tmp_path / "hang"
    hang.write_text("#!/bin/sh\nsleep 30\n")
    hang.chmod(0o755)
    sh("git", "remote", "set-url", "origin", f"ext::{hang}", cwd=F.REPO)
    sh("git", "config", "protocol.ext.allow", "always", cwd=F.REPO)
    rev = F.STORE.docs["j"]["rev"]
    t0 = time.time()
    assert call(F.cmd_wake, "j") == 5
    assert time.time() - t0 < 10
    assert "no answer in" in capsys.readouterr().err and F.STORE.docs["j"]["rev"] == rev


def test_m56_verify_env_busy_parallel_lock_exits_5_not_a_fatal_skip(vt, monkeypatch, capsys):
    """Step 6 review 1, minor 4 (probe p3): in mode on a parallel.lock that
    stays busy past PAR_LOCK_WAIT is `lock busy; run again` (exit 5, which
    every skill runs again), never a fatal skip that the skill's verify-env
    table escalates on the second one."""
    from test_verify_s1 import set_mode as set_vmode
    set_vmode("gate 2026-01-01")
    monkeypatch.setattr(F, "budget_state", lambda: {"go": True})
    monkeypatch.setattr(F.shutil, "disk_usage", lambda p: types.SimpleNamespace(total=2e12, used=0, free=1e12))
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", SID)
    F.STORE.docs[VJID]["lease"] = live(SID)
    set_par_mode(ON)
    monkeypatch.setattr(F, "PAR_LOCK_WAIT", 0.3)
    p = hold(Path(F.FACTORY), "par_lock")
    try:
        rc = call(F.cmd_verify_env, VJID, ["1"])
    finally:
        let_go(p)
    got = capsys.readouterr()
    assert rc == 5 and "lock busy; run again" in got.err and '"fatal"' not in got.out, got


# Item 5, fix round m56 (g): the 16 tests of review par6-1
# (review-par6-1/kill/test_review_par6_1_kill.py), each of which kills a
# mutant that survived the Step 6 suite (R30 is equivalent; k30 pins its
# rule). Moved here unchanged but for the module prefix.

def test_k03_owner_claim_in_mode_on_is_never_refused_by_admit(jobs, monkeypatch, capsys):
    """cmd_claim: admit runs only for a session caller; the owner takes
    today's body (a lease never refuses the owner)."""
    on_env(monkeypatch, slots=1)
    running_job(jobs, "r", ["r.py"])
    queued_job(jobs, "q", ["a.py"])
    as_owner(monkeypatch)
    assert call(F.cmd_claim, "q") == 0
    assert "no room" not in capsys.readouterr().err


def test_k04_claim_reads_the_phase_again_under_the_lock(jobs, monkeypatch, capsys):
    """A job parked between the first read and parallel.lock is not leased."""
    on_env(monkeypatch)
    queued_job(jobs, "q", ["a.py"])
    real = F.par_lock
    seen = []

    def racing_lock(*a, **k):
        if not seen:
            seen.append(1)
            F.STORE.docs["q"]["phase"] = "blocked"      # another session parks q meanwhile
        return real(*a, **k)

    monkeypatch.setattr(F, "par_lock", racing_lock)
    assert call(F.cmd_claim, "q") == 1
    assert "only active jobs take a lease" in capsys.readouterr().err
    assert F.STORE.docs["q"]["lease"] is None


def test_k05_owner_active_in_mode_on_reads_as_today(jobs, monkeypatch, capsys):
    """cmd_active: _active_on is for a session caller; the owner gets today's
    answer (the top job, no lease taken), not exit 3 from the slot cap."""
    on_env(monkeypatch, slots=1)
    running_job(jobs, "r", ["r.py"])
    queued_job(jobs, "q", ["a.py"])
    as_owner(monkeypatch)
    assert call(F.cmd_active, []) == 0
    assert json.loads(capsys.readouterr().out)["id"] == "q"
    assert F.STORE.docs["q"]["lease"] is None


def test_k06_slots_0_still_drives_a_queued_job(jobs, monkeypatch, capsys):
    """Spec 11.2 #10: lowering the slots strands nothing. With --slots 0,
    `F active` (slot 1) still hands a queued job (slots 0 refuses only new
    jobs)."""
    on_env(monkeypatch, slots=0)
    queued_job(jobs, "q", ["a.py"])
    assert call(F.cmd_active, []) == 0
    assert json.loads(capsys.readouterr().out)["id"] == "q"
    assert F.STORE.docs["q"]["lease"]["session"] == SID


def test_k11_init_in_mode_on_fetches_before_the_lock(jobs, monkeypatch, tmp_path, capsys):
    """Spec 5.4/appendix: in mode on, F init fetches before parallel.lock
    and skips the fetch inside; the new job's base is today's develop."""
    wt = init_env(monkeypatch, tmp_path)
    other = _clone(tmp_path, "other")
    sh("git", "checkout", "-q", "develop", cwd=other)
    (other / "new.txt").write_text("n\n")
    sh("git", "add", "new.txt", cwd=other)
    sh("git", "commit", "-qm", "develop moves", cwd=other)
    sh("git", "push", "-q", "origin", "develop", cwd=other)
    tip = sh("git", "rev-parse", "develop", cwd=other)
    on_env(monkeypatch)
    assert call(F.cmd_init, ["fix", "it"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert F.STORE.docs[data["id"]]["base_sha"] == tip
    assert sh("git", "rev-parse", "origin/develop", cwd=wt) == tip


def test_k19_a_missing_spec_is_no_current_claim(jobs, monkeypatch, tmp_path, capsys):
    """files_current fails to the safe side: no readable spec.md, no build."""
    files_on(jobs, monkeypatch, tmp_path, "backend/src/x.py")
    assert call(F.cmd_files, "w") == 0
    capsys.readouterr()
    assert F.STORE.docs["w"]["files"].get("claimed_at")
    spec = F.JOBS / "w" / "spec.md"
    spec.replace(spec.with_name("spec.md.moved"))
    assert call(F.cmd_set, "w", ["phase=build", "round=1"]) == 1
    assert "has no current claim" in capsys.readouterr().err


def test_k21_an_unknown_holder_is_soft_at_f_files(jobs, monkeypatch, tmp_path, capsys):
    """Spec 4.1 rule U: "An unknown set is soft for claims". A running job
    past the spec with no claim and no commit does not park a new claim."""
    files_on(jobs, monkeypatch, tmp_path, "backend/src/x.py")
    make_job(jobs, "u", phase="build", lease=live(), files=None, linear="GOO-8")
    assert F.claim_of(F.load("u"), {}) == "unknown"
    assert call(F.cmd_files, "w") == 0
    capsys.readouterr()
    d = F.STORE.docs["w"]
    assert d["phase"] == "spec" and d["files"].get("claimed_at")


def test_k24_files_reads_the_job_again_under_the_lock(jobs, monkeypatch, tmp_path, capsys):
    """A job that left the spec stage between the checks and parallel.lock
    (escalated meanwhile) gets no claim: exit 2, nothing saved."""
    files_on(jobs, monkeypatch, tmp_path, "backend/src/x.py")
    real = F.par_lock
    seen = []

    def racing_lock(*a, **k):
        if not seen:
            seen.append(1)
            F.STORE.docs["w"]["phase"] = "escalated"
        return real(*a, **k)

    monkeypatch.setattr(F, "par_lock", racing_lock)
    assert call(F.cmd_files, "w") == 2
    assert "F files runs in the spec stage" in capsys.readouterr().err
    assert not (F.STORE.docs["w"].get("files") or {}).get("claimed_at")


def test_k27_files_outside_spec_keeps_only_a_current_claim(jobs, monkeypatch, tmp_path, capsys):
    """Plan Q2: outside spec, `claim kept` needs claimed_at AND the spec_sha
    of the section as it is now; a spec edited after the claim exits 2."""
    files_on(jobs, monkeypatch, tmp_path, "backend/src/x.py")
    assert call(F.cmd_files, "w") == 0
    assert call(F.cmd_set, "w", ["phase=build", "round=1"]) == 0
    capsys.readouterr()
    assert call(F.cmd_files, "w") == 0
    assert json.loads(capsys.readouterr().out) == {"claim": "kept"}
    claim_spec(jobs, "w", "backend/src/y.py")
    assert call(F.cmd_files, "w") == 2
    assert "F files runs in the spec stage" in capsys.readouterr().err


def test_k29_wake_repairs_a_port_another_active_job_uses(jobs, tmp_path, monkeypatch, capsys):
    """Spec 4.6 step 6: the wake does the reopen's port repair."""
    wake_job(jobs, tmp_path, monkeypatch)
    port = F.load("j")["port"]
    on_env(monkeypatch)
    running_job(jobs, "o", ["zzz.py"], port=port)
    assert F.load("o")["port"] == port
    assert call(F.cmd_wake, "j") == 0
    capsys.readouterr()
    assert F.load("j")["port"] != port


def test_k30_wake_refuses_a_hard_relation_to_its_parked_spec_list(jobs, tmp_path, monkeypatch, capsys):
    """Spec 4.6 step 4 as amended by the wait/wake polish (2026-12-01): a
    running job on the woken job's parked spec list refuses the wake (exit
    7; GOO-867 (12): not 4, which Linear being down exits), as slot_answer
    already does before it lists a wake; a job with no spec list is left to
    F files."""
    wake_job(jobs, tmp_path, monkeypatch)
    on_env(monkeypatch)
    running_job(jobs, "r", ["a.py"], port=4999)
    assert call(F.cmd_wake, "j") == 7
    assert json.loads(capsys.readouterr().out)["blocked_by"][0]["job"] == "r"
    F.STORE.offline = True
    assert call(F.cmd_wake, "j") == 4                               # Linear down: its own code
    assert "Linear unreachable" in capsys.readouterr().err
    F.STORE.offline = False
    F.STORE.docs["j"]["files"] = {k: v for k, v in CLAIMED.items() if k != "predicted"}
    assert call(F.cmd_wake, "j") == 0
    assert json.loads(capsys.readouterr().out)["phase"] == "spec"


def test_k31_wake_in_shadow_counts_only_this_macs_jobs(jobs, tmp_path, monkeypatch, capsys):
    """Spec 4.6 step 4, modes off and shadow: no other job homed HERE is
    active. A job driven on the other Mac does not refuse the wake."""
    wake_job(jobs, tmp_path, monkeypatch)
    s5_env(monkeypatch)
    usage_file(SID)
    set_par_mode("shadow")
    make_job(jobs, "m", phase="build", home="mbp", lease=live(host="mbp"), port=4999, linear="GOO-9")
    assert call(F.cmd_wake, "j") == 0
    assert json.loads(capsys.readouterr().out)["phase"] == "spec"


def test_k35_wake_keeps_a_branch_with_its_own_commit(jobs, tmp_path, monkeypatch, capsys):
    """Spec 4.6 step 5: a branch with a commit of its own is not merged
    (clean worktree): the job wakes, HEAD stays, a wake-no-ff row."""
    wt = wake_job(jobs, tmp_path, monkeypatch)
    (wt / "own.py").write_text("x = 1\n")
    sh("git", "add", "own.py", cwd=wt)
    sh("git", "commit", "-qm", "own", cwd=wt)
    own = sh("git", "rev-parse", "HEAD", cwd=wt)
    on_env(monkeypatch)
    assert call(F.cmd_wake, "j") == 0
    out = json.loads(capsys.readouterr().out)
    assert out["ff"] is False and sh("git", "rev-parse", "HEAD", cwd=wt) == own
    assert [r["kind"] for r in log_rows()] == ["wake-no-ff", "wake"]


def test_k36_shadow_reopens_a_waiting_job_as_today(jobs, tmp_path, monkeypatch, capsys):
    """Shadow changes no decision: only mode on refuses a waiting job's
    reopen; in shadow (and off) `F reopen --to spec` exits 0 as today."""
    wake_job(jobs, tmp_path, monkeypatch)
    s5_env(monkeypatch)
    usage_file(SID)
    set_par_mode("shadow")
    assert call(F.cmd_reopen, "j", ["--to", "spec"]) == 0
    capsys.readouterr()
    assert F.STORE.docs["j"]["phase"] == "spec"


def test_k39_commit_reads_no_job_list_without_a_migration_path(jobs, monkeypatch):
    """Spec 4.5: the migration refusal reads the job list only when a
    migration path is present (a commit with none needs no Linear list)."""
    d = {"id": "w", "files": {"predicted": ["a.py"], "implied": []}}

    def boom():
        raise AssertionError("all_jobs read")

    monkeypatch.setattr(F, "all_jobs", boom)
    assert F.commit_migration_refusal(d, ["a.py", "backend/src/b.py"]) == []


def test_k_d06_a_helper_bug_in_ci_freshness_reads_unknown(jobs, monkeypatch):
    """D-d: "a helper bug here must never read as fresh". An unexpected
    exception inside the check is `unknown`, never `fresh`."""
    g = FakeGH()
    monkeypatch.setattr(F, "gh", g)
    assert F.ci_freshness("7", HEAD)["verdict"] == "fresh"
    commit(g, "g" * 40, T_RUN_EPOCH + 30, *F.CI_STALE_EXEMPT)
    monkeypatch.setattr(F, "CI_STALE_EXEMPT", None)       # `n in None` raises TypeError inside the try
    fr = F.ci_freshness("7", HEAD)
    assert fr["verdict"] == "unknown" and "TypeError" in fr["why"]


# Item 5, final minors round: the 6 tests of review parm56-1
# (review-parm56-1/stage/factory/tests/test_review_parm56_1_kill.py), each
# of which kills a mutant that survived the stage's suite (X01, X03, X04,
# X05, X15, X16, X25), moved here unchanged but for the module prefix, the
# verify fixtures' import and kx05's check that nothing was saved; then the
# date pass that needs a built job
# (review parm56-1, minor 1, with its probe r13 as the regression test).

from test_verify_s5 import BT as V5BT, JID as V5JID, parked as v5_parked, v5  # noqa: E402,F401

KX_NEW = "2026-11-27T10:00:00"      # created after the mode-on date (2026-11-26): no date pass
KX_OLD = "2026-11-20T10:00:00"      # created before it


def _kx_spec_job(jobs, monkeypatch, tmp_path, **kw):
    files_job(jobs, monkeypatch, tmp_path, None, jid="w")
    on_env(monkeypatch)
    d = F.STORE.docs["w"]
    d.update({"lease": live(SID), "created": KX_NEW, **kw})
    sha = claim_spec(jobs, "w", "backend/src/x.py")
    d["files"] = {"spec_sha": sha, "predicted": ["backend/src/x.py"]}
    (tmp_path / "n.md").write_text("rework\n")
    return d


def _kx_past_the_gate(monkeypatch):
    """ensure_worktree is the first step after every reopen check: stop
    there with exit 9, so a test sees which side of the gate it ended on."""
    monkeypatch.setattr(F, "ensure_worktree", lambda d: F.die("past the gate", 9))


def test_kx01_backtest_env_busy_parallel_lock_exits_5(v5, capsys, monkeypatch):
    """X01: `verify-env <job> backtest` also exits 5 on VERIFY_LOCK_BUSY,
    never a skip."""
    v5_parked(v5, monkeypatch, {"phase": "merged", "base_sha": v5.base, "pushed_head": v5.head, "pr": None})
    monkeypatch.setattr(F, "make_agent_env", lambda *a, **k: F.VERIFY_LOCK_BUSY)
    rc = call(F.cmd_verify_env, V5JID, [V5BT, "--proof", "pytest", "--expect", "PASS"])
    got = capsys.readouterr()
    assert rc == 5 and "lock busy; run again" in got.err and '"skip"' not in got.out, got


def test_kx03_kx04_wake_fetch_that_fails_in_mode_off_exits_5(jobs, tmp_path, monkeypatch, capsys):
    """X03, X04: in mode off a fetch that fails at once (an unreachable
    remote, not a hang) is exit 5 with nothing changed, as git(net=True)
    was before m56."""
    wake_job(jobs, tmp_path, monkeypatch)
    s5_env(monkeypatch)
    as_owner(monkeypatch)
    set_par_mode("off")
    sh("git", "remote", "set-url", "origin", str(tmp_path / "no-such-origin.git"), cwd=F.REPO)
    rev = F.STORE.docs["j"]["rev"]
    assert call(F.cmd_wake, "j") == 5
    assert "git remote unreachable" in capsys.readouterr().err
    assert F.STORE.docs["j"]["rev"] == rev and F.STORE.docs["j"]["phase"] == "blocked"


def test_kx05_a_refused_reopen_touches_no_worktree(jobs, monkeypatch, tmp_path, capsys):
    """X05: the claim gate of F reopen runs before ensure_worktree and
    sync_worktree (fix round m56 notes: 'before the worktree or any file
    is touched')."""
    _kx_spec_job(jobs, monkeypatch, tmp_path, phase="pr-open", pr=7)
    rev = F.STORE.docs["w"]["rev"]
    seen = []
    monkeypatch.setattr(F, "ensure_worktree", lambda d: seen.append("ensure"))
    monkeypatch.setattr(F, "sync_worktree", lambda d: seen.append("sync"))
    assert call(F.cmd_reopen, "w", ["--to", "build", "--note", str(tmp_path / "n.md")]) == 1
    assert "has no current claim" in capsys.readouterr().err and seen == []
    assert F.STORE.docs["w"]["rev"] == rev and not (jobs / "w" / "rework-2.md").exists()


def test_kx15_the_owner_leaves_spec_only_with_a_claim(jobs, monkeypatch, tmp_path, capsys):
    """X15: claim_problem 'A move out of `spec` passes only with a current
    claim, for every caller': the owner too."""
    _kx_spec_job(jobs, monkeypatch, tmp_path)
    as_owner(monkeypatch)
    for ph in ("build", "review"):
        assert call(F.cmd_set, "w", [f"phase={ph}", "round=1"]) == 1, ph
        assert "has no current claim" in capsys.readouterr().err
    assert F.STORE.docs["w"]["phase"] == "spec"


def test_kx16_an_old_escalation_without_a_stage_gets_the_date_pass(jobs, monkeypatch, tmp_path, capsys):
    """X16: an escalation with no escalated_stage (escalated before the
    field) of a job created before the mode-on date reads as parked, not
    as a move out of spec: its reopen into the build passes the gate."""
    _kx_spec_job(jobs, monkeypatch, tmp_path, phase="escalated", kind="DEFECT", round=1, created=KX_OLD)
    recorded_note("w", tmp_path / "n.md")
    _kx_past_the_gate(monkeypatch)
    assert call(F.cmd_reopen, "w", ["--to", "build", "--note", str(tmp_path / "n.md")]) == 9
    capsys.readouterr()


def test_kx25_reopen_to_spec_needs_no_claim_in_mode_on(jobs, monkeypatch, tmp_path, capsys):
    """X25: spec is where F files claims, so F reopen --to spec (and F set
    back to spec) is never refused for a missing claim."""
    _kx_spec_job(jobs, monkeypatch, tmp_path, phase="escalated", kind="DEFECT", escalated_stage="build", round=1)
    recorded_note("w", tmp_path / "n.md")
    _kx_past_the_gate(monkeypatch)
    assert call(F.cmd_reopen, "w", ["--to", "spec", "--note", str(tmp_path / "n.md")]) == 9
    capsys.readouterr()
    F.STORE.docs["w"].update(phase="review", round=1, lease=live(SID))
    assert call(F.cmd_set, "w", ["phase=spec"]) == 0
    capsys.readouterr()


# -- the date pass needs a job that has built (review parm56-1, minor 1) --

KX_TWO = "s-two"
KX_MSG = "has no current claim: run F files"


def _second_session_job(jobs, monkeypatch, tmp_path, jid="w", created=KX_NEW, **kw):
    """Review parm56-1's `second_session_job`: job `jid` in spec, homed
    here, whose lease is the second session's, with spec.md naming one
    file and no claim (no F files ran). Round 0, as F init leaves it."""
    kw.setdefault("round", 0)
    files_job(jobs, monkeypatch, tmp_path, None, jid=jid)
    on_env(monkeypatch, sid=KX_TWO)
    d = F.STORE.docs[jid]
    d.update(created=created, lease=live(KX_TWO), **kw)
    sha = claim_spec(jobs, jid, "backend/src/x.py")
    d["files"] = {"spec_sha": sha, "predicted": ["backend/src/x.py"]}   # predicted, never claimed
    (tmp_path / "n.md").write_text("rework\n")
    return d


def _kx_refused(capsys, rc, text=KX_MSG):
    err = capsys.readouterr().err
    assert rc == 1 and text in err, (rc, err)
    return err


@pytest.mark.parametrize("park", ["blocked", "pr-open"])
def test_r13_old_job_out_of_spec_by_detour_is_refused(jobs, monkeypatch, tmp_path, capsys, park):
    """Review parm56-1 probe r13, now the regression test: a job created
    before the mode-on date, still in spec with no claim, parked by F set
    (round 0) and reopened into the build, reads as a move out of spec: the
    reopen is refused before the worktree, and the job stays parked. The
    direct move is refused as before."""
    _second_session_job(jobs, monkeypatch, tmp_path, created=KX_OLD)
    _kx_refused(capsys, call(F.cmd_set, "w", ["phase=build", "round=1"]))      # direct: refused
    assert call(F.cmd_set, "w", [f"phase={park}"]) == 0
    capsys.readouterr()
    rev = F.STORE.docs["w"]["rev"]
    seen = []
    monkeypatch.setattr(F, "ensure_worktree", lambda d: seen.append("past the gate") or F.die("stop here", 9))
    _kx_refused(capsys, call(F.cmd_reopen, "w", ["--to", "build", "--note", str(tmp_path / "n.md")]))
    assert seen == [] and F.STORE.docs["w"]["phase"] == park and F.STORE.docs["w"]["rev"] == rev
    for to in ("review", "approve"):
        rc = call(F.cmd_reopen, "w", ["--to", to, "--note", str(tmp_path / "n.md")])
        err = capsys.readouterr().err
        assert rc == 1 and seen == [], (to, rc, err)


def test_r13_a_parked_job_cannot_be_made_to_read_as_built(jobs, monkeypatch, tmp_path, capsys):
    """The date pass reads the round. In mode on a session sets the round
    only in a gated phase or with the move into one, so a detour with
    `round=1` while parked (in the park's own F set, or after it) is
    refused and the job keeps round 0."""
    _second_session_job(jobs, monkeypatch, tmp_path, created=KX_OLD)
    _kx_refused(capsys, call(F.cmd_set, "w", ["phase=blocked", "round=1"]),
                "in parallel mode on a session sets the round only in build, review, approve, pushed")
    assert F.STORE.docs["w"]["phase"] == "spec"
    assert call(F.cmd_set, "w", ["phase=blocked"]) == 0
    capsys.readouterr()
    _kx_refused(capsys, call(F.cmd_set, "w", ["round=1"]), "sets the round only in")
    assert F.STORE.docs["w"]["round"] in (0, None)
    _kx_refused(capsys, call(F.cmd_reopen, "w", ["--to", "build", "--note", str(tmp_path / "n.md")]))


def test_r13_round_rule_holds_only_for_a_session_in_mode_on(jobs, monkeypatch, tmp_path, capsys):
    """Mode off and shadow change no decision, and the owner sets the round
    anywhere; a session in a gated phase sets it as today."""
    _second_session_job(jobs, monkeypatch, tmp_path, created=KX_OLD, phase="blocked")
    doc = lambda: F.STORE.docs["w"]
    for mode in ("off", "shadow"):
        set_par_mode(mode)
        doc()["round"] = 0
        assert call(F.cmd_set, "w", ["round=1"]) == 0, mode
        capsys.readouterr()
        assert doc()["round"] == 1
    set_par_mode(ON)
    doc()["round"] = 0
    with monkeypatch.context() as m:
        as_owner(m)
        assert call(F.cmd_set, "w", ["round=1"]) == 0
        capsys.readouterr()
    assert doc()["round"] == 1
    sha = claim_spec(jobs, "w", "backend/src/x.py")
    doc().update(phase="review", round=1, lease=live(KX_TWO),
                 files={"spec_sha": sha, "predicted": ["backend/src/x.py"], "claimed_at": "2026-11-27T10:00:00"})
    assert call(F.cmd_set, "w", ["round=2"]) == 0
    capsys.readouterr()
    assert doc()["round"] == 2


@pytest.mark.parametrize("park", ["pr-open", "blocked"])
def test_r13_an_old_job_that_has_built_keeps_the_date_pass(jobs, monkeypatch, tmp_path, capsys, park):
    """Spec 10.3: a job created before the mode-on date that has built
    (round 1 or more) needs no claim; its reopen into the build passes the
    gate. Created after the date, the same job is refused."""
    _second_session_job(jobs, monkeypatch, tmp_path, created=KX_OLD, phase=park, round=1, pr=7)
    _kx_past_the_gate(monkeypatch)
    assert call(F.cmd_reopen, "w", ["--to", "build", "--note", str(tmp_path / "n.md")]) == 9
    capsys.readouterr()
    F.STORE.docs["w"]["created"] = KX_NEW
    _kx_refused(capsys, call(F.cmd_reopen, "w", ["--to", "build", "--note", str(tmp_path / "n.md")]))


# -- close-out round: the owner's rule and the round no-change pass --
# (review parfinal-1, minors 1, 3 and 4: its kill tests H4 and H6 and its
# two probes, from review-parfinal-1/stage/factory/tests/test_review_parfinal_1.py,
# moved here as the regression tests of the rule the docstring and spec 3.2
# now state.)


def test_kill_h4_the_owner_passes_past_the_spec_whatever_the_round(jobs, monkeypatch, tmp_path, capsys):
    """Review parfinal-1 H4. The owner is trusted: the owner's reopen of a
    parked round-0 job created after the mode-on date passes the gate with
    no claim. H4 (the owner needs a built job too) refuses it."""
    _second_session_job(jobs, monkeypatch, tmp_path, created=KX_NEW, phase="pr-open", pr=7)
    as_owner(monkeypatch)
    _kx_past_the_gate(monkeypatch)
    rc = call(F.cmd_reopen, "w", ["--to", "build", "--note", str(tmp_path / "n.md")])
    err = capsys.readouterr().err
    assert rc == 9, (rc, err)


def test_kill_h6_a_round_set_that_changes_nothing_passes(jobs, monkeypatch, tmp_path, capsys):
    """Review parfinal-1 H6. The round rule refuses only a change:
    `round=<the same>` while parked passes in mode on (spec 3.2). H6 (any
    round= refused outside the four phases) fails it."""
    _second_session_job(jobs, monkeypatch, tmp_path, created=KX_OLD, phase="blocked")
    rev = F.STORE.docs["w"]["rev"]
    rc = call(F.cmd_set, "w", ["round=0"])
    err = capsys.readouterr().err
    assert rc == 0, (rc, err)
    assert F.STORE.docs["w"]["round"] == 0 and F.STORE.docs["w"]["rev"] >= rev


def test_the_owner_reopens_a_job_parked_from_spec_without_a_claim(jobs, monkeypatch, tmp_path, capsys):
    """Review parfinal-1 probe 1, now the regression test of the owner's
    rule: a job created after the mode-on date, round 0, no claim. The
    owner cannot leave spec directly (kx15). Parked by F set, the session's
    reopen is refused before the worktree, and the owner's passes."""
    _second_session_job(jobs, monkeypatch, tmp_path, created=KX_NEW)
    assert call(F.cmd_set, "w", ["phase=blocked"]) == 0
    capsys.readouterr()
    assert F.STORE.docs["w"]["round"] in (0, None)
    _kx_past_the_gate(monkeypatch)
    _kx_refused(capsys, call(F.cmd_reopen, "w", ["--to", "build", "--note", str(tmp_path / "n.md")]))
    assert F.STORE.docs["w"]["phase"] == "blocked"
    F.STORE.docs["w"]["phase"] = "spec"
    as_owner(monkeypatch)
    _kx_refused(capsys, call(F.cmd_set, "w", ["phase=build", "round=1"]))
    assert call(F.cmd_set, "w", ["phase=blocked"]) == 0
    capsys.readouterr()
    assert call(F.cmd_reopen, "w", ["--to", "build", "--note", str(tmp_path / "n.md")]) == 9
    capsys.readouterr()


def test_an_old_built_job_sent_back_to_spec_by_hand_keeps_the_date_pass(jobs, monkeypatch, tmp_path, capsys):
    """Review parfinal-1 probe 2 (minor 3): an old job that has built, moved
    back to spec by `F set phase=spec`, keeps its round. Its direct move out
    of spec is refused; its park then reopen passes on the date (spec 3.2
    and 10.3). Created after the date, the same reopen is refused."""
    _second_session_job(jobs, monkeypatch, tmp_path, created=KX_OLD, phase="build", round=1)
    assert call(F.cmd_set, "w", ["phase=spec"]) == 0
    capsys.readouterr()
    assert F.STORE.docs["w"]["round"] == 1
    _kx_refused(capsys, call(F.cmd_set, "w", ["phase=build"]))
    assert call(F.cmd_set, "w", ["phase=blocked"]) == 0
    capsys.readouterr()
    _kx_past_the_gate(monkeypatch)
    assert call(F.cmd_reopen, "w", ["--to", "build", "--note", str(tmp_path / "n.md")]) == 9
    capsys.readouterr()
    F.STORE.docs["w"].update(phase="blocked", created=KX_NEW)
    _kx_refused(capsys, call(F.cmd_reopen, "w", ["--to", "build", "--note", str(tmp_path / "n.md")]))


def test_close_out_text_states_the_owner_rule():
    """Spec 3.2 and the claim_problem docstring say what the code does: the
    owner passes past the spec whatever the round, only the round-0 park
    needs a claim for a session, and a no-change round= passes."""
    flat = lambda t: " ".join(t.split())
    spec = flat(doc_path("PARALLEL-SPEC.md").read_text())
    s32 = spec.split("### 3.2", 1)[1].split("### 3.3", 1)[0]
    assert ("A move out of `spec` and the reopen of an escalation that stopped in `spec` pass only with "
            "a current claim, for every caller, the owner included.") in s32
    assert ("The owner is trusted: the owner may reopen a parked job past the spec without a claim, also "
            "a job parked from `spec` at round 0 (close-out round).") in s32
    assert "For a session, the reopen of a job parked from `spec` at round 0 passes only with a current claim." in s32
    assert "(a `round=` that keeps the stored value passes)" in s32
    assert "(it keeps round 0)" not in s32
    doc = flat(F.claim_problem.__doc__)
    assert "the owner, whatever the job's round" in doc and "The owner is trusted (close-out round)" in doc
    assert "a job parked from `spec` at round 0 by `F set` reads as not built" in doc


def test_child_env_fails_before_any_start_without_a_safe_fake_bin(tmp_path):
    """Close-out round: child_env, the one env of every helper process these
    tests start, fails the test when its fake bin is not safe (here: a
    folder with no fakes and no marker), so no process is started."""
    saved = list(_FAKE_BIN)
    bare = tmp_path / "not-a-fake-bin"
    bare.mkdir()
    try:
        _FAKE_BIN[:] = [bare]
        with pytest.raises(pytest.fail.Exception, match="child_env: sandbox guard: FACTORY_FAKE_BIN="):
            child_env(tmp_path)
    finally:
        _FAKE_BIN[:] = saved
    env = child_env(tmp_path)
    assert sandbox_guard.problems(env) == [] and env["PATH"].startswith(str(saved[0]) + os.pathsep)


@pytest.mark.parametrize("slots", [3, 4])
def test_owner_extra_slots_admit_only_within_capacity(jobs, monkeypatch, capsys, slots):
    with monkeypatch.context() as owner:
        as_owner(owner)
        assert call(F.cmd_parallel, ["on", "--slots", str(slots)]) == 0
        assert par_json(capsys)["slots"] == slots
    s5_env(monkeypatch)
    assert call(F.cmd_parallel, ["on", "--slots", "4"]) == 1
    capsys.readouterr()
    assert F.par_mode()[1] == slots
    usage_file()
    for i in range(1, slots):
        running_job(jobs, f"j{i}", [f"file{i}.py"], lease=live(sid=f"worker{i}"))
    assert call(F.cmd_slot, ["--slot", str(slots)]) == 0
    assert par_json(capsys)["new"]
    assert call(F.cmd_slot, ["--slot", str(slots + 1)]) == 1
    assert par_json(capsys)["why"] == "no such slot"
    usage_file(five=60)
    assert F.admit(None, F.all_jobs(), True, slots, SID)[1].startswith("usage:")
    usage_file()
    with monkeypatch.context() as low:
        low.setattr(F, "free_gb", lambda: 19.0)
        assert F.admit(None, F.all_jobs(), False, slots, SID)[1].startswith("disk:")
    running_job(jobs, "remote", ["remote.py"], home="mbp", lease=live(host="mbp"))
    assert F.admit(None, F.all_jobs(), True, slots, SID)[1].startswith("global:")
    F.STORE.docs.pop("remote")
    running_job(jobs, "last", ["last.py"])
    assert F.admit(None, F.all_jobs(), False, slots, SID)[1].startswith("slot:")


def _park_migration_jobs(jobs, count):
    _escalated_alembic_holder(jobs)
    for i in range(count):
        make_job(jobs, f"wait{i}", phase="blocked", waiting_since=1,
                 files={**CLAIMED, "predicted": [ALEMBIC]},
                 waits_on=[{"job": "h", "kind": "alembic", "paths": [ALEMBIC]}])


@pytest.mark.parametrize(("slots", "limit"), [(2, 4), (3, 5), (4, 6)])
def test_waiting_limit_scales_with_enabled_slots(jobs, monkeypatch, slots, limit):
    on_env(monkeypatch, slots)
    _park_migration_jobs(jobs, limit - 1)
    running_job(jobs, "run", ["src/file.py"])
    result = F.slot_answer(F.all_jobs(), slots, SID)
    assert result["new"] and not result["wake"]

    usage_file(five=None, seven=73)
    assert F.slot_answer(F.all_jobs(), slots, SID)["why"].startswith("usage:")
    usage_file()
    make_job(jobs, "another", phase="blocked", waiting_since=1,
             waits_on=[{"job": "run", "kind": "file"}])
    result = F.slot_answer(F.all_jobs(), slots, SID)
    assert not result["new"] and result["resume"]
    assert result["why"] == f"waiting: {limit} jobs wait on this Mac; the cap is {limit}"


def test_four_dispatchers_start_once_each_while_migrations_wait(jobs, monkeypatch, tmp_path, capsys):
    init_env(monkeypatch, tmp_path)
    on_env(monkeypatch, slots=4)
    _park_migration_jobs(jobs, 4)

    for i in range(1, 6):
        sid = f"dispatcher{i}"
        monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", sid)
        usage_file(sid)
        rc = call(F.cmd_init, [f"independent task {i}"])
        output = capsys.readouterr().out
        if i <= 4:
            assert rc == 0 and json.loads(output)["lease"]["session"] == sid
        else:
            assert rc == 1 and output.startswith("INIT: REFUSED slot: 4 job(s)")
    assert len(F.running_here(F.all_jobs())) == 4
    assert all(F.is_waiting(F.STORE.docs[f"wait{i}"]) for i in range(4))
