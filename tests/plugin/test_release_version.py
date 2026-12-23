import json
import runpy
import subprocess
import sys
from pathlib import Path

import pytest

CHECK = Path(__file__).resolve().parents[2] / ".circleci/check-release-version.py"
PROFILE = CHECK.parents[1] / "payload/factory/repos/swe-factory.json"


def test_shipped_paths_trigger_plugin_and_version_lanes():
    lanes = json.loads(PROFILE.read_text())["related_tests"]["lanes"]
    shipped = runpy.run_path(str(CHECK))["SHIPPED"]
    for lane in lanes:
        if lane["name"] in ("plugin", "version-bump"):
            assert set(shipped) <= set(lane["paths"])


def test_profile_deselections_still_name_collected_tests():
    lane = next(lane for lane in json.loads(PROFILE.read_text())["related_tests"]["lanes"]
                if lane["name"] == "plugin")
    excluded = [arg.split("=", 1)[1] for arg in lane["argv"] if arg.startswith("--deselect=")]
    collected = subprocess.check_output(
        [sys.executable, "-m", "pytest", "--collect-only", "-q", "-p", "no:cacheprovider",
         "tests/plugin/test_sync.py"], cwd=CHECK.parents[1], text=True, timeout=60,
    )
    nodes = {line.split("[", 1)[0] for line in collected.splitlines()}
    assert not set(excluded) - nodes


@pytest.mark.parametrize(("old", "new", "shipped", "expected"), [
    ("0.2.20", "0.2.20", False, 0),
    ("0.2.20", "0.2.20", True, 1),
    ("0.2.20", "0.2.19", True, 1),
    ("0.2.20", "0.2.20+rebuild", True, 1),
    ("0.2.20", "0.2.20-rc.1", True, 1),
    ("0.2.20", "0.2.21", True, 0),
    ("0.2.20-rc.2", "0.2.20-rc.10", True, 0),
])
def test_release_check(tmp_path, old, new, shipped, expected):
    def git(*args):
        subprocess.run(["git", *args], cwd=tmp_path, check=True, capture_output=True)

    git("init", "-q")
    manifest = tmp_path / ".claude-plugin/plugin.json"
    manifest.parent.mkdir()
    manifest.write_text(json.dumps({"version": old}))
    git("add", ".")
    git("-c", "user.name=Tests", "-c", "user.email=tests@example.invalid", "commit", "-qm", "base")
    git("update-ref", "refs/remotes/origin/main", "HEAD")

    manifest.write_text(json.dumps({"version": new}))
    (tmp_path / ("payload.lock.json" if shipped else "README.md")).write_text("updated")
    local = subprocess.run([sys.executable, "-I", str(CHECK), "--worktree", "origin/main"],
                           cwd=tmp_path, capture_output=True)
    assert local.returncode == expected, local.stderr.decode()
    git("add", ".")
    git("-c", "user.name=Tests", "-c", "user.email=tests@example.invalid", "commit", "-qm", "update")

    result = subprocess.run([sys.executable, "-I", str(CHECK), "HEAD^"], cwd=tmp_path, capture_output=True)
    assert result.returncode == expected, result.stderr.decode()
    if expected:
        assert result.stderr.decode().strip() == f"Shipped plugin changes require a version newer than {old}. Found {new}."
