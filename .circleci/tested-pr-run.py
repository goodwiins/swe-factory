"""Print the PR run that already tested the exact tree a push brought to main.

A squash merge of an up-to-date PR gives main the same files the PR's last
plugin run tested, against the same base. Testing them again gives no new
evidence and holds the few Mac runners that open PRs wait for.

Prints the run ID only if every check below holds. In every other case,
including an API failure, it prints nothing and the push runs every job.
"""

import argparse
import datetime
import json
import subprocess
import sys

WORKFLOW = ".github/workflows/plugin.yml"
# Runner images and the packages fetched during a run change over time.
MAX_AGE = datetime.timedelta(days=3)
MAY_SKIP = "payload-macos"


def git(*args):
    return subprocess.check_output(["git", *args], text=True).strip()


def need(ok, why):
    if not ok:
        raise ValueError(why)


def tested_run(github, repository, base, macos, now):
    head = git("rev-parse", "HEAD")
    need(git("rev-parse", "HEAD^") == base, "The push brought more than one commit.")
    merged = [pr for pr in github(f"commits/{head}/pulls")
              if pr["merged_at"] and pr["merge_commit_sha"] == head and pr["base"]["ref"] == "main"]
    need(len(merged) == 1, "No single merged PR made this commit.")
    source = merged[0]["head"]
    need((source["repo"] or {}).get("full_name") == repository, "The PR came from another repository.")
    tested = source["sha"]
    need(github(f"git/commits/{tested}")["tree"]["sha"] == git("rev-parse", "HEAD^{tree}"),
         "The merged files differ from the PR head.")
    need(github(f"compare/{base}...{tested}")["behind_by"] == 0, "The PR head does not contain the base.")

    # Only the latest run counts: an earlier green run says nothing once a later one failed.
    runs = github(f"actions/workflows/plugin.yml/runs?event=pull_request&head_sha={tested}&per_page=1")
    need(runs["workflow_runs"], "The PR head has no plugin run.")
    run = runs["workflow_runs"][0]
    need(run["path"] == WORKFLOW and run["event"] == "pull_request" and run["head_sha"] == tested
         and run["head_repository"]["full_name"] == repository, "The run is not this PR's plugin run.")
    need(run["status"] == "completed" and run["conclusion"] == "success", "The PR run did not pass.")
    finished = datetime.datetime.fromisoformat(run["updated_at"].replace("Z", "+00:00"))
    need(now - finished <= MAX_AGE, "The PR run is too old.")

    listed = github(f"actions/runs/{run['id']}/jobs?filter=latest&per_page=100")
    jobs = listed["jobs"]
    need(len(jobs) == listed["total_count"], "The PR run has more jobs than one page lists.")
    need([job["conclusion"] for job in jobs if job["name"] == "ci"] == ["success"], "The PR's ci job did not pass.")
    for job in jobs:
        skipped = job["conclusion"] == "skipped" and job["name"].startswith(MAY_SKIP) and not macos
        need(job["conclusion"] == "success" or skipped, f"The PR's {job['name']} job did not pass.")
    need(not macos or any(job["name"].startswith(MAY_SKIP) for job in jobs), "The PR run has no Mac payload job.")
    return run["id"]


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--repository", required=True)
    parser.add_argument("--base", required=True, help="the tip of main before the push")
    parser.add_argument("--macos", choices=("true", "false"), required=True,
                        help="whether this change needs the Mac payload jobs")
    args = parser.parse_args()

    def github(path):
        return json.loads(subprocess.check_output(
            ["gh", "api", f"repos/{args.repository}/{path}"], timeout=30))

    try:
        run = tested_run(github, args.repository, args.base, args.macos == "true",
                         datetime.datetime.now(datetime.timezone.utc))
    except (ValueError, KeyError, TypeError, OSError, subprocess.SubprocessError) as error:
        print(f"Run every job: {error}", file=sys.stderr)
        return
    print(f"PR run {run} already passed on this exact tree.", file=sys.stderr)
    print(run)


if __name__ == "__main__":
    main()
