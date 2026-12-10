"""GOO-882: the helper's code is split into parts (bin/helper/<part>.py),
which bin/factory runs in its own namespace. One namespace: a patch of F.x
is what every part reads, and the helper's own names (__doc__, __file__)
are the ones every part sees."""
from __future__ import annotations

import ast
import hashlib
import importlib.machinery
import inspect
import json
import re
import shutil
import subprocess
import sys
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
    files = {f".claude/factory/bin/helper/{p.name}": hashlib.sha256(p.read_bytes()).hexdigest()
             for p in (root / "bin" / "helper").glob("*.py")}
    (root / ".plugin-sync.json").write_text(json.dumps({"files": files}))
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
    if broken != "missing":
        state_path = helper.parent.parent / ".plugin-sync.json"
        state = json.loads(state_path.read_text())
        state["files"][f".claude/factory/bin/helper/{part.name}"] = hashlib.sha256(part.read_bytes()).hexdigest()
        state_path.write_text(json.dumps(state))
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


def test_a_tampered_part_is_refused_before_any_of_its_code_runs(tmp_path):
    helper = helper_copy(tmp_path)
    marker = tmp_path / "part-ran"
    part = helper.parent / "helper" / "store.py"
    part.write_text(f"Path({str(marker)!r}).write_text('ran')\n")
    home = tmp_path / "home"
    home.mkdir()
    res = subprocess.run([sys.executable, "-I", str(helper), "constants"],
                         capture_output=True, text=True, timeout=120,
                         env={"PATH": "/usr/bin:/bin", "HOME": str(home),
                              "PYTHONDONTWRITEBYTECODE": "1"})
    assert res.returncode == 6 and "runtime integrity check failed" in res.stderr
    assert not marker.exists()


def test_an_installed_helper_without_sync_hashes_refuses_to_load_parts(tmp_path):
    helper = helper_copy(tmp_path)
    (helper.parent.parent / ".plugin-sync.json").unlink()
    home = tmp_path / "home"
    home.mkdir()
    res = subprocess.run([sys.executable, "-I", str(helper), "constants"],
                         capture_output=True, text=True, timeout=120,
                         env={"PATH": "/usr/bin:/bin", "HOME": str(home),
                              "PYTHONDONTWRITEBYTECODE": "1"})
    assert res.returncode == 6 and "is missing; start a new session" in res.stderr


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
