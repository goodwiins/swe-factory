"""Check a failed SWE Factory linux workflow. With --apply, retry only confirmed pre-start infrastructure failures."""
import argparse
import json
from pathlib import Path
import re
import subprocess
import time
import uuid

PROJECT = "gh/goodwiins/swe-factory"
FAILED_JOBS = ("failed", "infrastructure_fail")
PLACEHOLDER = "Error: Task information unavailable"


def require(ok, message):
    if not ok:
        raise ValueError(message)


def circle(*args):
    return json.loads(subprocess.check_output(["circleci", *args], text=True, timeout=30))


def items(path):
    page = circle("api", "api/v2/" + path)
    require(page.get("next_page_token") is None and isinstance(page["items"], list),
            "Incomplete CircleCI listing.")
    return page["items"]


def unstarted(job, workflow):
    number = job["job_number"]
    require(job["type"] == "build" and job.get("started_at") is None and
            type(number) is int and number > 0, "Failed job started or has no build number.")
    # Workflow summaries hide plan blocks. Inspect the job without logging
    # its response, which can also contain signed log URLs.
    detail = circle("api", f"api/v1.1/project/{PROJECT}/{number}")
    require(detail["build_num"] == number and detail["workflows"]["job_id"] == job["id"]
            and detail["workflows"]["workflow_id"] == workflow
            and f'gh/{detail["username"]}/{detail["reponame"]}' == PROJECT,
            "Job identity mismatch.")
    credit_blocks = ("free-plan-no-credits-available", "performance-plan-no-credits-available")
    if any(m.get("reason") in credit_blocks for m in detail["messages"]):
        raise ValueError(f"Job {number} blocked by exhausted credits.")
    require(detail["messages"] == [] and detail["status"] in FAILED_JOBS
            and detail["infrastructure_fail"] is True and detail["start_time"] is None
            and detail["retry_of"] is None and detail["retries"] in (None, []),
            f"Job {number} is not a first, unstarted infrastructure failure.")
    steps = detail["steps"]
    if steps != []:
        step, = steps
        require(step["name"] == PLACEHOLDER and step["actions"] and all(
            a["name"] == PLACEHOLDER and a["status"] == "canceled"
            and a["bash_command"] is None and a["exit_code"] is None for a in step["actions"]),
            f"Job {number} has executable steps.")
    return detail["vcs_revision"]


def checkout():
    return subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip()


def status(workflow, watch):
    deadline = time.monotonic() + 3600
    while True:
        flow = circle("api", f"api/v2/workflow/{workflow}")
        require(flow["id"] == workflow and flow["name"] == "linux"
                and flow["project_slug"] == PROJECT, "Expected a SWE Factory linux workflow.")
        if not watch or flow["status"] not in ("running", "failing"):
            return flow
        require(time.monotonic() < deadline, "Workflow watch timed out.")
        time.sleep(30)


def retry(workflow, apply=False, watch=False):
    workflow = str(uuid.UUID(workflow))
    flow = status(workflow, watch)
    pipeline = str(uuid.UUID(flow["pipeline_id"]))
    if watch:
        info = circle("api", f"api/v2/pipeline/{pipeline}")
        require(info["project_slug"] == PROJECT and info["id"] == pipeline and
                info["vcs"]["revision"] == checkout(), "Workflow is not for this checkout.")
        if flow["status"] == "success":
            return f"Workflow {workflow} succeeded."
    require(flow["status"] == "failed", "Workflow is not a completed failure.")
    jobs = items(f"workflow/{workflow}/job")
    require(all(job["status"] in ("success", "blocked", "not_run", *FAILED_JOBS) for job in jobs),
            "Workflow contains a running, canceled or unknown job.")
    heads = {unstarted(job, workflow) for job in jobs if job["status"] in FAILED_JOBS}
    require(len(heads) == 1, "Expected failures at one revision.")
    head = heads.pop()
    require(re.fullmatch("[0-9a-f]{40}", head), "Invalid revision.")
    attempts = [w for w in items(f"pipeline/{pipeline}/workflow") if w["name"] == "linux"]
    require(len(attempts) == 1 and attempts[0]["id"] == workflow and attempts[0]["status"] == "failed",
            "Workflow already retried or no longer current.")
    if not apply:
        return f"Eligible at {head}. Dry run only."
    require(checkout() == head, "Checkout differs from the failed revision.")
    common = subprocess.check_output(["git", "rev-parse", "--git-common-dir"], text=True).strip()
    receipt = Path(common) / "circleci-retries" / pipeline
    receipt.parent.mkdir(exist_ok=True)
    # Reserve before dispatch. Keep the receipt even on a lost reply so
    # concurrent worktrees or an immediate retry cannot spend a second run.
    with receipt.open("x") as f:
        f.write(workflow + "\n")
    result = circle("workflow", "rerun", workflow, "--from-failed", "--json")
    new = str(uuid.UUID(result["workflow_id"]))
    require(new != workflow, "Missing new workflow identity.")
    if watch:
        rerun = status(new, True)
        require(rerun["pipeline_id"] == pipeline and rerun["status"] == "success"
                and checkout() == head, f"Rerun {new} did not pass for this revision.")
        return f"Rerun {new} succeeded."
    return f"Requested rerun {new}."


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("workflow", help="CircleCI workflow UUID")
    parser.add_argument("--apply", action="store_true", help="request one rerun if eligible at HEAD")
    parser.add_argument("--watch", action="store_true", help="wait up to one hour per workflow")
    args = parser.parse_args()
    try:
        print(retry(args.workflow, args.apply, args.watch))
    except FileExistsError:
        parser.exit(1, "A retry is already reserved for this pipeline. Check CircleCI.\n")
    except (OSError, ValueError, KeyError, TypeError, AttributeError, subprocess.SubprocessError) as exc:
        parser.exit(1, f"Retry stopped. Check CircleCI before taking any further action. {exc}\n")
