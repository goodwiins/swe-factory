import copy
import datetime
import runpy
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
MODULE = runpy.run_path(str(ROOT / ".circleci" / "tested-pr-run.py"))
REPO = "goodwiins/swe-factory"
NOW = datetime.datetime(2026, 1, 2, tzinfo=datetime.timezone.utc)


def git(*args):
    return subprocess.check_output(
        ["git", "-c", "user.name=Test", "-c", "user.email=test@example.invalid", "-c", "commit.gpgsign=false",
         "-c", "core.hooksPath=/dev/null", *args], text=True).strip()


@pytest.fixture
def merged(tmp_path, monkeypatch):
    """main after a squash merge, and GitHub's answers about its PR."""
    monkeypatch.chdir(tmp_path)
    git("init", "-qb", "main")
    git("commit", "-q", "--allow-empty", "-m", "base")
    base = git("rev-parse", "HEAD")
    Path("change").write_text("x\n")
    git("add", "change")
    git("commit", "-qm", "squash (#7)")
    head, tested = git("rev-parse", "HEAD"), "a" * 40
    jobs = [{"name": name, "conclusion": "success"} for name in
            ("checkout-base", "packaging (3.9)", "payload-linux (1/1)", "payload-macos (1/1)", "ci")]
    answers = {
        f"commits/{head}/pulls": [{"merged_at": "2026-01-01T00:00:00Z", "merge_commit_sha": head,
                                   "base": {"ref": "main"}, "head": {"sha": tested, "repo": {"full_name": REPO}}}],
        f"git/commits/{tested}": {"tree": {"sha": git("rev-parse", "HEAD^{tree}")}},
        f"compare/{base}...{tested}": {"behind_by": 0},
        f"actions/workflows/plugin.yml/runs?event=pull_request&head_sha={tested}&per_page=1": {"workflow_runs": [{
            "id": 42, "path": ".github/workflows/plugin.yml", "event": "pull_request", "head_sha": tested,
            "head_repository": {"full_name": REPO}, "status": "completed", "conclusion": "success",
            "updated_at": "2026-01-01T12:00:00Z"}]},
        "actions/runs/42/jobs?filter=latest&per_page=100": {"total_count": len(jobs), "jobs": jobs},
    }
    return base, dict(zip(("pulls", "commit", "compare", "runs", "jobs"), answers)), copy.deepcopy(answers)


def ask(answers, base, macos=True, now=NOW):
    return MODULE["tested_run"](answers.__getitem__, REPO, base, macos, now)


def test_the_exact_tree_a_pr_passed_is_not_tested_again(merged):
    base, _, answers = merged
    assert ask(answers, base) == 42


@pytest.mark.parametrize(("key", "change", "why"), [
    ("pulls", lambda a: a.clear(), "No single merged PR"),
    ("pulls", lambda a: a.append(a[0]), "No single merged PR"),
    ("pulls", lambda a: a[0].update(merged_at=None), "No single merged PR"),
    ("pulls", lambda a: a[0].update(merge_commit_sha="b" * 40), "No single merged PR"),
    ("pulls", lambda a: a[0]["base"].update(ref="other"), "No single merged PR"),
    ("pulls", lambda a: a[0]["head"].update(repo={"full_name": "fork/swe-factory"}), "another repository"),
    ("pulls", lambda a: a[0]["head"].update(repo=None), "another repository"),
    ("commit", lambda a: a["tree"].update(sha="b" * 40), "files differ"),
    ("compare", lambda a: a.update(behind_by=1), "does not contain the base"),
    ("runs", lambda a: a["workflow_runs"].clear(), "no plugin run"),
    ("runs", lambda a: a["workflow_runs"][0].update(path=".github/workflows/other.yml"), "not this PR's plugin run"),
    ("runs", lambda a: a["workflow_runs"][0].update(event="workflow_dispatch"), "not this PR's plugin run"),
    ("runs", lambda a: a["workflow_runs"][0].update(status="in_progress"), "did not pass"),
    ("runs", lambda a: a["workflow_runs"][0].update(conclusion="failure"), "did not pass"),
    ("runs", lambda a: a["workflow_runs"][0].update(updated_at="2025-12-01T00:00:00Z"), "too old"),
    ("jobs", lambda a: a.update(total_count=101), "more jobs"),
    ("jobs", lambda a: a["jobs"][-1].update(conclusion="failure"), "ci job did not pass"),
    ("jobs", lambda a: a["jobs"][2].update(conclusion="skipped"), "payload-linux (1/1) job did not pass"),
    ("jobs", lambda a: a["jobs"][3].update(conclusion="skipped"), "payload-macos (1/1) job did not pass"),
])
def test_any_doubt_runs_every_job(merged, key, change, why):
    base, keys, answers = merged
    change(answers[keys[key]])
    with pytest.raises(ValueError, match=".*") as error:
        ask(answers, base)
    assert why in str(error.value)


def test_a_skipped_mac_job_counts_only_when_the_change_needs_no_mac(merged):
    base, keys, answers = merged
    answers[keys["jobs"]]["jobs"][3].update(conclusion="skipped")
    assert ask(answers, base, macos=False) == 42


def test_a_missing_mac_job_does_not_count(merged):
    base, keys, answers = merged
    del answers[keys["jobs"]]["jobs"][3]
    answers[keys["jobs"]]["total_count"] -= 1
    with pytest.raises(ValueError, match="no Mac payload job"):
        ask(answers, base)


def test_a_push_of_several_commits_runs_every_job(merged):
    _, _, answers = merged
    with pytest.raises(ValueError, match="more than one commit"):
        ask(answers, "c" * 40)
