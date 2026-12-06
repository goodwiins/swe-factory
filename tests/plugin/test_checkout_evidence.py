import json
import subprocess
import sys
from pathlib import Path

import pytest

CHECK = Path(__file__).resolve().parents[2] / ".circleci" / "checkout-evidence.py"


@pytest.fixture
def checkout(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()

    def git(*args):
        return subprocess.check_output(
            ["git", "-c", "core.hooksPath=/dev/null", "-c", "commit.gpgsign=false",
             "-c", "user.name=Test", "-c", "user.email=test@example.invalid", *args],
            cwd=repo, text=True, stderr=subprocess.PIPE,
        ).strip()

    def commit(path):
        target = repo / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("fixture\n", encoding="utf-8")
        git("add", path)
        git("commit", "-m", path)
        return git("rev-parse", "HEAD")

    git("init", "-b", "main")
    commit("base")
    return repo, git, commit


def evidence(repo, base, output):
    return subprocess.run([
        sys.executable, "-I", str(CHECK), "--repository", "example/factory",
        "--base", base, "--workflow-id", "fixture-workflow", "--output", str(output),
    ], cwd=repo, capture_output=True, text=True)


@pytest.mark.parametrize(("path", "macos"), [
    ("README.md", False),
    ("ui/run.sh", True),
    ("payload/factory/bin/factory", True),
    (".circleci/checkout-evidence.py", True),
])
def test_evidence_identifies_the_tested_tree(checkout, tmp_path, path, macos):
    repo, git, commit = checkout
    base = git("rev-parse", "main")
    git("switch", "-c", "topic")
    head = commit(path)
    output = tmp_path / "evidence.json"

    result = evidence(repo, base, output)

    assert result.returncode == 0, result.stderr
    assert json.loads(output.read_text()) == {
        "schema": 1, "repository": "example/factory", "head_sha": head,
        "tree_sha": git("rev-parse", "HEAD^{tree}"), "base_ref": "main",
        "base_sha": base, "workflow_id": "fixture-workflow", "macos_required": macos,
    }


def test_an_advanced_base_requires_a_new_checkout(checkout, tmp_path):
    repo, git, commit = checkout
    git("switch", "-c", "topic")
    commit("topic")
    git("switch", "main")
    base = commit("main-update")
    git("switch", "topic")
    output = tmp_path / "evidence.json"

    stale = evidence(repo, base, output)
    assert stale.returncode == 1
    assert "does not contain main" in stale.stderr
    assert not output.exists()

    git("rebase", "main")
    fresh = evidence(repo, base, output)
    assert fresh.returncode == 0, fresh.stderr
    assert json.loads(output.read_text())["base_sha"] == base
