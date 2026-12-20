"""Only fake CircleCI responses and a temporary Git receipt directory."""
import json
import runpy
import subprocess
from pathlib import Path

import pytest

TOOL = Path(__file__).resolve().parents[2] / "tools/retry-empty-circleci.py"
PIPE = "00000000-0000-4000-8000-000000000001"
FLOW = "00000000-0000-4000-8000-000000000002"
NEW = "00000000-0000-4000-8000-000000000003"
SHA = "a" * 40
PROJECT = "gh/goodwiins/swe-factory"


@pytest.fixture(params=["failed", "infrastructure_fail"])
def context(request, tmp_path, monkeypatch):
    app = runpy.run_path(str(TOOL))
    flow = {"id": FLOW, "name": "linux", "status": "failed", "pipeline_id": PIPE, "project_slug": PROJECT}
    jobs = [{"id": "job", "job_number": 819, "type": "build", "status": request.param},
            {"status": "blocked"}, {"status": "success"}]
    detail = {"username": "goodwiins", "reponame": "swe-factory", "build_num": 819,
              "status": request.param, "workflows": {"workflow_id": FLOW, "job_id": "job"},
              "vcs_revision": SHA, "start_time": None, "messages": [], "steps": [],
              "infrastructure_fail": True, "retry_of": None, "retries": None}
    attempts = [flow]
    data = {f"api/v2/pipeline/{PIPE}": {"id": PIPE, "project_slug": PROJECT, "vcs": {"revision": SHA}},
            f"api/v2/workflow/{FLOW}": flow,
            f"api/v2/workflow/{FLOW}/job": {"items": jobs},
            f"api/v2/pipeline/{PIPE}/workflow": {"items": attempts},
            f"api/v1.1/project/{PROJECT}/819": detail}
    calls = []

    def run(args, **kwargs):
        if args[:2] == ["circleci", "api"]:
            return json.dumps(data[args[2]])
        if args == ["git", "rev-parse", "HEAD"]:
            return SHA
        if args == ["git", "rev-parse", "--git-common-dir"]:
            return str(tmp_path)
        assert args == ["circleci", "workflow", "rerun", FLOW, "--from-failed", "--json"]
        calls.append(args)
        return json.dumps({"workflow_id": NEW})

    monkeypatch.setattr(subprocess, "check_output", run)
    return app["retry"], calls, detail, data, jobs, attempts


def test_read_only_then_retry_only_once(context, tmp_path):
    retry, calls, *_ = context
    assert SHA in retry(FLOW, apply=False)
    assert not calls and not list(tmp_path.iterdir())
    assert NEW in retry(FLOW, apply=True)
    with pytest.raises(FileExistsError):
        retry(FLOW, apply=True)
    assert len(calls) == 1


@pytest.mark.parametrize("reason", ["free-plan-no-credits-available", "performance-plan-no-credits-available"])
def test_exhausted_credits_never_retry(context, reason):
    retry, calls, detail, *_ = context
    detail.update(infrastructure_fail=False, messages=[{"reason": reason}],
                  steps=[{"name": "Error: Task information unavailable", "actions": [
                      {"name": "Error: Task information unavailable", "status": "canceled"}]}])
    with pytest.raises(ValueError, match="credits"):
        retry(FLOW, apply=True)
    assert not calls


@pytest.mark.parametrize("case", ["started", "steps", "unknown", "message", "foreign", "additional",
                                  "rerun", "partial", "missing", "history", "head", "mixed", "canceled"])
def test_ineligible_or_incomplete_never_retries(case, context):
    retry, calls, detail, data, jobs, attempts = context
    if case == "started":
        jobs[0]["started_at"] = "2026-12-01T01:02:03Z"
    if case == "steps":
        detail["steps"] = [{"name": "Checkout code"}]
    if case == "unknown":
        detail["infrastructure_fail"] = False
    if case == "message":
        detail["messages"] = [{"reason": "another-block"}]
    if case == "foreign":
        attempts[0]["project_slug"] = "gh/other/repo"
    if case == "additional":
        attempts.append(dict(attempts[0], id=NEW))
    if case == "rerun":
        detail["retry_of"] = 818
    if case == "partial":
        data[f"api/v2/workflow/{FLOW}/job"]["next_page_token"] = "next"
    if case == "missing":
        del detail["steps"]
    if case == "history":
        data[f"api/v2/pipeline/{PIPE}/workflow"]["next_page_token"] = "next"
    if case == "head":
        detail["vcs_revision"] = "b" * 40
    if case == "canceled":
        jobs.append({"status": "canceled"})
    if case == "mixed":
        jobs.append(dict(jobs[0], id="test", job_number=820, status="infrastructure_fail"))
        data[f"api/v1.1/project/{PROJECT}/820"] = dict(
            detail, build_num=820, workflows={"workflow_id": FLOW, "job_id": "test"},
            steps=[{"name": "Run tests"}])
    with pytest.raises((KeyError, ValueError)):
        retry(FLOW, apply=True)
    assert not calls


def test_only_the_canceled_platform_placeholder_can_appear(context):
    retry, calls, detail, *_ = context
    title = "Error: Task information unavailable"
    action = {"name": title, "status": "canceled", "bash_command": None, "exit_code": None}
    detail["steps"] = [{"name": title, "actions": [action]}]
    assert SHA in retry(FLOW)
    action["bash_command"] = "pytest"
    with pytest.raises(ValueError, match="executable steps"):
        retry(FLOW, apply=True)
    assert not calls


def test_lost_rerun_reply_does_not_trigger_another_request(context, monkeypatch):
    retry, calls, *_ = context
    send = subprocess.check_output

    def lost_reply(args, **kwargs):
        output = send(args, **kwargs)
        if args[:3] == ["circleci", "workflow", "rerun"]:
            raise subprocess.TimeoutExpired(args, 30)
        return output

    monkeypatch.setattr(subprocess, "check_output", lost_reply)
    with pytest.raises(subprocess.TimeoutExpired):
        retry(FLOW, apply=True)
    with pytest.raises(FileExistsError):
        retry(FLOW, apply=True)
    assert len(calls) == 1


@pytest.mark.parametrize("first,second", [("success", None), ("failed", "success"), ("failed", "failed")])
def test_watch_an_active_run_through_at_most_one_retry(context, monkeypatch, first, second):
    retry, calls, _, data, *_ = context
    flow = data[f"api/v2/workflow/{FLOW}"]
    flow["status"] = "running"
    rerun = data[f"api/v2/workflow/{NEW}"] = dict(flow, id=NEW)
    ticks = iter([(flow, first), (rerun, second)])

    def advance(seconds):
        assert seconds == 30
        run, result = next(ticks)
        run["status"] = result

    monkeypatch.setattr("time.sleep", advance)
    if second == "failed":
        with pytest.raises(ValueError, match="did not pass"):
            retry(FLOW, watch=True, apply=True)
    else:
        assert "succeeded" in retry(FLOW, watch=True, apply=True)
    assert len(calls) == int(second is not None)
