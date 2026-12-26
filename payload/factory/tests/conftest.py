"""Shared pytest settings for the factory tests."""
import os
import sys
import types
from pathlib import Path

import pytest

# Fix round 1 of the final review: an earlier step's tests left files in the
# live ~/.claude/factory/verify-private (a test that named no folder of its
# own used the helper's defaults). Every non-live test now starts with the
# helper's job and verify folders under pytest's own tmp folder, and a test
# whose folders still resolve under the real factory folder fails before its
# body runs, and again after it if the body pointed them back.
REAL_FACTORY = os.path.realpath(os.path.expanduser("~/.claude/factory"))
# Parallel jobs step 1: the mode file, the log and the two lock files are
# computed at import too, so a test that skips the jobs fixture would write
# the live ones; they are moved and guarded like the verify folders.
GUARDED = ("VERIFY_DIR", "VERIFY_PRIV", "JOBS", "PAR_MODE_FILE", "PAR_LOG", "PAR_LOCK", "PAR_GIT_LOCK",
           "CI_STALE_MODE_FILE", "CI_STALE_LOG")
DEFAULTS = {"JOBS": "jobs", "VERIFY_DIR": "verify", "VERIFY_PRIV": "verify-private",
            "VERIFY_MODE_FILE": "verify.mode", "VERIFY_BACKTEST": "verify-backtest.jsonl",
            "VERIFY_TIKTOKEN_CACHE": "cache/tiktoken", "VENVS": "venvs",
            "PAR_MODE_FILE": "parallel.mode", "PAR_LOG": "parallel-log.jsonl",
            "PAR_LOCK": "parallel.lock", "PAR_GIT_LOCK": "git.lock",
            # Step 5: the ci-stale mode file and its log (design review D-d).
            "CI_STALE_MODE_FILE": "ci-stale.mode", "CI_STALE_LOG": "ci-stale-log.jsonl"}

# Fix round 1 of the parallel-install review: gh-guard, linear-guard and the
# owner-chat hook compute LOG from the real home at import
# (~/.claude/factory/logs/...). A test that ran a guard's main() in-process
# without its own patch appended rows to the live log. load_module does not
# register those modules in sys.modules, so they are found through the
# globals of the loaded test modules: every module held there whose LOG
# resolves under the real ~/.claude starts each test with LOG under pytest's
# tmp folder, and a test that points one back fails.
TESTS_DIR = os.path.dirname(os.path.abspath(__file__))
REAL_CLAUDE = os.path.realpath(os.path.expanduser("~/.claude"))


def under_real_claude(p) -> bool:
    try:
        r = os.path.realpath(os.path.expanduser(os.fspath(p)))
    except TypeError:
        return False
    return r == REAL_CLAUDE or r.startswith(REAL_CLAUDE + os.sep)


def log_modules() -> list:
    """Every module with a LOG that a loaded test module (a file in this
    folder) holds in its globals, each once."""
    seen = {}
    for m in list(sys.modules.values()):
        f = getattr(m, "__file__", None)
        if not f or os.path.dirname(os.path.abspath(f)) != TESTS_DIR:
            continue
        for v in list(vars(m).values()):
            if isinstance(v, types.ModuleType) and id(v) not in seen and hasattr(v, "LOG"):
                seen[id(v)] = v
    return list(seen.values())


def live_logs() -> list:
    return [f"{m.__name__}.LOG={m.LOG}" for m in log_modules() if under_real_claude(m.LOG)]


def pytest_configure(config):
    # Tests that run real pytest, sandbox-exec, processes or git worktrees;
    # they skip unless FACTORY_LIVE=1 (verifier build steps).
    config.addinivalue_line("markers", "live: real processes, sandbox or worktrees; needs FACTORY_LIVE=1")
    # GOO-1036: tests that bound time (CPU time against a speed unit, or
    # wall-clock for a deadline); a failure there may be load, so they can be
    # selected (-m timing) and rerun alone.
    config.addinivalue_line("markers", "timing: bounds time (CPU against a speed unit, or a "
                                       "wall-clock deadline); sensitive to machine load")


def pytest_addoption(parser):
    parser.addoption("--part", action="append", default=[], metavar="FILE=I[,I...]/N",
                     help="deal FILE's tests into N parts and run only these (.circleci/run-payload-shard.py)")


def pytest_collection_modifyitems(config, items):
    parts, seen, drop = {}, {}, []
    for text in config.getoption("--part"):
        name, _, part = text.partition("=")
        indexes, _, total = part.partition("/")
        parts[name] = {int(index) - 1 for index in indexes.split(",")}, int(total)
    for item in items:
        name = item.path.name
        if name in parts:
            indexes, total = parts[name]
            if seen.setdefault(name, 0) % total not in indexes:
                drop.append(item)
            seen[name] += 1
    if set(parts) - set(seen):
        raise pytest.UsageError(f"--part names files with no tests here: {sorted(set(parts) - set(seen))}")
    if drop:
        config.hook.pytest_deselected(items=drop)
        dropped = set(drop)
        items[:] = [item for item in items if item not in dropped]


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



def owner_modules() -> list:
    """Every loaded helper (a module with OWNER_SUDO) that a test module
    holds in its globals, and _helper(), each once."""
    seen, found = {}, [_helper()]
    for t in list(sys.modules.values()):
        f = getattr(t, "__file__", None)
        if f and os.path.dirname(os.path.abspath(f)) == TESTS_DIR:
            found += list(vars(t).values())
    for m in found:
        if isinstance(m, types.ModuleType) and hasattr(m, "OWNER_SUDO"):
            seen.setdefault(id(m), m)
    return list(seen.values())


@pytest.fixture(autouse=True)
def _no_real_owner_authentication():
    """Autouse (GOO-907): the helper's is_owner asks sudo for the owner's
    password. No test runs sudo: in every loaded helper, every test starts
    with no sudo to run, so the authentication refuses, and a test that
    needs the owner stubs it (as_owner). Set directly, like the folders
    above; restored after."""
    saved = [(m, m.OWNER_SUDO) for m in owner_modules()]
    for m, _ in saved:
        m.OWNER_SUDO = "/nonexistent/sudo-in-tests"
    try:
        yield
    finally:
        for m, real in saved:
            m.OWNER_SUDO = real


@pytest.fixture(autouse=True)
def _guard_logs_off_the_live_home(tmp_path_factory):
    """Autouse, every test (live ones too): each guard LOG that still points
    under the real ~/.claude gets a scratch file. Set directly, like the
    helper's folders above, so a test's own monkeypatch comes back to it;
    restored after the test."""
    saved = [(m, m.LOG) for m in log_modules() if under_real_claude(m.LOG)]
    root = Path(tmp_path_factory.mktemp("guard-logs")) if saved else None
    for i, (m, old) in enumerate(saved):
        m.LOG = root / str(i) / os.path.basename(os.fspath(old))
    try:
        yield
    finally:
        for m, old in saved:
            m.LOG = old

@pytest.hookimpl(wrapper=True)
def pytest_runtest_call(item):
    mod = _helper()
    guard = mod is not None and item.get_closest_marker("live") is None
    if guard and live_paths(mod):
        pytest.fail("a non-live test points the helper at the live ~/.claude/factory: "
                    + ", ".join(live_paths(mod)), pytrace=False)
    if live_logs():
        pytest.fail("a test points a guard log at the live ~/.claude: " + ", ".join(live_logs()),
                    pytrace=False)
    try:
        return (yield)
    finally:
        if guard and live_paths(mod):
            pytest.fail("a non-live test pointed the helper at the live ~/.claude/factory: "
                        + ", ".join(live_paths(mod)), pytrace=False)
        if live_logs():
            pytest.fail("a test pointed a guard log at the live ~/.claude: " + ", ".join(live_logs()),
                        pytrace=False)
