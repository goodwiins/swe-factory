"""Shared pytest settings for the factory tests."""
import os
import sys
from pathlib import Path

import pytest

# Fix round 1 of the final review: an earlier step's tests left files in the
# live ~/.claude/factory/verify-private (a test that named no folder of its
# own used the helper's defaults). Every non-live test now starts with the
# helper's job and verify folders under pytest's own tmp folder, and a test
# whose folders still resolve under the real factory folder fails before its
# body runs, and again after it if the body pointed them back.
REAL_FACTORY = os.path.realpath(os.path.expanduser("~/.claude/factory"))
GUARDED = ("VERIFY_DIR", "VERIFY_PRIV", "JOBS")
DEFAULTS = {"JOBS": "jobs", "VERIFY_DIR": "verify", "VERIFY_PRIV": "verify-private",
            "VERIFY_MODE_FILE": "verify.mode", "VERIFY_BACKTEST": "verify-backtest.jsonl",
            "VERIFY_TIKTOKEN_CACHE": "cache/tiktoken", "VENVS": "venvs"}


def pytest_configure(config):
    # Tests that run real pytest, sandbox-exec, processes or git worktrees;
    # they skip unless FACTORY_LIVE=1 (verifier build steps).
    config.addinivalue_line("markers", "live: real processes, sandbox or worktrees; needs FACTORY_LIVE=1")


def under_real_factory(p) -> bool:
    r = os.path.realpath(os.path.expanduser(str(p)))
    return r == REAL_FACTORY or r.startswith(REAL_FACTORY + os.sep)


def live_paths(mod) -> list:
    """The guarded folders of the helper module `mod` that resolve under the
    real factory folder."""
    return [f"{n}={getattr(mod, n)}" for n in GUARDED
            if hasattr(mod, n) and under_real_factory(getattr(mod, n))]


def _helper():
    """The helper module the tests load (test_factory.F; load_module does not
    register it in sys.modules)."""
    tf = sys.modules.get("test_factory")
    return getattr(tf, "F", None) if tf is not None else sys.modules.get("factory_helper")


@pytest.fixture(autouse=True)
def _factory_paths_off_the_live_home(request, tmp_path_factory):
    """Autouse, set up before every other fixture of a test: a non-live test
    that names no folder of its own gets scratch ones. Set directly, not
    through monkeypatch, so a test's own `monkeypatch.undo()` comes back to
    these and never to the live folders; restored after the test."""
    mod = _helper()
    if mod is None or request.node.get_closest_marker("live") is not None:
        yield
        return
    # Only what still points at the live folders: a plugin or an earlier
    # fixture that already moved a path (test_verify_s3's forced mode) keeps it.
    saved = {n: getattr(mod, n) for n in DEFAULTS
             if hasattr(mod, n) and under_real_factory(getattr(mod, n))}
    root = Path(tmp_path_factory.mktemp("factory-guard")) if saved else None
    for n in saved:
        setattr(mod, n, root / DEFAULTS[n])
    try:
        yield
    finally:
        for n, v in saved.items():
            setattr(mod, n, v)


@pytest.hookimpl(wrapper=True)
def pytest_runtest_call(item):
    mod = _helper()
    guard = mod is not None and item.get_closest_marker("live") is None
    if guard and live_paths(mod):
        pytest.fail("a non-live test points the helper at the live ~/.claude/factory: "
                    + ", ".join(live_paths(mod)), pytrace=False)
    try:
        return (yield)
    finally:
        if guard and live_paths(mod):
            pytest.fail("a non-live test pointed the helper at the live ~/.claude/factory: "
                        + ", ".join(live_paths(mod)), pytrace=False)
