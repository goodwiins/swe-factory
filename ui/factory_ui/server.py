"""The HTTP server: GET and HEAD only, bound to 127.0.0.1, a closed route
table, and no request text ever reaching a path or a command."""

from __future__ import annotations

import errno
import hashlib
import json
import os
import re
import shutil
import socket
import sys
import time
from collections.abc import Callable
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from . import config, links, paths, sources
from .readers import budget, constants, failures, health, jobs, parallel, profiles, verifier
from .runner import Checks, Runner

PKG_DIR = Path(__file__).resolve().parent
STATIC_DIR = PKG_DIR.parent / "static"
CONTENT_TYPES = {
    ".html": "text/html; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".css": "text/css; charset=utf-8",
}
SECURITY_HEADERS = (
    (
        "Content-Security-Policy",
        "default-src 'none'; script-src 'self'; style-src 'self'; "
        "img-src 'self'; connect-src 'self'; base-uri 'none'; form-action 'none'; "
        "frame-ancestors 'none'",
    ),
    # No site may frame the UI (older browsers ignore frame-ancestors).
    ("X-Frame-Options", "DENY"),
    ("X-Content-Type-Options", "nosniff"),
    ("Referrer-Policy", "no-referrer"),
    ("Cache-Control", "no-store"),
)
_JOB = re.compile(r"^/api/jobs/([^/]+)$")
_ARTIFACT = re.compile(r"^/api/jobs/([^/]+)/artifact/([a-z0-9/-]+)$")
_STATIC = re.compile(r"^/static/([a-z]+\.(?:html|js|css))$")


def _load_static() -> dict[str, tuple[bytes, str]]:
    """The static files, listed and read once at start-up."""
    out = {}
    for p in sorted(STATIC_DIR.iterdir()):
        if p.is_file() and p.suffix in CONTENT_TYPES:
            out[p.name] = (p.read_bytes(), CONTENT_TYPES[p.suffix])
    return out


def code_version(pkg: Path, static: Path) -> str:
    """12 hex characters naming this server's code: a hash over every .py
    file of the package and every static file the server serves. An open
    page compares it on each response and reloads when it changes."""
    h = hashlib.sha256()
    files = sorted(pkg.rglob("*.py")) + sorted(
        p for p in static.iterdir() if p.is_file() and p.suffix in CONTENT_TYPES
    )
    for p in files:
        h.update(str(p.relative_to(p.parent.parent)).encode() + b"\0")
        h.update(p.read_bytes() + b"\0")
    return h.hexdigest()[:12]


def default_checks() -> Checks:
    """The PR checks through this Mac's gh; off when gh is not installed."""
    return Checks(shutil.which("gh"))


# Phases whose PR is no longer open: their checks are not read.
_DONE = ("merged", "closed", "abandoned")


def _slug(row: dict[str, Any]) -> str | None:
    url = row.get("repo_url")
    return url[len("https://github.com/") :] if isinstance(url, str) and url.startswith("https://github.com/") else None


class App:
    """Routes to views. Every view reads under `root` only."""

    def __init__(self, root: Path, runner: Runner | None = None, checks: Checks | None = None) -> None:
        self.root = root
        self.runner = runner or Runner(root)
        self.checks = checks or default_checks()
        self.static = _load_static()
        self.version = code_version(PKG_DIR, STATIC_DIR)

    def route(self, path: str, query: str) -> tuple[int, Any]:
        """(status, body): body is a JSON-able value or (bytes, type)."""
        refresh = query == "refresh=1"
        if path == "/":
            return 200, self.static["index.html"]
        m = _STATIC.match(path)
        if m:
            found = self.static.get(m.group(1))
            return (200, found) if found else (404, {"error": "not found"})
        if path == "/api/jobs":
            return 200, self.jobs(refresh)
        if path == "/api/verifier":
            return 200, self.verifier()
        if path == "/api/budget":
            return 200, self.budget(refresh)
        if path == "/api/health":
            return 200, self.health(refresh)
        if path == "/api/parallel":
            return 200, parallel.view(self.root)
        m = _JOB.match(path)
        if m:
            job = paths.listed_job(self.root, m.group(1))
            if job is None:
                return 404, {"error": "no such job"}
            detail = jobs.job_detail(self.root, job)
            detail["row"] = links.add(detail["row"], profiles.read(self.root))
            detail["checks_status"] = self.add_checks([detail["row"]], refresh)
            return 200, detail
        m = _ARTIFACT.match(path)
        if m:
            job = paths.listed_job(self.root, m.group(1))
            if job is None or paths.key_parts(m.group(2)) is None:
                return 404, {"error": "not found"}
            text = jobs.artifact(self.root, job, m.group(2))
            return (200, text) if text else (404, {"error": "not written yet"})
        return 404, {"error": "not found"}

    def jobs(self, refresh: bool) -> dict[str, Any]:
        """The job.json rows with `F --read-only list` on top; when the list
        has no answer (Linear down, timeout, helper bug) the files alone, and
        the command status says why."""
        res = self.runner.get("list", refresh)
        data = res.get("data") if res.get("status") == "answer" else None
        live_rows = data.get("rows") if isinstance(data, dict) else None
        repos = profiles.read(self.root)
        rows = [links.add(r, repos) for r in sources.jobs_rows(self.root, live_rows=live_rows)]
        checks_status = self.add_checks(rows, refresh)
        return {
            "rows": rows,
            "checks_status": checks_status,
            "now": time.time(),
            "source": "cache" if live_rows is None else "live",
            "skipped": data.get("skipped", 0) if live_rows is not None else 0,
            "command": _command(res),
        }

    def add_checks(self, rows: list[dict[str, Any]], refresh: bool) -> dict[str, Any]:
        """Put each open job PR's checks on its row (`checks`), read from
        GitHub once a minute per repo at most. Returns {slug: {status,
        error, as_of}} for the page's note; {} when gh is off."""
        want = [r for r in rows if r.get("pr") and r.get("phase") not in _DONE and _slug(r)]
        slugs = sorted({_slug(r) for r in want if _slug(r)})
        if not slugs:
            return {}
        got = self.checks.get(slugs, refresh)
        for r in want:
            res = got.get(_slug(r) or "")
            data = res.get("data") if res and res.get("status") == "answer" else None
            if isinstance(data, dict):
                c = data.get(str(r["pr"]), {"state": "unavailable"})
                # A copy of the summary and of each check: add_failures writes
                # `failure` on the checks, and the cached answer stays as GitHub gave it.
                r["checks"] = {**c, "checks": [dict(x) for x in c.get("checks", [])]} if "checks" in c else c
        self.add_failures(want)
        return {s: _command(res) for s, res in got.items()}

    def add_failures(self, rows: list[dict[str, Any]]) -> None:
        """Put `failure` (why it failed) on each failing Actions check of
        `rows`, from Checks.failures. Other checks get none."""
        by_slug: dict[str, list[tuple[dict[str, Any], str]]] = {}
        for r in rows:
            slug = _slug(r)
            for x in (r.get("checks") or {}).get("checks", []):
                job = failures.job_of(x.get("url"), slug) if x.get("state") == "fail" else None
                if slug and job:
                    by_slug.setdefault(slug, []).append((x, job))
        for slug, items in by_slug.items():
            got = self.checks.failures.get(slug, [job for _, job in items])
            for x, job in items:
                if job in got:
                    x["failure"] = got[job]

    def verifier(self) -> dict[str, Any]:
        mode, since = verifier.verify_mode(self.root)
        block = dict(sources.backtests_block(self.root))
        listing = block.pop("listing", None) or {}
        return {
            "mode": {"mode": mode, "since": since},
            "backtests": block,
            "rows": listing.get("rows", []),
            "skipped": listing.get("skipped", 0),
            "truncated": listing.get("truncated", False),
            "rounds": verifier.round_rows(sources.jobs_rows(self.root)),
        }

    def budget(self, refresh: bool) -> dict[str, Any]:
        res = self.runner.get(
            "budget",
            refresh,
            session_id=lambda: budget.newest_session(self.root),
        )
        command = _command(res)
        # The helper's diagnostics can name the usage file: scrub them like
        # the answer (_command took the paths out; this the bare session id).
        command["stderr"] = budget.scrub(command["stderr"], res.get("session"))
        # The windows, their default limits and the reading ages are the
        # helper's (GOO-886); without them the page says why.
        const_res = self.runner.get("constants")
        rules = constants.from_result(const_res)
        limits = rules["budget_limits"]
        readings = budget.recent_readings(self.root, time.time(), rules)
        return {
            "command": command,
            "answer": budget.answer(res.get("data"), res.get("session"), limits),
            "session": budget.short(res["session"]) if res.get("session") else None,
            "limits": limits,
            "usage_trust_s": rules["usage_trust_s"],
            "readings": readings,
            "constants_error": None if limits and readings is not None else _constants_note(const_res),
        }

    def health(self, refresh: bool) -> dict[str, Any]:
        res = self.runner.get("doctor", refresh)
        data = res.get("data")
        command = _command(res)
        return {
            "command": command,
            "doctor": health.doctor(data),
            "problems": health.problems(data, command),
        }


def _constants_note(res: dict[str, Any]) -> str:
    """Why the Budget view shows no limits or readings."""
    return "F --read-only constants: " + constants.failure(res)


def _command(res: dict[str, Any]) -> dict[str, Any]:
    out = {
        k: res.get(k)
        for k in ("status", "exit", "error", "stderr", "as_of", "next_refresh_at", "running")
    }
    # The page never shows a child's stderr (it says where to read it); what
    # the JSON carries names no file path, as for the budget diagnostics.
    out["stderr"] = budget.scrub(out["stderr"], None)
    return out


class Handler(BaseHTTPRequestHandler):
    server_version = "factory-ui"
    sys_version = ""
    # The base class answers a request it cannot parse as HTTP/0.9: a body
    # with no status line and no headers. Answer it as HTTP/1.0 instead, so
    # the 400 carries the security headers too.
    default_request_version = "HTTP/1.0"
    server: FactoryServer

    def __getattr__(self, name: str) -> Callable[[], None]:
        # Any method other than GET and HEAD: 405, before routing.
        if name.startswith("do_"):
            return self._not_allowed
        raise AttributeError(name)

    def _not_allowed(self) -> None:
        self._send(
            405, {"error": "method not allowed"}, extra=(("Allow", "GET, HEAD"),)
        )

    def do_GET(self) -> None:
        self._handle(body=True)

    def do_HEAD(self) -> None:
        self._handle(body=False)

    def _handle(self, body: bool) -> None:
        port = self.server.server_address[1]
        host = self.headers.get("Host")
        if host not in (f"127.0.0.1:{port}", f"localhost:{port}"):
            self._send(403, {"error": "forbidden host"}, body=body)
            return
        # Any page in the owner's browser can send a GET here (a link, an
        # img, a fetch), and a GET can start the helper or gh. The browser
        # names where a request comes from: refuse every other site.
        site = self.headers.get("Sec-Fetch-Site")
        origin = self.headers.get("Origin")
        if (site is not None and site not in ("same-origin", "none")) or (
            origin is not None and origin != f"http://{host}"
        ):
            self._send(403, {"error": "cross-site request refused: open the UI from the address bar"}, body=body)
            return
        path, _, query = self.path.partition("?")
        try:
            status, payload = self.server.app.route(path, query)
        except Exception as e:  # noqa: BLE001 - a view error is a 500, not a crash
            sys.stderr.write(f"factory-ui: {_printable(path)}: {type(e).__name__}\n")
            status, payload = 500, {"error": "internal error"}
        self._send(status, payload, body=body)

    def _send(
        self,
        status: int,
        payload: Any,
        body: bool = True,
        extra: tuple[tuple[str, str], ...] = (),
    ) -> None:
        if isinstance(payload, tuple):
            data, ctype = payload
        else:
            try:
                data = json.dumps(payload).encode()
            except (RecursionError, ValueError) as e:
                # Never drop the connection without a response.
                sys.stderr.write(f"factory-ui: response: {type(e).__name__}\n")
                status, data = 500, b'{"error": "internal error"}'
            ctype = "application/json; charset=utf-8"
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        for k, v in extra:
            self.send_header(k, v)
        self.end_headers()
        if body:
            self.wfile.write(data)

    def end_headers(self) -> None:
        # Every response, the server's own error pages included.
        for k, v in SECURITY_HEADERS:
            self.send_header(k, v)
        self.send_header("X-Factory-UI-Version", self.server.app.version)
        super().end_headers()

    def log_message(self, format: str, *args: Any) -> None:
        # A request the parser rejected may have no command or path yet.
        command = getattr(self, "command", None) or "-"
        path = str(getattr(self, "path", "") or "-").partition("?")[0]
        sys.stderr.write(f"factory-ui: {_printable(command)} {_printable(path)}\n")


_CONTROL = re.compile(r"[\x00-\x1f\x7f-\x9f]")


def _printable(text: str) -> str:
    """Escape control characters, as the stdlib log_message does, so a request
    line cannot send terminal escape sequences to the owner's terminal."""
    return _CONTROL.sub(lambda m: f"\\x{ord(m[0]):02x}", text)


class FactoryServer(ThreadingHTTPServer):
    daemon_threads = True
    # SO_REUSEADDR, so a restart (run.sh --reload) binds at once although the
    # old server's closed connections still sit in TIME_WAIT. On macOS it
    # would also let the server bind a port another process holds on
    # 0.0.0.0, so server_bind first refuses any port where something answers.
    allow_reuse_address = True
    request_queue_size = 64  # several tabs refreshing at once

    def server_bind(self) -> None:
        host, port = self.server_address[:2]
        if port:
            probe = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            probe.settimeout(0.5)
            try:
                answered = probe.connect_ex((host, port)) == 0
            finally:
                probe.close()
            if answered:
                raise OSError(errno.EADDRINUSE, os.strerror(errno.EADDRINUSE))
        super().server_bind()

    def __init__(self, port: int, app: App) -> None:
        self.app = app
        super().__init__((config.HOST, port), Handler)


def make_server(
    root: Path, port: int, runner: Runner | None = None, checks: Checks | None = None
) -> FactoryServer:
    """A server on 127.0.0.1:`port` over the factory dir `root`."""
    return FactoryServer(port, App(root, runner, checks))
