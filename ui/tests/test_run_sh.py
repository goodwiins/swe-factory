"""run.sh: argument handling and the sandbox-exec profile it builds."""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest

RUN_SH = Path(__file__).resolve().parent.parent / "run.sh"
SANDBOX = Path("/usr/bin/sandbox-exec")

# Stands in for python3: reports its arguments and what it reads on stdin,
# then tries one write inside the denied folders and one outside them.
SHIM = """#!/bin/bash
echo "args: $*"
echo "stdin: $(head -c 64)"
if echo x > "$HOME/.claude/probe" 2>/dev/null; then echo claude-write: ok; else echo claude-write: denied; fi
if echo x > "$HOME/.config/probe" 2>/dev/null; then echo config-write: ok; else echo config-write: denied; fi
if echo x > "$HOME/other/probe" 2>/dev/null; then echo other-write: ok; else echo other-write: denied; fi
"""


TYPED = "typed-in-the-terminal\n"


def _nested_sandbox_refused() -> bool:
    """macOS refuses sandbox_apply inside a sandbox whose profile has a deny
    rule (exit 71), as when the suite itself runs under sandbox-exec."""
    probe = subprocess.run(
        [str(SANDBOX), "-p", "(version 1)(allow default)", "/usr/bin/true"],
        capture_output=True,
        text=True,
        check=False,
    )
    return probe.returncode == 71 and "Operation not permitted" in probe.stderr


def _home(tmp_path: Path) -> Path:
    home = tmp_path.resolve() / "home"
    for d in (".claude", ".config", "other"):
        (home / d).mkdir(parents=True, exist_ok=True)
    return home


def _run(
    tmp_path: Path, *args: str, home: Path | None = None, extra_env: dict[str, str] | None = None
) -> str:
    home = home or _home(tmp_path)
    bindir = tmp_path / "bin"
    bindir.mkdir(exist_ok=True)
    shim = bindir / "python3"
    shim.write_text(SHIM)
    shim.chmod(0o755)
    env = {"HOME": str(home), "PATH": f"{bindir}:/usr/bin:/bin", **(extra_env or {})}
    out = subprocess.run(
        ["/bin/bash", str(RUN_SH), *args],
        capture_output=True,
        text=True,
        env=env,
        # What the owner would type in the terminal that started run.sh.
        input=TYPED,
        timeout=60,
        check=False,
    )
    assert out.returncode == 0, out.stderr
    return out.stdout


needs_sandbox = pytest.mark.skipif(
    not SANDBOX.exists(), reason="sandbox-exec is macOS only"
)


@pytest.fixture
def sandbox_ok() -> None:
    if _nested_sandbox_refused():
        pytest.skip("already inside a sandbox: macOS refuses a nested one")


@needs_sandbox
def test_sandbox_denies_writes_under_claude_and_config(
    tmp_path: Path, sandbox_ok: None
) -> None:
    out = _run(tmp_path, "--port", "9420")
    assert "args: -B -m factory_ui --port 9420" in out
    assert "claude-write: denied" in out
    assert "config-write: denied" in out
    assert "other-write: ok" in out
    assert "stdin: \n" in out


@needs_sandbox
def test_sandbox_denies_through_a_symlinked_claude_dir(
    tmp_path: Path, sandbox_ok: None
) -> None:
    home = _home(tmp_path)
    (home / ".claude").rmdir()
    elsewhere = tmp_path.resolve() / "dotfiles-claude"
    elsewhere.mkdir()
    (home / ".claude").symlink_to(elsewhere)
    out = _run(tmp_path, home=home)
    assert "claude-write: denied" in out
    assert "config-write: denied" in out


@needs_sandbox
def test_sandbox_denies_when_home_is_reached_through_a_symlink(
    tmp_path: Path, sandbox_ok: None
) -> None:
    real = _home(tmp_path)
    link = tmp_path.resolve() / "home-link"
    link.symlink_to(real)
    out = _run(tmp_path, home=link)
    assert "claude-write: denied" in out
    assert "config-write: denied" in out
    assert "other-write: ok" in out


def test_dangling_symlink_refuses_to_start(tmp_path: Path) -> None:
    home = _home(tmp_path)
    (home / ".claude").rmdir()
    (home / ".claude").symlink_to(tmp_path / "gone")
    out = subprocess.run(
        ["/bin/bash", str(RUN_SH)],
        capture_output=True,
        text=True,
        env={"HOME": str(home), "PATH": "/usr/bin:/bin"},
        timeout=60,
        check=False,
    )
    assert out.returncode != 0
    assert "dangling symlink" in out.stderr


def test_no_sandbox_runs_the_server_directly(tmp_path: Path) -> None:
    out = _run(tmp_path, "--no-sandbox")
    assert "args: -B -m factory_ui" in out
    assert "--no-sandbox" not in out
    assert "claude-write: ok" in out


def test_the_server_reads_nothing_from_the_terminal(tmp_path: Path) -> None:
    """GOO-828: run.sh gives the server /dev/null on stdin, so nothing the
    server starts can read what the owner types in that terminal."""
    out = _run(tmp_path, "--no-sandbox")
    assert "stdin: \n" in out
    assert TYPED.strip() not in out


def test_the_reloaded_server_reads_nothing_from_the_terminal(tmp_path: Path) -> None:
    """GOO-828: under --reload the server runs as a background child, also
    with /dev/null on stdin. Bash gives a background job /dev/null by itself
    only while job control is off, so BASH_ENV turns it on (set -m): the
    test then fails if run.sh's own redirect is removed. The stub server
    exits at once, and run.sh ends after a first start that ends."""
    rc = tmp_path / "job-control.sh"
    rc.write_text("set -m\n")
    out = _run(tmp_path, "--no-sandbox", "--reload", extra_env={"BASH_ENV": str(rc)})
    assert "args: -B -m factory_ui" in out
    assert "stdin: \n" in out
    assert TYPED.strip() not in out


def test_run_sh_is_valid_bash() -> None:
    assert shutil.which("bash")
    subprocess.run(["bash", "-n", str(RUN_SH)], check=True)
    assert os.access(RUN_SH, os.X_OK)
