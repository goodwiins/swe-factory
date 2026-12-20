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


def artifacts(checkout, tmp_path, path="payload/factory/bin/factory"):
    repo, git, commit = checkout
    git("update-ref", "refs/remotes/origin/main", "HEAD")
    commit(path)
    linux = tmp_path / "checkout-evidence.json"
    mac = tmp_path / "macos-result.json"
    run = subprocess.run([
        sys.executable, "-I", str(CHECK), "--repository", "goodwiins/swe-factory",
        "--base", "origin/main", "--workflow-id", "linux-workflow",
        "--branch", "topic", "--job-number", "12", "--output", str(linux),
    ], cwd=repo, capture_output=True, text=True)
    assert run.returncode == 0, run.stderr
    result = json.loads(linux.read_text())
    del result["branch"], result["job_number"]
    result.update(workflow_id="local", suite="focused", result="passed")
    mac.write_text(json.dumps(result))
    return linux, mac


def verify(repo, *args):
    return subprocess.run([
        sys.executable, "-I", str(CHECK.with_name("check-macos-evidence.py")), *args,
    ], cwd=repo, capture_output=True, text=True)


def test_required_result_and_suite(checkout, tmp_path):
    repo, git, _ = checkout
    linux, mac = artifacts(checkout, tmp_path)
    assert verify(repo, linux).returncode == 1
    assert verify(repo, linux, mac).returncode == 0
    assert verify(repo, linux, mac, "--full").returncode == 1
    mac.write_text(json.dumps(dict(json.loads(mac.read_text()), suite="full")))
    assert verify(repo, linux, mac, "--full").returncode == 0
    # On main itself the producer and runner use the first parent as base.
    git("update-ref", "refs/remotes/origin/main", "HEAD")
    assert verify(repo, linux, mac).returncode == 0


def test_docs_only_needs_no_result_unless_full_requested(checkout, tmp_path):
    repo, _, _ = checkout
    linux, mac = artifacts(checkout, tmp_path, "docs/ci.md")
    mac.unlink()
    assert verify(repo, linux).returncode == 0
    assert verify(repo, linux, "--full").returncode == 1
    assert verify(repo, linux, mac).returncode == 1


@pytest.mark.parametrize(("field", "bad"), [
    ("head_sha", "1" * 40), ("base_sha", "2" * 40), ("tree_sha", "3" * 40),
    ("base_ref", "dev"), ("repository", "another/factory"), ("schema", True),
    ("workflow_id", ""), ("macos_required", 1), ("suite", "smoke"), ("result", "failed"),
])
def test_wrong_macos_result(checkout, tmp_path, field, bad):
    repo, _, _ = checkout
    linux, mac = artifacts(checkout, tmp_path)
    result = json.loads(mac.read_text())
    result[field] = bad
    mac.write_text(json.dumps(result))
    run = verify(repo, linux, mac)
    assert run.returncode == 1 and field in run.stderr


def test_checkout_evidence_must_match_git(checkout, tmp_path):
    repo, _, commit = checkout
    linux, mac = artifacts(checkout, tmp_path)
    record = json.loads(linux.read_text())
    for bad in (False, 0, "true", None):
        linux.write_text(json.dumps(dict(record, macos_required=bad)))
        run = verify(repo, linux)
        assert run.returncode == 1 and "macos_required" in run.stderr
    linux.write_text(json.dumps(record))
    commit("README.md")
    assert verify(repo, linux, mac).returncode == 1


def test_macos_checkout_cannot_replace_circleci_artifact(checkout, tmp_path):
    repo, _, _ = checkout
    linux, mac = artifacts(checkout, tmp_path)
    record = json.loads(mac.read_text())
    del record["suite"], record["result"]
    linux.write_text(json.dumps(record))
    assert verify(repo, linux, mac).returncode == 1


def test_base_advanced_after_both_runs(checkout, tmp_path):
    repo, git, commit = checkout
    linux, mac = artifacts(checkout, tmp_path)
    git("switch", "-c", "other", "origin/main")
    git("update-ref", "refs/remotes/origin/main", commit("other-change"))
    git("switch", "main")
    run = verify(repo, linux, mac)
    assert run.returncode == 1 and "does not contain main" in run.stderr


def test_missing_or_invalid_evidence(checkout, tmp_path):
    repo, _, _ = checkout
    linux, mac = artifacts(checkout, tmp_path)
    for broken in ("{", "[]", "{}", '{"bad":NaN,' + mac.read_text()[1:],
                   '{"result":"failed",' + mac.read_text()[1:]):
        mac.write_text(broken)
        run = verify(repo, linux, mac)
        assert run.returncode == 1 and "Traceback" not in run.stderr
    linux.unlink()
    assert verify(repo, linux).returncode == 1
