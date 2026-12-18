"""pytest plugin for `F verify-run` and `F verify-confirm` (VERIFIER-SPEC 4.5, 6.1).

Loaded with `-p factory_verify_plugin` (PYTHONPATH=<VERIFY_LIB>). It writes one
JSON report to FACTORY_VERIFY_OUT at the end of the session, with one row per
test. A failed test is `assert-fail` only when all of these hold:

(a) it failed in the call phase with AssertionError (or a subclass) or
    pytest.fail (`Failed`, which `pytest.raises` also raises when nothing is
    raised);
(b) the innermost traceback frame outside pytest, pluggy and unittest.mock is
    in a reproduction file (FACTORY_VERIFY_TARGETS): an assert in production
    code or in a library (respx "not mocked") is not the reproduction's.
    For this rule the frames of unittest's case.py are skipped too
    (GOO-863): a TestCase assert method raises there;
(c) its exception chain (`__cause__` and `__context__`, every link) holds no
    ImportError or NameError, and no AttributeError or TypeError whose
    innermost frame outside pytest, pluggy and unittest.mock is in a
    reproduction file (the test touched a name or a signature the side
    lacks, directly or through `mock.patch` / `monkeypatch`);
(d) no network call or name lookup was blocked during the test, even one the
    code swallowed.
Rule (e), the import check, is `verify_imports.py`, run by the helper.
With no reproduction targets at all, every failure is `wrong-fail` ("no
reproduction targets"): rules (b) and (c) cannot be checked, so the plugin
fails closed.

Everything else that fails is `wrong-fail`. A test with a blocked network
call is `wrong-fail` whatever its outcome, and a blocked call outside any test
(at import or collection, or from a background thread between tests) makes
every test of the session `wrong-fail`.

Each test row starts as `not-run` when the test is collected and becomes
`pass` only when its call phase passed. A session that ends early
(`pytest.exit`, a crash in a hook) leaves `not-run` rows; the helper reads
`not-run` as not a pass.

The network guard blocks, and records per test: `socket.connect` and
`connect_ex` to any address that is not loopback (`create_connection` and
`ssl` go through them), `sendto` and `sendmsg` (UDP) to such an address, every
`AF_UNIX` connect or send, and the name lookups `getaddrinfo`,
`gethostbyname`, `gethostbyname_ex`, `gethostbyaddr` and `getnameinfo` of a
name or address that is not loopback. This machine's own host name is let
through for lookups only (`getfqdn()` resolves it), never for a connect.
Loopback is confined by the sandbox's port rules. When
FACTORY_VERIFY_LOOPBACK_PORTS is set, a loopback connect or send to any other
port is blocked and recorded here as well (the sandbox would refuse it with
EPERM, which the code under test may swallow); a port in the list, port 9
among them, reaches the real socket, so the code still sees
ConnectionRefused there. Each blocked row says
whether the main thread made the call (`thread`: `main` or `other`), and a
row outside every test (`test` null) says whether a reproduction file was on
the stack (`in_repro`, spec 1.3).

Fix round 2 of the final review (review r1, blocker): `bind` and `listen`
on an IP socket are blocked and recorded too (kinds `bind`, `listen`): every
one when FACTORY_VERIFY_LISTEN is `deny` (the helper's pytest sandbox
refuses them all), else one on an address that is not loopback (0.0.0.0 and
:: included, and `listen()` on an unbound socket, which binds every
interface). The sandbox cannot keep a listener on loopback, and a test that
swallows the EPERM must not read as an honest assertion.

Verifier spec 1.3 (F1 of the first live backtests): a bind to port 0 on a
loopback address (127/8, ::1, the localhost names; never 0.0.0.0 or ::)
made outside every test (no test's setup, call or teardown is running)
and with no reproduction file on the stack is a capability probe, not a
network escape (fix round 2 of the 1.3 review: a bind from a
reproduction's own module code stays a blocked `bind`). urllib3 runs one at import
(`HAS_IPV6 = _has_ipv6("::1")`, `bind(("::1", 0))`, the error swallowed), and
an autoloaded plugin such as langsmith's imports it before any test. The
probe is still refused when the policy above refuses it (FACTORY_VERIFY_LISTEN
`deny`), but it is recorded in PROBES (report key `probes`), not in BLOCKED,
so it voids no test. A listen() that follows on that socket finds it unbound
and is refused and recorded as `listen`, as before; a bind to a real port,
every connect, and every bind made inside a test (port 0 included: that is
how a test starts an ephemeral server, and the refused bind never reaches
its listen()) keep their rules. The plugin also imports
`urllib3.util.connection` (when it is installed) before the guards go in, so
its probe runs unguarded in the first place (PRELOAD).

Known limits (the sandbox still blocks the traffic, but no row is written): a
socket class that replaces the stdlib one (gevent's `monkey.patch_socket`),
child processes, and test code that reaches into this module's state. The
lint of section 6.3 refuses imports of this module.

Paths in the report's free text (collect errors, skip reasons, first lines,
unix socket paths) are scrubbed: the worktree root becomes `<WT>` and the home
folder `<HOME>`. The repo is public and this text is quoted in reviews.

The plugin also records skipped collect reports (a module-level importorskip,
which otherwise leaves exit 5 with no row), and every loaded module whose file
lies under FACTORY_VERIFY_FOREIGN (the worktrees folder) but outside
FACTORY_VERIFY_TREE (the wrong-tree check).

Report nodeids are relative to pytest's rootdir (`backend/` with
`-c backend/pytest.ini`). Each row and collect entry also carries `path`, the
test file relative to FACTORY_VERIFY_TREE, so the helper maps rows to its
repo-relative targets without guessing the rootdir.

A run the helper kills writes no report. `<FACTORY_VERIFY_OUT>.partial` then
names the test that was running; the helper treats a missing report as
`wrong-fail` (timeout) and may quote the partial file as evidence.

GOO-863 (report forgery): the report file sat in a folder the test process
may write, so a test could rewrite it (an atexit hook after the session).
Under the helper the report goes instead to FACTORY_VERIFY_REPORT_FD, the
write end of a pipe the helper holds, with FACTORY_VERIFY_NONCE in it. The
plugin reads both variables when it loads, before any conftest or test
module, and takes them out of os.environ. The helper imports it before
pytest starts (sandbox.VERIFY_PYTEST_BOOT), so a plugin the repo's ini
file names in addopts, which pytest loads before the command line's `-p`,
no longer finds them in the environment. Since that import comes first,
`-p` would mark an already imported module for assertion rewriting, and
pytest's warning about it is fatal under `filterwarnings = error`: this
module opts out (PYTEST_DONT_REWRITE; it has no assert to rewrite). The helper reads exactly one
JSON document from the pipe and refuses one without its nonce, so a test
that writes there too voids the run instead of changing it. Without the
pipe (the plugin's own tests) the report goes to FACTORY_VERIFY_OUT as
before. Test code that reaches into this module's state stays a known
limit (the lint refuses it).

Environment:
  FACTORY_VERIFY_OUT      report path (no report when unset and no pipe);
                          the .partial file is always written beside it
  FACTORY_VERIFY_REPORT_FD  the helper's report pipe (optional; GOO-863)
  FACTORY_VERIFY_NONCE    the nonce the report on the pipe carries
  FACTORY_VERIFY_NONCE_FD  a pipe that holds that nonce instead: the helper
                          never puts the nonce in the exec environment
  FACTORY_VERIFY_TARGETS  reproduction files, os.pathsep-separated; absolute,
                          or relative to FACTORY_VERIFY_TREE
  FACTORY_VERIFY_TREE     the side's worktree root (default: the cwd)
  FACTORY_VERIFY_FOREIGN  path prefix of other worktrees (optional)
  FACTORY_VERIFY_LOOPBACK_PORTS  comma-separated loopback ports the sandbox
                          allows (optional; unset allows every loopback port)
  FACTORY_VERIFY_LISTEN   `deny`: block every IP bind and listen (optional;
                          unset blocks those not on loopback)

Keep this file runnable on Python 3.9: no match, no 3.10-only syntax.
"""
from __future__ import annotations

import errno
import ipaddress
import json
import os
import socket
import sys
import threading

import pytest

PLUGIN_VERSION = 6  # prototype 3 was the stage 0 plugin; 5 = fix round 1 (s2 fix round 2 kept 5: see its log); 6 = spec 1.3 (probes)

QUIET = ("/_pytest/", "/pluggy/", "/unittest/mock.py")
# Rule (b) only (GOO-863): unittest's assert methods raise from case.py.
ORIGIN_QUIET = QUIET + ("/unittest/case.py",)
LOOPBACK_NAMES = ("localhost", "localhost.", "ip6-localhost", "ip6-loopback")

OUT = os.environ.get("FACTORY_VERIFY_OUT") or None


def _report_channel():
    """(fd, nonce) of the helper's report pipe, or (None, None). Read once
    at load and taken out of the environment (GOO-863): the code under test
    never finds them in os.environ."""
    raw = os.environ.pop("FACTORY_VERIFY_REPORT_FD", None)
    nonce = os.environ.pop("FACTORY_VERIFY_NONCE", None)
    nfd = os.environ.pop("FACTORY_VERIFY_NONCE_FD", None)
    if nfd is not None and nfd.strip().isdigit():
        nonce = _read_nonce(int(nfd))
    if raw is None or not raw.strip().isdigit():
        return None, None
    return int(raw), nonce or ""


def _read_nonce(fd: int) -> str:
    """The nonce from the helper's nonce pipe (runner startup code: the
    helper never puts the nonce itself in the exec environment, which
    `ps -wwE` shows for the whole run), read to its end and closed, so code
    that runs later finds nothing there."""
    got = b""
    try:
        while len(got) <= 256:
            b = os.read(fd, 257 - len(got))
            if not b:
                break
            got += b
    except OSError:
        pass
    finally:
        try:
            os.close(fd)
        except OSError:
            pass
    return got.decode("ascii", errors="replace").strip()


REPORT_FD, REPORT_NONCE = _report_channel()
HERE = os.path.realpath(os.environ.get("FACTORY_VERIFY_TREE") or os.getcwd())
FOREIGN = (os.path.realpath(os.environ["FACTORY_VERIFY_FOREIGN"])
           if os.environ.get("FACTORY_VERIFY_FOREIGN") else None)


def _ports(raw: str | None):
    """The loopback ports the sandbox lets a connect reach, or None (all)."""
    if raw is None:
        return None
    found = set()
    for part in raw.replace(os.pathsep, ",").split(","):
        part = part.strip()
        if part.isdigit():
            found.add(int(part))
    return frozenset(found)


# Read once at load: the code under test cannot widen it through os.environ.
LOOPBACK_PORTS = _ports(os.environ.get("FACTORY_VERIFY_LOOPBACK_PORTS"))
# Fix round 2 of the final review (review r1, blocker): "deny" when the
# sandbox refuses every IP bind and listen (the helper's pytest profile).
# Unset, a bind or listen on an address that is not loopback (the
# unspecified ones included: they are every interface) is still refused.
LISTEN_DENY = os.environ.get("FACTORY_VERIFY_LISTEN") == "deny"


def _targets(raw: str | None, here: str) -> list:
    out = []
    for p in (raw or "").split(os.pathsep):
        p = p.strip()
        if p:
            out.append(os.path.realpath(p if os.path.isabs(p) else os.path.join(here, p)))
    return out


TARGETS = _targets(os.environ.get("FACTORY_VERIFY_TARGETS"), HERE)

ROWS: dict = {}
COLLECT: list = []
COLLECT_SKIPPED: list = []
BLOCKED: list = []
PROBES: list = []   # spec 1.3: refused capability probes (a port-0 loopback bind); they void no test
CURRENT = {"test": None, "when": None}
FINISHED = [0]  # tests whose logfinish ran, for the .partial file


def _homes() -> list:
    """The home folder in every spelling it may take in a path: the real one
    (the child's HOME is a stand-in built by the helper), its realpath, and
    HOME."""
    found = []
    try:
        import pwd  # noqa: PLC0415 - POSIX only
        found.append(pwd.getpwuid(os.getuid()).pw_dir)
    except (ImportError, KeyError, OSError):
        pass
    if os.environ.get("HOME"):
        found.append(os.environ["HOME"])
    out = []
    for h in found:
        for v in (h, os.path.realpath(h)):
            v = v.rstrip(os.sep)
            if len(v) > 1 and v not in out:
                out.append(v)
    return out


def _scrub_pairs() -> list:
    pairs = []
    for wt in (HERE, os.environ.get("FACTORY_VERIFY_TREE") or "", os.path.abspath(os.getcwd())):
        wt = wt.rstrip(os.sep)
        if len(wt) > 1:
            pairs.append((wt, "<WT>"))
    pairs.extend((h, "<HOME>") for h in _homes())
    # longest first: the worktree lies under the home folder
    return sorted(set(pairs), key=lambda p: -len(p[0]))


SCRUB = _scrub_pairs()


def scrub(text):
    """`text` with the worktree root as <WT> and the home folder as <HOME>."""
    if text is None:
        return None
    text = str(text)
    for old, new in SCRUB:
        text = text.replace(old, new)
    return text


class VerifyNetworkBlocked(PermissionError):
    """Raised for a blocked connect. It is an OSError with errno EPERM, as the
    sandbox's own denial is, so production code sees what it would see under
    `sandbox-exec`; the attempt is recorded either way."""


# --------------------------------------------------------------- network guard

def _own_hostname() -> str:
    try:
        return socket.gethostname().lower()
    except OSError:
        return ""


def _host_text(host) -> str | None:
    if isinstance(host, (bytes, bytearray)):
        try:
            host = host.decode("ascii")
        except UnicodeDecodeError:
            return None
    return str(host).strip().lower()


def is_own_name(host) -> bool:
    """True for this machine's own host name (with or without its domain)."""
    host = _host_text(host)
    own = _own_hostname()
    return bool(host) and bool(own) and host in (own, own + ".", own.split(".")[0])


def lookup_exempt(host) -> bool:
    """A name lookup that is let through: loopback, or this machine's own
    host name (libraries resolve `gethostname()` and swallow the failure;
    `getfqdn()` does it on every call). Only lookups get the own-name
    exemption: a connect to the own name reaches the LAN address."""
    return is_loopback(host) or is_own_name(host)


def is_loopback(host) -> bool:
    """True for a loopback or unspecified address, `localhost` and a
    `*.localhost` name. Everything else, names and addresses (this machine's
    own host name included), is not loopback."""
    if host is None:
        return True
    if isinstance(host, (bytes, bytearray)):
        try:
            host = host.decode("ascii")
        except UnicodeDecodeError:
            return False
    host = str(host).strip().lower()
    if host == "":
        return True  # INADDR_ANY: stays on this machine
    if host.startswith("[") and host.endswith("]"):
        host = host[1:-1]
    host = host.split("%", 1)[0]  # an IPv6 scope id
    if host in LOOPBACK_NAMES or host.endswith(".localhost"):
        return True
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return False
    mapped = getattr(ip, "ipv4_mapped", None)
    if mapped is not None:
        ip = mapped
    return ip.is_loopback or ip.is_unspecified


def is_numeric(host) -> bool:
    if isinstance(host, (bytes, bytearray)):
        host = host.decode("ascii", "replace")
    host = str(host).strip().strip("[]").split("%", 1)[0]
    try:
        ipaddress.ip_address(host)
        return True
    except ValueError:
        return False


def _record(kind: str, host, port, into: list | None = None) -> dict:
    if isinstance(host, (bytes, bytearray)):
        host = host.decode("utf-8", "replace")
    main = threading.current_thread() is threading.main_thread()
    row = {"test": CURRENT["test"], "when": CURRENT["when"], "kind": kind,
           "host": scrub(host)[:200] if host is not None else None,
           "port": port if isinstance(port, (int, str)) or port is None else str(port),
           "thread": "main" if main else "other"}
    if row["test"] is None:
        # Spec 1.3 (F2): outside every test, whether a reproduction file is
        # on the stack (its module code at import, say). The helper reads a
        # row without one as the environment's, which no second attempt
        # can change (`env-blocked`).
        row["in_repro"] = _repro_on_stack()
    (BLOCKED if into is None else into).append(row)
    return row


def _repro_on_stack() -> bool:
    if not TARGETS:
        return False
    targets = set(TARGETS)
    f = sys._getframe(1)
    while f is not None:
        name = f.f_code.co_filename
        if name and not name.startswith("<") and os.path.realpath(name) in targets:
            return True
        f = f.f_back
    return False


def _split_address(sock, address):
    """(kind, host, port) when the connect must be blocked, else None."""
    fam = getattr(sock, "family", None)
    if getattr(socket, "AF_UNIX", None) is not None and fam == socket.AF_UNIX:
        return ("unix", address, None)
    if isinstance(address, (tuple, list)) and address and fam in (socket.AF_INET, socket.AF_INET6):
        host, port = address[0], (address[1] if len(address) > 1 else None)
        if not is_loopback(host):
            return ("connect", host, port)
        if LOOPBACK_PORTS is not None and not (isinstance(port, int) and port in LOOPBACK_PORTS):
            # The sandbox refuses this loopback port with EPERM; code that
            # swallows the error must not read as an assert-fail.
            return ("connect", f"{host}:{port}", port)
    return None


_ORIG = {}


def _guard_connect(self, address, *a, **k):
    hit = _split_address(self, address)
    if hit is not None:
        kind, host, port = hit
        _record(kind, host, port)
        raise VerifyNetworkBlocked(errno.EPERM, f"factory verify: network call to {host} blocked")
    return _ORIG["connect"](self, address, *a, **k)


def _guard_connect_ex(self, address, *a, **k):
    hit = _split_address(self, address)
    if hit is not None:
        kind, host, port = hit
        _record("unix" if kind == "unix" else "connect_ex", host, port)
        return errno.EPERM
    return _ORIG["connect_ex"](self, address, *a, **k)


def _guard_sendto(self, data, *rest):
    # sendto(data, address) or sendto(data, flags, address)
    hit = _split_address(self, rest[-1]) if rest else None
    if hit is not None:
        kind, host, port = hit
        _record("unix" if kind == "unix" else "sendto", host, port)
        raise VerifyNetworkBlocked(errno.EPERM, f"factory verify: network send to {host} blocked")
    return _ORIG["sendto"](self, data, *rest)


def _guard_sendmsg(self, *a, **k):
    # sendmsg(buffers[, ancdata[, flags[, address]]])
    address = a[3] if len(a) > 3 else k.get("address")
    hit = _split_address(self, address) if address is not None else None
    if hit is not None:
        kind, host, port = hit
        _record("unix" if kind == "unix" else "sendto", host, port)
        raise VerifyNetworkBlocked(errno.EPERM, f"factory verify: network send to {host} blocked")
    return _ORIG["sendmsg"](self, *a, **k)


def _listen_loopback(host) -> bool:
    """A listener address that stays on this machine: 127/8, ::1 and the
    localhost names. Unlike is_loopback, the unspecified addresses are not:
    a listener there takes connections from every interface."""
    if host is None:
        return False
    if isinstance(host, (bytes, bytearray)):
        try:
            host = host.decode("ascii")
        except UnicodeDecodeError:
            return False
    host = str(host).strip().lower().strip("[]").split("%", 1)[0]
    if host in LOOPBACK_NAMES or host.endswith(".localhost"):
        return True
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return False
    mapped = getattr(ip, "ipv4_mapped", None)
    return (mapped or ip).is_loopback


def _ip_socket(sock) -> bool:
    return getattr(sock, "family", None) in (socket.AF_INET, socket.AF_INET6)


def is_probe_bind(host, port) -> bool:
    """Spec 1.3 (F1): a bind to port 0 on a loopback address, the form of a
    capability probe (urllib3's `_has_ipv6("::1")` at import). The
    unspecified addresses are not loopback here (see _listen_loopback).
    _guard_bind reads it as a probe only outside every test and with no
    reproduction file on the stack."""
    return isinstance(port, int) and not isinstance(port, bool) and port == 0 and _listen_loopback(host)


def _guard_bind(self, address, *a, **k):
    # Fix round 2 of the final review (review r1, blocker): the sandbox
    # cannot keep a listener on loopback; see LISTEN_DENY.
    if _ip_socket(self) and isinstance(address, (tuple, list)) and address:
        host, port = address[0], (address[1] if len(address) > 1 else None)
        if LISTEN_DENY or not _listen_loopback(host):
            # Review minor (1.3): only on the main thread, where urllib3's import
            # probe and the preload run; a server thread's bind stays blocked.
            if (CURRENT["test"] is None and is_probe_bind(host, port) and not _repro_on_stack()
                    and threading.current_thread() is threading.main_thread()):
                # Spec 1.3 (F1): outside every test (urllib3's import-time
                # probe), refused as the policy says and recorded as a
                # probe. The socket stays unbound, so a listen() on it is
                # refused and recorded by _guard_listen. Fix round 1 of the
                # 1.3 review: inside a test the same bind is how a test
                # starts an ephemeral server, and the refusal stops it
                # before its listen(), so it stays a blocked `bind` (rule
                # (d): a test that swallows the EPERM is not an honest
                # assertion). Fix round 2 of the 1.3 review: the same holds
                # for a reproduction's own module code (a server started at
                # import): with a reproduction file on the stack the bind
                # stays a blocked `bind` (in_repro true, so it voids every
                # test but is not env-blocked, and the attempt can RETRY).
                _record("bind-probe", host, port, into=PROBES)
                raise VerifyNetworkBlocked(errno.EPERM, f"factory verify: bind to {host}:{port} blocked")
            _record("bind", host if host not in ("", None) else "*", port)
            raise VerifyNetworkBlocked(errno.EPERM, f"factory verify: bind to {host or '*'}:{port} blocked")
    return _ORIG["bind"](self, address, *a, **k)


def _guard_listen(self, *a, **k):
    if _ip_socket(self):
        try:
            host, port = self.getsockname()[:2]
        except OSError:
            host, port = "*", 0
        # An unbound socket (port 0) binds every interface on listen().
        if LISTEN_DENY or not port or not _listen_loopback(host):
            _record("listen", host if host not in ("", None) and port else "*", port)
            raise VerifyNetworkBlocked(errno.EPERM, f"factory verify: listen on {host or '*'}:{port} blocked")
    return _ORIG["listen"](self, *a, **k)


def _guard_getaddrinfo(*a, **k):
    host = a[0] if a else k.get("host")
    port = a[1] if len(a) > 1 else k.get("port")
    if host is not None and not lookup_exempt(host) and not is_numeric(host):
        _record("lookup", host, port)
        raise socket.gaierror(socket.EAI_NONAME, f"factory verify: name lookup of {host} blocked")
    return _ORIG["getaddrinfo"](*a, **k)


def _guard_gethostbyname(*a, **k):
    host = a[0] if a else k.get("hostname")
    if host is not None and not lookup_exempt(host) and not is_numeric(host):
        _record("lookup", host, None)
        raise socket.gaierror(socket.EAI_NONAME, f"factory verify: name lookup of {host} blocked")
    return _ORIG["gethostbyname"](*a, **k)


def _guard_gethostbyname_ex(*a, **k):
    host = a[0] if a else k.get("hostname")
    if host is not None and not lookup_exempt(host) and not is_numeric(host):
        _record("lookup", host, None)
        raise socket.gaierror(socket.EAI_NONAME, f"factory verify: name lookup of {host} blocked")
    return _ORIG["gethostbyname_ex"](*a, **k)


def _guard_gethostbyaddr(*a, **k):
    # a reverse lookup asks the resolver even for a numeric address
    host = a[0] if a else k.get("ip_address")
    if host is not None and not lookup_exempt(host):
        _record("lookup", host, None)
        raise socket.herror(1, f"factory verify: address lookup of {host} blocked")
    return _ORIG["gethostbyaddr"](*a, **k)


def _guard_getnameinfo(*a, **k):
    sockaddr = a[0] if a else k.get("sockaddr")
    flags = a[1] if len(a) > 1 else k.get("flags", 0)
    host = sockaddr[0] if isinstance(sockaddr, (tuple, list)) and sockaddr else None
    numeric = bool(flags & socket.NI_NUMERICHOST) if isinstance(flags, int) else False
    if host is not None and not numeric and not lookup_exempt(host):
        _record("lookup", host, sockaddr[1] if len(sockaddr) > 1 else None)
        raise socket.gaierror(socket.EAI_NONAME, f"factory verify: address lookup of {host} blocked")
    return _ORIG["getnameinfo"](*a, **k)


# (owner, attribute, guard): socket.socket methods and socket module functions
_PATCHES = (
    ("sock", "connect", _guard_connect),
    ("sock", "connect_ex", _guard_connect_ex),
    ("sock", "sendto", _guard_sendto),
    ("sock", "sendmsg", _guard_sendmsg),
    ("sock", "bind", _guard_bind),
    ("sock", "listen", _guard_listen),
    ("mod", "getaddrinfo", _guard_getaddrinfo),
    ("mod", "gethostbyname", _guard_gethostbyname),
    ("mod", "gethostbyname_ex", _guard_gethostbyname_ex),
    ("mod", "gethostbyaddr", _guard_gethostbyaddr),
    ("mod", "getnameinfo", _guard_getnameinfo),
)


def install() -> None:
    """Patch the socket module. Idempotent. Runs when pytest imports the
    plugin (`-p`), before any conftest or test module is imported, so a
    module that does `from socket import getaddrinfo` still gets the guard."""
    if _ORIG:
        return
    for owner, attr, guard in _PATCHES:
        target = socket.socket if owner == "sock" else socket
        if not hasattr(target, attr):  # sendmsg is POSIX only
            continue
        _ORIG[attr] = getattr(target, attr)
        setattr(target, attr, guard)


def uninstall() -> None:
    """Restore the socket module (used by the helper's own unit tests)."""
    if not _ORIG:
        return
    for owner, attr, _guard in _PATCHES:
        if attr in _ORIG:
            setattr(socket.socket if owner == "sock" else socket, attr, _ORIG.pop(attr))


# ------------------------------------------------------------------ classifier

def chain(exc) -> list:
    """`exc` first, then every exception reachable through `__cause__` and
    `__context__` (both links of each, depth first, each once)."""
    seen, stack = [], [exc]
    while stack:
        e = stack.pop()
        if e is None or any(e is s for s in seen):
            continue
        seen.append(e)
        stack.append(getattr(e, "__context__", None))
        stack.append(getattr(e, "__cause__", None))  # popped first
    return seen


def _quiet(path: str) -> bool:
    return any(q in path for q in QUIET)


def innermost(exc):
    """The innermost traceback frame of `exc` outside pytest, pluggy and
    unittest.mock (as rule (b) skips them), as a real path."""
    tb, path = getattr(exc, "__traceback__", None), None
    while tb is not None:
        p = tb.tb_frame.f_code.co_filename
        if not _quiet(p):
            path = p
        tb = tb.tb_next
    return os.path.realpath(path) if path else None


def missing_symbol(exc, targets) -> bool:
    if isinstance(exc, (ImportError, NameError)):
        return True
    return isinstance(exc, (AttributeError, TypeError)) and innermost(exc) in targets


def origin_frame(excinfo):
    frames = []
    for entry in excinfo.traceback:
        p = str(entry.path)
        if not any(q in p for q in ORIGIN_QUIET):
            frames.append(os.path.realpath(p))
    return frames[-1] if frames else None


def classify_failure(when: str, excinfo, targets) -> tuple:
    """(status, why) for a failed report, by rules (a) to (c). With no
    targets, rules (b) and (c) cannot be checked: every failure is
    `wrong-fail`."""
    exc_type = excinfo.type if excinfo is not None else None
    if when != "call" or exc_type is None:
        return "wrong-fail", f"{when}: {exc_type.__name__ if exc_type else 'error'}"
    if not (issubclass(exc_type, AssertionError) or issubclass(exc_type, pytest.fail.Exception)):
        return "wrong-fail", f"{when}: {exc_type.__name__}"
    if not targets:
        return "wrong-fail", "no reproduction targets"
    hidden = [e for e in chain(excinfo.value)[1:] if missing_symbol(e, targets)]
    if hidden:
        return "wrong-fail", f"missing symbol behind the failure: {type(hidden[0]).__name__}"
    origin = origin_frame(excinfo)
    if origin not in targets:
        return "wrong-fail", f"assertion raised outside the reproduction: {os.path.basename(origin or '?')}"
    return "assert-fail", None


def _first_line(excinfo):
    if excinfo is None:
        return None
    try:
        text = str(excinfo.value)
    except Exception:  # noqa: BLE001 - a broken __str__ must not lose the row
        return None
    return scrub(text.splitlines()[0])[:200] if text.strip() else None


def repo_rel(path) -> str | None:
    if path is None:
        return None
    real = os.path.realpath(str(path))
    if real == HERE or real.startswith(HERE + os.sep):
        return os.path.relpath(real, HERE)
    return None


def _item_path(item):
    p = getattr(item, "path", None)
    return p if p is not None else getattr(item, "fspath", None)


def _report_path(report):
    """The repo-relative file of a collect report, from its nodeid, which is
    relative to pytest's rootdir."""
    nodeid = getattr(report, "nodeid", "") or ""
    head = nodeid.split("::", 1)[0]
    if not head:
        return None
    return repo_rel(os.path.join(_ROOTDIR[0] or HERE, head))


_ROOTDIR = [None]


def _write_json(path: str, data) -> None:
    tmp = f"{path}.tmp{os.getpid()}"
    with open(tmp, "w") as fh:
        json.dump(data, fh, indent=1)
    os.replace(tmp, path)


def _write_pipe(fd: int, data) -> None:
    """The whole report on the helper's pipe, then the pipe closed. A write
    that fails (the code under test closed the fd) leaves the helper no
    report, which it reads as no result."""
    buf = json.dumps(data).encode()
    try:
        while buf:
            buf = buf[os.write(fd, buf):]
    except OSError:
        pass
    try:
        os.close(fd)
    except OSError:
        pass


# ----------------------------------------------------------------------- hooks

def pytest_configure(config):
    install()
    _ROOTDIR[0] = str(config.rootpath) if hasattr(config, "rootpath") else str(config.rootdir)


def _new_row(item) -> dict:
    return {"status": "not-run", "when": None, "exc": None, "why": None, "line": None,
            "path": repo_rel(_item_path(item)) if item is not None else None}


def pytest_collection_finish(session):
    """Every collected test gets a `not-run` row: a session that ends early
    leaves a row for each test it never ran, not a missing one."""
    for item in getattr(session, "items", None) or []:
        ROWS.setdefault(item.nodeid, _new_row(item))


def pytest_runtest_logstart(nodeid, location):
    CURRENT["test"], CURRENT["when"] = nodeid, "setup"
    if OUT:
        try:
            _write_json(OUT + ".partial", {"running": nodeid, "done": FINISHED[0]})
        except OSError:
            pass


def pytest_runtest_setup(item):
    CURRENT["test"], CURRENT["when"] = item.nodeid, "setup"


def pytest_runtest_call(item):
    CURRENT["when"] = "call"


def pytest_runtest_teardown(item, nextitem):
    CURRENT["when"] = "teardown"


def pytest_runtest_logfinish(nodeid, location):
    CURRENT["test"], CURRENT["when"] = None, None
    FINISHED[0] += 1


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_makereport(item, call):
    outcome = yield
    rep = outcome.get_result()
    row = ROWS.setdefault(item.nodeid, _new_row(item))
    if rep.when == "call" and rep.passed and row["status"] == "not-run":
        row["status"] = "pass"  # a non-strict xpass passes too
    if rep.skipped and row["status"] in ("not-run", "pass"):
        row["status"] = "skipped"
        row["when"] = rep.when
        row["why"] = "xfail" if hasattr(rep, "wasxfail") else "skip"
        lr = rep.longrepr
        if isinstance(lr, tuple) and len(lr) == 3:
            row["line"] = scrub(lr[2])[:200]
    if rep.failed:
        ei = call.excinfo
        status, why = classify_failure(rep.when, ei, TARGETS)
        if row["status"] != "wrong-fail":
            row.update(status=status, when=rep.when, exc=ei.type.__name__ if ei else None,
                       why=why, line=_first_line(ei))


def mark_blocked(rows: dict, blocked: list) -> None:
    """Rule (d) on one snapshot of the blocked rows: each test with a blocked
    call is `wrong-fail` (its first call names why); a blocked call outside
    every test makes every test `wrong-fail`. Each blocked row of the report
    is then reflected in the test rows, whatever thread wrote it."""
    first: dict = {}
    for b in blocked:
        if b.get("test") is not None and b["test"] not in first:
            first[b["test"]] = b
    for nodeid, b in first.items():
        row = rows.setdefault(nodeid, _new_row(None))
        row.update(status="wrong-fail", why=f"network call blocked: {b['kind']} {b['host']}")
    outside = [b for b in blocked if b.get("test") is None]
    if outside:
        for row in rows.values():
            row.update(status="wrong-fail",
                       why=f"network call blocked outside a test: {outside[0]['kind']} {outside[0]['host']}")


def pytest_collectreport(report):
    if report.failed:
        text = str(report.longrepr).strip()
        text = scrub(text)
        COLLECT.append({"nodeid": report.nodeid, "path": _report_path(report),
                        "line": (text.splitlines() or [""])[-1][:200], "text": text[:2000]})
    elif report.skipped:
        lr = report.longrepr
        reason = str(lr[2]) if isinstance(lr, tuple) and len(lr) == 3 else str(lr)
        COLLECT_SKIPPED.append({"nodeid": report.nodeid, "path": _report_path(report),
                                "reason": scrub(reason.strip())[:300]})


def _foreign_modules() -> list:
    if not FOREIGN:
        return []
    found = set()
    for m in list(sys.modules.values()):
        f = getattr(m, "__file__", None)
        if not f:
            continue
        real = os.path.realpath(f)
        if real.startswith(FOREIGN + os.sep) and not (real == HERE or real.startswith(HERE + os.sep)):
            found.add(os.path.relpath(real, FOREIGN))
    return sorted(found)[:20]


def _shown_target(path: str) -> str:
    rel = repo_rel(path)
    return rel if rel is not None else "<outside>/" + os.path.basename(path)


def pytest_sessionfinish(session, exitstatus):
    # One snapshot: background threads may still append while the report is
    # built, and the rows must agree with the blocked list they are shown with.
    blocked = list(BLOCKED)
    mark_blocked(ROWS, blocked)
    if not OUT and REPORT_FD is None:
        return
    rootdir = _ROOTDIR[0]
    report = {
        "plugin": PLUGIN_VERSION,
        "exit": int(exitstatus),
        "rootdir": repo_rel(rootdir) if rootdir else None,
        "python": sys.version.split()[0],
        "pytest": pytest.__version__,
        "targets": [_shown_target(t) for t in TARGETS],
        "tests": ROWS,
        "collect_errors": COLLECT,
        "collect_skipped": COLLECT_SKIPPED,
        "blocked": blocked,
        "blocked_after_finish": len(BLOCKED) - len(blocked),
        "probes": list(PROBES)[:50],
        "foreign_modules": _foreign_modules(),
    }
    if REPORT_FD is not None:
        _write_pipe(REPORT_FD, {**report, "nonce": REPORT_NONCE})
    else:
        _write_json(OUT, report)
    if OUT:
        try:
            os.remove(OUT + ".partial")
        except OSError:
            pass


# Spec 1.3 (F1, belt and braces): modules whose import runs a capability
# probe, imported before the guards go in. `-p` loads this plugin before the
# setuptools-autoloaded plugins (langsmith's imports requests, then urllib3).
PRELOAD = ("urllib3.util.connection",)


def preload() -> list:
    """Import PRELOAD where installed; returns the names imported."""
    import importlib  # noqa: PLC0415
    done = []
    for name in PRELOAD:
        if name in sys.modules:
            done.append(name)
            continue
        try:
            importlib.import_module(name)
            done.append(name)
        except Exception:  # noqa: BLE001 - absent or broken: the guard covers it
            pass
    return done


# The guard is in place as soon as pytest imports the plugin (`-p` loads it
# before the initial conftests). pytest_configure calls install() again, which
# does nothing the second time.
if not _ORIG:
    preload()
install()
