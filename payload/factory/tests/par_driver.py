"""Test driver for the parallel-jobs tests (PARALLEL-PLAN.md section 1, Q1).

Loads the helper as a module, points every path it computed under the
factory folder at a folder of the caller's choosing, installs a file-backed
store (FileLinear: one JSON file, its own flock) and runs the helper. It
gives the race tests real processes, and is the launcher for the live
tester. It adds no production variable: the helper is patched exactly as
the unit tests patch it.

Environment:
  FACTORY_FAKE_BIN  a fake bin (sandbox_guard.make_fake_bin), first on PATH
               (required, close-out round): herdr, claude, gh and launchctl
               must resolve inside it, or the driver exits 97 before it
               loads the helper or runs anything
  PAR_ROOT     the factory folder to use (required): jobs/, the mode file,
               the log, the locks and store.json live here
  PAR_REPO     the repo to use (REPO); its worktrees go to PAR_REPO/.claude/worktrees
  FACTORY_BIN  the helper file in ../bin (default: factory)

Usage:
  par_driver.py <helper command and arguments>   F.run(), as `F <command>`
  par_driver.py --exec CODE                      exec CODE with F, sys, time, json, os in scope
  par_driver.py --exec-file PATH                 the same, CODE read from PATH
"""
from __future__ import annotations

import fcntl
import importlib.machinery
import importlib.util
import json
import os
import sys
import time
from pathlib import Path

# The guard beside this file, also under `python -I` (3.11+ then leaves the
# script's folder off sys.path).
if str(Path(__file__).resolve().parent) not in sys.path:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
import sandbox_guard  # noqa: E402

BIN = Path(__file__).resolve().parent.parent / "bin"


def load(name: str = "factory_par_driver", path: Path | None = None):
    path = path or BIN / os.environ.get("FACTORY_BIN", "factory")
    loader = importlib.machinery.SourceFileLoader(name, str(path))
    spec = importlib.util.spec_from_loader(name, loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


def point(mod, root: Path, repo: Path | None = None, setter=setattr, ref=None) -> None:
    """Move every Path the module computed under its FACTORY to the same
    place under `root` (FACTORY included). BIN stays (the helper finds its
    hooks there) and VERIFY_LIB points at the staged lib folder beside BIN.
    With `repo`, REPO and WORKTREES move too. `setter` is setattr, or a
    test's monkeypatch.setattr so the move is undone after the test. `ref`
    is a fresh load of the same helper whose paths are still the ones
    computed at import (the tests' guard moves some of `mod`'s first)."""
    root = Path(root)
    ref = ref or mod
    orig = Path(ref.FACTORY)
    for name, val in list(vars(ref).items()):
        if name in ("BIN", "VERIFY_LIB") or not isinstance(val, Path):
            continue
        if val == orig or orig in val.parents:
            setter(mod, name, root / val.relative_to(orig))
    if hasattr(mod, "VERIFY_LIB"):
        setter(mod, "VERIFY_LIB", Path(mod.BIN).parent / "lib")
    if repo is not None:
        setter(mod, "REPO", Path(repo))
        setter(mod, "WORKTREES", Path(repo) / ".claude" / "worktrees")


class FileLinear:
    """The Linear attachment store as one JSON file under an flock, so two
    processes share it. Same interface as test_factory.FakeLinear."""

    def __init__(self, mod, path: Path):
        self.mod, self.path = mod, Path(path)
        self.lock = self.path.with_name(self.path.name + ".lock")

    def _with(self, fn):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(str(self.lock), os.O_RDWR | os.O_CREAT, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            try:
                data = json.loads(self.path.read_text())
            except (OSError, ValueError):
                data = {"docs": {}, "issues": []}
            out = fn(data)
            tmp = self.path.with_name(f"{self.path.name}.{os.getpid()}.tmp")
            tmp.write_text(json.dumps(data))
            tmp.replace(self.path)
            return out
        finally:
            os.close(fd)

    def get(self, job):
        return self._with(lambda s: s["docs"].get(job))

    def list(self):
        return self._with(lambda s: list(s["docs"].values()))

    def write(self, doc):
        if not doc.get("linear"):
            raise self.mod.StoreError("no Linear issue")
        self._with(lambda s: s["docs"].__setitem__(doc["id"], json.loads(json.dumps(doc))))

    def create_issue(self, title, body):
        def add(s):
            s["issues"].append(title)
            return f"GOO-{9000 + len(s['issues'])}"
        return self._with(add)

    def ping(self):
        return "ok"

    def issue_projects(self, linears):
        return {}  # no issue is in a project (claimable, GOO-879)

    def put_doc(self, linear, doc_id, title, content):
        return {"id": doc_id or f"doc-{abs(hash((linear, title))) % 10000}",
                "url": "https://linear.example/doc"}


def setup():
    root = os.environ.get("PAR_ROOT")
    if not root:
        print("par_driver: PAR_ROOT is not set", file=sys.stderr)
        sys.exit(2)
    mod = load()
    repo = os.environ.get("PAR_REPO")
    point(mod, Path(root), Path(repo) if repo else None)
    mod.STORE = FileLinear(mod, Path(root) / "store.json")
    mod.SETTLE = 0
    return mod


def main(argv: list[str]) -> None:
    sandbox_guard.require(who="par_driver")      # first: before the helper is loaded or run
    F = setup()
    if argv[:1] in (["--exec"], ["--exec-file"]):
        code = argv[1] if argv[0] == "--exec" else Path(argv[1]).read_text()
        exec(compile(code, "<par_driver>", "exec"),
             {"F": F, "sys": sys, "time": time, "json": json, "os": os, "Path": Path})
        return
    sys.argv = ["factory", *argv]
    F.run()


if __name__ == "__main__":
    main(sys.argv[1:])
