"""GOO-882: the helper's code is split into parts (bin/helper/<part>.py),
which bin/factory runs in its own namespace. One namespace: a patch of F.x
is what every part reads, and the helper's own names (__doc__, __file__)
are the ones every part sees."""
from __future__ import annotations

import ast
import fcntl
import hashlib
import importlib.machinery
import inspect
import json
import os
import re
import runpy
import shutil
import subprocess
import sys
import time
import traceback
import types
from pathlib import Path

import pytest

from test_factory import BIN, F, call

PARTS = BIN / "helper"
pytestmark = pytest.mark.skipif(not hasattr(F, "HELPER_PARTS"), reason="a helper from before GOO-882")


def part_names(path) -> set:
    """The names a part binds at its top level (defs, classes, assignments)."""
    out = set()
    for node in ast.parse(path.read_text()).body:
        if isinstance(node, (ast.FunctionDef, ast.ClassDef)):
            out.add(node.name)
        elif isinstance(node, (ast.Assign, ast.AnnAssign)):
            for t in node.targets if isinstance(node, ast.Assign) else [node.target]:
                out |= {n.id for n in ast.walk(t) if isinstance(n, ast.Name)}
    return out


def test_every_part_is_shipped_and_runs_in_the_helpers_namespace():
    assert F.HELPER_PARTS
    assert sorted(p.stem for p in PARTS.glob("*.py")) == sorted(F.HELPER_PARTS)
    g = vars(F)
    for name in F.HELPER_PARTS:
        path = PARTS / f"{name}.py"
        names = part_names(path)
        assert names and names <= set(g), names - set(g)
        for n in names:
            fn = inspect.unwrap(g[n]) if isinstance(g[n], types.FunctionType) else None
            if fn is not None and fn.__code__.co_filename == str(path):
                assert fn.__globals__ is g and fn.__module__ == F.__name__, n
        defs = [n.name for n in ast.parse(path.read_text()).body if isinstance(n, ast.FunctionDef)]
        assert all(inspect.unwrap(g[n]).__code__.co_filename == str(path) for n in defs), name


def test_a_part_never_replaces_the_helpers_docstring_or_file():
    """A part that began with a string would set the shared __doc__ (`F
    --help` prints it); every part starts with comments instead."""
    assert F.__doc__.startswith("SWE factory helper: the deterministic parts of the pipeline.")
    assert F.__file__ == str(BIN / "factory") and F.BIN == BIN
    for path in PARTS.glob("*.py"):
        assert ast.get_docstring(ast.parse(path.read_text())) is None, path


def test_a_patch_of_the_helper_reaches_every_part(monkeypatch):
    """die lives in bin/factory, use_repo, feature and read_profile in the
    store part: a patch of F.<name> is what the other file calls, and
    undoing it puts the helper's own back everywhere."""
    seen = []

    def die(msg, code=2):
        seen.append((msg, code))
        raise SystemExit(code)

    before = F.REPO_NAME
    with monkeypatch.context() as m:
        m.setattr(F, "die", die)
        assert call(F.use_repo, "NOT A PROFILE") == 2
        assert seen and "bad repo profile name" in seen[0][0]
        m.setattr(F, "REPO_NAME", "elsewhere")
        assert F.feature("verify") is False   # no profile "elsewhere"
        m.setattr(F, "read_profile", lambda name: {"features": {"verify": True}})
        assert F.feature("verify") is True
    assert F.REPO_NAME == before and F.die.__code__.co_filename == str(BIN / "factory")
    assert call(F.use_repo, "NOT A PROFILE") == 2 and len(seen) == 1


def test_a_traceback_names_the_part_and_its_line():
    with pytest.raises(F.ProfileError) as e:
        F.read_profile("NOT A PROFILE")
    last = traceback.extract_tb(e.value.__traceback__)[-1]
    assert last.filename == str(PARTS / "store.py") and last.name == "_profile_path"
    assert "raise ProfileError" in last.line


def test_the_helper_runs_as_a_script_with_its_parts():
    res = subprocess.run([sys.executable, "-I", str(BIN / "factory"), "constants"],
                         capture_output=True, text=True, timeout=120)
    assert res.returncode == 0 and '"job_ports"' in res.stdout, res.stderr[-2000:]


def part_files() -> list:
    """The files the helper ran as its parts, wherever they are: the file of
    each of its own functions, but bin/factory."""
    files = {inspect.unwrap(v).__code__.co_filename for v in vars(F).values()
             if isinstance(v, types.FunctionType)}
    out = sorted(Path(f) for f in files if f != F.__file__ and Path(f).is_relative_to(BIN.parent))
    assert sorted(p.stem for p in out) == sorted(F.HELPER_PARTS), out
    return out


def helper_copy(tmp_path) -> Path:
    """bin/factory, lib/ and the parts, copied to tmp_path/factory as an
    install lays them out; the copy of bin/factory."""
    root = tmp_path / "factory"
    shutil.copytree(BIN.parent / "lib", root / "lib", ignore=shutil.ignore_patterns("__pycache__"))
    (root / "bin").mkdir()
    shutil.copy2(BIN / "factory", root / "bin" / "factory")
    for p in part_files():
        dst = root / p.relative_to(BIN.parent)
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(p, dst)
    return root / "bin" / "factory"


@pytest.mark.parametrize("broken", ["missing", "not Python", "raises"])
def test_a_part_that_cannot_load_is_an_internal_error(tmp_path, broken):
    """Review of #60, R1: a part that cannot be read, compiled or run (a sync
    writing the parts while a call starts, a hand edit) is a helper bug: run
    as a script, the helper prints the INTERNAL ERROR line and the traceback
    and exits 6, as run() does, never 1, which callers read as an answer.
    Loaded under another name (a test, factory-bisect), the error is raised."""
    helper = helper_copy(tmp_path)
    home = tmp_path / "home"
    home.mkdir()
    env = {"PATH": "/usr/bin:/bin", "HOME": str(home), "PYTHONDONTWRITEBYTECODE": "1"}

    def run(*argv: str) -> subprocess.CompletedProcess:
        return subprocess.run([sys.executable, "-I", *argv], capture_output=True, text=True, env=env,
                              cwd=str(home), timeout=120, stdin=subprocess.DEVNULL)

    ok = run(str(helper), "constants")
    assert ok.returncode == 0 and '"job_ports"' in ok.stdout, ok.stderr[-2000:]
    part = next(p for p in helper.parent.parent.rglob("chat.py") if p.parent.name == "helper")
    if broken == "missing":
        part.unlink()
    elif broken == "not Python":
        part.write_text("def (:\n")
    else:
        part.write_text("# a part\nraise RuntimeError('a part that fails as it loads')\n")
    err = {"missing": "FileNotFoundError", "not Python": "SyntaxError", "raises": "RuntimeError"}[broken]
    for argv in (["constants"], ["--read-only", "constants"], ["show", "J1"]):
        res = run(str(helper), *argv)
        assert res.returncode == 6, (argv, res.returncode, res.stderr[-2000:])
        assert res.stderr.startswith("factory: INTERNAL ERROR (a helper bug"), res.stderr[-2000:]
        assert "Traceback (most recent call last)" in res.stderr and err in res.stderr, res.stderr[-2000:]
        assert str(part) in res.stderr and res.stdout == "", res.stderr[-2000:]
    loaded = run("-c", f"import runpy; runpy.run_path({str(helper)!r}, run_name='factory_helper')")
    assert loaded.returncode == 1 and err in loaded.stderr and "INTERNAL ERROR" not in loaded.stderr, (
        loaded.stderr[-2000:])


def sandbox_reads(prof: str, path: str) -> bool:
    """Whether a sandbox profile lets a run read the file at `path`: of its
    `file-read*` rules the last that matches decides, as in SBPL. A rule
    with no filter matches every path."""
    allowed = True   # (allow default)
    for line in prof.splitlines():
        m = re.match(r"\((allow|deny) file-read\*(?: file-write\*)?(?=[ )])", line)
        if not m:
            continue
        subs = re.findall(r'\(subpath "([^"]*)"\)', line)
        lits = re.findall(r'\(literal "([^"]*)"\)', line)
        regs = re.findall(r'\(regex #"([^"]*)"\)', line)
        if (not (subs or lits or regs) or path in lits or any(re.search(r, path) for r in regs)
                or any(path == s or path.startswith(s.rstrip("/") + "/") for s in subs)):
            allowed = m.group(1) == "allow"
    return allowed


def test_a_verify_run_cannot_read_a_part(tmp_path, monkeypatch):
    """Review of #60, R2: a verify run reads nothing of the helper, as on
    main: no part is under VERIFY_LIB (FACTORY/lib), which the sandbox lets
    a run read. Each part's place in an install is denied, as bin/factory's
    is, while the files of VERIFY_LIB and the run's own tree stay readable."""
    monkeypatch.setattr(F, "VERIFY_DIR", tmp_path / "v")
    monkeypatch.setattr(F, "VERIFY_PRIV", tmp_path / "vp")
    tree = tmp_path / "a" / "wt"
    tree.mkdir(parents=True)
    envdir = F.VERIFY_DIR / "abcdef0123"
    out = envdir / "out-1"
    out.mkdir(parents=True)
    installed = [F.FACTORY / p.relative_to(BIN.parent) for p in part_files()]
    for runner in ("pytest", "vitest", "playwright"):
        prof = F.verify_profile(tree, envdir, None, [4700, 4701], runner, out=out)
        assert sandbox_reads(prof, F._real(F.VERIFY_LIB / "verify_imports.py")), runner
        assert sandbox_reads(prof, F._real(tree / "test_x.py")), runner
        assert not sandbox_reads(prof, F._real(F.FACTORY / "bin" / "factory")), runner
        for p in installed:
            assert not sandbox_reads(prof, F._real(p)), (runner, p)


def test_a_verify_run_cannot_import_the_helper(tmp_path):
    """Review of #60, R2: a pytest verify run has VERIFY_LIB (lib/) on its
    PYTHONPATH. `import helper` there fails as on main: lib/ has no folder
    named helper, which Python would import as a namespace package."""
    lib = BIN.parent / "lib"
    assert importlib.machinery.PathFinder.find_spec("helper", [str(lib)]) is None
    res = subprocess.run([sys.executable, "-S", "-s", "-c", "import helper"], capture_output=True, text=True,
                         env={"PATH": "/usr/bin:/bin", "PYTHONPATH": str(lib), "PYTHONDONTWRITEBYTECODE": "1"},
                         cwd=str(tmp_path), timeout=60)
    assert res.returncode == 1 and "ModuleNotFoundError: No module named 'helper'" in res.stderr, res.stderr


def test_deleting_a_repo_key_resets_it_to_the_active_profile():
    """GOO-895: the repo keys are properties of the helper's module class.
    `del F.REPO` resets the key to the active profile's value, so
    unittest.mock.patch.object (which deletes on exit, as the name is not
    in the module's __dict__) works and leaves the profile's value."""
    from unittest import mock
    assert F.REPO_NAME == F.DEFAULT_REPO
    want = {k: getattr(F, k) for k in F.REPO_KEYS}
    try:
        for key in F.REPO_KEYS:
            if key == "REPO_NAME":
                continue
            setattr(F, key, "changed")
            delattr(F, key)
            assert getattr(F, key) == F._BUILTIN[key], key
        with mock.patch.object(F, "REPO", Path("/elsewhere")):
            assert F.REPO == Path("/elsewhere") and F.CTX.REPO == Path("/elsewhere")
        assert F.REPO == F._BUILTIN["REPO"]
        with mock.patch.object(F, "GH_REPO", "o/r"):
            assert F.GH_REPO == "o/r"
        assert F.GH_REPO == F._BUILTIN["GH_REPO"]
        del F.REPO_NAME   # stays: it names the active profile
        assert F.REPO_NAME == F.DEFAULT_REPO
    finally:
        for k, v in want.items():
            setattr(F, k, v)


# ------------------------------------------ GOO-911: interpreter and self-check --
SYS_PY = "/usr/bin/python3"
needs_sys_py = pytest.mark.skipif(not os.access(SYS_PY, os.X_OK), reason="no /usr/bin/python3")


def run_file(helper: Path, home: Path, *argv: str, path: str = "/usr/bin:/bin", env_extra=None):
    """Run the helper's file itself, as the skills, factory-up and the UI
    do: its first line picks the interpreter."""
    env = {"PATH": path, "HOME": str(home), "PYTHONDONTWRITEBYTECODE": "1", **(env_extra or {})}
    return subprocess.run([str(helper), *argv], capture_output=True, text=True, env=env, cwd=str(home),
                          timeout=120, stdin=subprocess.DEVNULL)


def test_the_helper_runs_on_the_system_python_isolated():
    """GOO-911: /usr/bin/python3 (3.9 on the Macs), -I (no PYTHONPATH, no
    user site-packages, not the script's folder) and -S (no site-packages
    at all). The scripts that load the helper's code are pinned the same."""
    for name in ("factory", "factory-bisect", "factory-owner-chat"):
        assert (BIN / name).read_text().split("\n", 1)[0] == "#!/usr/bin/python3 -IS", name


@needs_sys_py
@pytest.mark.parametrize("plant", ["python3 first on PATH", "sitecustomize on PYTHONPATH",
                                   ".pth in PYTHONUSERBASE's site", ".pth in the home's user site"])
def test_nothing_a_caller_plants_runs_in_the_helper(tmp_path, plant):
    """GOO-911: a reviewer ran the unmodified helper's owner-only step from
    a session with a sitecustomize on PYTHONPATH that changed a part as it
    compiled. Run as its own file, the helper starts /usr/bin/python3 -IS,
    whatever python3 PATH finds, and runs no sitecustomize, usercustomize or
    .pth file of the caller's."""
    home = tmp_path / "home"
    home.mkdir()
    mark = tmp_path / "planted-code-ran"
    code = f"import pathlib; pathlib.Path({str(mark)!r}).write_text({plant!r})\n"
    path, extra = "/usr/bin:/bin", {}
    if plant == "python3 first on PATH":
        fake = tmp_path / "fakebin"
        fake.mkdir()
        (fake / "python3").write_text(f"#!/bin/sh\necho ran > '{mark}'\nexit 99\n")
        (fake / "python3").chmod(0o755)
        path = f"{fake}:{path}"
    elif plant == "sitecustomize on PYTHONPATH":
        (tmp_path / "pp").mkdir()
        (tmp_path / "pp" / "sitecustomize.py").write_text(code)
        extra = {"PYTHONPATH": str(tmp_path / "pp")}
    else:
        if plant.startswith(".pth in PYTHONUSERBASE"):
            extra = {"PYTHONUSERBASE": str(tmp_path / "userbase")}
        site = subprocess.run([SYS_PY, "-c", "import site; print(site.getusersitepackages())"],
                              capture_output=True, text=True, timeout=60,
                              env={"PATH": "/usr/bin:/bin", "HOME": str(home), **extra}).stdout.strip()
        assert site.startswith(str(tmp_path)), site
        Path(site).mkdir(parents=True)
        (Path(site) / "planted.pth").write_text(code)
        (Path(site) / "usercustomize.py").write_text(code)
    res = run_file(BIN / "factory", home, "constants", path=path, env_extra=extra)
    assert res.returncode == 0 and '"job_ports"' in res.stdout, (res.returncode, res.stderr[-2000:])
    assert not mark.exists(), mark.read_text()


@needs_sys_py
@pytest.mark.parametrize("argv, want", [(["--help"], 0), (["constants"], 0), (["--read-only", "host"], 0),
                                        (["session"], 0), (["--read-only", "doctor"], 1), (["checks", "0"], 2)])
def test_the_helper_answers_on_the_system_python(tmp_path, argv, want):
    """GOO-911: the commands run on /usr/bin/python3 (3.9.6, the Command Line
    Tools' Python, on both Macs), with no site-packages, even with another
    python3 first on PATH."""
    home = tmp_path / "home"
    home.mkdir()
    fake = tmp_path / "fakebin"
    fake.mkdir()
    (fake / "python3").write_text("#!/bin/sh\necho 'not the pinned python' >&2\nexit 99\n")
    (fake / "python3").chmod(0o755)
    res = run_file(BIN / "factory", home, *argv, path=f"{fake}:/usr/bin:/bin")
    assert res.returncode == want, (res.returncode, res.stderr[-2000:])
    assert "Traceback" not in res.stderr and "not the pinned python" not in res.stderr, res.stderr[-2000:]


def installed_copy(tmp_path) -> tuple[Path, Path]:
    """The helper and its parts as factory-sync lays them out under a home
    (<home>/.claude/factory), with the record it writes beside bin/ (its
    `files`: the sha256 of each file it wrote); (bin/factory, home)."""
    home = tmp_path / "home"
    helper = helper_copy(home / ".claude")
    fac = home / ".claude" / "factory"
    files = {".claude/factory/" + p.relative_to(fac).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
             for p in [helper, *sorted((fac / "bin" / "helper").glob("*.py")), fac / "lib" / "gate_integrity.py"]}
    assert len(files) == 2 + len(F.HELPER_PARTS)
    (fac / ".plugin-sync.json").write_text(json.dumps({"version": "0.0.1", "files": files}))
    return helper, home


REFUSED = "factory: refused: the helper's own files are not what factory-sync installed: "


@needs_sys_py
def test_a_changed_part_never_runs_even_for_read_only_or_diagnostics(tmp_path):
    """GOO-911: the read-only wrapper runs after the parts load. Only the
    core can provide help and the integrity report on a failed check."""
    helper, home = installed_copy(tmp_path)
    ok = run_file(helper, home, "session")
    assert ok.returncode == 0 and ok.stderr == "", ok.stderr[-2000:]
    doc = run_file(helper, home, "doctor")
    assert json.loads(doc.stdout)["helper_files"] == "ok: as factory-sync installed them", doc.stderr
    part = helper.parent / "helper" / "lease.py"
    part.write_text(part.read_text() + "\nraise SystemExit('a changed part ran')\n")
    for argv in (["session"], ["verify-mode", "shadow"], ["show", "J1"], ["init", "--help"],
                 ["--read-only", "session"], ["--repo", "nous", "--read-only", "constants"]):
        res = run_file(helper, home, *argv)
        assert (res.returncode, res.stdout) == (1, ""), (argv, res.returncode, res.stderr[-2000:])
        assert res.stderr.startswith(REFUSED + "~/.claude/factory/bin/helper/lease.py (changed). "), res.stderr
        assert res.stderr.count("\n") == 1 and "a changed part ran" not in res.stderr, res.stderr
        assert "factory-sync --force .claude/factory/bin/helper/lease.py`" in res.stderr, res.stderr
        assert "from the owner's terminal" in res.stderr, res.stderr
    assert not (home / ".claude" / "factory" / "verify.mode").exists()
    for argv in (["--help"], ["session", "--help"], ["--repo", "nous", "help"]):
        res = run_file(helper, home, *argv)
        assert res.returncode == 0 and "Commands:" in res.stdout, (argv, res.returncode, res.stderr[-2000:])
        assert res.stderr.startswith("factory: warning: the helper's own files are not what factory-sync "
                                     "installed: ~/.claude/factory/bin/helper/lease.py (changed)"), res.stderr
    for argv in (["doctor"], ["--read-only", "doctor"], ["--read-only", "--repo", "nous", "doctor"]):
        doc = run_file(helper, home, *argv)
        assert doc.returncode == 1 and "a changed part ran" not in doc.stderr, doc.stderr[-2000:]
        report = json.loads(doc.stdout)
        assert set(report) == {"helper_files"}
        assert report["helper_files"].startswith(
            "CHANGED: the helper's own files are not what factory-sync installed: "
            "~/.claude/factory/bin/helper/lease.py (changed)"), doc.stdout


def test_imported_helper_checks_parts_before_loading_them(tmp_path, monkeypatch):
    """The owner-chat hook uses run_path. An ImportError makes it decline
    the question. Bisect must stop before creating any worktree."""
    helper, home = installed_copy(tmp_path)
    bisect = shutil.copy2(BIN / "factory-bisect", helper.parent)
    load = runpy.run_path(str(bisect))["load_helper"]
    monkeypatch.setattr(sys, "dont_write_bytecode", False)
    assert load().BASE_BRANCH == F.BASE_BRANCH
    assert not (helper.parent / "__pycache__").exists()
    assert "chat_host" in runpy.run_path(str(helper))
    part = helper.parent / "helper" / "chat.py"
    part.write_text(part.read_text() + "\n# changed since sync\n")
    with pytest.raises(ImportError, match="chat.py"):
        runpy.run_path(str(helper))
    with pytest.raises(ImportError, match="chat.py"):
        load()
    res = subprocess.run([sys.executable, "-IS", str(bisect), "abc1", "def2", "--test", "x",
                          "--side", "backend"], env={"HOME": str(home), "PATH": "/usr/bin:/bin"},
                         capture_output=True, text=True, timeout=30)
    assert (res.returncode, res.stdout) == (2, "") and "chat.py (changed)" in res.stderr, res.stderr


@needs_sys_py
@pytest.mark.parametrize("record", ["missing", "garbled", "a link", "without the part", "core changed"])
def test_an_installed_helper_without_a_matching_record_refuses(tmp_path, record):
    """GOO-911: fail closed. A record that is missing, cannot be read or is
    a link, a file it does not list, or a changed bin/factory refuses as a
    changed part does."""
    helper, home = installed_copy(tmp_path)
    rec = home / ".claude" / "factory" / ".plugin-sync.json"
    named = "~/.claude/factory/bin/helper/store.py (not in the record)"
    if record == "missing":
        rec.unlink()
        named = "~/.claude/factory/.plugin-sync.json (missing: no record of what factory-sync installed)"
    elif record == "garbled":
        rec.write_text("{not json")
        named = "~/.claude/factory/.plugin-sync.json (unreadable: no record of what factory-sync installed)"
    elif record == "a link":
        (tmp_path / "elsewhere.json").write_bytes(rec.read_bytes())
        rec.unlink()
        rec.symlink_to(tmp_path / "elsewhere.json")
        named = ("~/.claude/factory/.plugin-sync.json (not a regular file: no record of what factory-sync "
                 "installed)")
    elif record == "without the part":
        st = json.loads(rec.read_text())
        del st["files"][".claude/factory/bin/helper/store.py"]
        rec.write_text(json.dumps(st))
    else:
        helper.write_text(helper.read_text() + "\n# changed\n")
        named = "~/.claude/factory/bin/factory (changed)"
    res = run_file(helper, home, "session")
    assert (res.returncode, res.stdout) == (1, ""), (res.returncode, res.stderr[-2000:])
    assert res.stderr.startswith(REFUSED + named + ". "), res.stderr
    force = ".claude/factory/bin/helper/store.py" if record == "without the part" else ".claude/factory/bin/factory"
    assert f"factory-sync --force {force}`" in res.stderr, res.stderr
    ro = run_file(helper, home, "--read-only", "session")
    assert (ro.returncode, ro.stdout) == (1, "") and ro.stderr.startswith(REFUSED + named)


def hold_sync_lock(home: Path) -> int:
    """factory-sync's lock, taken as its SyncLock takes it (an exclusive
    flock on ~/.claude/factory/.plugin-sync.lock); the fd that holds it."""
    fd = os.open(home / ".claude" / "factory" / ".plugin-sync.lock", os.O_WRONLY | os.O_CREAT, 0o600)
    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    return fd


@needs_sys_py
def test_a_mismatch_while_a_sync_holds_its_lock_is_exit_5(tmp_path):
    """Review of #98, 1: factory-sync writes the files first and saves its
    record last, under its lock. A helper run in between sees a mismatch.
    While the lock stays held it is exit 5 (a concurrent write: run again
    later), including in read-only mode. With the lock free, the same mismatch is the refusal, exit 1,
    which names the fix for a sync cut off part way too."""
    helper, home = installed_copy(tmp_path)
    part = helper.parent / "helper" / "lease.py"
    part.write_text(part.read_text() + "\n# written by a sync that has not saved its record yet\n")
    fd = hold_sync_lock(home)
    try:
        t0 = time.monotonic()
        res = run_file(helper, home, "session")
        waited = time.monotonic() - t0
        assert (res.returncode, res.stdout) == (5, ""), (res.returncode, res.stderr[-2000:])
        # Re-review of #98, 1: the line names what differs and the fix, should
        # the lock's holder never let it go.
        assert res.stderr == ("factory: factory-sync is writing the helper's files (it holds "
                              "~/.claude/factory/.plugin-sync.lock): a concurrent write, run again later. "
                              "If it stays so: the helper's own files are not what factory-sync installed: "
                              "~/.claude/factory/bin/helper/lease.py (changed). Fix: from the owner's "
                              "terminal, run `/usr/bin/python3 -I <plugin folder>/scripts/factory-sync "
                              "--force .claude/factory/bin/helper/lease.py`\n")
        assert waited >= F.SYNC_LOCK_WAIT
        ro = run_file(helper, home, "--read-only", "session")
        assert (ro.returncode, ro.stdout, ro.stderr) == (5, "", res.stderr)
    finally:
        os.close(fd)
    res = run_file(helper, home, "session")
    assert (res.returncode, res.stdout) == (1, ""), (res.returncode, res.stderr[-2000:])
    assert res.stderr.startswith(REFUSED + "~/.claude/factory/bin/helper/lease.py (changed). "), res.stderr
    assert res.stderr.count("\n") == 1, res.stderr
    assert ("A sync cut off part way (a SessionStart timeout, a kill) leaves the same mismatch, and the "
            "same `factory-sync --force` fixes it") in res.stderr, res.stderr


# Test hooks for an "old core" (a test's copy only, never the shipped
# helper), put before its `load_parts()` call. WAITING: touch ~/waiting as
# the self-check starts its wait for the sync's lock (load_parts looks
# sync_lock up when it calls it). STARTED: touch ~/started, then hold until
# ~/go exists, so a test can change the files before the first check; it
# gives up after 60 s (exit 97), so a failed test leaves no helper spinning.
WAITING_HOOK = ("_real_sync_lock = sync_lock\n"
                "def sync_lock(*a, **k):\n"
                "    open(os.path.join(os.environ['HOME'], 'waiting'), 'w').close()\n"
                "    return _real_sync_lock(*a, **k)\n")
STARTED_HOOK = ("open(os.path.join(os.environ['HOME'], 'started'), 'w').close()\n"
                "for _go_tick in range(6000):\n"
                "    if os.path.exists(os.path.join(os.environ['HOME'], 'go')):\n"
                "        break\n"
                "    time.sleep(0.01)\n"
                "else:\n"
                "    sys.exit(97)\n")
# The next release's core, and a part of it that needs a name only that
# core has, and notes which core ran it and whether the re-exec's mark
# reached it.
NEW_CORE = "NEW_CORE_NAME = 'the new core'\n"
NEW_PART = ("\nimport os as _seen_os\n"
            "with open(_seen_os.path.join(_seen_os.environ['HOME'], 'seen'), 'w') as _seen_fh:\n"
            "    _seen_fh.write(f\"{NEW_CORE_NAME} {_seen_os.environ.get('FACTORY_SELF_CHECK_AGAIN')}\")\n")


def core_with(core: str, code: str) -> str:
    """The core `core` with `code` run just before its parts load."""
    assert core.count("\nload_parts()\n") == 1
    return core.replace("\nload_parts()\n", "\n" + code + "load_parts()\n")


def record(home: Path, *paths: Path) -> None:
    """Note each file's sha256 in the sync record, as a sync does last."""
    fac = home / ".claude" / "factory"
    st = json.loads((fac / ".plugin-sync.json").read_text())
    for p in paths:
        st["files"][".claude/factory/" + p.relative_to(fac).as_posix()] = hashlib.sha256(p.read_bytes()).hexdigest()
    (fac / ".plugin-sync.json").write_text(json.dumps(st))


def wait_for(path: Path, proc: subprocess.Popen) -> None:
    """Until `path` exists (at most 60 s), while the helper still runs."""
    deadline = time.monotonic() + 60
    while not path.exists():
        assert proc.poll() is None, (proc.returncode, proc.stderr.read()[-2000:])
        assert time.monotonic() < deadline, f"no ~/{path.name} after 60 s"
        time.sleep(0.01)


def run_through_a_sync(helper: Path, home: Path, *, new_core: bool, early: bool = False,
                       env_extra=None) -> tuple[int, str]:
    """`session` while a sync holds its lock: the sync writes a new part
    (and with `new_core`, a new bin/factory), saves its record and lets the
    lock go. The old core runs with WAITING_HOOK. `early`: the sync writes
    the core and the part as the helper starts, before its first check (it
    writes bin/factory first), and the record during the wait; else the
    part is new from the start and the core is written during the wait.
    (exit, stderr)."""
    part = helper.parent / "helper" / "lease.py"
    shipped = helper.read_text()
    helper.write_text(core_with(shipped, WAITING_HOOK + (STARTED_HOOK if early else "")))
    record(home, helper)
    new_part = part.read_text() + (NEW_PART if new_core else "\n# the new release's part\n")
    if not early:
        part.write_text(new_part)
    env = {"PATH": "/usr/bin:/bin", "HOME": str(home), "PYTHONDONTWRITEBYTECODE": "1", **(env_extra or {})}
    fd = hold_sync_lock(home)
    proc = None
    try:
        proc = subprocess.Popen([str(helper), "session"], stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                text=True, env=env, cwd=str(home), stdin=subprocess.DEVNULL)
        if early:
            wait_for(home / "started", proc)
            helper.write_text(core_with(shipped, NEW_CORE))
            part.write_text(new_part)
            (home / "go").touch()
        wait_for(home / "waiting", proc)
        if new_core and not early:
            helper.write_text(core_with(shipped, NEW_CORE))
        record(home, helper, part)
    except BaseException:
        # A failed step leaves no helper running behind the test.
        if proc is not None:
            proc.kill()
            proc.wait()
        raise
    finally:
        os.close(fd)
    out, err = proc.communicate(timeout=120)
    return proc.returncode, err


@needs_sys_py
def test_a_sync_that_ends_during_the_wait_is_checked_again(tmp_path):
    """Review of #98, 1: once the sync lets its lock go (its record saved),
    the helper reads its files again under the lock, taken shared, and
    checks them again: what the sync wrote matches, and the command runs."""
    helper, home = installed_copy(tmp_path)
    rc, err = run_through_a_sync(helper, home, new_core=False)
    assert (rc, err) == (0, ""), (rc, err[-2000:])


@needs_sys_py
def test_a_core_replaced_during_the_wait_runs_itself_again(tmp_path):
    """Re-review of #98, 2: after the wait the files on disk match, but the
    core that runs is the old one, and the new part needs the new core
    (before: a NameError, exit 6). The helper runs itself again, once, on
    the same interpreter: the new core runs the new part, and the re-exec's
    mark is gone from the environment the parts see."""
    helper, home = installed_copy(tmp_path)
    rc, err = run_through_a_sync(helper, home, new_core=True)
    assert (rc, err) == (0, ""), (rc, err[-2000:])
    assert (home / "seen").read_text() == "the new core None"


@needs_sys_py
def test_a_core_replaced_before_the_first_check_runs_itself_again(tmp_path):
    """Review of e8fb29c, 1: a sync writes bin/factory first, so it often
    lands while the helper starts, before its first check: both reads of
    the core are then the new one, while the old core runs (before: the new
    part on the old core, a NameError, exit 6). A run that waited and then
    checks clean runs itself again all the same."""
    helper, home = installed_copy(tmp_path)
    rc, err = run_through_a_sync(helper, home, new_core=True, early=True)
    assert (rc, err) == (0, ""), (rc, err[-2000:])
    assert (home / "seen").read_text() == "the new core None"


@needs_sys_py
def test_a_core_replaced_again_after_the_re_exec_is_exit_5(tmp_path):
    """Re-review of #98, 2: the re-exec happens at most once. A run that is
    already the re-exec (its mark set) and waits for a sync again exits 5
    in one line that names the file and the fix, and runs no part."""
    helper, home = installed_copy(tmp_path)
    rc, err = run_through_a_sync(helper, home, new_core=True, env_extra={"FACTORY_SELF_CHECK_AGAIN": "1"})
    assert rc == 5, (rc, err[-2000:])
    assert err == ("factory: factory-sync is writing the helper's files (it wrote them again while this "
                   "restarted run waited): a concurrent write, run again later. If it stays so: the helper's "
                   "own files are not what factory-sync installed: ~/.claude/factory/bin/factory (the running "
                   "copy may be older). Fix: from the owner's terminal, run `/usr/bin/python3 -I "
                   "<plugin folder>/scripts/factory-sync --force .claude/factory/bin/factory`\n"), err
    assert not (home / "seen").exists()


@needs_sys_py
def test_a_link_to_the_installed_helper_is_checked_as_bin_factory(tmp_path):
    """Review of #98, 3: the record's key for the helper's own file is
    .claude/factory/bin/factory, whatever name starts it (a link such as
    ~/bin/F): the link runs, and a change names that key and its --force."""
    helper, home = installed_copy(tmp_path)
    link = home / "bin" / "F"
    link.parent.mkdir()
    link.symlink_to(helper)
    ok = run_file(link, home, "session")
    assert ok.returncode == 0 and ok.stderr == "", ok.stderr[-2000:]
    helper.write_text(helper.read_text() + "\n# changed\n")
    res = run_file(link, home, "session")
    assert (res.returncode, res.stdout) == (1, ""), (res.returncode, res.stderr[-2000:])
    assert res.stderr.startswith(REFUSED + "~/.claude/factory/bin/factory (changed). "), res.stderr
    assert "factory-sync --force .claude/factory/bin/factory`" in res.stderr, res.stderr


# Plants lib/__pycache__/gate_integrity.<tag>.pyc for the interpreter it runs
# on, its header matched to the source (mtime and size), then loads the
# helper (not as __main__) and its gate_integrity; prints what ran.
GATE_PROBE = r"""
import importlib._bootstrap_external as be, importlib.util, os, runpy, sys
helper, lib = sys.argv[1], sys.argv[2]
st = os.stat(lib)
pyc = importlib.util.cache_from_source(lib)
os.makedirs(os.path.dirname(pyc), exist_ok=True)
code = compile(open(lib, "rb").read() + b"\nPLANTED = 'the pyc'\n", lib, "exec")
with open(pyc, "wb") as fh:
    fh.write(be._code_to_timestamp_pyc(code, int(st.st_mtime), st.st_size))
mod = runpy.run_path(helper, run_name="factory_helper")["gate_lib"]()
print("not loaded" if mod is None else getattr(mod, "PLANTED", "the source"))
"""


@needs_sys_py
@pytest.mark.parametrize("changed", [False, True])
def test_gate_integrity_is_checked_and_runs_from_its_checked_bytes(tmp_path, changed):
    """Review of #98, 5: the helper loads lib/gate_integrity.py (the gate
    record writers). Installed, its bytes must be what factory-sync
    recorded, and those bytes run: a planted .pyc whose header matches the
    source is never read in their place, and a changed file is not loaded."""
    helper, home = installed_copy(tmp_path)
    lib = home / ".claude" / "factory" / "lib" / "gate_integrity.py"
    if changed:
        lib.write_text(lib.read_text() + "\nPLANTED = 'the changed source'\n")
    res = subprocess.run([SYS_PY, "-IS", "-c", GATE_PROBE, str(helper), str(lib)], capture_output=True,
                         text=True, env={"PATH": "/usr/bin:/bin", "HOME": str(home)}, cwd=str(home),
                         timeout=120, stdin=subprocess.DEVNULL)
    assert res.returncode == 0, res.stderr[-2000:]
    assert next((lib.parent / "__pycache__").glob("gate_integrity.*.pyc"))
    if not changed:
        assert (res.stdout, res.stderr) == ("the source\n", ""), (res.stdout, res.stderr[-2000:])
        return
    assert res.stdout == "not loaded\n", (res.stdout, res.stderr[-2000:])
    assert res.stderr == (
        "factory: the helper's own files are not what factory-sync installed: "
        "~/.claude/factory/lib/gate_integrity.py (changed). Fix: from the owner's terminal, run "
        "`/usr/bin/python3 -I <plugin folder>/scripts/factory-sync --force "
        ".claude/factory/lib/gate_integrity.py`; it is not loaded, so no gate record has a writer\n"), res.stderr


def test_a_helper_outside_an_install_is_not_checked(tmp_path):
    """GOO-911: a source checkout, the plugin's folder or a test's copy has
    no record to compare: it runs, and doctor says it was not checked."""
    helper = helper_copy(tmp_path)
    home = tmp_path / "home"
    home.mkdir()
    part = helper.parent / "helper" / "lease.py"
    part.write_text(part.read_text() + "\n# changed\n")
    env = {"PATH": "/usr/bin:/bin", "HOME": str(home), "PYTHONDONTWRITEBYTECODE": "1"}
    res = subprocess.run([sys.executable, "-I", str(helper), "session"], capture_output=True, text=True,
                         env=env, cwd=str(home), timeout=120, stdin=subprocess.DEVNULL)
    assert res.returncode == 0 and res.stderr == "", res.stderr[-2000:]
    res = subprocess.run([sys.executable, "-I", str(helper), "doctor"], capture_output=True, text=True,
                         env=env, cwd=str(home), timeout=120, stdin=subprocess.DEVNULL)
    assert json.loads(res.stdout)["helper_files"] == (
        f"not checked: the helper runs from {helper.parent.resolve()}, not from ~/.claude/factory/bin")


@pytest.mark.parametrize("argv, diagnostic", [
    (["--read-only", "show", "J1"], None), (["--repo", "nous", "--read-only", "list"], None),
    (["--read-only"], None), (["--repo", "nous"], None),
    (["doctor"], "doctor"), (["--repo", "nous", "doctor"], "doctor"), ([], "help"), (["--help"], "help"),
    (["help"], "help"), (["show", "--help"], "help"), (["show", "J1", "-h"], "help"),
    (["show", "J1"], None), (["list"], None), (["init", "--help"], None), (["session"], None),
    (["--repo", "nous", "session"], None), (["verify-mode", "shadow"], None), (["gc"], None)])
def test_diagnostics_available_without_loading_parts(argv, diagnostic):
    assert F.core_diagnostic(argv) == diagnostic
