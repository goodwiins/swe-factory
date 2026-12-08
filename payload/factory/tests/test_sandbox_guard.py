"""Close-out round (review parfinal-1, its incident): the process harnesses
`par_driver.py` and `proc_up.py` abort before any call unless herdr, claude,
gh and launchctl resolve inside the sandbox fake bin (sandbox_guard.py).

Every run here has PATH = <trap>:/usr/bin:/bin. The trap folder holds four
recording fakes that are not a fake bin (FACTORY_FAKE_BIN never names it and
it has no marker), so even a broken guard reaches only the trap, never a
real herdr, Claude, gh or launchctl. "Before any call" is read from the
trap's log and from the files the harness would have written.

Run: cd ~/.claude/factory/tests && uv run -q --no-project --with pytest python -m pytest -q
"""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

import sandbox_guard
from test_factory import BIN

TESTS = Path(__file__).resolve().parent
DRIVER = TESTS / "par_driver.py"
PROC_UP = TESTS / "proc_up.py"
# What --exec runs once past the guard: a herdr call and a file.
PROBE = ("import subprocess\nsubprocess.run(['herdr', 'workspace', 'list'])\n"
         "open(os.path.join(os.environ['PAR_ROOT'], 'ran'), 'w').write('x')\n")


def _trap(tmp_path: Path) -> Path:
    trap = tmp_path / "trap"
    trap.mkdir()
    for tool in sandbox_guard.TOOLS:
        p = trap / tool
        p.write_text(f"#!/bin/sh\necho \"{tool} $*\" >> {trap / 'trap.log'}\nexit 1\n")
        p.chmod(0o755)
    (trap / "trap.log").write_text("")
    return trap


def _env(trap: Path, fake=None, **extra) -> dict:
    keep = ("HOME", "TMPDIR", "LANG", "LC_ALL", "SYSTEMROOT")
    env = {k: v for k, v in os.environ.items() if k in keep}
    env.update(PATH=f"{trap}{os.pathsep}/usr/bin{os.pathsep}/bin", PYTHONDONTWRITEBYTECODE="1", **extra)
    if fake is not None:
        env = sandbox_guard.env_with(fake, env)
    return env


def _bad_fake_bins(tmp_path: Path, trap: Path) -> dict:
    """name -> FACTORY_FAKE_BIN value (None: unset) of each unsafe case."""
    no_herdr = tmp_path / "no-herdr"
    sandbox_guard.make_fake_bin(no_herdr)
    (no_herdr / "herdr").rename(tmp_path / "herdr.set-aside")
    no_marker = tmp_path / "no-marker"
    sandbox_guard.make_fake_bin(no_marker)
    (no_marker / sandbox_guard.MARKER).rename(tmp_path / "marker.set-aside")
    linked = tmp_path / "linked"
    sandbox_guard.make_fake_bin(linked)
    (linked / "gh").rename(tmp_path / "gh.set-aside")
    (linked / "gh").symlink_to(trap / "gh")
    return {"unset": None, "missing": tmp_path / "no-such-fakebin", "no-herdr": no_herdr,
            "no-marker": no_marker, "gh-links-out": linked}


def _run(argv, env, timeout=60):
    return subprocess.run([sys.executable, *map(str, argv)], cwd=str(TESTS), env=env, stdin=subprocess.DEVNULL,
                          capture_output=True, text=True, timeout=timeout)


def _aborted(r, who):
    assert r.returncode == sandbox_guard.GUARD_EXIT, (r.returncode, r.stdout, r.stderr)
    assert f"{who}: sandbox guard:" in r.stderr and "abort before any process run" in r.stderr, r.stderr
    assert r.stdout == ""


@pytest.mark.parametrize("case", ["unset", "missing", "no-herdr", "no-marker", "gh-links-out"])
def test_par_driver_aborts_before_any_call_without_the_fake_bin(tmp_path, case):
    trap = _trap(tmp_path)
    fake = _bad_fake_bins(tmp_path, trap)[case]
    root = tmp_path / "root"
    root.mkdir()
    env = _env(trap, PAR_ROOT=str(root))
    if fake is not None:
        env = {**env, "PATH": f"{fake}{os.pathsep}{env['PATH']}", sandbox_guard.ENV: str(fake)}
    r = _run([DRIVER, "--exec", PROBE], env)
    _aborted(r, "par_driver")
    assert (trap / "trap.log").read_text() == ""
    assert list(root.iterdir()) == []


def test_par_driver_runs_with_the_fake_bin(tmp_path):
    """The control: with the fake bin first, the same probe runs, and its
    herdr call reaches the fake, not the trap."""
    trap = _trap(tmp_path)
    fake = sandbox_guard.make_fake_bin(tmp_path / "fakebin")
    root = tmp_path / "root"
    root.mkdir()
    r = _run([DRIVER, "--exec", PROBE], _env(trap, fake, PAR_ROOT=str(root)))
    assert r.returncode == 0, r.stderr
    assert (root / "ran").exists() and (trap / "trap.log").read_text() == ""
    assert (fake / "calls.log").read_text() == "herdr workspace list\n"


@pytest.mark.parametrize("case", ["unset", "missing", "no-herdr", "no-marker", "gh-links-out"])
def test_proc_up_aborts_before_any_call_without_the_fake_bin(tmp_path, case):
    """The incident's shape: the watchdog harness copied without its fake
    bin. It exits 97 before it makes its output folder or runs factory-up."""
    trap = _trap(tmp_path)
    fake = _bad_fake_bins(tmp_path, trap)[case]
    env = _env(trap)
    if fake is not None:
        env[sandbox_guard.ENV] = str(fake)
    out = tmp_path / "out"
    r = _run([PROC_UP, BIN, out, "off.empty"], env)
    _aborted(r, "proc_up")
    assert (trap / "trap.log").read_text() == ""
    assert not out.exists()


def test_proc_up_runs_with_the_fake_bin(tmp_path):
    """The control: with the fake bin, one mode-off case of the watchdog
    differential runs as real processes (old and new factory-up, dry and
    real) and differs in nothing; nothing reaches the trap."""
    if not (BIN / "factory-up").exists() or not (TESTS / "reference" / "factory-up.pre-parallel").exists():
        pytest.skip("no factory-up beside the helper, or no reference/factory-up.pre-parallel")
    trap = _trap(tmp_path)
    fake = sandbox_guard.make_fake_bin(tmp_path / "fakebin")
    env = _env(trap)
    env[sandbox_guard.ENV] = str(fake)
    out = tmp_path / "out"
    r = _run([PROC_UP, BIN, out, "off.empty"], env, timeout=300)
    assert r.returncode == 0, (r.stdout, r.stderr)
    assert r.stdout.strip() == "2 cases, 0 with a difference"
    assert (trap / "trap.log").read_text() == ""
    calls = (fake / "calls.log").read_text().splitlines()
    assert calls and all(c.startswith("herdr ") for c in calls), calls


def test_problems_names_each_unsafe_tool(tmp_path):
    trap = _trap(tmp_path)
    fake = sandbox_guard.make_fake_bin(tmp_path / "fakebin")
    assert sandbox_guard.problems(_env(trap, fake)) == []
    assert sandbox_guard.problems(_env(trap)) == ["FACTORY_FAKE_BIN is not set"]
    env = {**_env(trap), sandbox_guard.ENV: str(fake)}       # named, but not first on PATH
    got = sandbox_guard.problems(env)
    assert len(got) == 4 and all(f"{t} resolves to {trap / t}" in g for t, g in zip(sandbox_guard.TOOLS, got))


def test_par_driver_guards_under_isolated_mode(tmp_path):
    """The helper differential runs `python -I par_driver.py`; under -I (3.11+
    leaves the script's folder off sys.path) the guard still loads: no fake
    bin aborts with 97 before any call, the fake bin runs the probe."""
    trap = _trap(tmp_path)
    root = tmp_path / "root"
    root.mkdir()
    r = _run(["-I", "-B", DRIVER, "--exec", PROBE], _env(trap, PAR_ROOT=str(root)))   # -B: -I ignores PYTHONDONTWRITEBYTECODE
    _aborted(r, "par_driver")
    assert (trap / "trap.log").read_text() == "" and list(root.iterdir()) == []
    fake = sandbox_guard.make_fake_bin(tmp_path / "fakebin")
    r = _run(["-I", "-B", DRIVER, "--exec", PROBE], _env(trap, fake, PAR_ROOT=str(root)))
    assert r.returncode == 0, r.stderr
    assert (root / "ran").exists() and (trap / "trap.log").read_text() == ""
