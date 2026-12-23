"""GOO-866: with the swe-factory plugin disabled its hooks (the guards and
gates) are off, but the helper it installed under ~/.claude still runs. The
helper refuses its state-changing commands from such a session, and
`doctor` says so. A setting that is missing or unreadable never refuses."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
HELPER = REPO / "payload" / "factory" / "bin" / "factory"
REFUSED = "the swe-factory plugin is disabled"
JOB = "2026-01-01-some-job"


def helper(home: Path, *argv: str, cwd: Path | None = None, env_extra: dict | None = None):
    # stdin is not a terminal and no Claude/Codex variable leaks in from the
    # test runner: an agent's call, never the owner's.
    env = {"PATH": "/usr/bin:/bin", "HOME": str(home), "PYTHONDONTWRITEBYTECODE": "1",
           **(env_extra or {})}
    return subprocess.run([sys.executable, "-I", str(HELPER), *argv], cwd=str(cwd or home), env=env,
                          capture_output=True, text=True, timeout=120, stdin=subprocess.DEVNULL)


def settings(home: Path, value) -> None:
    (home / ".claude").mkdir(parents=True, exist_ok=True)
    text = value if isinstance(value, str) else json.dumps(
        {"enabledPlugins": {"swe-factory@swe-factory": value, "other@x": True}})
    (home / ".claude" / "settings.json").write_text(text)


@pytest.mark.parametrize("argv", [["set", JOB, "phase=build"], ["commit", JOB], ["push", JOB],
                                  ["pr-create", JOB], ["pr-comment", "12", "x"], ["init", "do a thing"],
                                  ["answers", JOB]])
def test_write_commands_refuse_while_the_plugin_is_disabled(tmp_path: Path, argv) -> None:
    home = tmp_path / "home"
    settings(home, False)
    res = helper(home, *argv)
    assert res.returncode == 2 and REFUSED in res.stderr, (res.returncode, res.stderr)
    assert not (home / ".claude" / "factory").exists()


@pytest.mark.parametrize("value", [True, "{not json", '{"enabledPlugins": {}}', None])
def test_unknown_or_enabled_never_refuses(tmp_path: Path, value) -> None:
    home = tmp_path / "home"
    home.mkdir()
    if value is not None:
        settings(home, value)
    res = helper(home, "set", JOB, "phase=build")
    assert REFUSED not in res.stderr
    assert res.returncode != 0  # no Linear key here: refused for that reason instead


@pytest.mark.parametrize("argv", [["list"], ["--read-only", "list"], ["doctor"], ["--help"],
                                  ["set", "--help"]])
def test_read_only_commands_still_run(tmp_path: Path, argv) -> None:
    home = tmp_path / "home"
    settings(home, False)
    res = helper(home, *argv)
    assert REFUSED not in res.stderr


def test_a_project_that_enables_it_is_not_refused(tmp_path: Path) -> None:
    home, project = tmp_path / "home", tmp_path / "project"
    settings(home, False)
    (project / ".claude").mkdir(parents=True)
    (project / ".claude" / "settings.local.json").write_text(
        json.dumps({"enabledPlugins": {"swe-factory@swe-factory": True}}))
    assert REFUSED not in helper(home, "set", JOB, "phase=build", cwd=project).stderr


def test_codex_session_reads_the_codex_config(tmp_path: Path) -> None:
    home = tmp_path / "home"
    settings(home, True)
    (home / ".codex").mkdir()
    (home / ".codex" / "config.toml").write_text(
        '[plugins."swe-factory@swe-factory"]\nenabled = false  # off\n')
    res = helper(home, "set", JOB, "phase=build", env_extra={"CODEX_THREAD_ID": "t-1"})
    assert res.returncode == 2 and "disabled in Codex" in res.stderr
    assert REFUSED not in helper(home, "set", JOB, "phase=build").stderr  # Claude Code: enabled


def test_doctor_reports_the_plugin_state(tmp_path: Path) -> None:
    home = tmp_path / "home"
    settings(home, False)
    out = json.loads(helper(home, "doctor").stdout)
    assert out["plugin"]["claude"] == "disabled" and "disabled in Claude Code" in out["plugin"]["warning"]
    assert list(out)[-2:] == ["plugin", "parallel"]
    settings(home, True)
    out = json.loads(helper(home, "doctor").stdout)
    assert out["plugin"] == {"claude": "enabled", "codex": "not listed"}
    os.remove(home / ".claude" / "settings.json")
    out = json.loads(helper(home, "doctor").stdout)
    assert out["plugin"]["claude"] == "not listed" and "not enabled" in out["plugin"]["warning"]
