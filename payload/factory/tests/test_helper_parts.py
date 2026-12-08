"""GOO-882: the helper's code is split into parts (bin/helper/<part>.py),
which bin/factory runs in its own namespace. One namespace: a patch of F.x
is what every part reads, and the helper's own names (__doc__, __file__)
are the ones every part sees."""
from __future__ import annotations

import ast
import importlib.machinery
import inspect
import re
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
