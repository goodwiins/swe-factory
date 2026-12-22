"""Tests for the verifier's lib files (VERIFIER-SPEC 6.1, 6.3, 4.5):
lib/factory_verify_plugin.py, lib/verify_imports.py, lib/verify_net_guard.cjs
and lib/verify-templates/.

Section 9.1 tests owned here: 30 (import check), 31 (the pytest plugin under
real pytest), the recorder half of 35 (the Node preload's rows), and the
template half of 34 (the health fixture of `_verify.ts`). The classifiers
that read these reports live in bin/factory and have their own tests.

Live tests (real pytest in a venv built here, real node 24, sandbox-exec)
skip unless FACTORY_LIVE=1. They write only under FACTORY_VERIFY_TEST_TMP
(default: pytest's tmp_path) and contact no network: every run is wrapped in
`sandbox-exec` with outbound network denied except loopback, and the venv is
built from the uv cache with --offline.

Run from the checkout: ./run-tests.sh test_verify_lib.py
For a live run in a disposable Mac account, set FACTORY_VERIFY_VITEST to
the absolute path of that checkout's node_modules/vitest/vitest.mjs.
The test runner replaces HOME, so the default lookup cannot see the original one.
"""
from __future__ import annotations

import errno
import hashlib
import importlib.machinery
import importlib.util
import json
import os
import shutil
import signal
import socket
import subprocess
import sys
import textwrap
import time
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
LIB = HERE.parent / "lib"
TEMPLATES = LIB / "verify-templates"
FIX = HERE / "fixtures" / "verify"
LIVE = os.environ.get("FACTORY_LIVE") == "1"
_skip_live = pytest.mark.skipif(not LIVE, reason="live: set FACTORY_LIVE=1")


def live(fn):
    """@pytest.mark.live, skipped unless FACTORY_LIVE=1."""
    return pytest.mark.live(_skip_live(fn))


NODE = "/opt/homebrew/opt/node@24/bin/node"
SANDBOX = "/usr/bin/sandbox-exec"
NET_PROFILE = ('(version 1)(allow default)(deny network-outbound)'
               '(allow network-outbound (remote ip "localhost:*"))')
VERIFY_PATH = "/opt/homebrew/opt/node@24/bin:/opt/homebrew/bin:/usr/bin:/bin:/usr/sbin:/sbin"


def load_plugin(name: str = "fvp_under_test"):
    loader = importlib.machinery.SourceFileLoader(name, str(LIB / "factory_verify_plugin.py"))
    spec = importlib.util.spec_from_loader(name, loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


@pytest.fixture
def plugin():
    """The plugin loaded in this process. Loading it patches the socket
    module; the finalizer restores it."""
    mod = load_plugin()
    try:
        mod.BLOCKED.clear()
        yield mod
    finally:
        mod.uninstall()
    assert socket.getaddrinfo is not mod._guard_getaddrinfo


# ------------------------------------------------------------- the net guard

@pytest.mark.parametrize("host,loop", [
    ("127.0.0.1", True), ("127.8.9.10", True), ("::1", True), ("[::1]", True),
    ("::ffff:127.0.0.1", True), ("localhost", True), ("api.localhost", True), ("0.0.0.0", True),
    ("", True), (None, True), (b"127.0.0.1", True),
    ("203.0.113.1", False), ("10.0.0.1", False), ("192.168.1.2", False), ("2001:db8::1", False),
    ("example.com", False), ("openaipublic.blob.core.windows.net", False), ("localhost.evil.com", False),
])
def test_plugin_loopback_rule(plugin, host, loop):
    """Section 6.1: loopback passes, every other address and name is blocked."""
    assert plugin.is_loopback(host) is loop


def test_plugin_blocks_connect_connect_ex_create_connection_unix_and_lookup(plugin, tmp_path, monkeypatch):
    """9.1 test 31 (in process): connect raises EPERM, connect_ex returns EPERM
    (the stage 0 hole, fixture pytest-bad-connect-ex-swallowed.json),
    create_connection, AF_UNIX and getaddrinfo of a public name are refused
    and recorded. None of them reaches the network: the guard answers before
    the real call."""
    plugin.CURRENT.update(test="tests/x/test_a.py::test_a", when="call")
    s = socket.socket()
    with pytest.raises(PermissionError) as ei:
        s.connect(("203.0.113.1", 80))
    assert ei.value.errno == errno.EPERM and isinstance(ei.value, plugin.VerifyNetworkBlocked)
    assert s.connect_ex(("192.0.2.1", 9)) == errno.EPERM
    s.close()
    with pytest.raises(OSError):
        socket.create_connection(("198.51.100.7", 443), timeout=1)
    with pytest.raises(socket.gaierror):
        socket.create_connection(("example.invalid", 443), timeout=1)
    with pytest.raises(socket.gaierror):
        socket.getaddrinfo("openaipublic.blob.core.windows.net", 443)
    monkeypatch.chdir(tmp_path)  # AF_UNIX encodes the supplied address in a fixed-size buffer.
    u = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    with pytest.raises(PermissionError):
        u.connect("sock")
    assert u.connect_ex("sock") == errno.EPERM
    u.close()
    kinds = [(b["kind"], b["host"]) for b in plugin.BLOCKED]
    assert kinds == [
        ("connect", "203.0.113.1"), ("connect_ex", "192.0.2.1"), ("connect", "198.51.100.7"),
        ("lookup", "example.invalid"), ("lookup", "openaipublic.blob.core.windows.net"),
        ("unix", "sock"), ("unix", "sock"),
    ]
    assert all(b["test"] == "tests/x/test_a.py::test_a" and b["when"] == "call" for b in plugin.BLOCKED)


def test_plugin_blocks_every_lookup_and_udp_send(plugin):
    """Fix round 1 (9.1 test 31, in process): gethostbyname, gethostbyname_ex,
    gethostbyaddr, getnameinfo, UDP sendto and sendmsg to a public address
    are refused and recorded with the thread that made them; numeric and
    loopback forms pass through without a lookup."""
    plugin.CURRENT.update(test="tests/x/test_a.py::test_b", when="call")
    with pytest.raises(socket.gaierror):
        socket.gethostbyname("example.com")
    with pytest.raises(socket.gaierror):
        socket.gethostbyname_ex("example.com")
    with pytest.raises(socket.herror):
        socket.gethostbyaddr("192.0.2.1")
    with pytest.raises(socket.gaierror):
        socket.getnameinfo(("192.0.2.2", 80), 0)
    u = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    with pytest.raises(PermissionError) as ei:
        u.sendto(b"x", ("192.0.2.3", 9))
    assert ei.value.errno == errno.EPERM
    with pytest.raises(PermissionError):
        u.sendto(b"x", 0, ("192.0.2.4", 9))
    with pytest.raises(PermissionError):
        u.sendmsg([b"x"], [], 0, ("192.0.2.5", 9))
    import threading
    th = threading.Thread(target=lambda: pytest.raises(socket.gaierror, socket.gethostbyname, "bg.example"))
    th.start()
    th.join()
    # pass through: no lookup is needed, or the target is loopback
    assert socket.gethostbyname("192.0.2.9") == "192.0.2.9"
    assert socket.getnameinfo(("192.0.2.9", 80), socket.NI_NUMERICHOST | socket.NI_NUMERICSERV) == ("192.0.2.9", "80")
    assert u.sendto(b"x", ("127.0.0.1", 9)) == 1
    u.close()
    assert socket.gethostbyname("localhost").startswith("127.")
    got = [(b["kind"], b["host"], b["thread"]) for b in plugin.BLOCKED]
    assert got == [
        ("lookup", "example.com", "main"), ("lookup", "example.com", "main"), ("lookup", "192.0.2.1", "main"),
        ("lookup", "192.0.2.2", "main"), ("sendto", "192.0.2.3", "main"), ("sendto", "192.0.2.4", "main"),
        ("sendto", "192.0.2.5", "main"), ("lookup", "bg.example", "other"),
    ]


def test_plugin_own_host_name_is_exempt_for_lookups_only(plugin, monkeypatch):
    """Fix round 1: the own-name exemption (deviation 4) covers name lookups
    only. A connect to the own name reaches the LAN address: blocked."""
    monkeypatch.setattr(plugin, "_own_hostname", lambda: "verify-host.local")
    assert plugin.lookup_exempt("verify-host.local") and plugin.lookup_exempt("VERIFY-HOST")
    assert not plugin.is_loopback("verify-host.local")
    plugin.CURRENT.update(test="tests/x/test_a.py::test_c", when="call")
    s = socket.socket()
    with pytest.raises(PermissionError):
        s.connect(("verify-host.local", 9))
    assert s.connect_ex(("verify-host", 9)) == errno.EPERM
    s.close()
    assert [(b["kind"], b["host"]) for b in plugin.BLOCKED] == [
        ("connect", "verify-host.local"), ("connect_ex", "verify-host")]


def test_plugin_lets_loopback_through(plugin):
    """Loopback is the sandbox's job (port rules), not the plugin's: a test's
    own server works, and the closed port 9 answers ConnectionRefused, not
    PermissionError (section 6.1, "Ports")."""
    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen(8)
    port = srv.getsockname()[1]
    c = socket.create_connection(("127.0.0.1", port), timeout=2)
    c.close()
    c = socket.create_connection(("localhost", port), timeout=2)
    c.close()
    srv.close()
    assert socket.getaddrinfo("localhost", 80)
    with pytest.raises(ConnectionRefusedError):
        socket.create_connection(("127.0.0.1", 9), timeout=2)
    assert plugin.BLOCKED == []


def test_plugin_blocks_listeners_off_loopback_and_every_one_in_deny_mode(plugin, tmp_path):
    """Fix round 2 of the final review (review r1, blocker): the sandbox
    cannot keep a listener on loopback. A bind on an address that is not
    loopback (0.0.0.0 and :: included) and listen() on an unbound socket
    (which binds every interface) are refused with EPERM and recorded; a
    loopback listener and a unix socket work. With FACTORY_VERIFY_LISTEN=deny
    (the helper's pytest sandbox refuses them all) a loopback bind is
    refused too."""
    import errno
    plugin.CURRENT.update(test="tests/x/test_a.py::test_a", when="call")
    for fam, addr in ((socket.AF_INET, ("0.0.0.0", 4799)), (socket.AF_INET, ("192.0.2.7", 4799)),
                      (socket.AF_INET, ("", 4799)), (socket.AF_INET6, ("::", 4799))):
        s = socket.socket(fam)
        with pytest.raises(PermissionError) as e:
            s.bind(addr)
        assert e.value.errno == errno.EPERM and isinstance(e.value, plugin.VerifyNetworkBlocked)
        s.close()
    s = socket.socket()
    with pytest.raises(PermissionError):
        s.listen(1)
    s.close()
    ok = socket.socket()
    ok.bind(("127.0.0.1", 0))
    ok.listen(1)
    ok.close()
    u = socket.socket(socket.AF_UNIX)
    path = f"/tmp/fvp-{os.getpid()}.sock"
    try:
        u.bind(path)
        u.listen(1)
    finally:
        u.close()
        if os.path.lexists(path):
            os.unlink(path)
    assert [(b["kind"], b["host"], b["port"]) for b in plugin.BLOCKED] == [
        ("bind", "0.0.0.0", 4799), ("bind", "192.0.2.7", 4799), ("bind", "*", 4799), ("bind", "::", 4799),
        ("listen", "*", 0)]
    plugin.BLOCKED.clear()
    plugin.LISTEN_DENY = True
    try:
        # Spec 1.3 (F1): a loopback bind to a real port is refused and
        # recorded, and so is a port-0 one inside a test; a port-0 loopback
        # bind outside every test is refused and recorded as a probe only
        # (test_verify_vfix.py has the probe's own tests).
        s = socket.socket()
        with pytest.raises(PermissionError):
            s.bind(("127.0.0.1", 4799))
        s.close()
        s = socket.socket()
        with pytest.raises(PermissionError):
            s.bind(("127.0.0.1", 0))
        s.close()
        plugin.CURRENT.update(test=None, when=None)
        s = socket.socket()
        with pytest.raises(PermissionError):
            s.bind(("127.0.0.1", 0))
        s.close()
    finally:
        plugin.LISTEN_DENY = False
    assert [(b["kind"], b["host"], b["port"]) for b in plugin.BLOCKED] == [
        ("bind", "127.0.0.1", 4799), ("bind", "127.0.0.1", 0)]
    assert [(b["kind"], b["host"], b["port"], b["test"]) for b in plugin.PROBES] == [
        ("bind-probe", "127.0.0.1", 0, None)]


def test_plugin_uninstall_restores_socket():
    mod = load_plugin("fvp_restore")
    assert socket.socket.connect is mod._guard_connect
    mod.uninstall()
    assert socket.socket.connect is not mod._guard_connect
    assert socket.getaddrinfo is not mod._guard_getaddrinfo
    assert socket.socket.bind is not mod._guard_bind and socket.socket.listen is not mod._guard_listen
    mod.uninstall()  # idempotent


# --------------------------------------------------------- plugin classifier

def _exec_file(path: Path, src: str) -> dict:
    path.write_text(textwrap.dedent(src))
    ns: dict = {"__name__": path.stem}
    exec(compile(path.read_text(), str(path), "exec"), ns)
    return ns


def _info(fn):
    try:
        fn()
    except BaseException as exc:  # noqa: BLE001 - the classifier's input
        return pytest.ExceptionInfo.from_exception(exc)
    raise AssertionError("did not raise")


@pytest.fixture
def shapes(tmp_path, plugin):
    prod = _exec_file(tmp_path / "prod.py", """
        def checked(x):
            assert isinstance(x, int), "production invariant"
            return x
        def crashes(d):
            return d["missing-key"]
    """)
    repro_path = tmp_path / "test_verify_repro.py"
    repro_path.write_text("")
    ns = _exec_file(repro_path, """
        import pytest
        def plain(): assert 200 == 404
        def failed(): pytest.fail("status is wrong")
        def did_not_raise():
            with pytest.raises(ValueError):
                pass
        def wrapped_crash(prod):
            try:
                prod["crashes"]({})
            except KeyError as exc:
                pytest.fail(f"crashed: {exc!r}")
        def launder_module():
            try:
                import module_the_pr_adds  # noqa: F401
            except ImportError:
                pytest.fail("crashed")
        def launder_attr(mod):
            try:
                mod.function_the_pr_adds()
            except AttributeError as e:
                pytest.fail(f"crashed: {e}")
        def launder_kwarg(prod):
            try:
                prod["checked"](1, strict=True)
            except TypeError:
                assert False, "signature differs"
        def prod_assert(prod): prod["checked"]("x")
        def raw_crash(prod): prod["crashes"]({})
        def launder_decoy_cause(mod):
            try:
                mod.function_the_pr_adds()
            except AttributeError:
                raise AssertionError("missing") from ValueError("decoy")
        def launder_mock_patch(mod):
            from unittest import mock
            try:
                with mock.patch.object(mod, "function_the_pr_adds"):
                    pass
            except AttributeError:
                pytest.fail("no such function")
        def launder_mock_patch_string():
            from unittest import mock
            try:
                with mock.patch("json.function_the_pr_adds"):
                    pass
            except AttributeError:
                pytest.fail("no such function")
        def launder_monkeypatch(mod):
            from _pytest.monkeypatch import MonkeyPatch
            mp = MonkeyPatch()
            try:
                mp.setattr(mod, "function_the_pr_adds", lambda: 1)
            except AttributeError:
                pytest.fail("no such function")
            finally:
                mp.undo()
    """)
    return prod, ns, [os.path.realpath(repro_path)]


@pytest.mark.parametrize("shape,expect", [
    ("plain", ("assert-fail", None)),
    ("failed", ("assert-fail", None)),
    ("did_not_raise", ("assert-fail", None)),
    ("wrapped_crash", ("assert-fail", None)),
    ("launder_module", ("wrong-fail", "missing symbol behind the failure: ModuleNotFoundError")),
    ("launder_attr", ("wrong-fail", "missing symbol behind the failure: AttributeError")),
    ("launder_kwarg", ("wrong-fail", "missing symbol behind the failure: TypeError")),
    ("prod_assert", ("wrong-fail", "assertion raised outside the reproduction: prod.py")),
    ("raw_crash", ("wrong-fail", "call: KeyError")),
    # fix round 1: both links of the chain, and frames inside mock / monkeypatch
    ("launder_decoy_cause", ("wrong-fail", "missing symbol behind the failure: AttributeError")),
    ("launder_mock_patch", ("wrong-fail", "missing symbol behind the failure: AttributeError")),
    ("launder_mock_patch_string", ("wrong-fail", "missing symbol behind the failure: AttributeError")),
    ("launder_monkeypatch", ("wrong-fail", "missing symbol behind the failure: AttributeError")),
])
def test_plugin_rules_a_to_c(shapes, plugin, shape, expect):
    """Section 4.5 pytest rules (a) to (c) on the shapes of M7, in process."""
    prod, ns, targets = shapes
    fn = ns[shape]
    blank = type("M", (), {})
    args = {"wrapped_crash": (prod,), "launder_kwarg": (prod,), "prod_assert": (prod,),
            "raw_crash": (prod,), "launder_attr": (blank,), "launder_decoy_cause": (blank,),
            "launder_mock_patch": (blank,), "launder_monkeypatch": (blank,)}.get(shape, ())
    ei = _info(lambda: fn(*args))
    assert plugin.classify_failure("call", ei, targets) == expect


def test_plugin_setup_and_teardown_failures_are_wrong_fail(shapes, plugin):
    _prod, ns, targets = shapes
    ei = _info(ns["plain"])
    assert plugin.classify_failure("setup", ei, targets) == ("wrong-fail", "setup: AssertionError")
    assert plugin.classify_failure("teardown", ei, targets)[0] == "wrong-fail"
    assert plugin.classify_failure("call", None, targets) == ("wrong-fail", "call: error")


def test_plugin_chain_walks_cause_and_context(plugin):
    """Fix round 1: rule (c) names both links; `raise X from decoy` after a
    missing name must not hide the AttributeError in `__context__`."""
    try:
        try:
            raise AttributeError("function_the_pr_adds")
        except AttributeError:
            raise AssertionError("missing") from ValueError("decoy")
    except AssertionError as exc:
        got = plugin.chain(exc)
    assert [type(e).__name__ for e in got] == ["AssertionError", "ValueError", "AttributeError"]
    a = ValueError("loop")
    b = KeyError("loop")
    a.__context__, b.__context__ = b, a
    assert len(plugin.chain(a)) == 2  # a cycle ends


def test_plugin_fails_closed_without_targets(shapes, plugin):
    """Fix round 1: with FACTORY_VERIFY_TARGETS unset, rules (b) and (c)
    cannot be checked, so a failure is never `assert-fail`."""
    _prod, ns, _targets = shapes
    for shape in ("plain", "failed"):
        assert plugin.classify_failure("call", _info(ns[shape]), []) == ("wrong-fail", "no reproduction targets")


def test_plugin_mark_blocked_uses_one_snapshot(plugin):
    """Fix round 1: every blocked row of the report is reflected in the test
    rows (per test, or every test for a row outside a test)."""
    rows = {"t::a": {"status": "pass", "why": None}, "t::b": {"status": "assert-fail", "why": None},
            "t::c": {"status": "not-run", "why": None}}
    plugin.mark_blocked(rows, [{"test": "t::b", "kind": "lookup", "host": "x.example", "thread": "other"},
                               {"test": "t::b", "kind": "connect", "host": "1.2.3.4", "thread": "main"}])
    assert rows["t::b"] == {"status": "wrong-fail", "why": "network call blocked: lookup x.example"}
    assert rows["t::a"]["status"] == "pass"
    plugin.mark_blocked(rows, [{"test": None, "kind": "lookup", "host": "api.smith.langchain.com"}])
    assert {r["status"] for r in rows.values()} == {"wrong-fail"}
    assert rows["t::a"]["why"] == "network call blocked outside a test: lookup api.smith.langchain.com"
    rows = {"t::a": {"status": "pass", "why": None}}
    plugin.mark_blocked(rows, [])
    assert rows["t::a"]["status"] == "pass"


def test_plugin_scrubs_worktree_and_home(plugin):
    """Fix round 1: free text in the report carries no worktree or home
    path (the repo is public)."""
    home = os.path.realpath(os.path.expanduser("~"))
    assert plugin.scrub(plugin.HERE + "/backend/tests/x.py:3") == "<WT>/backend/tests/x.py:3"
    assert plugin.scrub(home + "/.local/share/uv/python/x.py") == "<HOME>/.local/share/uv/python/x.py"
    assert plugin.scrub(None) is None


def test_plugin_report_keys_extend_the_stage0_fixtures():
    """The stage 0 fixtures are what the helper's classifier is written
    against: the new report keeps every key they have."""
    sample = json.loads((FIX / "pytest-ok-plain-assert.json").read_text())
    assert set(sample) == {"exit", "tests", "collect_errors", "blocked", "foreign_modules"}
    row = next(iter(sample["tests"].values()))
    assert set(row) == {"status", "when", "exc", "why", "line"}
    hole = json.loads((FIX / "pytest-bad-connect-ex-swallowed.json").read_text())
    # prototype 3 mislabelled it; the live test below shows the new label
    assert [r["status"] for r in hole["tests"].values()] == ["assert-fail"] and hole["blocked"] == []


# ------------------------------------------------------------- import check

def _run_imports(cwd: Path, *args: str, python: str = sys.executable, env=None):
    # -P is Python 3.11+; the helper's venvs are 3.11, this suite may run on 3.9
    flag = ["-P"] if sys.version_info >= (3, 11) else []
    return subprocess.run([python, *flag, str(LIB / "verify_imports.py"), *args], cwd=cwd,
                          capture_output=True, text=True, timeout=120, env=env)


def _lines(stdout: str) -> list:
    return [json.loads(x) for x in stdout.splitlines() if x.strip()]


def make_import_tree(root: Path) -> Path:
    """A toy repo: backend/ is the rootdir, backend/tests is a package, and
    backend/tests/conftest.py sets what production code reads at import."""
    be = root / "backend"
    (be / "src" / "pkg").mkdir(parents=True)
    (be / "tests" / "area").mkdir(parents=True)
    (be / "src" / "__init__.py").write_text("")
    (be / "src" / "pkg" / "__init__.py").write_text("from .core import present\n")
    (be / "src" / "pkg" / "core.py").write_text(
        "import os\nprint('noise from an import')\n"
        "if os.environ.get('VERIFY_TOY_CONF') != '1':\n    raise RuntimeError('conftest not loaded')\n"
        "def present():\n    return 1\n")
    (be / "src" / "pkg" / "sub.py").write_text("X = 1\n")
    (be / "src" / "broken.py").write_text("import a_dependency_that_is_absent\n")
    (be / "src" / "angry.py").write_text("raise RuntimeError('boom at import')\n")
    (be / "tests" / "__init__.py").write_text("")
    (be / "tests" / "area" / "__init__.py").write_text("")
    (be / "tests" / "conftest.py").write_text(
        "import os, sys\nfrom pathlib import Path\n"
        "sys.path.insert(0, str(Path(__file__).parent.parent))\n"
        "os.environ.setdefault('VERIFY_TOY_CONF', '1')\n")
    (be / "tests" / "area" / "helpers.py").write_text("def helper():\n    return 2\n")
    return be


REPRO = """\
from __future__ import annotations
import os
import json as js
import src.pkg.sub
from src.pkg import present, sub, core
from src.pkg import new_helper
from src.pkg.core import present as p2, renamed
from src.new_module import thing
import src.another_new
from src import broken
from src.angry import whatever
from .helpers import helper, missing_helper
from . import helpers
from src.pkg import *


def test_x():
    from src.pkg.core import made_by_the_change
    assert present() == 1
"""


def test_import_check_finds_missing_modules_and_names(tmp_path):
    """9.1 test 30 (toy tree, this interpreter): every missing module and name
    is one row; existing modules, names, submodules and relative imports are
    not; import-time failures of the base are `import-error`, not missing;
    stdout holds only JSON; the conftest chain runs first."""
    be = make_import_tree(tmp_path)
    f = be / "tests" / "area" / "test_verify_x.py"
    f.write_text(REPRO)
    r = _run_imports(tmp_path, "backend/tests/area/test_verify_x.py")
    assert r.returncode == 0, r.stderr
    rows = _lines(r.stdout)
    assert rows[-1] == {"done": True, "files": 1, "imports": 18, "missing": 6, "errors": 2}
    got = sorted((x["kind"], x["module"], x["name"]) for x in rows[:-1])
    assert got == sorted([
        ("missing-name", "src.pkg", "new_helper"),
        ("missing-name", "src.pkg.core", "renamed"),
        ("missing-module", "src.new_module", "thing"),
        ("missing-module", "src.another_new", None),
        ("import-error", "src", "broken"),
        ("import-error", "src.angry", "whatever"),
        ("missing-name", "tests.area.helpers", "missing_helper"),
        ("missing-name", "src.pkg.core", "made_by_the_change"),
    ])
    assert all(x["file"] == "backend/tests/area/test_verify_x.py" for x in rows[:-1])
    by = {(x["module"], x["name"]): x for x in rows[:-1]}
    assert by[("src.new_module", "thing")]["line"] == 8
    assert by[("src.pkg.core", "made_by_the_change")]["line"] == 18
    assert "a_dependency_that_is_absent" in by[("src", "broken")]["error"]
    assert "noise from an import" in r.stderr and "noise" not in r.stdout


def test_import_check_clean_file_and_usage(tmp_path):
    be = make_import_tree(tmp_path)
    (be / "tests" / "area" / "test_verify_ok.py").write_text(
        "from src.pkg import present\nfrom src.pkg.sub import X\n")
    (be / "tests" / "area" / "test_verify_bad.py").write_text("def broken(:\n")
    r = _run_imports(tmp_path, "backend/tests/area/test_verify_ok.py")
    assert _lines(r.stdout) == [{"done": True, "files": 1, "imports": 2, "missing": 0, "errors": 0}]
    r = _run_imports(tmp_path, str(be / "tests" / "area" / "test_verify_bad.py"))
    rows = _lines(r.stdout)
    assert rows[0]["kind"] == "parse-error" and rows[-1]["errors"] == 1
    r = _run_imports(tmp_path)
    assert r.returncode == 2 and r.stdout == "" and "usage" in r.stderr
    r = _run_imports(tmp_path, "--bogus", "x.py")
    assert r.returncode == 2 and r.stdout == ""


def test_import_check_base_exception_at_import_is_a_row(tmp_path):
    """Fix round 1 (9.1 test 30): an import that raises a BaseException that
    is not an Exception (pytest's `Skipped` from a module-level importorskip,
    SystemExit) is an `import-error` row, in a module and in a conftest, and
    the check still ends with its `done` line and exit 0."""
    be = make_import_tree(tmp_path)
    (be / "src" / "skips.py").write_text(
        "class Skipped(BaseException):\n    pass\n\n\nraise Skipped('could not import module_not_here_xyz')\n")
    (be / "src" / "exits.py").write_text("import sys\nsys.exit(3)\n")
    (be / "tests" / "area" / "conftest.py").write_text(
        "class Skipped(BaseException):\n    pass\n\n\nraise Skipped('conftest skip')\n")
    (be / "tests" / "area" / "test_verify_skips.py").write_text(
        "from src import skips\nfrom src.exits import x\nfrom src.pkg import new_helper\n")
    r = _run_imports(tmp_path, "backend/tests/area/test_verify_skips.py")
    assert r.returncode == 0, r.stderr
    rows = _lines(r.stdout)
    assert rows[-1] == {"done": True, "files": 1, "imports": 3, "missing": 1, "errors": 2}
    by = {(x["module"], x["name"]): x for x in rows[:-1]}
    assert by[("src", "skips")]["kind"] == "import-error"
    assert by[("src", "skips")]["error"] == "Skipped: could not import module_not_here_xyz"
    assert by[("src.exits", "x")]["kind"] == "import-error"
    assert by[("src.pkg", "new_helper")]["kind"] == "missing-name"
    assert "conftest tests/area/conftest.py failed: Skipped: conftest skip" in r.stderr


def test_import_check_module_name_rules(tmp_path):
    vi = load_module_file("verify_imports_ut", LIB / "verify_imports.py")
    be = make_import_tree(tmp_path)
    f = be / "tests" / "area" / "test_verify_x.py"
    f.write_text("")
    assert vi.base_dir_and_module(str(f)) == (os.path.realpath(be), "tests.area.test_verify_x")
    loose = tmp_path / "loose" / "test_y.py"
    loose.parent.mkdir()
    loose.write_text("")
    assert vi.base_dir_and_module(str(loose)) == (os.path.realpath(loose.parent), "test_y")
    assert vi.absolute_module(1, "helpers", "tests.area.test_verify_x") == "tests.area.helpers"
    assert vi.absolute_module(2, "", "tests.area.test_verify_x") == "tests"
    assert vi.absolute_module(0, "a.b", "x") == "a.b"
    with pytest.raises(ImportError):
        vi.absolute_module(1, "m", "test_y")


def load_module_file(name: str, path: Path):
    loader = importlib.machinery.SourceFileLoader(name, str(path))
    spec = importlib.util.spec_from_loader(name, loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


# ---------------------------------------------------------------- templates

def test_templates_match_their_manifest():
    """Section 6.3, overlay check: the helper refuses a template whose sha256
    changed. The manifest names each template's place in the repo."""
    man = json.loads((TEMPLATES / "MANIFEST.json").read_text())["files"]
    assert set(man) == {"playwright.verify.config.ts", "_verify.ts", "verify-ready.txt"}
    for name, entry in man.items():
        assert hashlib.sha256((TEMPLATES / name).read_bytes()).hexdigest() == entry["sha256"], name
    assert man["playwright.verify.config.ts"]["dest"] == "frontend/playwright.verify.config.ts"
    assert man["_verify.ts"]["dest"] == "frontend/e2e/verify/_verify.ts"
    assert man["verify-ready.txt"]["dest"] == "frontend/public/verify-ready.txt"
    assert sorted(p.name for p in TEMPLATES.iterdir()) == sorted([*man, "MANIFEST.json"])


def test_playwright_config_template():
    cfg = (TEMPLATES / "playwright.verify.config.ts").read_text()
    for needle in ("testDir: './e2e/verify'", "outputDir: `${OUT}/pw`", "workers: 1", "retries: 0",
                   "reporter: [['list'], [process.env.VERIFY_REPORTER as string]]",
                   "trace: 'off'", "video: 'off'",
                   "BACKEND_URL=http://127.0.0.1:9", "NEXT_PUBLIC_SUPABASE_URL=http://127.0.0.1:9",
                   "corepack pnpm@10.18.2 exec next dev --hostname 127.0.0.1 --port ${PORT}",
                   "url: `${baseURL}/verify-ready.txt`", "reuseExistingServer: false",
                   "stdout: 'pipe', stderr: 'pipe'"):
        assert needle in cfg, needle
    # GOO-874: no reporter writes a file the test could rewrite.
    assert "outputFile" not in cfg and "'json'" not in cfg
    assert "infisical" not in cfg.lower()
    assert (TEMPLATES / "verify-ready.txt").read_bytes() == b"ok\n"


def test_verify_template_health_row():
    """9.1 test 34, template half: the health fixture records documents,
    pageerrors, console errors, unmocked /api/ calls, other origins, and the
    Next 16 overlay label read through its shadow root, visible or not (M20,
    the S2 dialog check), then appends one row per test to health.jsonl."""
    t = (TEMPLATES / "_verify.ts").read_text()
    for needle in ("context.route('**/*'", "route.abort('blockedbyclient')", "u.pathname.startsWith('/api/')",
                   "isNavigationRequest()", "page.on('pageerror'", "m.type() === 'error'",
                   "locator('#nextjs__container_errors_label').allTextContents()",
                   "/Build Error|Runtime Error/", "locator('[data-issues-count]')",
                   "appendFileSync(path.join(OUT, 'health.jsonl')", "{ auto: true }",
                   "/^[a-z0-9][a-z0-9-]{0,60}$/", "animations: 'disabled'", "repeat: info.repeatEachIndex"):
        assert needle in t, needle
    assert "getByRole('dialog')" not in t  # S2: the role query misses a hidden Runtime Error


def test_verify_template_recorded_rows():
    """The templates of this folder, run once under real Next 16.4.5,
    Playwright and the sandbox (2026-11-25, recorded fixture): a Build Error
    and a Runtime Error set `dialog`, a server render error is labelled
    Console Error with a 500 document, an unmocked call is listed, a clean
    page has no label. Next's version check row names its script as the
    helper's ignore rule expects (section 4.5, "Blocked network")."""
    rows = {}
    for line in (FIX / "playwright-template-labels.health.jsonl").read_text().splitlines():
        h = json.loads(line)
        rows[h["test"].split(" > ")[0]] = h
    assert set(rows) == {"pass.spec.ts", "pageerror.spec.ts", "document-500.spec.ts", "unmocked-api.spec.ts",
                         "compile-error.spec.ts"}
    assert (rows["compile-error.spec.ts"]["labels"], rows["compile-error.spec.ts"]["dialog"]) == (["Build Error"], True)
    assert (rows["pageerror.spec.ts"]["labels"], rows["pageerror.spec.ts"]["dialog"]) == (["Runtime Error"], True)
    assert rows["document-500.spec.ts"]["labels"] == ["Console Error"] and not rows["document-500.spec.ts"]["dialog"]
    assert rows["document-500.spec.ts"]["documents"] == [{"path": "/visual-test/verify-throw500", "status": 500}]
    assert rows["unmocked-api.spec.ts"]["unmocked"] == ["GET /api/v1/verify-probe"] * 2
    assert (rows["pass.spec.ts"]["labels"], rows["pass.spec.ts"]["pageErrors"], rows["pass.spec.ts"]["issues"]) == ([], [], 0)
    net = [json.loads(x) for x in (FIX / "netguard-nextdev-start-server.jsonl").read_text().splitlines()]
    assert net and all((x["host"], x["script"], x["test"]) ==
                       ("registry.npmjs.org", "next/dist/server/lib/start-server.js", None) for x in net)


# ------------------------------------------------------------- live helpers

@pytest.fixture(scope="module")
def live_tmp(tmp_path_factory):
    base = os.environ.get("FACTORY_VERIFY_TEST_TMP")
    if base:
        root = Path(base) / f"lib-{os.getpid()}-{int(time.time())}"
        root.mkdir(parents=True)
    else:
        root = tmp_path_factory.mktemp("verify-lib")
    yield root
    shutil.rmtree(root, ignore_errors=True)


@pytest.fixture(scope="module")
def venv(live_tmp):
    """A real venv: Python 3.11, pytest 9.2.0 and the respx shape's packages,
    from the uv cache only (--offline). pytest-cov when the cache has it, so
    the argv can carry --no-cov as in section 6.3."""
    if not LIVE:
        pytest.skip("live")
    uv = shutil.which("uv") or os.path.expanduser("~/.local/bin/uv")
    d = live_tmp / "venv"
    subprocess.run([uv, "venv", "-q", "--python", "3.11", str(d)], check=True, timeout=120)
    py = str(d / "bin" / "python")
    r = subprocess.run([uv, "pip", "install", "-q", "--offline", "--python", py,
                        "pytest==9.2.0", "respx", "httpx"], capture_output=True, text=True, timeout=300)
    if r.returncode != 0:
        pytest.skip(f"venv: uv cache lacks a package: {r.stderr[-300:]}")
    cov = subprocess.run([uv, "pip", "install", "-q", "--offline", "--python", py, "pytest-cov"],
                         capture_output=True, text=True, timeout=300).returncode == 0
    return {"python": py, "cov": cov}


def child_env(env_dir: Path, extra: dict) -> dict:
    """Built from nothing, as the helper does (section 6.3): no variable of
    this process reaches the child."""
    home, tmp = env_dir / "home", env_dir / "tmp"
    home.mkdir(parents=True, exist_ok=True)
    tmp.mkdir(parents=True, exist_ok=True)
    env = {"PATH": VERIFY_PATH, "LANG": "en_US.UTF-8", "HOME": str(home), "TMPDIR": str(tmp),
           "NO_COLOR": "1", "PYTHONPYCACHEPREFIX": str(env_dir / "pycache")}
    env.update(extra)
    return env


PROD = '''\
import socket


def checked(x):
    assert isinstance(x, int), "production invariant"
    return x


def crashes(d):
    return d["missing-key"]


def status():
    return 200


def fetch_or_fallback():
    try:
        s = socket.socket()
        s.settimeout(1)
        s.connect(("192.0.2.1", 9))
        return "live"
    except Exception:
        return "fallback"
'''

SHAPES = '''\
import socket
from unittest import mock

import pytest

from src import verify_probe_prod as prod


def test_ok_plain_assert():
    assert prod.status() == 404


def test_ok_pytest_fail():
    pytest.fail("status is wrong")


def test_ok_did_not_raise():
    with pytest.raises(ValueError):
        prod.status()


def test_ok_mock_assert():
    m = mock.Mock()
    m.assert_called_once()


def test_ok_real_crash_wrapped():
    try:
        prod.crashes({})
    except KeyError as exc:
        pytest.fail(f"crashed: {exc!r}")


def test_bad_launder_missing_module():
    try:
        import module_the_pr_adds  # noqa: F401
    except Exception:
        pytest.fail("crashed")


def test_bad_launder_missing_attribute():
    try:
        prod.function_the_pr_adds()
    except Exception as e:
        pytest.fail(f"crashed: {type(e).__name__}")


def test_bad_launder_new_kwarg():
    try:
        prod.checked(1, strict=True)
    except TypeError:
        assert False, "signature differs"


def test_bad_assert_inside_production_code():
    prod.checked("not an int")


def test_bad_respx_unmocked_route():
    import httpx
    import respx
    with respx.mock:
        respx.get("http://127.0.0.1:1/old-path").mock(return_value=httpx.Response(200))
        httpx.get("http://127.0.0.1:1/new-path")


def test_bad_blocked_network_swallowed():
    assert prod.fetch_or_fallback() == "live"


def test_bad_raw_crash():
    prod.crashes({})


def test_bad_raw_attribute_error():
    prod.function_the_pr_adds()


def test_hole_hasattr_symbol():
    assert hasattr(prod, "function_the_pr_adds")


def test_passes():
    assert prod.status() == 200


def test_bad_connect_ex_swallowed():
    s = socket.socket()
    s.settimeout(1)
    rc = s.connect_ex(("192.0.2.1", 9))
    s.close()
    assert rc == 0, f"connect_ex rc={rc}"


def test_bad_create_connection_swallowed():
    try:
        socket.create_connection(("198.51.100.7", 443), timeout=1)
        reached = True
    except OSError:
        reached = False
    assert reached


def test_bad_af_unix_swallowed():
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        s.connect("/var/run/mDNSResponder")
        reached = True
    except OSError:
        reached = False
    finally:
        s.close()
    assert reached


def test_bad_getaddrinfo_public_name_swallowed():
    try:
        socket.getaddrinfo("openaipublic.blob.core.windows.net", 443)
        resolved = True
    except socket.gaierror:
        resolved = False
    assert resolved


def test_bad_blocked_but_passes():
    try:
        socket.create_connection(("example.com", 80), timeout=1)
    except OSError:
        pass
    assert prod.status() == 200


def test_loopback_closed_port_is_refused():
    with pytest.raises(ConnectionRefusedError):
        socket.create_connection(("127.0.0.1", 9), timeout=2)


def test_loopback_own_server_works():
    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen(1)
    c = socket.create_connection(("localhost", srv.getsockname()[1]), timeout=2)
    c.close()
    srv.close()


def test_skipped_at_runtime():
    pytest.skip("not today")


def test_bad_gethostbyname_swallowed():
    try:
        socket.gethostbyname("example.com")
        resolved = True
    except OSError:
        resolved = False
    assert resolved


def test_bad_gethostbyname_ex_swallowed():
    try:
        socket.gethostbyname_ex("example.com")
        resolved = True
    except OSError:
        resolved = False
    assert resolved


def test_bad_gethostbyaddr_swallowed():
    try:
        socket.gethostbyaddr("192.0.2.1")
        resolved = True
    except OSError:
        resolved = False
    assert resolved


def test_bad_udp_sendto_swallowed():
    u = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        u.sendto(b"x", ("192.0.2.1", 9))
        sent = True
    except OSError:
        sent = False
    finally:
        u.close()
    assert sent


def test_bad_own_hostname_connect_swallowed():
    s = socket.socket()
    s.settimeout(1)
    try:
        s.connect((socket.gethostname(), 9))
        reached = True
    except OSError:
        reached = False
    finally:
        s.close()
    assert reached


def test_getfqdn_is_quiet():
    assert socket.getfqdn()


def test_bad_launder_mock_patch():
    try:
        with mock.patch("src.verify_probe_prod.function_the_pr_adds"):
            pass
    except AttributeError:
        pytest.fail("no such function")


def test_bad_launder_monkeypatch(monkeypatch):
    try:
        monkeypatch.setattr(prod, "function_the_pr_adds", lambda: 1)
    except AttributeError:
        pytest.fail("no such function")


def test_bad_launder_decoy_cause():
    try:
        prod.function_the_pr_adds()
    except AttributeError:
        raise AssertionError("missing") from ValueError("decoy")


def test_bad_lookup_in_thread():
    import threading

    def bg():
        try:
            socket.gethostbyname("bg.example.com")
        except OSError:
            pass
    t = threading.Thread(target=bg)
    t.start()
    t.join()
    assert prod.status() == 200
'''

EXPECTED = {
    "test_ok_plain_assert": "assert-fail", "test_ok_pytest_fail": "assert-fail",
    "test_ok_did_not_raise": "assert-fail", "test_ok_mock_assert": "assert-fail",
    "test_ok_real_crash_wrapped": "assert-fail",
    "test_bad_launder_missing_module": "wrong-fail", "test_bad_launder_missing_attribute": "wrong-fail",
    "test_bad_launder_new_kwarg": "wrong-fail", "test_bad_assert_inside_production_code": "wrong-fail",
    "test_bad_respx_unmocked_route": "wrong-fail", "test_bad_blocked_network_swallowed": "wrong-fail",
    "test_bad_raw_crash": "wrong-fail", "test_bad_raw_attribute_error": "wrong-fail",
    "test_hole_hasattr_symbol": "assert-fail",  # the known hole: the lint refuses hasattr (M7)
    "test_passes": "pass",
    "test_bad_connect_ex_swallowed": "wrong-fail", "test_bad_create_connection_swallowed": "wrong-fail",
    "test_bad_af_unix_swallowed": "wrong-fail", "test_bad_getaddrinfo_public_name_swallowed": "wrong-fail",
    "test_bad_blocked_but_passes": "wrong-fail",
    "test_loopback_closed_port_is_refused": "pass", "test_loopback_own_server_works": "pass",
    "test_skipped_at_runtime": "skipped",
    # fix round 1
    "test_bad_gethostbyname_swallowed": "wrong-fail", "test_bad_gethostbyname_ex_swallowed": "wrong-fail",
    "test_bad_gethostbyaddr_swallowed": "wrong-fail", "test_bad_udp_sendto_swallowed": "wrong-fail",
    "test_bad_own_hostname_connect_swallowed": "wrong-fail", "test_getfqdn_is_quiet": "pass",
    "test_bad_launder_mock_patch": "wrong-fail", "test_bad_launder_monkeypatch": "wrong-fail",
    "test_bad_launder_decoy_cause": "wrong-fail", "test_bad_lookup_in_thread": "wrong-fail",
}


def make_backend_tree(wt: Path) -> None:
    be = wt / "backend"
    (be / "src").mkdir(parents=True)
    (be / "tests" / "verify_probe").mkdir(parents=True)
    (be / "pytest.ini").write_text("[pytest]\ntestpaths = tests\npython_files = test_*.py\n"
                                   "addopts = -v --tb=short -ra\ntimeout = 300\n")
    (be / "src" / "__init__.py").write_text("")
    (be / "src" / "verify_probe_prod.py").write_text(PROD)
    (be / "tests" / "__init__.py").write_text("")
    (be / "tests" / "verify_probe" / "__init__.py").write_text("")
    (be / "tests" / "conftest.py").write_text(
        "import sys\nfrom pathlib import Path\nsys.path.insert(0, str(Path(__file__).parent.parent))\n")


def run_pytest(venv: dict, wt: Path, env_dir: Path, targets: list, foreign: Path | None = None,
               timeout: float = 120, kill_when=None, env_targets: list | None = None):
    """One invocation with the argv of section 6.3 under sandbox-exec.
    `kill_when(partial)` kills the group as soon as it is true of the
    .partial file (polled; bounded by `timeout`). `env_targets` overrides
    FACTORY_VERIFY_TARGETS ([] leaves it empty).
    Returns (exit, report | None, partial | None, log)."""
    env_dir.mkdir(parents=True, exist_ok=True)
    out = env_dir / f"report-{len(list(env_dir.glob('report-*.json')))}.json"
    extra = {"PYTHONPATH": str(LIB), "FACTORY_VERIFY_OUT": str(out), "FACTORY_VERIFY_TREE": str(wt),
             "FACTORY_VERIFY_TARGETS": os.pathsep.join(targets if env_targets is None else env_targets)}
    if foreign is not None:
        extra["FACTORY_VERIFY_FOREIGN"] = str(foreign)
    argv = [SANDBOX, "-p", NET_PROFILE, venv["python"], "-P", "-m", "pytest", "-c", "backend/pytest.ini",
            "-p", "no:cacheprovider", "-p", "no:timeout", *(["--no-cov"] if venv["cov"] else []),
            "-p", "factory_verify_plugin", *targets]
    partial = Path(str(out) + ".partial")
    logf = env_dir / (out.stem + ".log")
    with open(logf, "wb") as fh:
        proc = subprocess.Popen(argv, cwd=wt, env=child_env(env_dir, extra), stdout=fh,
                                stderr=subprocess.STDOUT, start_new_session=True)
        deadline = time.monotonic() + timeout
        while proc.poll() is None:
            hit = False
            if kill_when is not None and partial.exists():
                try:
                    hit = kill_when(json.loads(partial.read_text()))
                except ValueError:
                    hit = False  # caught between write and rename
            if hit or time.monotonic() > deadline:
                os.killpg(proc.pid, signal.SIGKILL)
                proc.wait()
                break
            time.sleep(0.2)
    log = logf.read_text(errors="replace")
    report = json.loads(out.read_text()) if out.exists() else None
    return proc.returncode, report, (json.loads(partial.read_text()) if partial.exists() else None), log


# ------------------------------------------------------------------ live tests

@live
def test_classify_pytest_real_plugin_smoke(venv, live_tmp):
    """9.1 test 31: real pytest 9.2.0 in a venv built here, the argv and a
    built-from-nothing environment of section 6.3, under sandbox-exec. The 15
    shapes of M7 keep their stage 0 labels; connect_ex (the stage 0 mislabel),
    create_connection, AF_UNIX and getaddrinfo of a public name are now
    wrong-fail with a blocked row; loopback still works; nodeids are relative
    to backend/ and each row names its repo-relative path."""
    wt = live_tmp / "wt-shapes"
    make_backend_tree(wt)
    target = "backend/tests/verify_probe/test_verify_shapes.py"
    (wt / target).write_text(SHAPES)
    code, rep, partial, log = run_pytest(venv, wt, live_tmp / "env-shapes", [target])
    assert rep is not None, log[-2000:]
    assert code == 1 and rep["exit"] == 1
    got = {k.split("::")[-1]: v["status"] for k, v in rep["tests"].items()}
    assert got == EXPECTED, {k: (got.get(k), v) for k, v in EXPECTED.items() if got.get(k) != v}
    assert rep["plugin"] == 6 and rep["rootdir"] == "backend" and rep["pytest"] == "9.2.0"
    assert rep["targets"] == [target]
    assert all(k.startswith("tests/verify_probe/test_verify_shapes.py::") for k in rep["tests"])
    assert {v["path"] for v in rep["tests"].values()} == {target}
    blocked = {(b["test"].split("::")[-1], b["kind"]) for b in rep["blocked"]}
    assert blocked == {
        ("test_bad_blocked_network_swallowed", "connect"), ("test_bad_connect_ex_swallowed", "connect_ex"),
        ("test_bad_create_connection_swallowed", "connect"), ("test_bad_af_unix_swallowed", "unix"),
        ("test_bad_getaddrinfo_public_name_swallowed", "lookup"), ("test_bad_blocked_but_passes", "lookup"),
        ("test_bad_gethostbyname_swallowed", "lookup"), ("test_bad_gethostbyname_ex_swallowed", "lookup"),
        ("test_bad_gethostbyaddr_swallowed", "lookup"), ("test_bad_udp_sendto_swallowed", "sendto"),
        ("test_bad_own_hostname_connect_swallowed", "connect"), ("test_bad_lookup_in_thread", "lookup"),
    }
    assert {b["thread"] for b in rep["blocked"] if b["test"].endswith("test_bad_lookup_in_thread")} == {"other"}
    assert {b["thread"] for b in rep["blocked"] if not b["test"].endswith("test_bad_lookup_in_thread")} == {"main"}
    assert rep["blocked_after_finish"] == 0
    rows = {k.split("::")[-1]: v for k, v in rep["tests"].items()}
    assert rows["test_bad_connect_ex_swallowed"]["why"] == "network call blocked: connect_ex 192.0.2.1"
    for name in ("test_bad_launder_mock_patch", "test_bad_launder_monkeypatch", "test_bad_launder_decoy_cause"):
        assert rows[name]["why"] == "missing symbol behind the failure: AttributeError", name
    assert rows["test_bad_respx_unmocked_route"]["why"].startswith("assertion raised outside the reproduction")
    assert rows["test_bad_launder_missing_module"]["why"] == "missing symbol behind the failure: ModuleNotFoundError"
    assert rows["test_skipped_at_runtime"]["line"] == "Skipped: not today"
    assert partial is None  # removed at the end of a finished session
    fixture = json.loads((FIX / "pytest-ok-plain-assert.json").read_text())
    assert set(fixture) <= set(rep)
    assert all(set(next(iter(fixture["tests"].values()))) <= set(r) for r in rep["tests"].values())


@live
def test_plugin_collection_outcomes_and_wrong_tree(venv, live_tmp):
    """9.1 test 31, the rest: a module-level importorskip keeps its reason
    (exit 5, stage 0 lost it); a missing module at the top is a collect error
    with its path (exit 2); a blocked call at import that the code swallowed
    makes every test wrong-fail; a module loaded from another worktree is
    listed."""
    wt = live_tmp / "wts" / "wt-a"
    make_backend_tree(wt)
    other = live_tmp / "wts" / "wt-other" / "lib"
    other.mkdir(parents=True)
    (other / "foreign_mod_xyz.py").write_text("VALUE = 1\n")
    t = "backend/tests/verify_probe/"
    (wt / (t + "test_verify_modskip.py")).write_text(
        "import pytest\npytest.importorskip('module_the_base_lacks_xyz')\n\n\ndef test_x():\n    pass\n")
    (wt / (t + "test_verify_colerr.py")).write_text("import module_the_pr_adds_xyz\n\n\ndef test_x():\n    pass\n")
    (wt / (t + "test_verify_atimport.py")).write_text(
        "import socket\ntry:\n    socket.create_connection(('192.0.2.1', 9), timeout=1)\nexcept OSError:\n    pass\n\n\n"
        "def test_passes():\n    assert True\n")
    (wt / (t + "test_verify_foreign.py")).write_text(
        f"import sys\nsys.path.insert(0, {str(other)!r})\nimport foreign_mod_xyz\n\n\n"
        "def test_passes():\n    assert foreign_mod_xyz.VALUE == 1\n")
    env = live_tmp / "env-collect"
    code, rep, _p, log = run_pytest(venv, wt, env, [t + "test_verify_modskip.py"])
    assert code == 5 and rep["exit"] == 5 and rep["tests"] == {}, log[-1500:]
    assert rep["collect_skipped"] == [{"nodeid": "tests/verify_probe/test_verify_modskip.py",
                                       "path": t + "test_verify_modskip.py",
                                       "reason": rep["collect_skipped"][0]["reason"]}]
    assert "module_the_base_lacks_xyz" in rep["collect_skipped"][0]["reason"]
    code, rep, _p, log = run_pytest(venv, wt, env, [t + "test_verify_colerr.py"])
    assert code == 2 and rep["tests"] == {}
    assert rep["collect_errors"][0]["path"] == t + "test_verify_colerr.py"
    assert "module_the_pr_adds_xyz" in rep["collect_errors"][0]["text"]
    # fix round 1: no worktree or home path in the free text (the uv Python
    # lives under the home folder; the child's HOME is a stand-in)
    dumped = json.dumps(rep)
    assert str(wt) not in dumped and os.path.realpath(str(wt)) not in dumped
    assert os.path.realpath(os.path.expanduser("~")) not in dumped
    assert "<WT>/backend/tests/verify_probe/test_verify_colerr.py" in rep["collect_errors"][0]["text"]
    code, rep, _p, log = run_pytest(venv, wt, env, [t + "test_verify_atimport.py"])
    assert [r["status"] for r in rep["tests"].values()] == ["wrong-fail"]
    assert [r["why"] for r in rep["tests"].values()] == ["network call blocked outside a test: connect 192.0.2.1"]
    assert rep["blocked"][0]["test"] is None
    code, rep, _p, log = run_pytest(venv, wt, env, [t + "test_verify_foreign.py"], foreign=live_tmp / "wts")
    assert code == 0 and rep["foreign_modules"] == ["wt-other/lib/foreign_mod_xyz.py"]


@live
def test_plugin_session_edges(venv, live_tmp):
    """Fix round 1 (9.1 test 31): a session ended by `pytest.exit` inside a
    test leaves `not-run` rows (not `pass`) for that test and every test
    after it; with FACTORY_VERIFY_TARGETS empty the plugin fails closed (a
    plain assert and an assert in production code are both wrong-fail) and
    the report shows the empty target list."""
    wt = live_tmp / "wt-edges"
    make_backend_tree(wt)
    t = "backend/tests/verify_probe/"
    (wt / (t + "test_verify_exit.py")).write_text(
        "import pytest\n\n\ndef test_first():\n    pass\n\n\n"
        "def test_exits():\n    pytest.exit('bye', returncode=0)\n\n\n"
        "def test_after():\n    assert False\n")
    (wt / (t + "test_verify_notargets.py")).write_text(
        "from src import verify_probe_prod as prod\n\n\n"
        "def test_plain():\n    assert prod.status() == 404\n\n\n"
        "def test_prod_assert():\n    prod.checked('x')\n\n\n"
        "def test_passes():\n    assert prod.status() == 200\n")
    env = live_tmp / "env-edges"
    code, rep, _p, log = run_pytest(venv, wt, env, [t + "test_verify_exit.py"])
    assert code == 0 and rep["exit"] == 0, log[-1500:]
    got = {k.split("::")[-1]: v["status"] for k, v in rep["tests"].items()}
    assert got == {"test_first": "pass", "test_exits": "not-run", "test_after": "not-run"}
    code, rep, _p, log = run_pytest(venv, wt, env, [t + "test_verify_notargets.py"], env_targets=[])
    assert code == 1 and rep["targets"] == [], log[-1500:]
    rows = {k.split("::")[-1]: v for k, v in rep["tests"].items()}
    assert {k: v["status"] for k, v in rows.items()} == {
        "test_plain": "wrong-fail", "test_prod_assert": "wrong-fail", "test_passes": "pass"}
    assert rows["test_plain"]["why"] == rows["test_prod_assert"]["why"] == "no reproduction targets"


@live
def test_killed_pytest_run_leaves_no_report_and_names_the_running_test(venv, live_tmp):
    """M27: a run the helper kills writes no report (the helper's rule: a
    missing report is wrong-fail). The partial file names the test that hung."""
    wt = live_tmp / "wt-hang"
    make_backend_tree(wt)
    target = "backend/tests/verify_probe/test_verify_hang.py"
    (wt / target).write_text("import time\n\n\ndef test_first():\n    pass\n\n\n"
                             "def test_hangs():\n    time.sleep(120)\n")
    code, rep, partial, log = run_pytest(
        venv, wt, live_tmp / "env-hang", [target], timeout=90,
        kill_when=lambda p: p.get("running", "").endswith("::test_hangs"))
    assert code == -signal.SIGKILL and rep is None, log[-1500:]
    assert partial == {"running": "tests/verify_probe/test_verify_hang.py::test_hangs", "done": 1}


@live
def test_import_check_marks_a_missing_symbol_wrong_fail(venv, live_tmp):
    """9.1 test 30: the import check in a real venv (the one built here, with
    the sandbox and the built-from-nothing environment): a module the base
    lacks and a name the base lacks are rows; an installed library and a
    module of the base are not."""
    root = live_tmp / "wt-imports"
    be = make_import_tree(root)
    (be / "src" / "skips.py").write_text("import pytest\n\npytest.importorskip('module_not_here_xyz')\n")
    (be / "tests" / "area" / "test_verify_lib.py").write_text(
        "import respx\nfrom httpx import Response, NotAThing\nfrom src.pkg import present\n"
        "from src.pkg.core import renamed\nimport module_the_pr_adds_xyz\nfrom src import skips\n")
    env = child_env(live_tmp / "env-imports", {})
    r = subprocess.run([SANDBOX, "-p", NET_PROFILE, venv["python"], "-P", str(LIB / "verify_imports.py"),
                        "--root", "backend", "backend/tests/area/test_verify_lib.py"],
                       cwd=root, env=env, capture_output=True, text=True, timeout=120)
    assert r.returncode == 0, r.stderr[-1500:]
    rows = _lines(r.stdout)
    assert rows[-1] == {"done": True, "files": 1, "imports": 7, "missing": 3, "errors": 1}
    assert sorted((x["kind"], x["module"], x["name"]) for x in rows[:-1]) == [
        ("import-error", "src", "skips"),
        ("missing-module", "module_the_pr_adds_xyz", None),
        ("missing-name", "httpx", "NotAThing"),
        ("missing-name", "src.pkg.core", "renamed"),
    ]
    # fix round 1: pytest's Skipped (a BaseException) is a row, not a crash
    assert [x["error"] for x in rows if x.get("name") == "skips"][0].startswith("Skipped: ")


NODE_PROBE = r"""
const net = require('node:net');
const { Worker } = require('node:worker_threads');
const { spawnSync } = require('node:child_process');
function attempt(make) {
  return new Promise((resolve) => {
    let s;
    try { s = make(); } catch (e) { return resolve('throw ' + e.code); }
    s.on('connect', () => { s.destroy(); resolve('connected'); });
    s.on('error', (e) => resolve(e.code));
  });
}
(async () => {
  const res = {};
  const srv = net.createServer((c) => c.end()).listen(0, '127.0.0.1');
  await new Promise((r) => srv.on('listening', r));
  const port = srv.address().port;
  res.loop = await attempt(() => net.connect(port, '127.0.0.1'));
  res.loopName = await attempt(() => net.connect({ host: 'localhost', port }));
  res.loopDefault = await attempt(() => net.connect(port));
  res.loopCb = await attempt(() => net.connect(port, () => {}));
  srv.close();
  res.unix = await attempt(() => net.connect(process.env.PROBE_SOCK));
  res.opts = await attempt(() => net.connect({ host: '203.0.113.1', port: 80 }));
  res.args = await attempt(() => net.connect(81, '203.0.113.1'));
  res.name = await attempt(() => net.connect({ host: 'example.com', port: 443 }));
  try { await fetch('http://203.0.113.1:82/', { signal: AbortSignal.timeout(3000) }); res.fetch = 'ok'; }
  catch (e) { res.fetch = String((e.cause && e.cause.code) || e.name); }
  globalThis.__vitest_worker__ = { current: { name: 'swallows the error', file: { name: 'src/x/__tests__/verify-a.test.ts' },
    suite: { name: 'Save button', suite: { name: 'src/x/__tests__/verify-a.test.ts', filepath: '/abs/verify-a.test.ts' } } } };
  res.vitest = await attempt(() => net.connect({ host: '203.0.113.1', port: 83 }));
  delete globalThis.__vitest_worker__;
  res.worker = await new Promise((resolve) => {
    const w = new Worker("const net=require('node:net');const s=net.connect({host:'203.0.113.1',port:84});"
      + "s.on('error',()=>process.exit(0));s.on('connect',()=>process.exit(0));", { eval: true });
    w.on('exit', () => resolve('done'));
  });
  const child = spawnSync(process.execPath, ['-e', "const s=require('node:net').connect(85,'203.0.113.1');s.on('error',()=>{});s.on('connect',()=>s.destroy())"]);
  res.child = child.status;
  console.log(JSON.stringify(res));
})();
"""


@live
def test_node_net_guard_rows(live_tmp):
    """9.1 test 35, recorder half: under real node 24 and the sandbox, the
    preload records every non-loopback connect attempt (options, port and
    host, a name, fetch, a worker thread, a child process) and nothing for
    loopback or a unix socket; in a vitest worker the row names the test.
    The sandbox still refuses the connects (EPERM): the preload never blocks."""
    if not Path(NODE).exists():
        pytest.skip("node 24 missing")
    d = live_tmp / "node"
    d.mkdir()
    probe = d / "probe.cjs"
    probe.write_text(NODE_PROBE)
    log = d / "net.jsonl"
    env = child_env(d / "env", {"NODE_OPTIONS": f"--require {LIB / 'verify_net_guard.cjs'}",
                                "VERIFY_NET_LOG": str(log), "PROBE_SOCK": str(d / "nosock")})
    r = subprocess.run([SANDBOX, "-p", NET_PROFILE, NODE, str(probe)], cwd=d, env=env,
                       capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stderr[-1500:]
    res = json.loads(r.stdout.strip().splitlines()[-1])
    assert res["loop"] == res["loopName"] == res["loopDefault"] == res["loopCb"] == "connected"
    assert res["opts"] == res["args"] == res["vitest"] == "EPERM"
    assert res["unix"] in ("ENOENT", "EPERM") and res["child"] == 0
    rows = [json.loads(x) for x in log.read_text().splitlines()]
    seen = sorted((x["host"], x["port"]) for x in rows)
    assert seen == [("203.0.113.1", 80), ("203.0.113.1", 81), ("203.0.113.1", 82), ("203.0.113.1", 83),
                    ("203.0.113.1", 84), ("203.0.113.1", 85), ("example.com", 443)], seen
    for x in rows:
        assert set(x) == {"pid", "argv", "script", "main", "host", "port", "test", "full", "file"}
        assert str(live_tmp) not in json.dumps(x)
    vt = [x for x in rows if x["port"] == 83][0]
    assert (vt["test"], vt["full"], vt["file"]) == (
        "swallows the error", "Save button swallows the error", "src/x/__tests__/verify-a.test.ts")
    assert all(x["test"] is None for x in rows if x["port"] != 83)
    # Spec 1.3, fix round 2 of its review: only the worker thread's row is not main.
    assert {x["port"]: x["main"] for x in rows if x["port"] in (83, 84, 85)} == {83: True, 84: False, 85: True}
    assert len({x["pid"] for x in rows}) == 2  # the probe (and its worker) and the child
    fx = json.loads((FIX / "vitest-blocked-fetch-netguard.json").read_text())
    assert all({"pid", "host", "port", "test"} <= set(x) for x in fx)


@live
def test_node_net_guard_is_silent_without_a_log(live_tmp):
    d = live_tmp / "node-off"
    d.mkdir()
    env = child_env(d / "env", {"NODE_OPTIONS": f"--require {LIB / 'verify_net_guard.cjs'}"})
    r = subprocess.run([SANDBOX, "-p", NET_PROFILE, NODE, "-e",
                        "const s=require('node:net').connect(80,'203.0.113.1');s.on('error',e=>console.log(e.code))"],
                       cwd=d, env=env, capture_output=True, text=True, timeout=60)
    assert r.returncode == 0 and r.stdout.strip() == "EPERM"
    assert list(d.glob("*.jsonl")) == []


# ------------------------------------------------------ real vitest (fix round 1)

VITEST = Path(os.environ.get("FACTORY_VERIFY_VITEST")
              or Path.home() / "development" / "RAG_system" / "node_modules" / "vitest" / "vitest.mjs")

VITEST_NESTED = """\
async function swallow(port: number) {
  try { await fetch(`http://203.0.113.1:${port}/`, { signal: AbortSignal.timeout(2000) }); return 'live'; }
  catch { return 'fallback'; }
}
test('top level swallowed', async () => { expect(await swallow(80)).toBe('live'); });
describe('Save button', () => {
  describe('when offline', () => {
    test('swallows the error', async () => { expect(await swallow(81)).toBe('live'); });
  });
  test('same title', async () => { expect(await swallow(82)).toBe('live'); });
});
describe('Other', () => {
  test('same title', async () => { expect(1).toBe(1); });
  test.each([1, 2])('each %i', async (n) => { expect(await swallow(90 + n)).toBe('live'); });
});
"""


def _match_vitest_rows(net: list, results: list) -> dict:
    """{port: (fullName, status)} for each net row, matched to the JSON
    reporter's assertion by `file` and `full` (titles repeat across describe
    blocks, so `test` alone is ambiguous)."""
    by = {(r["file"], r["fullName"]): r["status"] for r in results}
    return {x["port"]: (x["full"], by.get((x["file"], x["full"]))) for x in net}


def test_vitest_nested_describe_fixture():
    """9.1 test 35, recorder half, on a run of real vitest 3.2.7 (pool
    forks, the repo's default) with nested describe blocks, a repeated title
    and test.each (recorded 2026-11-25): every net row's `full` and `file`
    match exactly one assertion of the JSON reporter."""
    net = [json.loads(x) for x in (FIX / "vitest-nested-describe-netguard.jsonl").read_text().splitlines()]
    results = json.loads((FIX / "vitest-nested-describe-report.json").read_text())
    got = _match_vitest_rows(net, results)
    assert got == {
        80: ("top level swallowed", "failed"),
        81: ("Save button when offline swallows the error", "failed"),
        82: ("Save button same title", "failed"),
        91: ("Other each 1", "failed"),
        92: ("Other each 2", "failed"),
    }
    assert [r["fullName"] for r in results].count("Other same title") == 1
    assert all(x["test"] and x["file"] == "src/__tests__/verify-a.test.ts" for x in net)


@live
def test_node_net_guard_under_real_vitest(live_tmp):
    """9.1 test 35, recorder half, under real vitest (the repo's
    node_modules) and the sandbox: the preload names each row's test with
    the JSON reporter's fullName and the root-relative file, in pools forks
    and threads."""
    if not Path(NODE).exists() or not VITEST.exists():
        pytest.skip("node 24 or the repo's vitest missing")
    root = live_tmp / "vitest"
    (root / "src" / "__tests__").mkdir(parents=True)
    (root / "src" / "__tests__" / "verify-a.test.ts").write_text(VITEST_NESTED)
    (root / "vitest.config.mjs").write_text(
        "export default { test: { globals: true, environment: 'node', include: ['src/**/*.test.ts'], "
        "testTimeout: 15000 }, cacheDir: './.vite-cache' };\n")
    for pool in ("forks", "threads"):
        log, rep = root / f"net-{pool}.jsonl", root / f"report-{pool}.json"
        env = child_env(root / "env", {"NODE_OPTIONS": f"--require {LIB / 'verify_net_guard.cjs'}",
                                       "VERIFY_NET_LOG": str(log)})
        r = subprocess.run([SANDBOX, "-p", NET_PROFILE, NODE, str(VITEST), "run", "--root", str(root),
                            "--config", str(root / "vitest.config.mjs"), f"--pool={pool}",
                            "--reporter=json", f"--outputFile={rep}"],
                           cwd=root, env=env, capture_output=True, text=True, timeout=120)
        assert rep.exists(), (r.stdout[-800:], r.stderr[-800:])
        data = json.loads(rep.read_text())
        results = [{"file": os.path.relpath(f["name"], str(root)), "fullName": a["fullName"],
                    "status": a["status"]} for f in data["testResults"] for a in f["assertionResults"]]
        net = [json.loads(x) for x in log.read_text().splitlines()]
        assert _match_vitest_rows(net, results) == {
            80: ("top level swallowed", "failed"),
            81: ("Save button when offline swallows the error", "failed"),
            82: ("Save button same title", "failed"),
            91: ("Other each 1", "failed"),
            92: ("Other each 2", "failed"),
        }, pool
        assert str(root) not in log.read_text()


# ------------------------------------------------------------ GOO-863 --

def test_plugin_unittest_assert_methods_are_assert_fail(tmp_path, plugin):
    """GOO-863 (7): a TestCase assert method raises from unittest/case.py.
    Rule (b) skips those frames as it skips pytest's, so an assertEqual in
    the reproduction is `assert-fail`; one called from production code is
    still not the reproduction's."""
    repro = tmp_path / "test_verify_ut.py"
    repro.write_text("")
    ns = _exec_file(repro, """
        import unittest
        def eq(): unittest.TestCase().assertEqual(200, 404)
        def true(): unittest.TestCase().assertTrue(False)
        def fail(): unittest.TestCase().fail("status is wrong")
        def in_(): unittest.TestCase().assertIn("x", [])
        def seq(): unittest.TestCase().assertListEqual([1, 2], [1, 3])
    """)
    prod = _exec_file(tmp_path / "prod.py", """
        import unittest
        def check(x):
            unittest.TestCase().assertEqual(x, 1)
    """)
    targets = [os.path.realpath(repro)]
    for name in ("eq", "true", "fail", "in_", "seq"):
        assert plugin.classify_failure("call", _info(ns[name]), targets) == ("assert-fail", None), name
    assert plugin.classify_failure("call", _info(lambda: prod["check"](2)), targets) == (
        "wrong-fail", "assertion raised outside the reproduction: prod.py")


def _pipe_run(tmp_path: Path, body: str, nonce: str = "a" * 32, fd: bool = True):
    """Real pytest (this interpreter) with the plugin and, when `fd`, the
    helper's report pipe. Returns (pipe bytes, exit code, report file)."""
    wt = tmp_path / "wt"
    (wt / "backend" / "tests").mkdir(parents=True, exist_ok=True)
    (wt / "backend" / "pytest.ini").write_text("[pytest]\n")
    (wt / "backend" / "tests" / "test_verify_x.py").write_text(textwrap.dedent(body))
    out = tmp_path / "out" / "report.json"
    out.parent.mkdir(exist_ok=True)
    env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": str(tmp_path),
           "TMPDIR": str(tmp_path) + "/", "PYTHONPATH": str(LIB), "FACTORY_VERIFY_OUT": str(out),
           "FACTORY_VERIFY_TREE": str(wt), "FACTORY_VERIFY_TARGETS": "backend/tests/test_verify_x.py"}
    r, w = os.pipe()
    if fd:
        env.update(FACTORY_VERIFY_REPORT_FD=str(w), FACTORY_VERIFY_NONCE=nonce)
    with open(tmp_path / "log.txt", "wb") as log:
        p = subprocess.Popen([sys.executable, "-P", "-m", "pytest", "-c", "backend/pytest.ini", "-p",
                              "no:cacheprovider", "-p", "factory_verify_plugin",
                              "backend/tests/test_verify_x.py"],
                             cwd=wt, env=env, pass_fds=(w,) if fd else (), stdout=log, stderr=log)
    os.close(w)
    chunks = []
    while True:
        b = os.read(r, 65536)
        if not b:
            break
        chunks.append(b)
    os.close(r)
    return b"".join(chunks), p.wait(timeout=120), out


def test_plugin_writes_its_report_to_the_helpers_pipe_only(tmp_path):
    """GOO-863 (1): with FACTORY_VERIFY_REPORT_FD the report goes to the
    helper's pipe, with the helper's nonce, and never to the report file
    the test process could rewrite. The plugin takes both variables out of
    the environment before any test runs."""
    data, code, out = _pipe_run(tmp_path, """
        import os

        def test_env_is_clean():
            assert "FACTORY_VERIFY_REPORT_FD" not in os.environ
            assert "FACTORY_VERIFY_NONCE" not in os.environ

        def test_fails():
            assert 1 == 2
    """)
    assert code == 1, (tmp_path / "log.txt").read_text()
    rep = json.loads(data.decode())
    assert rep["nonce"] == "a" * 32 and rep["exit"] == 1
    assert {k.split("::")[-1]: v["status"] for k, v in rep["tests"].items()} == {
        "test_env_is_clean": "pass", "test_fails": "assert-fail"}
    assert not out.exists()
    # Without the pipe (the plugin's own tests), the file as before.
    data, code, out = _pipe_run(tmp_path, "def test_ok():\n    assert True\n", fd=False)
    assert data == b"" and json.loads(out.read_text())["tests"] and "nonce" not in json.loads(out.read_text())
