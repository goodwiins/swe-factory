"""Verify the plugin workflow and its final ci job on a single revision."""

from typing import NamedTuple

REPO = "goodwiins/swe-factory"
ACTIONS_APP = 15368


class VerifiedRun(NamedTuple):
    branch: str
    number: str
    attempt: int
    job_id: int
    suite_id: int
    completed_at: str


def positive(value):
    return type(value) is int and value > 0


def verify_ci(github, head, branch, run_id, pr=None):
    """Return a snapshot for comparison if verification needs a second read."""
    event = "pull_request" if pr is not None else "push"
    checks = github(f"commits/{head}/check-runs?check_name=ci&app_id={ACTIONS_APP}&filter=latest")
    if not (positive(checks["total_count"]) and checks["total_count"] == len(checks["check_runs"]) == 1):
        raise ValueError("Expected one current GitHub Actions ci check.")
    job = checks["check_runs"][0]
    suite_id = job["check_suite"]["id"]
    if not (positive(run_id) and positive(suite_id) and positive(job["id"]) and job["name"] == "ci"
            and isinstance(job["completed_at"], str) and job["completed_at"]
            and job["details_url"] == f"https://github.com/{REPO}/actions/runs/{run_id}/job/{job['id']}"):
        raise ValueError("The ci check does not match the specified Actions run.")
    suite = github(f"check-suites/{suite_id}")
    if not (suite["id"] == suite_id and suite["repository"]["full_name"] == REPO
            and suite["head_branch"] == branch and job["app"]["id"] == suite["app"]["id"] == ACTIONS_APP):
        raise ValueError("GitHub Actions app, suite or branch mismatch.")

    # A same-named job in a different workflow or a delayed completion event
    # must not authorize a merge or a release.
    runs = github(f"actions/workflows/plugin.yml/runs?event={event}&head_sha={head}&per_page=1")
    run, = runs["workflow_runs"]
    if not (run["id"] == run_id and run["check_suite_id"] == suite_id and run["event"] == event
            and run["path"] == ".github/workflows/plugin.yml" and run["head_branch"] == branch
            and run["repository"]["full_name"] == run["head_repository"]["full_name"] == REPO
            and positive(run["run_attempt"]) and positive(run["run_number"])):
        raise ValueError(f"Expected the current plugin {event} run for this repository.")
    for item in (job, suite, run):
        if not (item["head_sha"] == head and item["status"] == "completed" and item["conclusion"] == "success"):
            raise ValueError("Expected a successful Actions job, suite and workflow for this commit.")
        if pr is not None:
            links = item["pull_requests"]
            if not (isinstance(links, list) and len(links) == 1 and links[0]["number"] == pr["number"]
                    and all(links[0][side][key] == pr[side][key]
                            for side in ("head", "base") for key in ("ref", "sha"))):
                raise ValueError("Expected an Actions run for this PR alone.")
    return VerifiedRun(branch, str(run["run_number"]), run["run_attempt"], job["id"], suite_id, job["completed_at"])
