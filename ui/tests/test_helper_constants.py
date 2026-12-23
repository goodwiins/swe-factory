"""GOO-886: the UI reads the helper's JSON and keeps no copy of its
constants.

The contract tests run this repository's real helper (`--read-only
constants`, and `--read-only list --json` offline, with no Linear key) with
HOME set to a temporary folder; they are skipped where the UI is not beside
the helper's source (an installed copy).
"""

from __future__ import annotations

import ast
import hashlib
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from conftest import ACTIVE, PKG_ROOT
from factory_ui import config, runner
from factory_ui.readers import constants, live, loads, profiles

REPO_HELPER = PKG_ROOT.parent / "payload" / "factory" / "bin" / "factory"
UI_PY = sorted((PKG_ROOT / "factory_ui").rglob("*.py"))
UI_JS = sorted((PKG_ROOT / "static").glob("*.js"))
# The helper's names for what the UI once copied, and the lease_state values.
HELPER_NAMES = ("LIMITS", "VERIFY_DENY_PORTS", "USAGE_TRUST", "USAGE_MAX_AGE", "LEASE_STATES")
# Ports the helper protects (a sample of VERIFY_DENY_PORTS, and the ends of
# its job and verify port ranges): none may be a literal in the UI's code.
HELPER_PORTS = {3000, 3010, 4100, 4699, 4700, 4899, 5432, 5433, 6333, 6334, 6379, 7474, 7687,
                8000, 8010, 8888, 11434, 54321, 54324}


def test_the_ui_holds_no_copy_of_the_helpers_constants() -> None:
    for name in HELPER_NAMES:
        assert not hasattr(config, name), name
    assert UI_PY and UI_JS
    for path in UI_PY + UI_JS:
        text = path.read_text()
        for name in HELPER_NAMES:
            assert not re.search(rf"\b{name}\b", text), f"{name} in {path.name}"
        # The budget windows are the keys of the helper's limits.
        for window in ("five_hour", "seven_day"):
            assert window not in text, f"{window} in {path.name}"
    for path in UI_PY:
        for node in ast.walk(ast.parse(path.read_text(), filename=str(path))):
            if isinstance(node, ast.Constant) and type(node.value) is int:
                assert node.value not in HELPER_PORTS, f"port {node.value} in {path.name}"
            if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)):
                # The default budget limits (75 and 85) and reading ages.
                assert node.value not in (75, 85, 1800, 21600), f"{node.value} in {path.name}"
    for path in UI_JS:
        for port in HELPER_PORTS:
            assert not re.search(rf"\b{port}\b", path.read_text()), f"port {port} in {path.name}"


@pytest.fixture
def real_factory(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A factory folder under a temporary HOME whose bin/factory is this
    repository's helper."""
    if not REPO_HELPER.is_file():
        pytest.skip("the helper's source is not beside the UI")
    home = tmp_path / "home"
    root = home / ".claude" / "factory"
    bin_ = root / "bin"
    bin_.mkdir(parents=True)
    shutil.copy2(REPO_HELPER, bin_ / "factory")
    shutil.copytree(REPO_HELPER.parent / "helper", bin_ / "helper")
    # The installed helper checks the sync record even for read-only calls.
    files = {p.relative_to(home).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
             for p in [bin_ / "factory", *(bin_ / "helper").glob("*.py")]}
    (root / ".plugin-sync.json").write_text(json.dumps({"files": files}))
    monkeypatch.setenv("HOME", str(home))
    return root


def test_the_real_helpers_constants_give_every_rule(real_factory: Path) -> None:
    res = runner.run("constants", real_factory)
    assert res["status"] == "answer", res
    rules = constants.read(res["data"])
    assert all(v is not None for v in rules.values()), rules
    assert set(rules["budget_limits"]) and rules["usage_trust_s"] > rules["usage_max_age_s"]
    lo, hi = rules["job_ports"]
    vlo, vhi = rules["verify_ports"]
    for port in (*rules["verify_deny_ports"], lo, hi, vlo, vhi):
        if 1024 <= port <= 49151:
            assert config.port_refusal(port, rules), port
    assert config.port_refusal(config.DEFAULT_PORT, rules) is None


@pytest.mark.parametrize("issue", [None, "GOO-234"])
def test_the_real_helpers_list_json_reads_as_rows(real_factory: Path, issue: str | None) -> None:
    folder = real_factory / "jobs" / ACTIVE
    folder.mkdir(parents=True)
    cache = {"id": ACTIVE, "phase": "review", "round": 1, "pr": 12, "home": "mac-a",
             "lease": None, "linear": issue}
    (folder / "job.json").write_text(json.dumps({"id": ACTIVE, "cache": cache, "cache_at": 1}))
    # No Linear key under this HOME: the helper prints this Mac's cache,
    # offline (exit 4), which the UI does not take as the live list.
    res = runner.run("list", real_factory)
    assert (res["status"], res["exit"]) == ("error", 4), res
    assert res["error"].startswith("offline: "), res
    # The same output read by the live reader: the documented shape.
    env = {"HOME": str(real_factory.parent.parent), "PATH": "/usr/bin:/bin"}
    out = subprocess.run(
        [str(real_factory / "bin" / "factory"), "--read-only", "list", "--json"],
        capture_output=True, text=True, env=env, timeout=60, check=False,
    )
    assert out.returncode == 4, out.stderr
    data = loads(out.stdout)
    assert live.offline_reason(data) == res["error"]
    assert live.parse_list(data) == {
        "rows": [
            {"id": ACTIVE, "phase": "review", "round": 1, "pr": 12, "home": "mac-a",
             "lease_state": None, "owner_status": None, "linear": issue},
        ],
        "skipped": 0,
    }


def test_the_builtin_nous_repo_is_the_helpers(real_factory: Path) -> None:
    """GOO-899: the UI's DEFAULT_GH_REPO, NOUS's repo when there is no
    nous.json, is the `gh_repo` of the helper's built-in NOUS profile: the
    real helper, copied with its parts into a folder with no repos/, prints
    it (`--read-only profile --repo nous`)."""
    home = real_factory.parent.parent
    assert not (real_factory / "repos").exists()
    out = subprocess.run(
        [sys.executable, "-I", str(real_factory / "bin/factory"), "--read-only", "profile", "--repo", "nous"],
        capture_output=True, text=True, env={"HOME": str(home), "PATH": "/usr/bin:/bin"},
        timeout=60, check=False,
    )
    assert out.returncode == 0, out.stderr
    assert loads(out.stdout)["gh_repo"] == profiles.DEFAULT_GH_REPO
