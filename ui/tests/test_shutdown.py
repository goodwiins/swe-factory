"""GOO-828: stopping the server stops the helper runs it started.

Each helper runs in its own process group (start_new_session), so the
Ctrl-C that stops the server never reaches it. The server stops them
itself on its way out.
"""

from __future__ import annotations

import os
import random
import signal
import socket
import subprocess
import sys
import threading
import time

import pytest
from conftest import PKG_ROOT, Factory, raw_request

MAIN = (
    "import sys; from pathlib import Path; sys.path.insert(0, sys.argv[1]); "
    "from factory_ui.__main__ import main; main(['--port', sys.argv[2]], root=Path(sys.argv[3]))"
)


def _free_port() -> int:
    """A free port in a range the helper's port rules allow (the fake
    helper's constants: jobs 4100-4699, verify runs 4700-4899)."""
    for _ in range(100):
        port = random.randint(20000, 29999)
        with socket.socket() as s:
            try:
                s.bind(("127.0.0.1", port))
            except OSError:
                continue
            return port
    raise AssertionError("no free port")


def _alive(pgid: int) -> bool:
    try:
        os.killpg(pgid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


@pytest.mark.parametrize("sig", [signal.SIGTERM, signal.SIGINT, signal.SIGHUP, None],
                         ids=["term", "int", "hup", "interrupt-cleanup"])
def test_stopping_the_server_stops_a_running_helper(factory: Factory, sig: int | None) -> None:
    factory.set_control("doctor", out={"linear": "ok"}, sleep=30, ignore_term=sig is None)
    port = _free_port()
    server = subprocess.Popen(
        [sys.executable, "-c", MAIN, str(PKG_ROOT), str(port), str(factory.root)],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
    )
    pgid = None
    try:
        assert server.stderr is not None
        line = server.stderr.readline().decode()
        assert "listening" in line, line
        # The request waits on the doctor run; its answer does not matter
        # (the server closes the connection as it stops).
        threading.Thread(target=_request, args=(port,), daemon=True).start()
        deadline = time.monotonic() + 10
        while pgid is None and time.monotonic() < deadline:
            pgid = next((c["pgid"] for c in factory.calls() if c["name"] == "doctor"), None)
            time.sleep(0.05)
        assert pgid is not None, "the doctor run never started"
        assert _alive(pgid)
        server.send_signal(sig or signal.SIGTERM)
        if sig is None:
            # Interrupt the grace period for a helper ignoring SIGTERM.
            time.sleep(0.5)
            server.send_signal(signal.SIGINT)
        assert server.wait(15) == 0
        deadline = time.monotonic() + 5
        while _alive(pgid) and time.monotonic() < deadline:
            time.sleep(0.05)
        assert not _alive(pgid), "the helper outlived the server"
    finally:
        if server.poll() is None:
            server.kill()
            server.wait(5)
        if server.stderr is not None:
            server.stderr.close()
        if pgid is not None and _alive(pgid):
            os.killpg(pgid, signal.SIGKILL)


def _request(port: int) -> None:
    try:
        raw_request(port, "/api/health?refresh=1")
    except (OSError, IndexError):
        pass


def test_late_request_cannot_start_a_helper_during_shutdown(factory: Factory, monkeypatch: pytest.MonkeyPatch) -> None:
    from factory_ui import runner

    monkeypatch.setattr(runner, "_STOPPING", False)
    runner.stop_all()
    result = runner.run("constants", factory.root)
    assert result["status"] == "error"
    assert result["error"] == "server is stopping"
    assert not factory.calls()
