"""Auto reload: `run.sh --reload` restarts the server when a UI file
changes, and an open page reloads itself when the server's code changed."""

from __future__ import annotations

import json
import os
import re
import shutil
import signal
import subprocess
import time
from pathlib import Path

import pytest
from conftest import PKG_ROOT, Running
from factory_ui import server

RUN_SH = PKG_ROOT / "run.sh"
NODE = shutil.which("node")

# Stands in for python3: logs each start with its arguments, then serves
# "forever" until stopped.
SHIM = """#!/bin/bash
# While $SHIM_FAIL holds a count above 0, fail as a busy port would.
if [ -n "${SHIM_FAIL:-}" ] && [ -s "$SHIM_FAIL" ] && [ "$(cat "$SHIM_FAIL")" -gt 0 ]; then
  echo $(( $(cat "$SHIM_FAIL") - 1 )) > "$SHIM_FAIL"
  echo "fail" >> "$SHIM_LOG"
  echo "cannot listen: Address already in use" >&2
  exit 1
fi
echo "start $*" >> "$SHIM_LOG"
trap 'echo "stop" >> "$SHIM_LOG"; exit 0' TERM INT
while true; do sleep 0.1; done
"""


# ------------------------------------------------------- code version --


def test_code_version_changes_with_any_ui_file(tmp_path: Path) -> None:
    pkg, static = tmp_path / "factory_ui", tmp_path / "static"
    (pkg / "readers").mkdir(parents=True)
    static.mkdir()
    (pkg / "server.py").write_text("x = 1\n")
    (pkg / "readers" / "jobs.py").write_text("y = 1\n")
    (static / "app.js").write_text("a\n")
    v1 = server.code_version(pkg, static)
    assert re.fullmatch(r"[0-9a-f]{12}", v1)
    assert server.code_version(pkg, static) == v1
    (static / "app.js").write_text("b\n")
    v2 = server.code_version(pkg, static)
    assert v2 != v1
    (pkg / "readers" / "jobs.py").write_text("y = 2\n")
    assert server.code_version(pkg, static) not in (v1, v2)
    # Bytecode and other files do not count.
    (pkg / "x.pyc").write_bytes(b"\0")
    (static / "notes.txt").write_text("n\n")
    v3 = server.code_version(pkg, static)
    (pkg / "x.pyc").write_bytes(b"\1")
    assert server.code_version(pkg, static) == v3


def test_every_response_carries_the_version(running: Running) -> None:
    seen = set()
    for path in ("/", "/api/jobs", "/api/health", "/api/no-such", "/static/app.js"):
        res = running.get(path)
        seen.add(res.headers.get("x-factory-ui-version"))
    assert len(seen) == 1
    (v,) = seen
    assert v == running.server.app.version
    assert v and re.fullmatch(r"[0-9a-f]{12}", v)


# ------------------------------------------------------------- the page --


def _note_versions(versions: list[str | None]) -> list[bool]:
    if NODE is None:
        pytest.skip("node is not installed")
    assert NODE is not None
    script = (
        "const vm = require('vm'); const fs = require('fs');"
        "const ctx = {}; ctx.globalThis = ctx; vm.createContext(ctx);"
        f"vm.runInContext(fs.readFileSync({json.dumps(str(PKG_ROOT / 'static' / 'app.js'))}, 'utf8'), ctx);"
        f"const vs = {json.dumps(versions)};"
        "console.log(JSON.stringify(vs.map((v) => ctx.FactoryUI.noteVersion(v))));"
    )
    out = subprocess.run(
        [NODE, "-e", script], capture_output=True, text=True, timeout=60, check=False
    )
    assert out.returncode == 0, out.stderr
    result: list[bool] = json.loads(out.stdout)
    return result


def test_page_reloads_only_when_the_version_changes() -> None:
    assert _note_versions(["aaa", "aaa", None, "aaa", "bbb"]) == [
        False,
        False,
        False,
        False,
        True,
    ]


def test_page_without_a_version_never_reloads() -> None:
    assert _note_versions([None, None, "aaa", "aaa"]) == [False, False, False, False]


# -------------------------------------------------------- run.sh --reload --


def _wait(log: Path, pred, timeout: float = 15) -> list[str]:
    end = time.monotonic() + timeout
    lines: list[str] = []
    while time.monotonic() < end:
        lines = log.read_text().splitlines() if log.exists() else []
        if pred(lines):
            return lines
        time.sleep(0.1)
    raise AssertionError(f"timed out; log: {lines}")


def test_reload_restarts_the_server_on_a_change(tmp_path: Path) -> None:
    ui = tmp_path / "ui"
    (ui / "factory_ui").mkdir(parents=True)
    (ui / "static").mkdir()
    shutil.copy(RUN_SH, ui / "run.sh")
    (ui / "factory_ui" / "server.py").write_text("x = 1\n")
    (ui / "static" / "app.js").write_text("a\n")
    bindir = tmp_path / "bin"
    bindir.mkdir()
    (bindir / "python3").write_text(SHIM)
    (bindir / "python3").chmod(0o755)
    log = tmp_path / "shim.log"
    env = {
        "HOME": str(tmp_path),
        "PATH": f"{bindir}:/usr/bin:/bin",
        "SHIM_LOG": str(log),
        "TMPDIR": str(tmp_path),
    }
    proc = subprocess.Popen(
        ["/bin/bash", str(ui / "run.sh"), "--no-sandbox", "--reload", "--port", "9555"],
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        start_new_session=True,
    )
    try:
        lines = _wait(log, lambda ls: len(ls) >= 1)
        assert lines[0] == "start -B -m factory_ui --port 9555"
        time.sleep(1.2)
        (ui / "static" / "app.js").write_text("b\n")
        lines = _wait(log, lambda ls: ls.count("start -B -m factory_ui --port 9555") >= 2)
        assert lines[1] == "stop"
        time.sleep(1.2)
        (ui / "factory_ui" / "server.py").write_text("x = 2\n")
        _wait(log, lambda ls: ls.count("start -B -m factory_ui --port 9555") >= 3)
        # A file that is not code changes nothing.
        time.sleep(1.2)
        (ui / "static" / "notes.txt").write_text("n\n")
        time.sleep(2.5)
        assert log.read_text().count("start ") == 3
    finally:
        os.killpg(proc.pid, signal.SIGINT)
        _, err = proc.communicate(timeout=15)
    assert proc.returncode == 0, err
    assert "--reload" not in log.read_text()
    assert log.read_text().splitlines()[-1] == "stop"


def test_reload_ends_when_the_first_start_fails(tmp_path: Path) -> None:
    ui = tmp_path / "ui"
    (ui / "factory_ui").mkdir(parents=True)
    (ui / "static").mkdir()
    shutil.copy(RUN_SH, ui / "run.sh")
    bindir = tmp_path / "bin"
    bindir.mkdir()
    (bindir / "python3").write_text("#!/bin/bash\necho busy >&2\nexit 1\n")
    (bindir / "python3").chmod(0o755)
    out = subprocess.run(
        ["/bin/bash", str(ui / "run.sh"), "--no-sandbox", "--reload"],
        env={"HOME": str(tmp_path), "PATH": f"{bindir}:/usr/bin:/bin", "TMPDIR": str(tmp_path)},
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert out.returncode == 1
    assert "busy" in out.stderr


def test_reload_retries_while_the_port_is_still_busy(tmp_path: Path) -> None:
    ui = tmp_path / "ui"
    (ui / "factory_ui").mkdir(parents=True)
    (ui / "static").mkdir()
    shutil.copy(RUN_SH, ui / "run.sh")
    (ui / "static" / "app.js").write_text("a\n")
    bindir = tmp_path / "bin"
    bindir.mkdir()
    (bindir / "python3").write_text(SHIM)
    (bindir / "python3").chmod(0o755)
    log, fail = tmp_path / "shim.log", tmp_path / "fail"
    env = {
        "HOME": str(tmp_path),
        "PATH": f"{bindir}:/usr/bin:/bin",
        "SHIM_LOG": str(log),
        "SHIM_FAIL": str(fail),
        "TMPDIR": str(tmp_path),
    }
    proc = subprocess.Popen(
        ["/bin/bash", str(ui / "run.sh"), "--no-sandbox", "--reload"],
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        start_new_session=True,
    )
    try:
        _wait(log, lambda ls: ls == ["start -B -m factory_ui"])
        fail.write_text("2\n")
        time.sleep(1.2)
        (ui / "static" / "app.js").write_text("b\n")
        lines = _wait(log, lambda ls: ls.count("start -B -m factory_ui") >= 2)
        assert lines == [
            "start -B -m factory_ui",
            "stop",
            "fail",
            "fail",
            "start -B -m factory_ui",
        ]
    finally:
        os.killpg(proc.pid, signal.SIGINT)
        _, err = proc.communicate(timeout=15)
    assert proc.returncode == 0, err
    assert "retrying every second" in err
    # The marker file is gone.
    assert not list(tmp_path.glob("factory-ui-reload.*"))
