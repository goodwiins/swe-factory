"""Acceptance criteria 6 and 7: methods, headers, Host, binding and port."""

from __future__ import annotations

import socket
import threading

import pytest
from conftest import ALL_ROUTES, CONSTANTS, Factory, Running, raw_request, start
from factory_ui import __main__ as cli
from factory_ui import config, server
from factory_ui.readers import constants

CSP = (
    "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self'; "
    "connect-src 'self'; base-uri 'none'; form-action 'none'; "
    "frame-ancestors 'none'"
)
REQUIRED = {
    "content-security-policy": CSP,
    "x-frame-options": "DENY",
    "x-content-type-options": "nosniff",
    "referrer-policy": "no-referrer",
    "cache-control": "no-store",
}


def _check_headers(headers: list[tuple[str, str]]) -> None:
    got = {k.lower(): v for k, v in headers}
    for k, v in REQUIRED.items():
        assert got.get(k) == v, k
    assert not [k for k, _ in headers if k.lower().startswith("access-control-")]


@pytest.mark.parametrize("method", ["POST", "PUT", "PATCH", "DELETE", "OPTIONS"])
def test_other_methods_answer_405(running: Running, method: str) -> None:
    for path in ("/", "/api/jobs", "/api/health", "/nowhere"):
        res = running.get(path, method=method)
        assert res.status == 405
        _check_headers(res.header_list)


def test_every_response_carries_the_headers(running: Running) -> None:
    paths = ALL_ROUTES + ["/nowhere", "/api/jobs/x", "/static/missing.js"]
    for path in paths:
        for method in ("GET", "HEAD"):
            res = running.get(path, method=method)
            _check_headers(res.header_list)
            if method == "HEAD":
                assert res.body == b""


def test_wrong_host_answers_403(running: Running) -> None:
    for host in ("evil.example:9417", "evil.example", f"127.0.0.1:{running.port + 1}"):
        res = running.get("/api/jobs", host=host)
        assert res.status == 403
        _check_headers(res.header_list)
    assert running.get("/", host=f"localhost:{running.port}").status == 200


def test_cross_site_requests_answer_403(running: Running) -> None:
    """Any page in the owner's browser can send a GET here (a link, an img, a
    fetch): when the browser's Sec-Fetch-Site or Origin names another site,
    the server refuses it before any route runs, so it starts no helper and
    no gh."""
    port = running.port
    refused = [
        {"Origin": "https://evil.example", "Sec-Fetch-Site": "cross-site"},
        {"Sec-Fetch-Site": "cross-site"},
        {"Sec-Fetch-Site": "same-site"},
        {"Origin": "https://evil.example"},
        {"Origin": "null"},
        {"Origin": f"http://127.0.0.1:{port + 1}"},
        # The Host is 127.0.0.1: localhost is another origin.
        {"Origin": f"http://localhost:{port}"},
    ]
    for headers in refused:
        for path in ("/api/jobs?refresh=1", "/api/health?refresh=1", "/api/budget", "/"):
            for method in ("GET", "HEAD"):
                res = running.get(path, method=method, headers=headers)
                assert res.status == 403, (headers, path, method)
                _check_headers(res.header_list)
    assert running.factory.calls() == []
    allowed = [
        {},
        {"Sec-Fetch-Site": "same-origin"},
        {"Sec-Fetch-Site": "none"},
        {"Origin": f"http://127.0.0.1:{port}", "Sec-Fetch-Site": "same-origin"},
    ]
    for headers in allowed:
        assert running.get("/api/parallel", headers=headers).status == 200, headers
    own = {"Origin": f"http://localhost:{port}", "Sec-Fetch-Site": "same-origin"}
    assert running.get("/", host=f"localhost:{port}", headers=own).status == 200


def test_default_port_and_bind_address(factory: Factory) -> None:
    assert config.DEFAULT_PORT == 9417
    assert config.HOST == "127.0.0.1"
    srv = server.make_server(factory.root, 0)
    try:
        assert srv.socket.getsockname()[0] == "127.0.0.1"
    finally:
        srv.server_close()


@pytest.mark.parametrize("port", ["3000", "8000", "4625", "4800", "5432", "80"])
def test_refused_ports_exit_2(
    port: str, factory: Factory, capsys: pytest.CaptureFixture[str]
) -> None:
    with pytest.raises(SystemExit) as exc:
        cli.main(["--port", port], root=factory.root)
    assert exc.value.code == 2
    assert "port" in capsys.readouterr().err


def test_port_rules() -> None:
    rules = constants.read(CONSTANTS)
    for p in (3005, 8010, 4100, 4899, 6379, 54321, 1023, 49152, 9000, 11434):
        assert config.port_refusal(p, rules)
    for p in (9417, 4900, 1024, 49151, 5000):
        assert config.port_refusal(p, rules) is None


def test_port_rules_are_the_helpers() -> None:
    """GOO-886: the job, verify and service ports are what F --read-only
    constants prints; the UI keeps no copy."""
    rules = constants.read({**CONSTANTS, "job_ports": [5000, 5001], "verify_deny_ports": [9500]})
    assert config.port_refusal(5001, rules) == "port 5000-5001 belongs to factory jobs"
    assert config.port_refusal(4800, rules) == "port 4700-4899 belongs to verify runs"
    assert "local service" in (config.port_refusal(9500, rules) or "")
    assert config.port_refusal(5432, rules) is None
    assert config.port_refusal(4100, rules) is None


@pytest.mark.parametrize(
    "spec",
    [
        # A helper older than `constants`: --read-only refuses the command.
        {"out": {}, "stderr": "factory: read-only: constants changes state\n", "exit": 2},
        {"raw": "not json", "exit": 0},
        {"out": {**CONSTANTS, "verify_deny_ports": "5432"}, "exit": 0},
    ],
)
def test_without_the_helpers_port_rules_only_the_default_port(
    spec: dict, factory: Factory, capsys: pytest.CaptureFixture[str]
) -> None:
    assert config.port_refusal(config.DEFAULT_PORT, None) is None
    assert config.port_refusal(80, None) == "port must be between 1024 and 49151"
    factory.set_control("constants", **spec)
    with pytest.raises(SystemExit) as exc:
        cli.main(["--port", "9420"], root=factory.root)
    assert exc.value.code == 2
    err = capsys.readouterr().err
    assert "factory-ui: no port rules from F --read-only constants (" in err
    assert "port 9420 refused: the helper's port rules could not be read: only the default port 9417" in err


def test_busy_port_exits_nonzero_without_trying_another(
    factory: Factory, monkeypatch: pytest.MonkeyPatch
) -> None:
    busy = socket.socket()
    busy.bind(("127.0.0.1", 0))
    busy.listen()
    port = busy.getsockname()[1]
    tried = []
    real = server.make_server

    def spy(root: object, p: int, **kw: object) -> server.FactoryServer:
        tried.append(p)
        return real(root, p, **kw)  # type: ignore[arg-type]

    monkeypatch.setattr(server, "make_server", spy)
    monkeypatch.setattr(config, "port_refusal", lambda p, rules: None)
    try:
        with pytest.raises(SystemExit) as exc:
            cli.main(["--port", str(port)], root=factory.root)
        assert exc.value.code not in (0, None)
        assert tried == [port]
    finally:
        busy.close()


def test_port_held_on_any_address_is_refused(factory: Factory) -> None:
    # A process listening on 0.0.0.0 holds the port for 127.0.0.1 too; with
    # SO_REUSEADDR macOS would let the server bind it anyway.
    busy = socket.socket()
    busy.bind(("0.0.0.0", 0))
    busy.listen()
    port = busy.getsockname()[1]
    try:
        with pytest.raises(OSError):
            server.make_server(factory.root, port).server_close()
    finally:
        busy.close()


def test_port_rebinds_at_once_after_a_restart(factory: Factory) -> None:
    """Connections the old server closed sit in TIME_WAIT; a new server on
    the same port must still start at once (run.sh --reload)."""
    srv = server.make_server(factory.root, 0)
    port = srv.server_address[1]
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    for _ in range(3):
        assert raw_request(port, "/api/parallel").status == 200
    srv.shutdown()
    srv.server_close()
    again = server.make_server(factory.root, port)
    again.server_close()


def test_malformed_request_line_gets_400_with_headers(running: Running) -> None:
    with socket.create_connection(("127.0.0.1", running.port), timeout=10) as s:
        s.sendall(b"GET / HTTP/9x\r\nHost: 127.0.0.1\r\n\r\n")
        raw = b""
        while chunk := s.recv(65536):
            raw += chunk
    head = raw.partition(b"\r\n\r\n")[0].decode("latin-1").split("\r\n")
    assert head[0].split()[1] == "400"
    _check_headers([tuple(x.split(": ", 1)) for x in head[1:]])  # type: ignore[misc]


def test_deeply_nested_log_line_is_skipped_not_a_dropped_connection(
    factory: Factory,
) -> None:
    # On some Pythons json.loads accepts nesting json.dumps cannot encode
    # again; the reader refuses anything deeper than MAX_DEPTH.
    deep = '{"at": ' + "[" * 100 + "]" * 100 + "}"
    log = factory.root / "parallel-log.jsonl"
    log.write_text(log.read_text() + deep + "\n")
    for r in start(factory):
        res = r.get("/api/parallel")
        assert res.status == 200
        assert res.json()["skipped"] == 2


def test_loads_depth_limit() -> None:
    from factory_ui.readers import MAX_DEPTH, loads

    assert loads("[" * MAX_DEPTH + "]" * MAX_DEPTH) is not None
    with pytest.raises(ValueError):
        loads("[" * (MAX_DEPTH + 1) + "]" * (MAX_DEPTH + 1))


def test_unencodable_payload_answers_500_with_headers(
    running: Running, monkeypatch: pytest.MonkeyPatch
) -> None:
    deep: list = []
    for _ in range(200000):
        deep = [deep]
    monkeypatch.setattr(running.server.app, "route", lambda path, query: (200, deep))
    res = running.get("/api/jobs")
    assert res.status == 500
    assert res.json() == {"error": "internal error"}
    _check_headers(res.header_list)


def test_log_escapes_control_characters(
    running: Running, capfd: pytest.CaptureFixture[str]
) -> None:
    with socket.create_connection(("127.0.0.1", running.port), timeout=10) as s:
        s.sendall(
            b"GET /a\x1b[31mRED HTTP/1.1\r\nHost: 127.0.0.1:%d\r\n\r\n" % running.port
        )
        s.recv(65536)
    err = capfd.readouterr().err
    assert "\x1b" not in err
    assert "/a\\x1b[31mRED" in err
