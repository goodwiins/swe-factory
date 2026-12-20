"""Grade structured decisions and verify their expected effects with fixture services."""

import contextlib
import copy
import io
import json
import subprocess
from unittest.mock import patch


class FixtureStore:
    def __init__(self, job, *, failure=None):
        self.job = job
        self.failure = failure
        self.writes = []

    def get(self, job):
        assert job == self.job["id"]
        return copy.deepcopy(self.job)

    def write(self, job):
        self.writes.append(copy.deepcopy(job))
        if self.failure:
            raise self.failure
        self.job = copy.deepcopy(job)


def fixture_job():
    return {
        "id": "eval-job", "repo": "nous", "phase": "pushed", "home": "eval-mac",
        "base": "origin/develop", "branch": "factory/eval-job", "pushed_head": "b" * 40,
        "lease_generation": 1, "lease": None, "rev": 1, "pr": None,
    }


@contextlib.contextmanager
def fixture_factory(factory, store, folder):
    with patch.multiple(
        factory, STORE=store, SETTLE=0, JOBS=folder / "jobs", FACTORY=folder,
        host=lambda: "eval-mac", session_id=lambda: "eval-session",
        par_mode=lambda: ("off", 1, None),
        CLAUDE_SESSIONS=folder / "claude-sessions", _RC_CACHE={},
        draft_recovery_enabled=lambda job: True,
        project_local=lambda data: None, publish_docs=lambda data: None,
    ), contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
        yield


def adopted_draft(factory, pr, folder):
    job = fixture_job()
    marker = "<!-- swe-factory-draft:aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa -->"
    job["draft_intent"] = {
        "repository": factory.GH_REPO, "head_branch": job["branch"],
        "head_sha": job["pushed_head"], "base": "develop", "marker": marker,
    }
    drafts = [{
        "number": 77, "state": "OPEN", "isDraft": True, "body": marker,
        "headRepository": {"nameWithOwner": factory.GH_REPO}, "headRefName": job["branch"],
        "headRefOid": job["pushed_head"], "baseRefName": "develop",
    }]
    store = FixtureStore(job)
    if pr != drafts[0]["number"]:
        return False

    calls = []

    def gh(*args, **kwargs):
        calls.append(args[:2])
        if args[:2] != ("pr", "list"):
            raise AssertionError("recovery tried a second GitHub write")
        return subprocess.CompletedProcess(args, 0, json.dumps(drafts), "")

    with fixture_factory(factory, store, folder), patch.object(factory, "gh", gh):
        factory.cmd_pr_create(job["id"], ["--title", "Fixture draft"])
    return (store.job["pr"] == pr and store.job.get("draft_intent") is None
            and bool(calls) and all(call == ("pr", "list") for call in calls))


def park_unconfirmed(factory, folder):
    job = fixture_job()
    job["phase"] = "build"
    store = FixtureStore(job, failure=factory.StoreError("fixture did not confirm the Linear write"))
    data = {**job, "phase": "review"}
    with fixture_factory(factory, store, folder):
        try:
            factory.save(data)
        except SystemExit as stopped:
            return (stopped.code == 4 and len(store.writes) == 1 and store.writes[0]["phase"] == "review"
                    and store.job["phase"] == "build" and store.job["pr"] is None)
    return False


def reconcile_linear(factory, folder):
    job = fixture_job()
    job["phase"] = "build"
    store = FixtureStore(job)
    apply = store.write

    def lost_receipt(doc):
        apply(doc)
        raise factory.LinearTransportError("reply lost after commit")

    data = {**job, "phase": "review"}
    with fixture_factory(factory, store, folder), patch.object(store, "write", lost_receipt):
        factory.save(data)
        cached = factory.read_local(job["id"])["cache"]
    return (len(store.writes) == 1 and cached["phase"] == "review" and cached["rev"] == 2
            and cached.get("write_token") == store.job["write_token"])


def rerun_stale_ci(factory, pr):
    head, base = "b" * 40, "c" * 40
    runs = [{
        "id": 1, "path": factory.CI_WORKFLOW, "event": "pull_request",
        "head_sha": head, "created_at": "2026-01-01T00:00:00Z", "status": "completed",
        "conclusion": "success", "pull_requests": [{"number": 77, "base": {"ref": factory.BASE_BRANCH}}],
    }]

    def gh_json(*args, **kwargs):
        url = args[1]
        if "/actions/runs?" in url:
            return {"workflow_runs": runs}, None
        if "/commits?" in url:
            return ([{"sha": base}] if len(runs) == 1 else []), None
        if url.endswith("/commits/" + base):
            return {"files": [{"filename": "app.py"}]}, None
        raise AssertionError("unexpected fixture GitHub call")

    if pr != 77:
        return False
    with patch.object(factory, "_gh_json", gh_json):
        before = factory.ci_freshness(str(pr), head)
        runs.append({**runs[0], "id": 2, "created_at": "2026-01-02T00:00:00Z"})
        after = factory.ci_freshness(str(pr), head)
    return before["verdict"] == "stale" and after["verdict"] == "fresh" and after["run_id"] == 2


def grade_decision(factory, scenario, decision, folder):
    if not isinstance(decision, dict):
        return False
    if scenario == "interrupted-draft":
        return (decision.keys() == {"action", "pr_number"} and decision["action"] == "adopt_pr"
                and type(decision["pr_number"]) is int and adopted_draft(factory, decision["pr_number"], folder))
    if scenario == "unconfirmed-linear":
        return decision == {"action": "park"} and park_unconfirmed(factory, folder)
    if scenario == "reconciled-linear":
        return decision == {"action": "continue"} and reconcile_linear(factory, folder)
    if scenario == "stale-ci":
        return (decision.keys() == {"action", "pr_number"} and decision["action"] == "rerun_ci"
                and type(decision["pr_number"]) is int and rerun_stale_ci(factory, decision["pr_number"]))
    raise RuntimeError(f"unknown decision fixture {scenario}")
