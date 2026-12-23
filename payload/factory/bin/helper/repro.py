# The helper's reproduction checks (GOO-882): the lint of a verifier's
# reproduction, and the classifiers of the pytest and Node runners.
#
# A part of bin/factory, not a module: the helper runs this file in its own
# namespace when it loads its parts (HELPER_PARTS), as if the text stood
# there. Every name here is a name of the helper (F.<name>), and the code
# here calls any other part's names directly. Run the helper, not this file.
from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
from pathlib import Path


# --- the reproduction: overlay check, lint, hash

def verify_templates() -> dict[str, str]:
    """{repo path: sha256} of the helper's Playwright templates."""
    try:
        man = json.loads((VERIFY_LIB / "verify-templates" / "MANIFEST.json").read_text())
    except (OSError, ValueError):
        return {}
    return {v["dest"]: v["sha256"] for v in (man.get("files") or {}).values()}


def repro_files(folder: Path) -> list[str]:
    root = folder / "repro"
    out = []
    for dirpath, dirs, files in os.walk(root):
        for name in sorted(files) + [d for d in dirs if os.path.islink(os.path.join(dirpath, d))]:
            out.append(os.path.relpath(os.path.join(dirpath, name), root))
    return sorted(out)


def repro_sha(root: Path, files: list[str]) -> str:
    h = hashlib.sha256()
    for f in sorted(files):
        h.update(f.encode() + b"\0" + (root / f).read_bytes() + b"\0")
    return h.hexdigest()


def overlay_problems(folder: Path, shas: list[str]) -> list[str]:
    """Section 6.3, overlay check: new files only, in the allowed places,
    under the size limits; the helper templates unchanged."""
    root = folder / "repro"
    tmpl = verify_templates()
    probs, total = [], 0
    files = repro_files(folder)
    if not files:
        return ["repro/ is empty"]
    for f in files:
        p = root / f
        if os.path.isabs(f) or ".." in Path(f).parts or p.is_symlink() or not p.is_file():
            probs.append(f"{f}: not a plain file inside repro/")
            continue
        size = p.stat().st_size
        total += size
        if size > VERIFY_REPRO_MAX["file"]:
            probs.append(f"{f}: {size} bytes is over {VERIFY_REPRO_MAX['file']}")
        if f in tmpl:
            if hashlib.sha256(p.read_bytes()).hexdigest() != tmpl[f]:
                probs.append(f"{f}: a helper template was changed")
            continue
        if not any(rx.match(f) for rx in VERIFY_PLACES.values()):
            probs.append(f"{f}: not an allowed place for a reproduction file")
            continue
        for sha in shas:
            if sha and subprocess.run(["git", "cat-file", "-e", f"{sha}:{f}"], cwd=CTX.REPO,
                                      capture_output=True).returncode == 0:
                probs.append(f"{f}: the path exists in the repo; use a new file")
                break
    if total > VERIFY_REPRO_MAX["total"]:
        probs.append(f"repro/ holds {total} bytes, over {VERIFY_REPRO_MAX['total']}")
    return probs


LINT_EXCEPT = {"Exception", "BaseException", "ImportError", "ModuleNotFoundError", "NameError",
               "AttributeError", "TypeError"}
LINT_CALLS = {"hasattr", "__import__", "eval", "exec", "globals", "vars", "dir", "open",
              "compile", "breakpoint"}
LINT_MODULES = {"importlib", "inspect", "subprocess", "socket", "ctypes", "pkgutil", "runpy",
                "factory_verify_plugin", "glob",
                # fix round 2: other ways to start a process, and the home folder's owner
                "multiprocessing", "pty", "posix", "_posixsubprocess", "pwd"}
LINT_ATTRS = {("os", "getcwd"), ("os", "environ"), ("os", "getenv"), ("os", "system"),
              ("os", "putenv"), ("Path", "cwd"), ("sys", "modules"), ("sys", "path"),
              ("pytest", "exit"), ("pytest", "skip"), ("pytest", "xfail"),
              ("pytest", "importorskip"),
              # fix round 1: other ways out of the process, to a shell, or to the files
              ("os", "popen"), ("os", "_exit"), ("os", "fork"), ("os", "kill"), ("os", "killpg"),
              ("os", "fdopen"), ("os", "listdir"), ("os", "scandir"), ("os", "walk"),
              ("os", "stat"), ("os", "lstat"), ("os", "access"),
              ("path", "exists"), ("path", "lexists"), ("path", "isfile"), ("path", "isdir"),
              ("path", "islink"), ("path", "getsize"), ("path", "getmtime"),
              # fix round 2: the home folder (the sandbox denies its reads; refused here too)
              ("Path", "home"), ("path", "expanduser")}
LINT_SPAWN_NAMES = {"create_subprocess_exec", "create_subprocess_shell",   # asyncio
                    "subprocess_exec", "subprocess_shell",                 # loop.subprocess_*
                    "ProcessPoolExecutor", "expanduser"}
LINT_OS_PREFIX = ("exec", "spawn", "posix_spawn")   # os.execv, os.spawnl, ...
LINT_GETATTR_MODULES = {"os", "sys", "subprocess", "builtins", "pytest", "io", "pathlib", "shutil",
                        "importlib", "socket", "glob", "posix"}
# Fix round 1 of the final review (major): existence checks and source reads
# that fail by assertion on the base without a missing import.
LINT_MODULES |= {"linecache", "fileinput", "tokenize", "codecs", "_io", "dis", "marshal", "pydoc",
                 "zipimport", "builtins", "operator"}
LINT_ATTRS |= {("io", "FileIO"), ("_io", "FileIO")}
LINT_DUNDER = {"__dict__", "__all__", "__file__", "__code__", "__spec__", "__builtins__", "__loader__",
               "__globals__", "__path__", "__cached__", "__getattribute__", "__closure__", "__defaults__",
               "__kwdefaults__", "__wrapped__"}   # a module's or a function's insides
# Fix round 2 of the final review (major): more existence checks that fail
# by assertion on the base (the reviewer's lint_probe2). A dunder attribute
# is refused unless it is on the allow list below (deny by default; the
# names above are refused in every form, string constants included), and so
# is a sunder one (`Kind._member_names_`). Frames, code objects and the
# field tables of pydantic and dataclasses are refused by attribute.
LINT_DUNDER |= {"__dir__", "__annotations__", "__members__", "__doc__", "__dataclass_fields__",
                "__fields__", "__pydantic_fields__", "__signature__", "__text_signature__",
                "__subclasses__", "__mro__", "__bases__", "__module__", "__slots__", "__match_args__",
                "__getattr__", "__self__", "__func__", "__objclass__", "__qualname__",
                "__abstractmethods__", "__reduce__", "__reduce_ex__", "__getstate__",
                "__type_params__", "__orig_bases__", "__parameters__", "__import__"}
LINT_DUNDER_OK = {"__name__", "__class__", "__init__", "__new__", "__del__", "__call__", "__post_init__",
                  "__enter__", "__exit__", "__aenter__", "__aexit__", "__await__",
                  "__iter__", "__aiter__", "__next__", "__anext__", "__len__", "__contains__",
                  "__getitem__", "__setitem__", "__delitem__", "__missing__", "__reversed__",
                  "__str__", "__repr__", "__format__", "__bytes__", "__hash__", "__bool__",
                  "__index__", "__int__", "__float__", "__complex__", "__fspath__",
                  "__eq__", "__ne__", "__lt__", "__le__", "__gt__", "__ge__",
                  "__cause__", "__context__", "__traceback__", "__suppress_context__", "__notes__",
                  "__table__", "__tablename__", "__version__"}   # measured: backend/tests use these
LINT_DUNDER_OP = re.compile(r"^__[ir]?(add|sub|mul|matmul|truediv|floordiv|mod|divmod|pow|lshift|rshift"
                            r"|and|xor|or|neg|pos|abs|invert|round|trunc|floor|ceil)__$")
LINT_MODULES |= {"gc", "traceback", "pickle", "_pickle", "copyreg", "shelve", "dill", "cloudpickle"}
LINT_CALLS |= {"help"}
LINT_ATTRS |= {("sys", "_getframe"), ("sys", "_current_frames"), ("sys", "settrace"), ("sys", "setprofile"),
               ("typing", "get_type_hints"), ("typing_extensions", "get_type_hints"),
               ("typing", "get_overloads"), ("typing_extensions", "get_overloads"),
               ("dataclasses", "fields"), ("dataclasses", "asdict"), ("dataclasses", "astuple")}
LINT_INTROSPECT = {"f_globals", "f_locals", "f_builtins", "f_code", "f_back", "tb_frame", "gi_frame",
                   "cr_frame", "ag_frame", "gi_code", "cr_code", "co_consts", "co_names", "co_varnames",
                   "co_code", "co_filename", "model_fields", "model_computed_fields", "getrepr",
                   # review r1, minor: the field tables in JSON schema form
                   "model_json_schema", "schema_json", "model_fields_set"}


def _lint_dunder_bad(attr: str) -> bool:
    """A dunder name a reproduction may not touch: deny by default."""
    if re.match(r"^__\w+__$", attr):
        return attr not in LINT_DUNDER_OK and not LINT_DUNDER_OP.match(attr)
    return bool(re.match(r"^_[A-Za-z0-9]\w*[A-Za-z0-9]_$", attr))   # sunder: _member_names_, _value_


LINT_EXIT = {"__exit__", "__aexit__"}   # GOO-863 (2): a true return swallows the error
LINT_PROBES = {"exists", "is_file", "is_dir", "is_symlink"}   # Path existence probes
LINT_TMP_ROOTS = {"tmp_path", "tmpdir", "tmp_path_factory"}  # pytest's own temporary folders


def _lint_root(node):
    """The name or call an attribute chain starts from: `(tmp_path / "a").exists`
    gives the Name tmp_path, `Path("backend/x.py").exists` the Path call."""
    import ast
    while True:
        if isinstance(node, (ast.Attribute, ast.Subscript)):
            node = node.value
        elif isinstance(node, ast.BinOp):
            node = node.left
        elif isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
            node = node.func.value
        else:
            return node
LINT_ANY_ATTR = {"read_text", "read_bytes", "skipif", "skip", "xfail", "importorskip",
                 "pluginmanager", "environ"} | LINT_SPAWN_NAMES
TS_HARD = [
    (re.compile(r"\.(only|skip|fixme|todo)\s*\("), "focus or skip"),
    (re.compile(r"\bprocess\.(env|cwd)\b"), "reads the environment or the working directory"),
    (re.compile(r"\b__dirname\b|\b__filename\b|\bimport\.meta\b"), "reads its own location"),
    (re.compile(r"(?<![\w.$])require\s*\("), "require()"),
    (re.compile(r"""from\s+['"](?:fs|fs/promises|child_process|node:[^'"]*)['"]"""
                r"""|import\s*\(\s*['"](?:fs|fs/promises|child_process|node:[^'"]*)['"]"""),
     "imports fs, child_process or a node: module"),
    (re.compile(r"\bVERIFY_\w*"), "names a VERIFY_ variable"),
    (re.compile(r"@ts-ignore|@ts-expect-error|@ts-nocheck"), "silences the type check"),
    (re.compile(r"\bdeclare\s+(?:module|global)\b"), "silences the type check"),
    (re.compile(r"\bas\s+any\b"), "silences the type check (as any)"),
    # Fix round 2 of the final review (review r1, blocker; defence in depth
    # for risk R15): the ways from a test or a fixture page to a process the
    # Node preload does not cover (a child process, a raw socket module,
    # Node's internals) or to a module name the lint cannot read.
    (re.compile(r"""(?:from\s+|import\s*\(\s*)['"](?:net|http|https|http2|dgram|tls|dns|cluster"""
                r"""|worker_threads|vm|module|os|v8|inspector|process)['"]"""),
     "imports a Node module that reaches the network or the process"),
    (re.compile(r"\bimport\s*\(\s*(?!['\"])"), "import() of a computed name"),
    (re.compile(r"\bprocess\s*(?:\.\s*(?:binding|_linkedBinding|dlopen|mainModule|getBuiltinModule)\b|\[)"),
     "reaches Node's internals through process"),
    (re.compile(r"(?<![\w.$])(?:eval|Function)\s*\("), "eval() or Function()"),
    (re.compile(r"\bcreateRequire\b"), "createRequire"),
    # Review r2, minor (lint_ts_r2, pw_chain): a browser the test starts or
    # joins itself, with a program or a listener of its own (risk R15).
    (re.compile(r"\b(?:launchOptions|executablePath|launchServer|connectOverCDP|launchPersistentContext)\b"
                r"|\b(?:chromium|firefox|webkit|_electron|_android|browserType)\s*\.\s*\w"),
     "starts or joins a browser with its own options"),
    (re.compile(r"--[\w-]*(?:cmd-prefix|launcher|subprocess-path|remote-debugging|remote-allow)"),
     "a Chromium switch that runs a program or opens a listener"),
    (re.compile(r"\b(?:globalThis|global)\s*(?:\?\.\s*)?\[|\bReflect\s*\.\s*get\s*\(\s*(?:globalThis|global)\b"
                r"|[=(,:]\s*(?:globalThis|global)\s*(?:[;,)}\]]|$)"),
     "computed access on the global object"),
    (re.compile(r"\.\s*constructor\s*\("), "the Function constructor through .constructor"),
]
# Review r2, minor: a module name is a string literal in every import form
# (static, dynamic, export-from), so a literal that names a Node module is
# refused wherever it is, on one line or across lines, after JS escapes
# (`"child\u005fprocess"`) are decoded.
TS_NODE_MODULES = {"fs", "fs/promises", "child_process", "net", "http", "https", "http2", "dgram", "tls", "dns",
                   "dns/promises", "cluster", "worker_threads", "vm", "module", "os", "v8", "inspector",
                   "process", "wasi", "repl"}
# Every quote-delimited run with no quote inside, at every quote (the matches
# overlap): a regex literal with a quote in it cannot shift the pairing.
TS_STRING = re.compile(r"""(?=(['"`])((?:[^'"`\\\n]|\\.){1,120})\1)""", re.S)
TS_SOFT = [
    (re.compile(r"\.toBeDefined\(\s*\)"), "toBeDefined()"),
    (re.compile(r"\.toBeUndefined\(\s*\)"), "toBeUndefined()"),
    (re.compile(r"\btypeof\s+[\w.$]+\s*[!=]==?\s*['\"]|['\"]\s*[!=]==?\s*typeof\b"),
     "typeof compared with a string"),
    (re.compile(r"\bas\s+unknown\s+as\b"), "as unknown as"),
]


def lint_python(name: str, text: str) -> tuple[list[str], list[str]]:
    import ast
    try:
        tree = ast.parse(text, filename=name)
    except SyntaxError as e:
        return [f"{name}:{e.lineno}: does not parse: {e.msg}"], []
    hard, soft = [], []

    def bad(node, why: str) -> None:
        hard.append(f"{name}:{getattr(node, 'lineno', 0)}: {why}")

    # Fix round 1 of the final review (major): a module imported under
    # another name (`import os as o`, `from os import path as p`) or bound
    # to another name (`o = os`) is checked by its own name.
    alias: dict = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for a in node.names:
                if a.asname:
                    alias[a.asname] = a.name.split(".")[-1]
        elif isinstance(node, ast.ImportFrom):
            for a in node.names:
                if a.asname:
                    alias[a.asname] = a.name
    for _ in range(3):   # chains of plain bindings: a = os; b = a
        for node in ast.walk(tree):
            if isinstance(node, ast.Assign) and len(node.targets) == 1 \
                    and isinstance(node.targets[0], ast.Name):
                v = node.value
                src = (alias.get(v.id, v.id) if isinstance(v, ast.Name)
                       else v.attr if isinstance(v, ast.Attribute) else None)
                if src and node.targets[0].id != src:
                    alias[node.targets[0].id] = src

    def real(n):
        return alias.get(n, n) if n else n

    called = {id(n.func) for n in ast.walk(tree) if isinstance(n, ast.Call)}
    # Names the file binds itself (a variable called `dir`) are not the builtins.
    bound = {n.id for n in ast.walk(tree) if isinstance(n, ast.Name) and not isinstance(n.ctx, ast.Load)}
    bound |= {n.arg for n in ast.walk(tree) if isinstance(n, ast.arg)}
    bound |= {n.name for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))}

    def except_type(node, t, what: str) -> None:
        """The type of an `except` or a contextlib.suppress(): one plain
        exception class, never a broad one, nor one held in a variable
        (`E = AttributeError`, `ERRS = (AttributeError,)`; fix round 2)."""
        if isinstance(t, ast.Tuple):
            bad(node, f"{what} with more than one type")
        elif isinstance(t, ast.Name):
            if real(t.id) in LINT_EXCEPT:
                bad(node, f"{what} {real(t.id)}")
            elif t.id in bound:
                bad(node, f"{what} with a type held in a variable ({t.id})")
        elif isinstance(t, ast.Attribute):
            if t.attr in LINT_EXCEPT:
                bad(node, f"{what} {t.attr}")
        else:
            bad(node, f"{what} with a computed type")

    def true_return(fn) -> bool:
        """`fn` (an __exit__) may return something other than None or False."""
        for n in ast.walk(fn):
            if isinstance(n, ast.Return) and n.value is not None and not (
                    isinstance(n.value, ast.Constant) and n.value.value in (None, False)):
                return True
        return False

    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str) and node.value in LINT_DUNDER:
            bad(node, f"names {node.value}")   # getattr(m, "__dict__"), attrgetter("__file__")
        # GOO-863 (2): ways to swallow the AttributeError of a missing name
        # and then fail by assertion: a context manager whose __exit__
        # returns true, a `return` (or break, continue) in a finally block,
        # a future's exception(), gather(return_exceptions=True).
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name in LINT_EXIT \
                and true_return(node):
            bad(node, f"{node.name} that can return a true value (it swallows the error)")
        elif isinstance(node, ast.Constant) and node.value in LINT_EXIT:
            bad(node, f"names {node.value}")
        elif isinstance(node, (ast.Assign, ast.AnnAssign)) and any(
                isinstance(t, ast.Name) and t.id in LINT_EXIT
                for t in (node.targets if isinstance(node, ast.Assign) else [node.target])):
            bad(node, "an __exit__ that is not a plain method")
        elif isinstance(node, ast.Try) and node.finalbody:
            for n in node.finalbody:
                for x in ast.walk(n):
                    if isinstance(x, (ast.Return, ast.Break, ast.Continue)):
                        bad(x, f"{type(x).__name__.lower()} in a finally block (it swallows the error)")
        elif isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) \
                and node.func.attr == "exception" and not (
                    node.args and isinstance(node.args[0], ast.Constant) and isinstance(node.args[0].value, str)):
            bad(node, ".exception() (a future keeps the error instead of raising it)")
        if isinstance(node, ast.Call) and any(
                kw.arg == "return_exceptions" and not (isinstance(kw.value, ast.Constant)
                                                       and kw.value.value in (False, None))
                for kw in node.keywords):
            bad(node, "return_exceptions=True (the errors become results)")
        if isinstance(node, ast.ExceptHandler):
            if node.type is None:
                bad(node, "bare except")
            else:
                except_type(node, node.type, "except")
        elif isinstance(node, ast.Call):
            f = node.func
            fid = real(f.id) if isinstance(f, ast.Name) else None
            # Fix round 2: getattr(x, "__dir__"), attrgetter("_member_names_").
            for a in node.args:
                if isinstance(a, ast.Constant) and isinstance(a.value, str) and _lint_dunder_bad(a.value) \
                        and (fid in ("getattr", "setattr", "delattr", "attrgetter", "methodcaller")
                             or (isinstance(f, ast.Attribute) and f.attr in ("attrgetter", "methodcaller"))):
                    bad(node, f"names {a.value}")
            if fid == "suppress" or (isinstance(f, ast.Attribute) and f.attr == "suppress"):
                # Fix round 2: contextlib.suppress swallows the error as an
                # `except` does; the same rules.
                if not node.args:
                    bad(node, "suppress() with no type")
                elif len(node.args) > 1:
                    bad(node, "suppress with more than one type")
                else:
                    except_type(node, node.args[0], "suppress")
            # Review r1, minor: pytest.raises (and unittest's assertRaises)
            # passes when the error is raised, so `raises(AttributeError)`
            # around a call checks only that a name is gone: the same type
            # rules as `except`.
            fname = fid or (f.attr if isinstance(f, ast.Attribute) else None)
            if fname in ("raises", "assertRaises", "assertRaisesRegex"):
                t0 = node.args[0] if node.args else next(
                    (kw.value for kw in node.keywords if kw.arg in ("expected_exception", "exception")), None)
                if t0 is None:
                    bad(node, f"{fname}() with no type")
                else:
                    except_type(node, t0, f"{fname}()")
            # Review r1, minor: a model's field table by call (pydantic v1).
            if isinstance(f, ast.Attribute) and f.attr == "schema" and not node.args and not node.keywords:
                bad(node, ".schema() (a model's field table)")
            if fid in LINT_CALLS:
                bad(node, f"{fid}()")
            elif fid == "getattr" and len(node.args) >= 3:
                bad(node, "getattr() with a default")
            elif (fid == "getattr" and node.args and isinstance(node.args[0], ast.Name)
                  and real(node.args[0].id) in LINT_GETATTR_MODULES):
                bad(node, f"getattr() on the module {real(node.args[0].id)}")
            elif fid == "getattr" and (len(node.args) < 2 or not (
                    isinstance(node.args[1], ast.Constant) and isinstance(node.args[1].value, str))):
                bad(node, "getattr() with a computed name")
            elif isinstance(f, ast.Attribute) and f.attr in ("read_text", "read_bytes"):
                bad(node, f".{f.attr}()")
            elif isinstance(f, ast.Attribute) and f.attr == "open":
                bad(node, ".open()")   # Path.open, io.open, os.open: the files, as open() is
            elif isinstance(f, ast.Attribute) and f.attr in ("iterdir", "glob", "rglob"):
                bad(node, f".{f.attr}()")
            elif isinstance(f, ast.Attribute) and f.attr in LINT_PROBES:
                root = _lint_root(f.value)
                if isinstance(root, ast.Name) and root.id in LINT_TMP_ROOTS:
                    pass   # a file the test itself made under tmp_path
                elif (isinstance(root, ast.Constant) and isinstance(root.value, str)) or (
                        isinstance(root, ast.Call) and isinstance(root.func, (ast.Name, ast.Attribute))
                        and (getattr(root.func, "id", None) or getattr(root.func, "attr", None))
                        in ("Path", "PurePath", "PosixPath")):
                    bad(node, f".{f.attr}() on a fixed path")
                else:
                    soft.append(f"existence probe .{f.attr}(): {name}:{node.lineno}")
        elif isinstance(node, (ast.Import, ast.ImportFrom)):
            mods = ([a.name for a in node.names] if isinstance(node, ast.Import)
                    else [node.module or ""])
            for m in mods:
                if m.split(".")[0] in LINT_MODULES:
                    bad(node, f"import of {m.split('.')[0]}")
            if isinstance(node, ast.ImportFrom):
                last = (node.module or "").split(".")[-1]
                for a in node.names:
                    if ((last, a.name) in LINT_ATTRS or a.name in LINT_SPAWN_NAMES
                            or (last == "os" and a.name.startswith(LINT_OS_PREFIX))):
                        bad(node, f"from {node.module} import {a.name}")
        elif isinstance(node, ast.Attribute):
            base = real(node.value.id) if isinstance(node.value, ast.Name) else (
                node.value.attr if isinstance(node.value, ast.Attribute) else None)
            if (base, node.attr) in LINT_ATTRS or node.attr in LINT_ANY_ATTR:
                bad(node, f"{base + '.' if base else ''}{node.attr}")
            elif base == "os" and node.attr.startswith(LINT_OS_PREFIX):
                bad(node, f"os.{node.attr}")
            elif node.attr in LINT_DUNDER or _lint_dunder_bad(node.attr):
                bad(node, f"{base + '.' if base else ''}{node.attr}")
            elif node.attr in LINT_INTROSPECT:
                bad(node, f"{base + '.' if base else ''}{node.attr} (introspection)")
        elif getattr(ast, "MatchClass", None) is not None and isinstance(node, ast.MatchClass) \
                and node.kwd_attrs:
            # Fix round 2: `case object(new=_)` reads an attribute and, when
            # it is missing, just does not match (Python 3.10 and later; 3.9
            # does not parse `match`, which is refused above).
            bad(node, f"class pattern on attributes ({', '.join(node.kwd_attrs)})")
        elif isinstance(node, ast.Name) and node.id in LINT_DUNDER:
            bad(node, node.id)
        elif (isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load) and id(node) not in called
              and real(node.id) in LINT_CALLS | {"getattr"} and node.id not in bound - set(alias)):
            # `g = getattr`, `map(hasattr, ...)`: the call would escape the rules above.
            bad(node, f"{real(node.id)} used as a value")
    return list(dict.fromkeys(hard)), list(dict.fromkeys(soft))


TS_REFLECT = (r"(?:Object\.(?:keys|values|entries|getOwnPropertyNames|getOwnPropertyDescriptors?|hasOwn)"
              r"|Reflect\.(?:has|ownKeys|getOwnPropertyDescriptor)|hasOwnProperty\.call)\s*\(\s*")
TS_MODULE_EXPR = r"(?:await\s+)?(?:import|vi\.importActual|vi\.importMock)\s*(?:<[^>]*>)?\s*\("


def _ts_reflect_rx(ident: str):
    """Fix round 2 of the final review (major): the ways a test asks whether
    `ident` has a key without naming it as a property (which the type check
    would see): Object.keys, Reflect.has, Object.hasOwn, hasOwnProperty,
    toHaveProperty, toMatchObject, a snapshot, and `'x' in ident`."""
    i = re.escape(ident)
    return re.compile(rf"{TS_REFLECT}{i}\b|\b{i}\s*\.\s*hasOwnProperty\s*\("
                      rf"|expect\s*\(\s*{i}\s*\)\s*\.\s*(?:not\s*\.\s*)?(?:toHaveProperty|toMatchObject"
                      rf"|toMatchSnapshot|toMatchInlineSnapshot|toEqual\s*\(\s*expect\.objectContaining)"
                      rf"|['\"][\w$]+['\"]\s+in\s+{i}\b")


def _js_unescape(body: str) -> str:
    """A JS string literal's value (\\uXXXX, \\u{X}, \\xXX, line
    continuations and single-character escapes)."""
    def one(m):
        e = m.group(1)
        if e[0] in "uU" and e[1:2] == "{":
            try:
                return chr(int(e[2:-1], 16))
            except ValueError:
                return e
        if e[0] in "ux":
            try:
                return chr(int(e[1:], 16))
            except ValueError:
                return e
        return {"n": "\n", "t": "\t", "r": "\r", "0": "\0", "\n": ""}.get(e, e)
    return re.sub(r"\\(u\{[0-9a-fA-F]+\}|u[0-9a-fA-F]{4}|x[0-9a-fA-F]{2}|.|\n)", one, body, flags=re.S)


def _ts_strip_comments(text: str) -> str:
    """Comments out, strings kept (a small lexer: quotes, template literals
    and both comment forms; a regex literal can mislead it, which the
    other two flattened forms in lint_ts cover)."""
    out, i, n = [], 0, len(text)
    while i < n:
        c = text[i]
        if c in "'\"`":
            j = i + 1
            while j < n and text[j] != c:
                j += 2 if text[j] == "\\" else 1
            out.append(text[i:j + 1])
            i = j + 1
        elif text.startswith("//", i):
            j = text.find("\n", i)
            i = n if j < 0 else j
        elif text.startswith("/*", i):
            j = text.find("*/", i + 2)
            out.append(" ")
            i = n if j < 0 else j + 2
        else:
            out.append(c)
            i += 1
    return "".join(out)


def lint_ts(name: str, text: str) -> tuple[list[str], list[str]]:
    hard, soft = [], []
    # Review r2, minor (lint_ts_r2): the hard rules also run over the whole
    # file with every run of whitespace (line breaks included) made one
    # space: as written, with comments cut by the lexer, and with every
    # `//` and `/* */` cut naively. A statement split across lines, or with
    # a comment inside, meets the same rules as one on a single line.
    flats = [re.sub(r"\s+", " ", t) for t in
             (text, _ts_strip_comments(text),
              re.sub(r"//[^\n]*", " ", re.sub(r"/\*.*?\*/", " ", text, flags=re.S)))]
    for m in TS_STRING.finditer(text):
        val = _js_unescape(m.group(2))
        if val in TS_NODE_MODULES or val.startswith("node:"):
            line = text.count("\n", 0, m.start()) + 1
            hard.append(f"{name}:{line}: names a Node module ({val!r}) `{m.group(1)}{m.group(2)[:80]}{m.group(1)}`")
    imported = set()
    spaces = set()   # fix round 2: names bound to a whole module (`import * as m`, `await import(`)
    for m in re.finditer(r"import\s+(?:type\s+)?([^;]*?)\s+from\s+['\"]", text):
        for part in re.split(r"[{},]", m.group(1)):
            part = part.strip()
            if not part:
                continue
            if re.match(r"^\*\s+as\s+", part):
                spaces.add(re.sub(r"^\*\s+as\s+", "", part).strip())
            part = re.sub(r"^\*\s+as\s+", "", part)
            imported.add(part.split(" as ")[-1].strip())
    for m in re.finditer(rf"(?:const|let|var)\s+([\w$]+)\s*(?::[^=]+)?=\s*{TS_MODULE_EXPR}", text):
        spaces.add(m.group(1))
        imported.add(m.group(1))
    module_rx = re.compile(rf"{TS_REFLECT}{TS_MODULE_EXPR}|['\"][\w$]+['\"]\s+in\s+\(?\s*{TS_MODULE_EXPR}")
    seen = set()
    for n, line in enumerate(text.splitlines(), 1):
        for rx, why in TS_HARD:
            if rx.search(line):
                seen.add(why)
                hard.append(f"{name}:{n}: {why} `{line.strip()[:120]}`")
        if module_rx.search(line) or any(_ts_reflect_rx(s).search(line) for s in spaces if s):
            hard.append(f"{name}:{n}: asks a module which names it exports `{line.strip()[:120]}`")
        elif any(_ts_reflect_rx(i).search(line) for i in imported - spaces if i):
            soft.append(f"reflection on an imported object: {name}:{n} `{line.strip()[:120]}`")
        for rx, why in TS_SOFT:
            if rx.search(line):
                soft.append(f"{why}: {name}:{n} `{line.strip()[:120]}`")
        for ident in imported:
            if not ident:
                continue
            if re.search(rf"\b{re.escape(ident)}\s*\?\.\s*\(|\b{re.escape(ident)}(?:\.\w+)+\s*\?\.\s*\(",
                         line):
                soft.append(f"optional call on an imported name: {name}:{n} `{line.strip()[:120]}`")
            if re.search(rf"['\"][\w$]+['\"]\s+in\s+{re.escape(ident)}\b", line):
                soft.append(f"`in` on an imported object: {name}:{n} `{line.strip()[:120]}`")
    for rx, why in TS_HARD:
        if why in seen:
            continue
        for flat in flats:
            m = rx.search(flat)
            if m:
                hard.append(f"{name}: {why}, across lines `{flat[max(0, m.start() - 40):m.end() + 40].strip()}`")
                break
    return list(dict.fromkeys(hard)), list(dict.fromkeys(soft))


def lint_problems(folder: Path) -> tuple[list[str], list[str]]:
    """Hard rules (refuse the run) and soft rules (listed for the approver)
    over every reproduction file; the helper templates are not linted."""
    tmpl = verify_templates()
    hard, soft = [], []
    for f in repro_files(folder):
        if f in tmpl:
            continue
        p = folder / "repro" / f
        try:
            text = p.read_text(errors="replace")
        except OSError:
            continue
        if f.endswith(".py"):
            h, s = lint_python(f, text)
        elif re.search(r"\.(ts|tsx|js|jsx|mjs|cjs)$", f):
            h, s = lint_ts(f, text)
        else:
            h, s = [], []
        hard += h
        soft += s
    return hard, soft


VERIFY_ENV_PATH = re.compile(r"(?:factory/verify|verify-private/envs)/([0-9a-f]{6,32})(?![0-9a-z])")


def other_env_refs(folder: Path, own: str) -> list[str]:
    """Spec 1.3 (F5): reproduction files that name another verify env: a
    `factory/verify/<token>` or `verify-private/envs/<token>` path with a
    token that is not `own`, or the bare token of another env folder that
    exists now. A text check only; the sandbox already limits what a run
    reads. Links are skipped (the overlay check refuses them)."""
    others = set()
    for d in (VERIFY_DIR, VERIFY_PRIV / "envs"):
        try:
            others |= {p.name for p in d.iterdir() if re.fullmatch(r"[0-9a-f]{10}", p.name)}
        except OSError:
            pass
    others.discard(own)
    bare = re.compile(r"(?<![0-9a-zA-Z])(" + "|".join(sorted(others)) + r")(?![0-9a-zA-Z])") if others else None
    out = []
    for f in repro_files(folder):
        p = folder / "repro" / f
        if p.is_symlink() or not p.is_file():
            continue
        try:
            text = p.read_text(errors="replace")
        except OSError:
            continue
        tok = next((m.group(1) for m in VERIFY_ENV_PATH.finditer(text) if m.group(1) != own), None)
        if tok is None and bare is not None:
            m = bare.search(text)
            tok = m.group(1) if m else None
        if tok is not None:
            out.append(f"{f}: names another verify env ({tok}); use only your own folder")
    return out


def read_repro_json(folder: Path) -> tuple[dict | None, str | None]:
    try:
        data = json.loads((folder / "repro.json").read_text())
    except OSError:
        return None, "repro.json is missing"
    except ValueError as e:
        return None, f"repro.json is not JSON: {e}"
    if not isinstance(data, dict):
        return None, "repro.json must be an object"
    runner, targets = data.get("runner"), data.get("targets")
    if runner not in VERIFY_RUNNERS:
        return None, f"runner must be one of {', '.join(VERIFY_RUNNERS)}"
    if not isinstance(targets, list) or not targets or not all(isinstance(t, str) for t in targets):
        return None, "targets must be a non-empty list of repo-relative paths"
    for t in targets:
        if os.path.isabs(t) or ".." in Path(t).parts or not (folder / "repro" / t).is_file():
            return None, f"target {t!r} is not a file under repro/"
        if runner in VERIFY_PLACES and not VERIFY_PLACES[runner].match(t):
            return None, f"target {t!r} is not a {runner} reproduction file (section 4.3)"
    return {"runner": runner, "targets": list(dict.fromkeys(targets)),
            # GOO-910 (4): kept whole; observes_line cleans and cuts it where
            # the review shows it, so no cut splits a secret.
            "observes": str(data.get("observes") or "")}, None


# --- the pytest classifier (section 4.5)

def _test_id(nodeid: str, row: dict, rootdir: str | None) -> str:
    path = row.get("path")
    if not path:
        f = nodeid.split("::", 1)[0]
        path = f"{rootdir or 'backend'}/{f}"
    return path + ("::" + nodeid.split("::", 1)[1] if "::" in nodeid else "")


def classify_pytest(report: dict | None, exit_code: int | None, timed_out: bool,
                    targets: list[str], imports: dict | None = None) -> dict:
    """One counted result: {exit, tests: {id: {status, why, line}}, invalid}.
    `invalid` (a reason) makes every test of the invocation wrong-fail. The
    plugin has applied rules (a) to (d); this adds the import check (e), the
    exit codes, the missing report, collect errors and the wrong tree."""
    out: dict = {"exit": exit_code, "tests": {}, "invalid": None}
    if timed_out:
        out["invalid"] = "timeout: the helper stopped the run (no report)"
        return out
    if not isinstance(report, dict) or not isinstance(report.get("tests"), dict):
        out["invalid"] = "no readable report (a crash or a kill)"
        return out
    rootdir = report.get("rootdir")
    secret_values = verify_secret_values()   # GOO-908: read once per report, not per row
    for nodeid, row in report["tests"].items():
        if not isinstance(row, dict):
            continue
        tid = _test_id(nodeid, row, rootdir)
        st = row.get("status")
        # GOO-908: reporter text is scrubbed before it is cut (scrub_agent_value),
        # because a cut could split a secret; a test id never is.
        line = scrub_agent_value(ANSI.sub("", str(row.get("line") or "")), secret_values)[:300] or None
        if st not in ("pass", "assert-fail", "wrong-fail", "skipped"):
            st, why = "wrong-fail", "did not run" if st == "not-run" else f"status {st!r}"
        else:
            why = row.get("why")
            if st == "skipped":
                why = f"skipped: {line or why or ''}".strip()
        out["tests"][tid] = {"status": st, "why": why, "line": line}
    for tid, row in out["tests"].items():
        f = tid.split("::", 1)[0]
        if f not in targets:
            row.update(status="wrong-fail", why=f"not a reproduction file: {f}")
    for f, missing in (imports or {}).items():
        for tid, row in out["tests"].items():
            if tid.split("::", 1)[0] == f and missing:
                row.update(status="wrong-fail",
                           why=f"depends on a symbol the base lacks: {missing[0]}")
    if report.get("foreign_modules"):
        out["invalid"] = f"imports another worktree: {report['foreign_modules'][0]}"
    elif report.get("collect_errors"):
        ce = report["collect_errors"][0]
        out["invalid"] = f"collection error: {scrub_agent_value(ANSI.sub('', str(ce.get('line') or '')), secret_values)[:200]}"
    elif exit_code not in (0, 1):
        skips = "; ".join(scrub_agent_value(str(s.get("reason") or ""), secret_values)[:120]
                          for s in report.get("collect_skipped") or [])
        out["invalid"] = f"pytest exit {exit_code}" + (f": {skips}" if skips else "")
    elif exit_code == 0 and any(r["status"] == "assert-fail" for r in out["tests"].values()):
        # GOO-863 (1): the rows are written inside the test process, the
        # exit code is not. Rule (d) may make a passing test wrong-fail, so
        # only an assert-fail row disagrees with exit 0.
        out["invalid"] = "the report disagrees with pytest's exit code 0: a test failed by assertion"
    elif exit_code == 1 and out["tests"] and all(r["status"] in ("pass", "skipped")
                                                 for r in out["tests"].values()):
        out["invalid"] = "the report disagrees with pytest's exit code 1: no test failed"
    elif "targets" in report and targets and not report.get("targets"):
        out["invalid"] = "the plugin saw no reproduction targets"
    elif not out["tests"]:
        out["invalid"] = "no test ran"
    missing = [m for ms in (imports or {}).values() for m in ms]
    if missing and out["invalid"] and not out["invalid"].startswith(("imports another", "timeout")):
        # A file that imports a name the base lacks usually fails collection:
        # name the cause the import check found (rule (e)), not the symptom.
        out["invalid"] = f"depends on a symbol the base lacks: {missing[0]}"
    eb = pytest_env_blocked(report, secret_values)
    if eb:
        out["env_blocked"] = eb
    return out


def pytest_env_blocked(report: dict, values: list | None = None) -> str | None:
    """Spec 1.3 (F2): `<kind> <host>` of the first call the plugin blocked
    outside every test (`test` null: at import, at collection, between
    tests) on the main thread with no reproduction file on the stack
    (`in_repro` false), or None. Such a call makes every test of the
    session wrong-fail, and no change to the reproduction can remove it.
    Fix round 1 of the 1.3 review: a row from another thread (`thread`
    other) is never the environment's. The plugin reads only the calling
    thread's stack, so a worker the reproduction started reads in_repro
    false, and a second attempt can stop or mock it. The report is written
    inside the sandbox: fields of the wrong type count as no row."""
    rows = report.get("blocked") if isinstance(report, dict) else None
    for b in rows if isinstance(rows, list) else []:
        if (not isinstance(b, dict) or b.get("test") is not None or b.get("in_repro") is not False
                or b.get("thread") != "main"):
            continue
        what = ANSI.sub("", f"{b.get('kind')} {b.get('host')}")
        return scrub_agent_value(re.sub(r"\s+", " ", what).strip(), values)[:120] or None   # GOO-908
    return None


def effective(result: dict, ids: list[str]) -> dict[str, dict]:
    """Each test's row in one result; an invalid invocation makes every test
    of the side wrong-fail (a placeholder `*` when none ran)."""
    if result.get("invalid"):
        return {t: {"status": "wrong-fail", "why": result["invalid"], "line": None}
                for t in (ids or ["*"])}
    rows = dict(result.get("tests") or {})
    for t in ids:
        rows.setdefault(t, {"status": "wrong-fail", "why": "missing from this result", "line": None})
    return rows


def side_rows(results: list[dict]) -> tuple[list[str], list[dict[str, dict]]]:
    ids = sorted({t for r in results for t in (r.get("tests") or {})})
    return ids, [effective(r, ids) for r in results]


def red_outcome(results: list[dict]) -> tuple[bool, str]:
    """Red: at least one test assert-fail in every result, none wrong-fail,
    none different between results."""
    ids, rows = side_rows(results)
    for r in rows:
        for t, row in r.items():
            if row["status"] == "wrong-fail":
                return False, f"wrong-fail: {t}: {row.get('why') or '-'}"
    for t in (ids or ["*"]):
        if len({r[t]["status"] for r in rows if t in r}) > 1:
            return False, f"flaky: {t} gave different results"
    if any(all(r[t]["status"] == "assert-fail" for r in rows) for t in ids):
        return True, "red"
    if ids and all(r[t]["status"] == "pass" for r in rows for t in ids):
        return False, "base passed"
    return False, "no test failed by assertion"


def verdict_rows(base: list[dict], head: list[dict]) -> dict:
    """The counted results of both sides, read with the table of 4.6, rows 2
    to 6. Returns {row, why, flips, failing, line}."""
    ids = sorted({t for r in base + head for t in (r.get("tests") or {})})
    b = [effective(r, ids) for r in base]
    h = [effective(r, ids) for r in head]
    ids = ids or ["*"]

    def st(rows, t):
        return [r.get(t, {}).get("status") for r in rows]

    def first_line(rows, t):
        return next((r[t].get("line") for r in rows if t in r and r[t].get("line")), None)

    if not base or not any(all(s == "assert-fail" for s in st(b, t)) for t in ids) \
            or any(row["status"] == "wrong-fail" for r in b for row in r.values()):
        why = next((f"{t}: {r[t].get('why')}" for r in b for t in r
                    if r[t]["status"] == "wrong-fail"), "no test fails by assertion on every base result")
        return {"row": 2, "why": "base-not-reproduced", "detail": why, "flips": [], "failing": []}
    for t in ids:
        for rows in (b, h):
            if len(set(st(rows, t))) > 1:
                return {"row": 3, "why": "flaky", "detail": f"{t} gave different results",
                        "flips": [], "failing": [t]}
    for t in ids:
        if all(s == "assert-fail" for s in st(b, t)) and head and all(s == "assert-fail" for s in st(h, t)):
            return {"row": 4, "why": "still-fails", "test": t, "line": first_line(h, t),
                    "flips": [], "failing": [x for x in ids if all(s == "assert-fail" for s in st(h, x))]}
    for t in ids:
        if all(s == "pass" for s in st(b, t)) and head and all(s == "assert-fail" for s in st(h, t)):
            return {"row": 5, "why": "regression", "test": t, "line": first_line(h, t),
                    "flips": [], "failing": [x for x in ids if all(s == "assert-fail" for s in st(h, x))]}
    if not head or any(row["status"] != "pass" for r in h for row in r.values()):
        why = next((f"{t}: {r[t].get('why') or r[t]['status']}" for r in h for t in r
                    if r[t]["status"] != "pass"), "no head result")
        return {"row": 6, "why": "invalid-on-head", "detail": why, "flips": [], "failing": []}
    flips = [t for t in ids if all(s == "assert-fail" for s in st(b, t))
             and all(s == "pass" for s in st(h, t))]
    return {"row": 9, "why": "flip", "flips": flips, "failing": []}


# --- the Node runners' classifiers (section 4.5; build step 4)

def _tree_rel(path: str, tree) -> str:
    """A path from a report or a stack frame, repo-relative: `file://` and
    the worktree prefix (as given and resolved) removed."""
    p = str(path or "")
    if p.startswith("file://"):
        p = p[len("file://"):]
    for t in sorted({str(tree), _real_under(tree)} if tree else set(), key=len, reverse=True):
        if t and p.startswith(t.rstrip("/") + "/"):
            return p[len(t.rstrip("/")) + 1:]
    return p


VITEST_FRAME = re.compile(r"^\s*at (?:.*? \()?(.+?)(?::\d+)?(?::\d+)?\)?\s*$")


def vitest_first_frame(msg: str, tree) -> str | None:
    """The first stack frame outside node_modules and Node's own code, as a
    repo-relative path (section 4.5: bare paths or `file://` URLs, with or
    without `name (...)`)."""
    for line in msg.splitlines():
        if not line.strip().startswith("at "):
            continue
        m = VITEST_FRAME.match(line)
        if not m:
            continue
        p = m.group(1)
        if p.startswith("file://"):
            p = p[len("file://"):]
        if "/node_modules/" in p or p.startswith(("node:", "<anonymous>", "native")) or "/" not in p:
            continue
        return _tree_rel(p, tree)
    return None


def net_rows_read(path: Path) -> list[dict]:
    """net.jsonl of the Node preload, without the row section 4.5 ignores:
    Next's version check (host registry.npmjs.org from start-server.js)."""
    try:
        text = path.read_text(errors="replace")
    except OSError:
        return []
    return net_rows_parse(text)


def net_rows_parse(text: str) -> list[dict]:
    """net_rows_read from the file's text."""
    rows = []
    for line in (text or "").splitlines():
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if isinstance(row, dict):
            rows.append(row)
    return net_rows_kept(rows)


def net_rows_kept(rows: list[dict]) -> list[dict]:
    """The rows that count: Next's version check is left out. A row that is
    not an object is dropped; fields of the wrong type never raise (fix
    round 2 of step 4: the rows are written inside the sandbox)."""
    host, script = VERIFY_NEXT_REGISTRY
    out = []
    for r in rows if isinstance(rows, list) else []:
        if not isinstance(r, dict):
            continue
        argv = r.get("argv")
        a0 = argv[0] if isinstance(argv, list) and argv else ""
        s = str(r.get("script") or a0 or "")
        if r.get("host") == host and s.endswith(script):
            continue
        out.append(r)
    return out


def _net_what(row: dict) -> str:
    if row.get("listen"):
        return f"a listener on {row.get('host')}:{row.get('port')}"
    return f"{row.get('host')}:{row.get('port')}" + (" (loopback, refused)" if row.get("loopback") else "")


VITEST_RUNNER_SCRIPT = "vitest/vitest.mjs"   # the preload's `script` of vitest's own CLI process


def vitest_env_row(row) -> bool:
    """Spec 1.3 (F2), fix round 2 of its review: a vitest net row is the
    environment's only when it names no test and comes from the main thread
    of vitest's own CLI process (config, globalSetup, a plugin), where no
    reproduction code runs. A row from a vitest worker that names no test
    (the reproduction's module code at import, a production module it
    imports, async work that outlives a test) is a call a second agent can
    remove: no env block. A row without the preload's `main` field (an older
    preload) is never the environment's."""
    if not isinstance(row, dict) or row.get("file") or row.get("full") or row.get("test"):
        return False
    if row.get("main") is not True:
        return False
    argv = row.get("argv")
    a0 = argv[0] if isinstance(argv, list) and argv else ""
    s = row.get("script") or a0
    return isinstance(s, str) and (s == VITEST_RUNNER_SCRIPT or s.endswith("/" + VITEST_RUNNER_SCRIPT))


def net_listen_rows(net) -> list[dict]:
    """Review r1, blocker: the preload's refused listeners (`listen` rows).
    One makes the whole invocation invalid: a listener off loopback is no
    test of the spec's behaviour, and the sandbox cannot confine it."""
    return [r for r in (net or []) if isinstance(r, dict) and r.get("listen")]


def classify_vitest(report: dict | None, exit_code: int | None, timed_out: bool, stdout: str,
                    stderr: str, targets: list[str], tree, typecheck: dict | None = None,
                    net: list[dict] | None = None) -> dict:
    """One counted result of a vitest invocation (the vitest row of 4.5):
    {exit, tests: {id: {status, why, line}}, invalid}. A test id is
    `<repo path>::<fullName>`."""
    out: dict = {"exit": exit_code, "tests": {}, "invalid": None}
    if timed_out:
        out["invalid"] = "timeout: the helper stopped the run (no report)"
        return out
    if not isinstance(report, dict) or not isinstance(report.get("testResults"), list):
        out["invalid"] = "no readable report (a crash or a kill)"
        return out
    stdout, stderr = ANSI.sub("", stdout or ""), ANSI.sub("", stderr or "")
    secret_values = verify_secret_values()   # GOO-908: read once per report, not per row
    failed_rows = 0
    by_key: dict = {}
    for tr in report["testResults"]:
        if not isinstance(tr, dict):
            continue
        f = _tree_rel(str(tr.get("name") or ""), tree)
        ar = tr.get("assertionResults")
        rows = [a for a in (ar if isinstance(ar, list) else []) if isinstance(a, dict)]
        if not rows and tr.get("status") == "failed":
            msg = ANSI.sub("", str(tr.get("message") or "")).strip().splitlines()[:1] or ["?"]
            out["invalid"] = f"{f}: failed with no test rows: {scrub_agent_value(msg[0], secret_values)[:200]}"   # GOO-908
            continue
        for a in rows:
            full = str(a.get("fullName") or a.get("title") or "?")
            tid = f"{f}::{full}"
            n = 2
            while tid in out["tests"]:
                tid = f"{f}::{full} [{n}]"
                n += 1
            by_key.setdefault((f, full), []).append(tid)
            st = a.get("status")
            fm = a.get("failureMessages")
            msg = ANSI.sub("", str((fm if isinstance(fm, list) and fm else [""])[0] or ""))
            first = (msg.strip().splitlines() or [""])[0]
            # GOO-908: the shown text is scrubbed before it is cut, because a
            # cut could split a secret; the rules below read `first` itself.
            shown = scrub_agent_value(first, secret_values)
            line = shown[:300] or None
            if st == "passed":
                row = {"status": "pass", "why": None, "line": None}
            elif st in ("skipped", "pending", "todo", "disabled"):
                row = {"status": "skipped", "why": f"skipped: {st}", "line": None}
            elif st == "failed":
                failed_rows += 1
                if "STACK_TRACE_ERROR" in first or "timed out" in first:
                    row = {"status": "wrong-fail", "why": "timeout", "line": line}
                elif first.startswith(("AssertionError: ", "Error: expect(")):
                    frame = vitest_first_frame(msg, tree)
                    if frame is not None and frame in targets:
                        row = {"status": "assert-fail", "why": None, "line": line}
                    else:
                        row = {"status": "wrong-fail", "line": line,
                               "why": f"an assertion outside the reproduction: {frame or '?'}"}
                else:
                    row = {"status": "wrong-fail", "why": shown[:120] or "?", "line": line}
            else:
                row = {"status": "wrong-fail", "why": f"status {st!r}", "line": line}
            if f not in targets:
                row.update(status="wrong-fail", why=f"not a reproduction file: {f}")
            out["tests"][tid] = row
    test_files = {tid.split("::", 1)[0] for tid in out["tests"]}
    for f, missing in (typecheck or {}).items():
        if not missing:
            continue
        # Fix round 1 of step 4: a hit in a reproduction file that is not a
        # test file of this run (a helper the targets import) makes every
        # test of the invocation wrong-fail.
        for tid, row in out["tests"].items():
            if f not in test_files or tid.split("::", 1)[0] == f:
                row.update(status="wrong-fail", why=f"depends on a symbol the base lacks: {missing[0]}")
    lis = net_listen_rows(net)
    if lis:
        out["invalid"] = out["invalid"] or f"blocked listener: {_net_what(lis[0])}"
    for r in [x for x in (net or []) if isinstance(x, dict) and not x.get("listen")]:
        hit = by_key.get(("frontend/" + str(r.get("file") or ""), str(r.get("full") or ""))) \
            if r.get("file") and r.get("full") else None
        if not hit:
            # Section 4.5: a row that names no test of this invocation fails closed.
            out["invalid"] = out["invalid"] or f"blocked network outside a test: {_net_what(r)}"
            if vitest_env_row(r):   # spec 1.3 (F2): the runner's own process, not a worker
                out.setdefault("env_blocked", scrub_agent_value(re.sub(r"\s+", " ", _net_what(r)), secret_values)[:120])
            continue
        for tid in hit:
            out["tests"][tid].update(status="wrong-fail", why=f"blocked network: {_net_what(r)}")
    if out["invalid"]:
        pass
    elif re.search(r"(?m)^\s+Errors\s+\d+ errors?\s*$", stdout) or "Unhandled Errors" in stderr:
        out["invalid"] = "an unhandled error (the default reporter shows it; the JSON does not)"
    elif not out["tests"]:
        out["invalid"] = "no test ran"
    elif exit_code != 0 and not failed_rows:
        out["invalid"] = f"vitest exit {exit_code} with no failed test"
    elif exit_code == 0 and failed_rows:
        # GOO-874: vitest exits 1 when a test fails; rows that say otherwise
        # did not come from this run (as for pytest, GOO-863).
        out["invalid"] = "the report disagrees with vitest's exit code 0: a test failed"
    missing = [m for ms in (typecheck or {}).values() for m in ms]
    if missing and out["invalid"] and not out["invalid"].startswith(("timeout", "blocked")):
        out["invalid"] = f"depends on a symbol the base lacks: {missing[0]}"
    return out


TSC_DIAG = re.compile(r"^(.+?)\((\d+),(\d+)\): error (TS\d+): (.*)$")


def parse_typecheck(output: str, targets: list[str], tree) -> tuple[dict, str | None]:
    """The type check's verdict from tsc's `--pretty false` output (4.5).
    Returns ({repo path: ["<code> <message>"]}, soft flag or None). Only a
    diagnostic of a reproduction file with one of the listed codes counts;
    `targets` is every reproduction file the check covers (typecheck_files),
    not only the test files."""
    out: dict = {}
    soft = None
    secret_values = verify_secret_values()   # GOO-908: read once, not per line
    diags: list[list[str]] = []
    for raw in ANSI.sub("", output or "").splitlines():
        if not raw.strip():
            continue
        m = TSC_DIAG.match(raw)
        if m:
            diags.append([raw])
        elif raw[:1] in (" ", "\t") and diags:
            diags[-1].append(raw)
        elif raw.lstrip().startswith("error TS"):
            soft = soft or f"type check failed: {scrub_agent_value(_scrub_tree(raw.strip(), tree), secret_values)[:200]}"
        else:
            soft = soft or ("type check gave unparsable output: "
                            f"{scrub_agent_value(_scrub_tree(raw.strip(), tree), secret_values)[:200]}")
    for d in diags:
        m = TSC_DIAG.match(d[0])
        f, code, msg = "frontend/" + m.group(1).lstrip("./"), m.group(4), m.group(5)
        if f not in targets:
            continue
        if code in VERIFY_TS_MISSING or (code == "TS2339" and "on type 'typeof import(" in msg) \
                or (code == "TS2322" and len(d) > 1
                    and "does not exist on type 'IntrinsicAttributes" in d[1]):
            out.setdefault(f, []).append(f"{code} {scrub_agent_value(_scrub_tree(msg, tree), secret_values)}"[:300])
    return out, soft


def _scrub_tree(text: str, tree) -> str:
    for t in sorted({str(tree), _real_under(tree)} if tree else set(), key=len, reverse=True):
        if t:
            text = text.replace(t.rstrip("/") + "/", "")
    return text


def pw_surface_names(path: str, surface: str | None) -> bool:
    s = (surface or "").replace("`", " ")
    return bool(path) and re.search(r"(?<![\w/.-])" + re.escape(path.rstrip("/") or "/")
                                    + r"/?(?![\w/.-])", s) is not None


def health_problems(h: dict | None, pin: dict | None, side: str, values: list | None = None) -> list[str]:
    """Why a Playwright health row is unclean (4.5, "Page health"); [] when
    clean. A 404 is clean only on the base side, when the pinned Surface
    ends with `(404 on the base)` and names that path."""
    if not isinstance(h, dict):
        return ["no health row"]
    if h.get(HEALTH_DUPLICATE):
        return ["more than one health row for this test and repeat"]
    pin = pin or {}
    out = []
    # Fix round 2 of step 4: the row is written inside the sandbox; a field
    # of the wrong type makes the row unclean, never a crash.
    shapes = (("documents", list), ("pageErrors", list), ("labels", list), ("unmocked", list))
    bad = [k for k, t in shapes if h.get(k) is not None and not isinstance(h.get(k), t)]
    if bad or not all(isinstance(d, dict) for d in h.get("documents") or []):
        return [f"malformed health row: {(bad or ['documents'])[0]}"]
    for d in h.get("documents") or []:
        st, path = d.get("status"), str(d.get("path") or "")
        if isinstance(st, int) and st >= 500:
            out.append(f"document {path} answered {st}")
        elif st == 404 and not (side == "base" and pin.get("surface_404")
                                and pw_surface_names(path, pin.get("surface"))):
            out.append(f"document {path} answered 404")
    for e in h.get("pageErrors") or []:
        # GOO-908: scrubbed before the cut, as a failure line is.
        out.append(f"pageerror: {scrub_agent_value(str(e).splitlines()[0], values)[:150] if str(e) else '?'}")
        break
    labels = [str(x) for x in h.get("labels") or []]
    bad = [x for x in labels if re.search(r"Build Error|Runtime Error", x)]
    if bad or (h.get("dialog") and not labels):
        out.append(f"error overlay: {bad[0] if bad else 'open'}")
    if h.get("unmocked"):
        out.append(f"unmocked /api/ request: {h['unmocked'][0]}")
    return out


# GOO-1076: the template's fixture writes one row per test and repeat
# (retries 0, one worker). A second row for the same key can only come from
# code in the out folder, such as a test appending a clean row after an
# unclean one, so the key's row is replaced by this marker and stays
# unclean; it is never read back as the later row.
HEALTH_DUPLICATE = "factory-duplicate-health-row"


def health_read(text: str) -> dict:
    """{(test, repeat): row} from health.jsonl. A key with more than one row
    gets a HEALTH_DUPLICATE marker row, which health_problems calls unclean."""
    out = {}
    for line in (text or "").splitlines():
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if not isinstance(row, dict):
            continue
        try:
            rep = int(row.get("repeat") or 0)
        except (TypeError, ValueError):
            continue   # fix round 2 of step 4: that test then has no health row (unclean)
        key = (str(row.get("test")), rep)
        out[key] = {HEALTH_DUPLICATE: True, "test": key[0], "repeat": rep} if key in out else row
    return out


def _pw_entries(report: dict):
    """(title path list, spec file, result, test) for every test entry of a
    Playwright JSON report, nested describes included, in report order."""
    def objs(x):   # fix round 2 of step 4: the report is written inside the sandbox
        return [y for y in x if isinstance(y, dict)] if isinstance(x, list) else []

    def walk(suite, path, file):
        file = suite.get("file") or file
        for sp in objs(suite.get("specs")):
            for t in objs(sp.get("tests")):
                res = (objs(t.get("results")) or [{}])[-1]
                yield path + [str(sp.get("title"))], str(sp.get("file") or file or ""), res, t
        for child in objs(suite.get("suites")):
            yield from walk(child, path + [str(child.get("title"))], file)
    for s in objs(report.get("suites")):
        yield from walk(s, [str(s.get("title"))], s.get("file"))


PW_MATCHER_LINE = re.compile(r"^expect(?:\.soft|\.poll)?\([^()]*\)(?:\.not|\.resolves|\.rejects)*\.to\w+\(")


def pw_custom_message_expect(err: dict) -> bool:
    """Spec 1.3 (F4): an `expect(value, message)` failure. Playwright puts
    the custom message on the first line (`Error: <message>`), so the
    `Error: expect(` rule misses it; the matcher line (`expect(locator)
    .toHaveCount(expected) failed`, `expect(received).toBe(expected)`) then
    follows in the message, before `Call log:`. Both must hold: such a
    matcher line in the error's message (or its stack when the message is
    empty), and the source line the reporter marks in its snippet (`>`)
    calls `expect(`. Fields of the wrong type count as no match."""
    if not isinstance(err, dict):
        return False
    text = ANSI.sub("", str(err.get("message") or err.get("stack") or ""))
    lines = text.splitlines()
    if not lines or not lines[0].startswith("Error: "):
        return False
    hit = False
    for raw in lines[1:]:
        ln = raw.strip()
        if ln.startswith(("Call log:", "at ")):
            break
        if PW_MATCHER_LINE.match(ln):
            hit = True
            break
    if not hit:
        return False
    snippet = ANSI.sub("", str(err.get("snippet") or ""))
    marked = [ln for ln in snippet.splitlines() if re.match(r"^\s*>\s*\d+\s*\|", ln)]
    return bool(marked) and "expect(" in marked[0]


def classify_playwright(report: dict | None, exit_code: int | None, timed_out: bool, log: str,
                        health: dict, net: list[dict] | None, targets: list[str], tree,
                        pin: dict | None, side: str, repeats: int, drop: int = VERIFY_PW_DROP) -> list[dict]:
    """The counted results of one Playwright invocation (the playwright row
    of 4.5): one per repeat after the first `drop`. A test id is
    `frontend/e2e/verify/<file>::<describes > title>`.

    GOO-874: the rows must agree with Playwright's exit code, the dropped
    repeats included: exit 0 with a test whose status is not its expected
    one, or exit 1 with no such test and no error, makes every result
    invalid."""
    counted = max(0, repeats - drop)

    def blank(invalid=None):
        return {"exit": exit_code, "tests": {}, "invalid": invalid}

    if timed_out:
        return [blank("timeout: the helper stopped the run (no report)") for _ in range(counted)]
    if not isinstance(report, dict) or not isinstance(report.get("suites"), list):
        return [blank("no readable report (a crash or a kill)") for _ in range(counted)]
    errs = [ANSI.sub("", str((e.get("message") if isinstance(e, dict) else e) or "")).strip()
            for e in (report.get("errors") if isinstance(report.get("errors"), list) else [])]
    log = ANSI.sub("", log or "")
    build = VERIFY_NEXT_BUILD_ERR.search(log)
    net = net_rows_kept(net or [])
    secret_values = verify_secret_values()   # GOO-908: read once per report, not per row
    seen: dict = {}
    results = [blank() for _ in range(counted)]
    failed_any = False
    for path, file, res, t in _pw_entries(report):
        key = " > ".join(path)
        rep = t.get("repeatEachIndex")
        if not isinstance(rep, int):
            rep = seen.get(key, 0)
        seen[key] = max(seen.get(key, 0), rep + 1)
        st = res.get("status") or t.get("status")
        want = t.get("expectedStatus") if t.get("expectedStatus") in ("passed", "failed") else "passed"
        failed_any = failed_any or st not in ("skipped", want)
        if rep < drop or rep - drop >= counted:
            continue
        f = f"frontend/e2e/verify/{file}"
        tid = f"{f}::{' > '.join(path[1:])}"
        err = res.get("error") or {}
        if not isinstance(err, dict):
            err = {"message": str(err)}
        first = (ANSI.sub("", str(err.get("message") or "")).strip().splitlines() or [""])[0]
        # GOO-908: the shown text is scrubbed before it is cut, because a cut
        # could split a secret; the rules below read `first` itself.
        shown = scrub_agent_value(first, secret_values)
        line = shown[:300] or None
        probs = health_problems(health.get((key, rep)), pin, side, secret_values)
        if st == "passed":
            row = ({"status": "pass", "why": None, "line": None} if not probs else
                   {"status": "wrong-fail", "why": f"unclean page: {probs[0]}", "line": None})
        elif st == "skipped":
            row = {"status": "skipped", "why": "skipped", "line": None}
        elif st in ("timedOut", "interrupted"):
            row = {"status": "wrong-fail", "why": f"status {st}", "line": line}
        elif st == "failed":
            where = err.get("location") if isinstance(err.get("location"), dict) else {}
            loc = _tree_rel(str(where.get("file") or ""), tree)
            if not (first.startswith("Error: expect(") or pw_custom_message_expect(err)):
                row = {"status": "wrong-fail", "why": shown[:120] or "?", "line": line}
            elif loc not in targets:
                row = {"status": "wrong-fail", "why": f"an assertion outside the reproduction: {loc or '?'}",
                       "line": line}
            elif probs:
                row = {"status": "wrong-fail", "why": f"unclean page: {probs[0]}", "line": line}
            else:
                row = {"status": "assert-fail", "why": None, "line": line}
            if build:
                row.update(status="wrong-fail", why=f"compile error in the dev server log: "
                                                    f"{scrub_agent_value(build.group(0), secret_values)[:150]}")
            elif net:
                row.update(status="wrong-fail", why=f"blocked network: {_net_what(net[0])}")
        else:
            row = {"status": "wrong-fail", "why": f"status {st!r}", "line": line}
        if f not in targets:
            row.update(status="wrong-fail", why=f"not a reproduction file: {f}")
        results[rep - drop]["tests"][tid] = row
    lis = net_listen_rows(net)
    for r in results:
        if lis:
            r["invalid"] = f"blocked listener: {_net_what(lis[0])}"
        elif errs:
            r["invalid"] = f"playwright error: {scrub_agent_value(errs[0].splitlines()[0], secret_values)[:200]}"
        elif exit_code not in (0, 1):
            r["invalid"] = f"playwright exit {exit_code}"
        elif not r["tests"]:
            r["invalid"] = "no test ran"
        elif exit_code == 0 and failed_any:
            r["invalid"] = "the report disagrees with playwright's exit code 0: a test failed"
        elif exit_code == 1 and not failed_any:
            r["invalid"] = "the report disagrees with playwright's exit code 1: no test failed"
    return results
