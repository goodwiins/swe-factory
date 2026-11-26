"""Import check for pytest reproductions (VERIFIER-SPEC 4.5 rule (e), 6.1).

Run by the helper in the side's venv, before the red run, with the worktree
root as the cwd and the same environment and sandbox as pytest:

    <venv>/bin/python -P <VERIFY_LIB>/verify_imports.py [--root backend] <file>...

(`-P` needs Python 3.11; the venvs are 3.11. On an older interpreter leave it
out: the script does not depend on it.)

Each <file> is a reproduction file, repo-relative or absolute. For each one it
does what pytest does before it imports a test module: it puts `--root` (the
rootdir of `-c backend/pytest.ini`) and the file's base folder (the first
folder upward without `__init__.py`, pytest's `prepend` import mode) on
`sys.path`, and imports the `conftest.py` files from the root down to the
file's folder. Then it parses the file with `ast` and resolves every `import`
and `from ... import` in it, at any depth: the module, and for `from` imports
each name, as an attribute or as a submodule.

Output on stdout, one JSON object per line:

    {"file", "line", "module", "name", "kind", "error"}   one per problem
    {"done": true, "files", "imports", "missing", "errors"}   always last

`kind` is:
  missing-module  the base has no such module (ModuleNotFoundError for the
                  module itself or one of its parents)
  missing-name    the module imports, and has no such name or submodule
  import-error    the module exists but failed to import for another reason
                  (a broken dependency, a blocked network call, a module-level
                  `pytest.importorskip` or `sys.exit`: any BaseException but
                  KeyboardInterrupt). pytest
                  reports the same failure itself; it is not a missing symbol.
  parse-error     the file could not be read or parsed

The helper makes every test of a file with a `missing-module` or
`missing-name` row `wrong-fail`: "depends on a symbol the base lacks: <name>".
No `done` line, or an exit code other than 0, means the check itself failed.
Exit 2: usage. Anything the imported code prints goes to stderr; stdout holds
only the JSON lines.

Keep this file runnable on Python 3.9: no match, no 3.10-only syntax.
"""
from __future__ import annotations

import ast
import contextlib
import importlib
import importlib.util
import json
import os
import sys


def base_dir_and_module(path: str) -> tuple:
    """pytest's `prepend` import mode: (folder put on sys.path, dotted name)."""
    path = os.path.realpath(path)
    folder = os.path.dirname(path)
    parts = [os.path.splitext(os.path.basename(path))[0]]
    while os.path.isfile(os.path.join(folder, "__init__.py")):
        parts.insert(0, os.path.basename(folder))
        parent = os.path.dirname(folder)
        if parent == folder:
            break
        folder = parent
    return folder, ".".join(parts)


def collect_imports(tree) -> list:
    """[(line, level, module, name | None)] for every import of the module, in
    source order. `import a.b` gives (line, 0, "a.b", None); `from .m import x`
    gives (line, 1, "m", "x"); `from m import *` gives (line, 0, "m", None)."""
    found = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                found.append((node.lineno, 0, alias.name, None))
        elif isinstance(node, ast.ImportFrom):
            if node.module == "__future__":
                continue
            for alias in node.names:
                found.append((node.lineno, node.level or 0, node.module or "",
                              None if alias.name == "*" else alias.name))
    return sorted(found, key=lambda t: (t[0], t[2], t[3] or ""))


def absolute_module(level: int, module: str, dotted: str) -> str:
    """The absolute module of a (possibly relative) import in module `dotted`."""
    if not level:
        return module
    package = dotted.rpartition(".")[0]
    if not package:
        raise ImportError("attempted relative import with no known parent package")
    return importlib.util.resolve_name("." * level + module, package)


def _is_missing(exc, wanted: str) -> bool:
    name = getattr(exc, "name", None)
    return isinstance(exc, ModuleNotFoundError) and bool(name) and (
        wanted == name or wanted.startswith(name + "."))


def _err(exc) -> str:
    return f"{type(exc).__name__}: {exc}".splitlines()[0][:300]


class Checker:
    def __init__(self) -> None:
        self.modules: dict = {}

    def module(self, name: str) -> tuple:
        """(module | None, kind | None, error | None), cached."""
        if name not in self.modules:
            try:
                mod = importlib.import_module(name)
                self.modules[name] = (mod, None, None)
            except ImportError as exc:
                kind = "missing-module" if _is_missing(exc, name) else "import-error"
                self.modules[name] = (None, kind, _err(exc))
            except KeyboardInterrupt:
                raise
            except BaseException as exc:  # noqa: BLE001 - SystemExit, pytest's Skipped: a row
                self.modules[name] = (None, "import-error", _err(exc))
        return self.modules[name]

    def name(self, module: str, attr: str) -> tuple:
        """(kind | None, error | None) for `from module import attr`."""
        mod, kind, err = self.module(module)
        if mod is None:
            return kind, err
        try:
            getattr(mod, attr)
            return None, None
        except AttributeError:
            pass
        except KeyboardInterrupt:
            raise
        except BaseException as exc:  # noqa: BLE001 - a module __getattr__ that raises
            return "import-error", _err(exc)
        sub = f"{module}.{attr}"
        try:
            importlib.import_module(sub)
            return None, None
        except ImportError as exc:
            if _is_missing(exc, sub):
                return "missing-name", f"cannot import name {attr!r} from {module!r}"
            return "import-error", _err(exc)
        except KeyboardInterrupt:
            raise
        except BaseException as exc:  # noqa: BLE001
            return "import-error", _err(exc)


def load_conftests(root: str, folder: str) -> None:
    """Import each conftest.py from `root` down to `folder`, as pytest does
    before it imports a test module in `folder`. A conftest that fails is
    left out; pytest reports that failure itself."""
    root, folder = os.path.realpath(root), os.path.realpath(folder)
    if not (folder == root or folder.startswith(root + os.sep)):
        return
    chain = [folder]
    while chain[-1] != root:
        chain.append(os.path.dirname(chain[-1]))
    for d in reversed(chain):
        conf = os.path.join(d, "conftest.py")
        if not os.path.isfile(conf):
            continue
        base, dotted = base_dir_and_module(conf)
        if dotted in sys.modules:
            continue
        if base not in sys.path:
            sys.path.insert(0, base)
        try:
            importlib.import_module(dotted)
        except KeyboardInterrupt:
            raise
        except BaseException as exc:  # noqa: BLE001 - SystemExit, pytest's Skipped
            print(f"verify_imports: conftest {os.path.relpath(conf, root)} failed: {_err(exc)}",
                  file=sys.stderr)


def check_file(path: str, shown: str, root: str, checker: Checker, emit) -> tuple:
    """Check one file. Returns (imports, missing, errors)."""
    try:
        with open(path, encoding="utf-8") as fh:
            tree = ast.parse(fh.read(), filename=path)
    except (OSError, SyntaxError, ValueError) as exc:
        emit({"file": shown, "line": getattr(exc, "lineno", None), "module": None, "name": None,
              "kind": "parse-error", "error": _err(exc)})
        return 0, 0, 1
    base, dotted = base_dir_and_module(path)
    for p in (base, root):
        if p not in sys.path:
            sys.path.insert(0, p)
    load_conftests(root, os.path.dirname(path))
    imports = missing = errors = 0
    for line, level, module, name in collect_imports(tree):
        imports += 1
        try:
            target = absolute_module(level, module, dotted)
        except (ImportError, ValueError) as exc:
            emit({"file": shown, "line": line, "module": "." * level + module, "name": name,
                  "kind": "import-error", "error": _err(exc)})
            errors += 1
            continue
        if name is None:
            _mod, kind, err = checker.module(target)
        elif not target:
            kind, err = "import-error", "empty module name"
        else:
            kind, err = checker.name(target, name)
        if kind is None:
            continue
        emit({"file": shown, "line": line, "module": target, "name": name, "kind": kind, "error": err})
        if kind == "import-error":
            errors += 1
        else:
            missing += 1
    return imports, missing, errors


def main(argv: list) -> int:
    root = "backend"
    files = []
    it = iter(argv)
    for a in it:
        if a == "--root":
            root = next(it, None)
            if not root:
                print("usage: verify_imports.py [--root DIR] FILE...", file=sys.stderr)
                return 2
        elif a.startswith("-"):
            print(f"verify_imports: unknown option {a}", file=sys.stderr)
            return 2
        else:
            files.append(a)
    if not files:
        print("usage: verify_imports.py [--root DIR] FILE...", file=sys.stderr)
        return 2
    cwd = os.getcwd()
    root = os.path.realpath(root if os.path.isabs(root) else os.path.join(cwd, root))
    # stdout carries only our JSON lines: keep a private handle on it, and send
    # everything else written to fd 1 (imported code, C extensions) to stderr.
    sys.stdout.flush()
    out = os.fdopen(os.dup(1), "w", buffering=1)
    os.dup2(2, 1)

    def emit(obj: dict) -> None:
        out.write(json.dumps(obj, sort_keys=True) + "\n")
        out.flush()

    checker = Checker()
    totals = [0, 0, 0]
    with contextlib.redirect_stdout(sys.stderr):
        for f in files:
            path = f if os.path.isabs(f) else os.path.join(cwd, f)
            shown = os.path.relpath(os.path.realpath(path), os.path.realpath(cwd))
            got = check_file(path, shown, root, checker, emit)
            totals = [a + b for a, b in zip(totals, got)]
    emit({"done": True, "files": len(files), "imports": totals[0], "missing": totals[1],
          "errors": totals[2]})
    out.close()
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
