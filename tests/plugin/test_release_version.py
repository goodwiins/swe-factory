import json
import subprocess
import sys
from pathlib import Path

import pytest

CHECK = Path(__file__).resolve().parents[2] / ".circleci/check-release-version.py"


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

    manifest.write_text(json.dumps({"version": new}))
    (tmp_path / ("payload.lock.json" if shipped else "README.md")).write_text("updated")
    git("add", ".")
    git("-c", "user.name=Tests", "-c", "user.email=tests@example.invalid", "commit", "-qm", "update")

    result = subprocess.run([sys.executable, "-I", str(CHECK), "HEAD^"], cwd=tmp_path, capture_output=True)
    assert result.returncode == expected, result.stderr.decode()
    if expected:
        assert result.stderr.decode().strip() == f"Shipped plugin changes require a version newer than {old}. Found {new}."
