# The helper's CI freshness (GOO-882): the ci-stale constants and checks,
# and the commands ci-stale, evidence, checks, ci-report, ci-refresh, merge,
# ready, external and pr-review.
#
# A part of bin/factory, not a module: the helper runs this file in its own
# namespace when it loads its parts (HELPER_PARTS), as if the text stood
# there. Every name here is a name of the helper (F.<name>), and the code
# here calls any other part's names directly. Run the helper, not this file.
from __future__ import annotations

import datetime as dt
import fcntl
import hashlib
import json
import os
import re
import stat
import subprocess
import tempfile
import sys
import time
from pathlib import Path


# ------------------------------------------------------------- ci-stale --
# The stale-CI gate of F evidence (addendum A1 as changed by the design
# review's D-d), behind its own per-Mac mode file: off (absent, unreadable
# or malformed), shadow (measure and log; every answer as in off) or on
# (hold the merge). It never reads parallel.mode, never fetches and writes
# no ref: it asks GitHub (gh api) only.
CI_STALE_MODE_FILE = FACTORY / "ci-stale.mode"     # "off" | "shadow" | "on"; absent = off. Per Mac.
CI_STALE_LOG = FACTORY / "ci-stale-log.jsonl"      # one row per F evidence check and per F ci-refresh
CTX.CI_WORKFLOW = ".github/workflows/test-pipeline.yml"   # the workflow that runs develop's required Release Gate
CI_STALE_MARGIN = 120            # s: the run's merge ref is built when the run is created; a commit this close counts
# A develop commit whose changed files are all in this list cannot change
# what CI tests: the gitops image bumps (`chore(gitops): propose dev image`).
CI_STALE_EXEMPT = ("infrastructure/helm/knowledge-graph-analytics/values-aws.yaml",)
CI_STALE_MAX_COMMITS = 30        # per-commit file reads per check; the rest count as not exempt
CI_GH_TIMEOUT = 20               # s per gh call of the check; then "freshness unknown"
CI_CHECK_BUDGET = 60             # s for one whole freshness check (all its gh calls); then "unknown"
CI_CLOCK = time.monotonic        # the budget's clock (tests replace it)
# Fix round 1 (review par5-1, major 2): a CLOSED PR whose job has a
# ci_refresh with reopened false was closed by F ci-refresh when its
# closedAt is no later than this after ci_refresh.at; gc then reopens it
# and never closes the job, whatever its age. A later close is someone's own.
CI_REFRESH_GRACE = 900
CI_REFRESH_BUSY = 3600           # s: one refresh at a time; another PR's younger refresh refuses
CI_REFRESH_MAX = 3               # refreshes per PR head; then a hold
# Fix round 1 (major 1): F ci-refresh waits until the newest counted develop
# commit is older than CI_STALE_MARGIN plus this, so the new run (created
# after the reopen) is past the margin of that commit and can read fresh.
CI_REFRESH_SETTLE = 60
CI_REOPEN_TRIES, CI_REOPEN_PAUSE = 3, 2
# D-d (changes in order, bullet 3; fix round 2 of build step 5): a token
# that makes GitHub skip the workflows of a push or a pull_request. In a
# factory head commit it leaves the PR with no pull_request run (freshness
# unknown on every tick); in pr-body.md it becomes the squash message on
# develop. Refused in ci-stale mode on, logged in shadow, unread in off.
CI_SKIP_TOKEN = re.compile(r"\[(?:skip ci|ci skip|no ci|skip actions|actions skip)\]|^skip-checks\s*:\s*true\b",
                           re.I | re.M)


# ------------------------------------------------- ci-stale: the CI freshness --
# Addendum A1 as changed by the design review (D-d): fixes 1 (the run's
# createdAt, not Release Gate's start), 2 (a path-based gitops exemption, not
# `[skip ci]`), 3 (pull_request runs only), 4 (F ci-refresh: close and reopen
# in one process, state first), 5 (running / stale / unknown), 6 (one at a
# time, capped), 7 (its own mode) and 8 (no fetch: gh api only).

CI_STALE_USAGE = "usage: ci-stale [off | shadow | on]"


def ci_stale_mode() -> str:
    """This Mac's ci-stale mode: off, shadow or on. An absent, unreadable or
    malformed file is off, and so is a repo whose profile leaves the
    ci_stale feature off (the check knows NOUS's workflow only)."""
    if not feature("ci_stale"):
        return "off"
    try:
        words = CI_STALE_MODE_FILE.read_text().split()
    except (OSError, ValueError):
        return "off"
    return words[0] if len(words) == 1 and words[0] in ("off", "shadow", "on") else "off"


def cmd_ci_stale(argv: list[str]) -> None:
    """`F ci-stale [off | shadow | on]`: print this Mac's ci-stale mode, or
    (the owner, at their own terminal) set it. No Linear and no GitHub call."""
    if not argv:
        print(json.dumps({"mode": ci_stale_mode(), "host": host()}))
        return
    if len(argv) != 1 or argv[0] not in ("off", "shadow", "on"):
        die(CI_STALE_USAGE)
    if not is_owner():
        die("only the owner sets the ci-stale mode, from their own terminal", 1)
    CI_STALE_MODE_FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp = CI_STALE_MODE_FILE.with_name(f"{CI_STALE_MODE_FILE.name}.{os.getpid()}.tmp")
    tmp.write_text(argv[0] + "\n")
    tmp.replace(CI_STALE_MODE_FILE)
    print(json.dumps({"mode": ci_stale_mode(), "host": host()}))


def ci_log(kind: str, **row) -> None:
    """One row of ci-stale-log.jsonl, modes shadow and on. Never raises."""
    mode = ci_stale_mode()
    if mode != "off":
        log_row(CI_STALE_LOG, mode, kind, row)


def ci_skip_problems(text: str, where: str) -> list[str]:
    """The CI-skip token in `text` (CI_SKIP_TOKEN) as a problem, in ci-stale
    mode on only; shadow logs one `skip-token` row and returns none; off
    reads nothing but the mode file. Never raises."""
    mode = ci_stale_mode()
    if mode == "off":
        return []
    m = CI_SKIP_TOKEN.search(text or "")
    if not m:
        return []
    ci_log("skip-token", where=where, token=m.group(0)[:40], refused=mode == "on")
    if mode != "on":
        return []
    return [f"{where} holds the CI-skip token `{m.group(0)}`: GitHub would run no CI for it; remove it"]


def _gh_json(*args: str, timeout: float = CI_GH_TIMEOUT):
    """(parsed JSON, None) of one gh call with `timeout` (CI_GH_TIMEOUT), or
    (None, why)."""
    what = " ".join(args[:2])
    try:
        res = gh(*args, timeout=timeout)
    except (OSError, subprocess.TimeoutExpired) as e:
        return None, f"gh {what}: {type(e).__name__}"
    if res.returncode != 0:
        return None, f"gh {what}: exit {res.returncode}: {' '.join((res.stderr or '').split())[-120:]}"
    try:
        return json.loads(res.stdout), None
    except ValueError:
        return None, f"gh {what}: not JSON"


def _iso_epoch(text) -> float | None:
    try:
        return dt.datetime.strptime(str(text), "%Y-%m-%dT%H:%M:%SZ").replace(
            tzinfo=dt.timezone.utc).timestamp()
    except ValueError:
        return None


def ci_run_for_pr(run: dict, pr: str) -> bool:
    """Identify the PR whose merge result the configured workflow tested."""
    path, _, ref = str(run.get("path") or "").partition("@")
    pulls = run.get("pull_requests", [])
    if path != CTX.CI_WORKFLOW or not isinstance(pulls, list):
        return False
    if ref.startswith("refs/pull/"):
        if ref != f"refs/pull/{pr}/merge":
            return False
        if not pulls:
            return True
    elif len(pulls) != 1:
        # A SHA can be in several PRs. A bare workflow path cannot distinguish them.
        return False
    return any(isinstance(p, dict) and str(p.get("number")) == pr
               and isinstance(p.get("base"), dict) and p["base"].get("ref") == CTX.BASE_BRANCH
               for p in pulls)


def ci_freshness(pr: str, head: str) -> dict:
    """Did the PR's CI see today's develop? {"verdict": fresh|stale|running|
    unknown, "why", "run_id", "run_created_at", "run_status",
    "run_conclusion", "n", "counted", "exempt", "capped", "tip"}.

    The run: the newest run of CI_WORKFLOW for this PR and `head` whose event is
    pull_request (a workflow_dispatch run tests the branch without the
    merge) and that was not cancelled (a reopen cancels the run in
    progress, and Release Gate still reports). Its merge ref was built when
    it was created, so the anchor is its createdAt minus CI_STALE_MARGIN.
    Counted: the develop commits since the anchor (gh api, no fetch) that
    change a file outside CI_STALE_EXEMPT. Running and nothing counted:
    running; completed and nothing counted: fresh; otherwise stale. Any gh
    failure, no such run, or more than CI_STALE_MAX_COMMITS to read is
    never fresh: unknown, or stale for the commits past the cap. The whole
    check has CI_CHECK_BUDGET seconds; past it the verdict is unknown.
    `newest_at`: the committer date (epoch) of the newest counted commit,
    None when unknown. Never raises.

    Known limit: GitHub's `since` filters by committer date, so a develop
    commit pushed with an older committer date than the anchor is not
    seen. A squash merge made on GitHub has the merge time as its
    committer date (PARALLEL-SPEC 5.3a)."""
    out = {"verdict": "unknown", "why": "", "run_id": None, "run_created_at": None, "run_status": None,
           "run_conclusion": None, "n": 0, "counted": [], "exempt": 0, "capped": False, "tip": None,
           "newest_at": None}
    deadline = CI_CLOCK() + CI_CHECK_BUDGET

    def ask(*args: str):
        left = deadline - CI_CLOCK()
        if left < 1:
            return None, f"the check ran past its {CI_CHECK_BUDGET} s budget"
        return _gh_json(*args, timeout=min(CI_GH_TIMEOUT, left))
    try:
        if not re.fullmatch(r"[0-9a-f]{40}", head or ""):
            out["why"] = "the PR head is not a commit sha"
            return out
        data, err = ask("api", f"repos/{CTX.GH_REPO}/actions/runs?head_sha={head}&event=pull_request"
                               "&per_page=50")
        if err:
            out["why"] = err
            return out
        runs = [r for r in (data.get("workflow_runs") or []) if isinstance(r, dict)
                and r.get("event") == "pull_request" and r.get("head_sha") == head
                and ci_run_for_pr(r, pr)
                and r.get("conclusion") != "cancelled" and _iso_epoch(r.get("created_at")) is not None]
        if not runs:
            out["why"] = f"no pull_request run of {CTX.CI_WORKFLOW} identifiable for PR #{pr} at head {head[:9]}"
            return out
        run = max(runs, key=lambda r: (_iso_epoch(r["created_at"]), _num(r.get("id"))))
        out.update(run_id=run.get("id"), run_created_at=run["created_at"], run_status=run.get("status"),
                   run_conclusion=run.get("conclusion"))
        since = dt.datetime.fromtimestamp(_iso_epoch(run["created_at"]) - CI_STALE_MARGIN, dt.timezone.utc)
        commits, err = ask("api", f"repos/{CTX.GH_REPO}/commits?sha={CTX.BASE_BRANCH}&per_page=100&since="
                                  + since.strftime("%Y-%m-%dT%H:%M:%SZ"))
        if err or not isinstance(commits, list):
            out["why"] = err or "gh api commits: not a list"
            return out
        shas, dates = [], {}
        for c in commits:
            if isinstance(c, dict) and isinstance(c.get("sha"), str):
                shas.append(c["sha"])
                try:
                    dates[c["sha"]] = _iso_epoch(c["commit"]["committer"]["date"])
                except (KeyError, TypeError):
                    dates[c["sha"]] = None
        out["tip"] = shas[0] if shas else None
        counted, exempt = [], 0
        for i, sha in enumerate(shas):
            if i >= CI_STALE_MAX_COMMITS or len(shas) >= 100:
                out["capped"] = True
                counted.append(sha)
                continue
            c, err = ask("api", f"repos/{CTX.GH_REPO}/commits/{sha}")
            if err or not isinstance(c, dict):
                out["why"] = err or "gh api commit: not an object"
                return out
            names = [x.get("filename") for x in c.get("files") or [] if isinstance(x, dict)]
            # Step 5 review 3, nit 3: a rename counts on both paths, so a
            # file renamed into the exempt path is not exempt.
            names += [x.get("previous_filename") for x in c.get("files") or []
                      if isinstance(x, dict) and x.get("previous_filename")]
            if names and all(n in CI_STALE_EXEMPT for n in names):
                exempt += 1
            else:
                counted.append(sha)
        known = [dates[s] for s in counted if dates.get(s) is not None]
        out.update(n=len(counted), counted=[x[:9] for x in counted][:20], exempt=exempt,
                   newest_at=max(known) if known else None)
        if counted:
            out["verdict"], out["why"] = "stale", (f"develop moved {len(counted)} commit(s) since run "
                                                   f"{run.get('id')} was created {run['created_at']}")
        elif run.get("status") != "completed":
            out["verdict"], out["why"] = "running", f"run {run.get('id')} is {run.get('status')}"
        else:
            out["verdict"], out["why"] = "fresh", f"run {run.get('id')} saw develop"
        return out
    except Exception as e:   # a helper bug here must never read as fresh
        out.update(verdict="unknown", why=f"{type(e).__name__}: {e}"[:200])
        return out


def circleci_json(url: str, token: str, timeout: float) -> dict:
    import urllib.parse
    import urllib.request

    parsed = urllib.parse.urlsplit(url)
    domain = parsed.hostname or ""
    permitted = (domain in {"circleci.com", "dl.circleci.com"} or
                 re.fullmatch(r"[a-z0-9-]+\.circle-artifacts\.com", domain))
    if parsed.scheme != "https" or parsed.netloc != domain or not permitted:
        raise ValueError("CircleCI returned an unexpected download host")
    class HTTPSRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, req, fp, code, msg, headers, newurl):
            if urllib.parse.urlsplit(newurl).scheme != "https":
                raise ValueError("CircleCI attempted a non-HTTPS redirect")
            return super().redirect_request(req, fp, code, msg, headers, newurl)

    request = urllib.request.Request(url)
    request.add_unredirected_header("Circle-Token", token)
    with urllib.request.build_opener(HTTPSRedirect()).open(request, timeout=timeout) as response:
        value = json.loads(response.read(2_000_000))
    if not isinstance(value, dict):
        raise ValueError("CircleCI returned an unexpected payload")
    return value


CIRCLECI_JOB = "packaging-and-dashboard-python312"
CIRCLECI_JOBS = {"packaging-python39", CIRCLECI_JOB, "factory-payload-linux"}
WORKFLOW_URL = re.compile(r"https://app\.circleci\.com/workflow/([0-9a-f-]{36})(?:\?[^#]*)?")


def circleci_job(pr: str) -> dict:
    """Read shared approval state without refreshing local job caches."""
    jobs = [job for job in STORE.list() if str(job.get("pr")) == pr and job_repo(job) == CTX.REPO_NAME]
    if len(jobs) > 1:
        raise StoreError("more than one Factory job is attached to the PR")
    return jobs[0] if jobs else {}


def circleci_review_revision(job: dict, branch: str, head_sha: str, base_sha: str) -> str:
    """Report whether recorded approval evidence belongs to this PR revision."""
    decision = job.get("decision") or {}
    if decision.get("verdict") != "APPROVE" or not decision.get("head"):
        return "unrecorded"
    if (job.get("branch") != branch or decision["head"] != head_sha or job.get("base_sha") != base_sha
            or job.get("pr_review") not in (head_sha, f"waived:{head_sha}")):
        return "mismatched"
    return "matched"


def circleci_report(pr: str, app_id: int, *, record_timing: bool = False) -> dict:
    """Report evidence separately from Factory review approvals."""
    out = {"verdict": "unknown", "repository": CTX.GH_REPO, "pr": pr}
    deadline = CI_CLOCK() + CI_CHECK_BUDGET

    def remaining() -> float:
        left = deadline - CI_CLOCK()
        if left < 1:
            raise ValueError("CI evidence lookup timed out")
        return min(CI_GH_TIMEOUT, left)

    def github(path: str) -> dict:
        value, error = _gh_json("api", f"repos/{CTX.GH_REPO}/{path}", timeout=remaining())
        if error or not isinstance(value, dict):
            raise ValueError("GitHub did not confirm the requested PR evidence")
        return value

    def circle(url: str) -> dict:
        token = os.environ.get("FACTORY_CIRCLECI_TOKEN")
        if not token:
            raise ValueError("CircleCI artifact access requires FACTORY_CIRCLECI_TOKEN")
        try:
            return circleci_json(url, token, remaining())
        except OSError as exc:
            raise ValueError("CircleCI did not confirm the workflow or its artifact") from exc

    def latest_run(head_sha: str) -> dict:
        data = github(f"commits/{head_sha}/check-runs?check_name=linux&app_id={app_id}&filter=all&per_page=100")
        runs = [r for r in data["check_runs"] if r.get("head_sha") == head_sha and r.get("name") == "linux"
                and (r.get("app") or {}).get("id") == app_id and type(r.get("id")) is int]
        if not runs or data.get("total_count", 0) > len(data["check_runs"]):
            raise ValueError("no complete CircleCI Checks App result was found for this head")
        started = [r for r in runs if _iso_epoch(r.get("started_at")) is not None]
        latest = max(started or runs, key=lambda r: (_iso_epoch(r.get("started_at")) or 0, r["id"]))
        queued = [r for r in runs if not r.get("started_at") and r.get("status") != "completed"
                  and r["id"] > latest["id"]]
        return max(queued, key=lambda r: r["id"]) if queued else latest

    try:
        pull = github(f"pulls/{pr}")
        src, target = pull["head"], pull["base"]
        head_sha, base_sha = src["sha"], target["sha"]
        if (pull.get("state") != "open" or target["ref"] != CTX.BASE_BRANCH
                or not same_gh_repo(src["repo"]["full_name"])   # GOO-889: an old login too
                or not same_gh_repo(target["repo"]["full_name"])
                or not all(re.fullmatch(r"[0-9a-f]{40}", sha) for sha in (head_sha, base_sha))):
            raise ValueError("PR must be open from this repository into its configured base")
        out.update(head_sha=head_sha, base_sha=base_sha)
        latest = latest_run(head_sha)
        out["check_id"] = latest["id"]
        if latest.get("status") != "completed":
            return {**out, "verdict": "pending", "why": "the latest CircleCI workflow is still running"}
        if latest.get("conclusion") != "success":
            return {**out, "verdict": "failed", "why": "the latest CircleCI workflow did not pass"}
        link = WORKFLOW_URL.fullmatch(latest.get("details_url") or "")
        if not link:
            raise ValueError("the CircleCI check did not identify its workflow")
        workflow = link[1]
        out["workflow_id"] = workflow
        api = "https://circleci.com/api/v2"
        jobs = circle(f"{api}/workflow/{workflow}/job")
        matching = [row for row in jobs["items"] if row["name"] in CIRCLECI_JOBS]
        if (jobs.get("next_page_token") or len(matching) != len(CIRCLECI_JOBS)
                or {row["name"] for row in matching} != CIRCLECI_JOBS
                or any(row.get("status") != "success" for row in matching)):
            raise ValueError("the workflow did not confirm success for every required Linux job")
        job = next(row for row in matching if row["name"] == CIRCLECI_JOB)
        slug, number = job["project_slug"], job["job_number"]
        # GOO-898: an OAuth project's slug may name the owner's other login
        # (the account was renamed): owner/name as same_gh_repo reads it.
        gh_slug = re.fullmatch(r"(?:gh|github)/([^/]+/[^/]+)", slug, re.I | re.A)
        if not (type(number) is int and number > 0 and (
                (gh_slug and same_gh_repo(gh_slug[1])) or
                re.fullmatch(r"circleci/[a-f0-9-]{36}/[a-f0-9-]{36}", slug))):
            raise ValueError("the CircleCI job did not identify its project")
        artifacts = circle(f"{api}/project/{slug}/{number}/artifacts")
        urls = [row["url"] for row in artifacts["items"] if row["path"] == "checkout-evidence.json"]
        if len(urls) != 1 or artifacts.get("next_page_token"):
            raise ValueError("the successful job has no unique checkout evidence artifact")
        artifact = circle(urls[0])
        artifact_base = artifact.get("base_sha")
        if (type(artifact.get("schema")) is not int or artifact["schema"] != 1
                or not same_gh_repo(artifact.get("repository"))   # GOO-898: either login
                or artifact.get("workflow_id") != workflow or artifact.get("head_sha") != head_sha
                or artifact.get("base_ref") != CTX.BASE_BRANCH or artifact.get("branch") != src["ref"]
                or str(artifact.get("job_number")) != str(number)
                or not isinstance(artifact_base, str) or not re.fullmatch(r"[0-9a-f]{40}", artifact_base)):
            raise ValueError("checkout evidence does not belong to this PR head and workflow")
        tree = github(f"git/commits/{head_sha}")["tree"]["sha"]
        if artifact.get("tree_sha") != tree or type(artifact.get("macos_required")) is not bool:
            raise ValueError("the artifact did not identify the tested tree and macOS requirement")
        if artifact_base != base_sha:
            return {**out, "verdict": "stale", "why": "the PR base moved after CI tested it"}
        current = github(f"pulls/{pr}")
        if (current.get("state") != "open" or current["head"]["sha"] != head_sha
                or current["head"]["ref"] != src["ref"] or current["base"]["sha"] != base_sha
                or current["base"]["ref"] != CTX.BASE_BRANCH):
            return {**out, "verdict": "stale", "why": "the PR target or head changed during the lookup"}
        rechecked = latest_run(head_sha)
        if any(rechecked.get(k) != latest.get(k) for k in ("id", "status", "conclusion", "details_url")):
            retry = {**out, "check_id": rechecked["id"]}
            retry.pop("workflow_id")
            if rechecked.get("status") != "completed":
                return {**retry, "verdict": "pending", "why": "a new CircleCI run started during the lookup"}
            if rechecked.get("conclusion") != "success":
                return {**retry, "verdict": "failed", "why": "a new CircleCI run failed during the lookup"}
            return {**retry, "why": "the selected CircleCI run changed during the lookup"}
        try:
            job = circleci_job(pr)
            review = circleci_review_revision(job, src["ref"], head_sha, base_sha)
            if record_timing and job.get("branch") == src["ref"]:
                timing_event("ci-completed", job, head_sha=head_sha)
        except (StoreError, AttributeError, TypeError, ValueError):
            review = "unknown"
        return {**out, "verdict": "fresh", "tree_sha": tree, "macos_required": artifact["macos_required"],
                "review_revision": review,
                "why": "CircleCI checkout evidence matches this PR head and current base"}
    except ValueError as exc:
        return {**out, "why": str(exc)}
    except (AttributeError, KeyError, TypeError, StopIteration):
        return {**out, "why": "the CI providers returned incomplete evidence"}


def cmd_ci_report(pr: str, argv: list[str]) -> None:
    if not re.fullmatch(r"[1-9][0-9]*", pr) or argv not in ([], ["--record-timing"]):
        die("usage: ci-report <pr-number> [--record-timing]", 2)
    if argv and READ_ONLY:
        die("--record-timing needs permission to write the local metrics log", 2)
    app_id = read_profile(CTX.REPO_NAME).get("circleci_checks_app_id")
    if app_id is None:
        die("this repository profile has no CircleCI Checks App", 2)
    print(json.dumps(circleci_report(pr, app_id, record_timing=bool(argv)), indent=2))


def ci_evidence_line(pr: str, fr: dict) -> str:
    """The `EVIDENCE: NONE` line of mode on for a verdict that is not fresh."""
    if fr["verdict"] == "stale":
        return (f"EVIDENCE: NONE stale CI: develop moved {fr['n']} commit(s) since the pull_request run "
                f"{fr['run_id']} was created {fr['run_created_at']}; F ci-refresh {pr} re-tests it")
    if fr["verdict"] == "running":
        return (f"EVIDENCE: NONE CI running: run {fr['run_id']} (created {fr['run_created_at']}) is "
                f"{fr['run_status']}; wait for it")
    return f"EVIDENCE: NONE CI freshness unknown: {fr['why']}; hold, and run F evidence {pr} again next tick"


def ci_check(job: dict, pr: str, head: str) -> None:
    """The freshness step of F evidence, after every other check passed.
    Mode off: nothing. Shadow: one `would` row (reason stale-ci) and no
    change to the answer. On: a verdict other than fresh exits 1."""
    mode = ci_stale_mode()
    if mode == "off":
        return
    fr = ci_freshness(pr, head)
    if fr["run_status"] == "completed" and fr["verdict"] == "fresh":
        timing_event("ci-completed", job, head_sha=head)
    row = {k: fr[k] for k in ("verdict", "run_id", "run_created_at", "run_status", "run_conclusion", "n",
                              "counted", "exempt", "capped", "why")}
    if mode == "shadow":
        ci_log("would", job=job.get("id"), reason="stale-ci", pr=pr, head=head[:9], **row)
        return
    held = fr["verdict"] != "fresh"
    ci_log("hold" if held else "pass", job=job.get("id"), reason="stale-ci", pr=pr, head=head[:9], **row)
    if held:
        next_is("refresh_ci" if fr["verdict"] == "stale" else "hold")
        print(ci_evidence_line(pr, fr))
        sys.exit(1)


def ci_refresh_pending(d: dict) -> bool:
    """F ci-refresh wrote its state (it closes the PR next) and has not seen
    the PR open again: `ci_refresh` with reopened false, at any age. Fix
    round 1 (review par5-1, major 2): unmerged() reads such a PR as open,
    and gc reopens it (ci_closed_by_refresh) instead of closing the job.
    Fix round 2 (review par5-2, minor 4): a refresh that gc ended (`ended`:
    gc moved the job to merged or closed) is not pending."""
    r = d.get("ci_refresh")
    return isinstance(r, dict) and r.get("reopened") is not True and not r.get("ended")


def ci_closed_by_refresh(d: dict, closed_at) -> bool | None:
    """Was this CLOSED PR closed by F ci-refresh (D-d fix 4)? True: the
    job's refresh is pending and the PR's closedAt is no later than
    CI_REFRESH_GRACE after ci_refresh.at. False: no pending refresh, or a
    later close (someone closed it by hand). None: a pending refresh and
    no readable closedAt (keep the job, reopen nothing)."""
    if not ci_refresh_pending(d):
        return False
    c = _iso_epoch(closed_at)
    if c is None:
        return None
    return c <= _num(d["ci_refresh"].get("at")) + CI_REFRESH_GRACE


def _ci_try_reopen(d: dict, pr: str, closed: bool = False) -> tuple[bool, str]:
    """The reopen of F ci-refresh, tried CI_REOPEN_TRIES times, then the
    state read back; when the PR is OPEN, ci_refresh.reopened is saved
    true. (ok, the tip or why not). Never exits on GitHub's answer; every
    gh call has CI_GH_TIMEOUT. `closed` (F ci-refresh saw its close take):
    `closed: true` is saved in the same save as the result, after the
    reopen was tried (Step 5 review 3, minor 1)."""
    err = ""
    for i in range(CI_REOPEN_TRIES):
        try:
            res = gh("pr", "reopen", pr, "--repo", CTX.GH_REPO, timeout=CI_GH_TIMEOUT)
            if res.returncode == 0:
                break
            err = " ".join((res.stderr or "").split())[-120:]
        except (OSError, subprocess.TimeoutExpired) as e:
            err = type(e).__name__
        if i + 1 < CI_REOPEN_TRIES:
            time.sleep(CI_REOPEN_PAUSE)
    info, e2 = _gh_json("pr", "view", pr, "--repo", CTX.GH_REPO, "--json", "state")
    if info is None or info.get("state") != "OPEN":
        why = (err or e2 or f"the PR is {(info or {}).get('state')}")[:200]
        ci_log("refresh", job=d["id"], pr=pr, result="reopen-failed", why=why)
        if closed:
            d = load(d["id"])
            d["ci_refresh"] = {**(d.get("ci_refresh") or {}), "closed": True}
            save(d)
        return False, why
    d = load(d["id"])
    r = dict(d.get("ci_refresh") or {})
    r["reopened"] = True
    if closed:
        r["closed"] = True
    d["ci_refresh"] = r
    save(d)
    ci_log("refresh", job=d["id"], pr=pr, result="ok", tip=(r.get("tip") or "")[:9], n=r.get("n"))
    return True, (r.get("tip") or "")[:9]


def _ci_reopen(d: dict, pr: str, closed: bool = False) -> None:
    """_ci_try_reopen for F ci-refresh: exit 0 when the PR is open again,
    else 2 (nothing is cleared)."""
    ok, why = _ci_try_reopen(d, pr, closed)
    if not ok:
        next_is("retry_now")
        print(f"CI-REFRESH: FAILED PR #{pr} is closed and the reopen failed ({why}); "
              f"run F ci-refresh {pr} again now")
        sys.exit(2)
    print(f"CI-REFRESH: OK PR #{pr} closed and reopened against develop {why}; "
          "wait for the new Release Gate")


def _ci_stale_prs(t: float) -> set:
    """The PRs whose newest F evidence check of mode on in the last
    CI_REFRESH_BUSY seconds (ci-stale-log.jsonl, appended in time order)
    held them for stale CI. Unreadable rows are skipped."""
    newest: dict = {}
    try:
        text = CI_STALE_LOG.read_text(errors="replace")
    except OSError:
        return set()
    for line in text.splitlines():
        try:
            r = json.loads(line)
        except ValueError:
            continue
        if (isinstance(r, dict) and r.get("kind") in ("hold", "pass")
                and t - _num(r.get("at")) < CI_REFRESH_BUSY):
            newest[str(r.get("pr"))] = r
    return {p for p, r in newest.items() if r.get("kind") == "hold" and r.get("verdict") == "stale"}


def _ci_closed(r) -> bool:
    """Was this refresh's close seen (`closed`, or reopened since)? Fix
    round 2 (review par5-2, minor 1): only such a refresh re-tested
    anything; one that died before its close, or whose close was never
    read back, did not."""
    return isinstance(r, dict) and (r.get("closed") is True or r.get("reopened") is True)


def _ci_refreshing(jobs: list[dict], me: str, t: float) -> list[dict]:
    """The other pr-open jobs with a refresh under way: one seen closed and
    younger than CI_REFRESH_BUSY, or one not seen closed (written, its
    close not yet confirmed) and younger than CI_REFRESH_GRACE."""
    out = []
    for j in jobs:
        r = j.get("ci_refresh")
        if j.get("id") == me or j.get("phase") != "pr-open" or not isinstance(r, dict):
            continue
        if t - _num(r.get("at")) < (CI_REFRESH_BUSY if _ci_closed(r) else CI_REFRESH_GRACE):
            out.append(j)
    return out


def _pr_no(j: dict) -> int | None:
    p = str(j.get("pr") or "")
    return int(p) if re.fullmatch(r"[0-9]+", p) else None


def cmd_ci_refresh(pr: str) -> None:
    """`F ci-refresh <pr>` (D-d fix 4 and 6): make GitHub test the PR again
    against today's develop without moving its head, so the head-bound
    evidence stands. Mode on only (any mode: finish a reopen this command
    left undone, when the PR's closedAt shows this command closed it).
    Refused (exit 1): no factory job, a hold, not pr-open, the PR not open,
    CI not stale, this develop tip refreshed already, another PR's refresh
    younger than CI_REFRESH_BUSY (one at a time), an older approved PR
    whose newest check held it for stale CI (it goes first), or
    CI_REFRESH_MAX refreshes on this head (then a hold). `CI-REFRESH: WAIT`
    (exit 1): the newest counted develop commit is younger than
    CI_STALE_MARGIN + CI_REFRESH_SETTLE; a run created now could still
    count it, so run it again next tick. Else it writes `ci_refresh = {tip,
    head, at, n, reopened: false, run}` to the job first, reads the jobs
    back (another session that wrote a refresh at the same time: both back
    off), then closes and reopens the PR in this one process; a close seen
    to take is saved (`closed: true`). Only such a refresh counts for "this
    tip refreshed already", the cap and the one-at-a-time rule (fix round
    2); a close whose result cannot be read (twice) exits 2 with the state
    kept and never reopens. Exit 0 done, 2 the PR may be closed: run it
    again now, 4 Linear, 5 GitHub unreachable before anything changed."""
    if not re.fullmatch(r"[0-9]+", pr):
        die("usage: ci-refresh <pr-number>")
    jobs = all_jobs()
    # PR numbers repeat across repos: only the current repo's jobs (F --repo).
    d = next((j for j in jobs if str(j.get("pr")) == pr and job_repo(j) == CTX.REPO_NAME), None)
    if d is None:
        print(f"CI-REFRESH: REFUSED no factory job for PR #{pr}")
        sys.exit(1)
    info, err = _gh_json("pr", "view", pr, "--repo", CTX.GH_REPO, "--json",
                         "state,headRefOid,headRefName,closedAt")
    if info is None:
        die(f"GitHub unreachable: {err}; run again later", 5)
    if info.get("state") == "CLOSED" and ci_closed_by_refresh(d, info.get("closedAt")):
        _ci_reopen(d, pr)
        return
    mode = ci_stale_mode()

    def refuse(why: str) -> None:
        print(f"CI-REFRESH: REFUSED {why}")
        sys.exit(1)
    if mode != "on":
        refuse(f"the ci-stale mode is {mode}; F ci-refresh closes and reopens a PR in mode on only")
    if d.get("hold"):
        refuse(f"on hold: {d['hold']}")
    if d.get("phase") != "pr-open":
        refuse(f"job is {d.get('phase')}, not pr-open")
    if info.get("state") != "OPEN" or info.get("headRefName") != d.get("branch"):
        refuse(f"PR #{pr} is {info.get('state')} on {info.get('headRefName')}, not the open job branch")
    head = str(info.get("headRefOid") or "")
    fr = ci_freshness(pr, head)
    if fr["verdict"] != "stale":
        refuse(f"CI is {fr['verdict']}: {fr['why']}")
    old = d.get("ci_refresh") if isinstance(d.get("ci_refresh"), dict) else {}
    if fr["tip"] and old.get("tip") == fr["tip"] and _ci_closed(old):
        refuse(f"PR #{pr} was refreshed for develop {fr['tip'][:9]} already; wait for its run")
    t = time.time()
    settle = CI_STALE_MARGIN + CI_REFRESH_SETTLE
    if fr["newest_at"] is not None and t - fr["newest_at"] < settle:
        left = int(fr["newest_at"] + settle - t) + 1
        print(f"CI-REFRESH: WAIT develop moved {int(max(0, t - fr['newest_at']))} s ago; a run created now "
              f"could still miss it: run F ci-refresh {pr} again in {left} s (next tick)")
        sys.exit(1)
    busy = _ci_refreshing(jobs, d["id"], t)
    if busy:
        refuse(f"PR #{busy[0].get('pr')} is being re-tested; one refresh at a time")
    stale = _ci_stale_prs(t)
    older = sorted((j for j in jobs if j.get("id") != d["id"] and j.get("phase") == "pr-open"
                    and not j.get("hold") and ((j.get("decision") or {}).get("verdict") == "APPROVE")
                    and str(j.get("pr")) in stale and _pr_no(j) is not None and _pr_no(j) < int(pr)),
                   key=_pr_no)
    if older:
        refuse(f"PR #{older[0].get('pr')} is older and its CI is stale too; it is re-tested first")
    n = int(_num(old.get("n"))) if old.get("head") == head else 0
    if n and not _ci_closed(old):
        n -= 1                 # that refresh closed nothing: it does not count
    if n >= CI_REFRESH_MAX:
        d["hold"] = (f"ci refresh: {n} refreshes on head {head[:9]} and develop still moves; merge by hand "
                     "or wait for a quiet develop")
        d["hold_by"] = "session"
        save(d)
        ci_log("refresh", job=d["id"], pr=pr, result="cap", n=n)
        refuse(f"{n} refreshes on this head; the job is on hold")
    d["ci_refresh"] = {"tip": fr["tip"], "head": head, "at": now(), "n": n + 1, "reopened": False,
                       "run": fr["run_id"]}
    save(d)
    # Two sessions may both have passed the busy check: read back, and back
    # off on any other refresh written meanwhile (the next tick goes again).
    rivals = _ci_refreshing(all_jobs(), d["id"], time.time())
    if rivals:
        d = load(d["id"])
        if old:
            d["ci_refresh"] = old
        else:
            d.pop("ci_refresh", None)
        save(d)
        ci_log("refresh", job=d["id"], pr=pr, result="race", on=str(rivals[0].get("pr")))
        refuse(f"PR #{rivals[0].get('pr')} started a refresh at the same time; one refresh at a time")
    try:
        gh("pr", "close", pr, "--repo", CTX.GH_REPO, timeout=CI_GH_TIMEOUT)
    except (OSError, subprocess.TimeoutExpired):
        pass
    info, err = _gh_json("pr", "view", pr, "--repo", CTX.GH_REPO, "--json", "state")
    if info is None:
        info, err = _gh_json("pr", "view", pr, "--repo", CTX.GH_REPO, "--json", "state")   # once more
    if info is None:
        # Closed or not, nobody knows: keep the state (gc's closedAt test and
        # the next call sort it out) and never reopen a PR that may be open.
        ci_log("refresh", job=d["id"], pr=pr, result="close-unknown", why=(err or "")[:200])
        next_is("retry_now")
        print(f"CI-REFRESH: FAILED PR #{pr}: the close was sent and its result could not be read ({err}); "
              f"run F ci-refresh {pr} again now")
        sys.exit(2)
    if info.get("state") != "CLOSED":
        d = load(d["id"])
        if old:
            d["ci_refresh"] = old
        else:
            d.pop("ci_refresh", None)
        save(d)
        ci_log("refresh", job=d["id"], pr=pr, result="close-failed", why=(err or info.get("state") or "")[:200])
        next_is("retry_now")
        print(f"CI-REFRESH: FAILED the close of PR #{pr} did not take; nothing changed")
        sys.exit(2)
    # Step 5 review 3, minor 1: no save between the close and the reopen
    # (a Linear outage or a lost CAS there left the PR closed). The reopen
    # runs at once; `closed: true` is saved with its result.
    _ci_reopen(d, pr, closed=True)


def ci_stats() -> dict:
    """The `ci_stale` block of F stats (modes shadow and on): the checks by
    verdict, one per (PR, head, run, verdict), and the refreshes."""
    rows, bad = [], 0
    try:
        text = CI_STALE_LOG.read_text(errors="replace")
    except OSError:
        text = ""
    for line in text.splitlines():
        try:
            r = json.loads(line)
        except ValueError:
            bad += 1
            continue
        if isinstance(r, dict):
            rows.append(r)
        else:
            bad += 1
    checks = {}
    for r in rows:
        if r.get("kind") in ("would", "hold", "pass"):
            checks[(r.get("pr"), r.get("head"), r.get("run_id"), r.get("verdict"))] = r
    by: dict = {}
    for r in checks.values():
        by[str(r.get("verdict"))] = by.get(str(r.get("verdict")), 0) + 1
    ref = [r for r in rows if r.get("kind") == "refresh"]
    return {"mode": ci_stale_mode(), "rows": len(rows), "bad": bad, "checks": len(checks),
            "by_verdict": dict(sorted(by.items())),
            "stale_prs": sorted({str(r.get("pr")) for r in checks.values() if r.get("verdict") == "stale"}),
            "exempt_commits": sum(int(_num(r.get("exempt"))) for r in checks.values()),
            "refreshes": {x: sum(1 for r in ref if r.get("result") == x)
                          for x in ("ok", "reopen-failed", "close-failed", "close-unknown", "cap", "race")},
            "skip_tokens": {"refused": sum(1 for r in rows if r.get("kind") == "skip-token" and r.get("refused")),
                            "seen": sum(1 for r in rows if r.get("kind") == "skip-token")}}


def cmd_evidence(pr: str) -> tuple[dict, str]:
    """Exit 0 only when a factory APPROVE covers the PR's current head.

    POLICY escalations ([needs decision] PRs) never qualify: they wait for the
    human. Any push after the review (a conflict fix, a rebase) moves the head
    and voids the evidence. A UI change also needs its before/after
    screenshots in front of the human, and every PR needs a Claude Code
    review that passed on its current head (`pr-review`, run by the review
    loop). The owner may waive either, for the current PR head only, with
    `set <job> screenshots=waived` or `pr_review=waived` at their terminal.
    GOO-827: a lens's CHANGES of the final round counts when the owner
    waived that lens on the PR head (`set <job> waive:<lens>=<head>`, or
    `F resolve`); the OK line names it (`waived=<lens>@<sha7>`)."""
    # PR numbers repeat across repos: only the current repo's jobs (F --repo).
    job = next((d for d in shared_jobs() if str(d.get("pr")) == pr and job_repo(d) == CTX.REPO_NAME),
               None)
    if not job:
        outside_review_hint(pr)
        print(f"EVIDENCE: NONE no factory job for PR #{pr}"); sys.exit(1)
    job = merge(job, read_local(job["id"]))
    if job.get("hold"):
        print(f"EVIDENCE: NONE on hold: {job['hold']}"); sys.exit(1)
    if job.get("phase") != "pr-open":
        print(f"EVIDENCE: NONE job is {job.get('phase')}, not pr-open"); sys.exit(1)
    first = (job.get("decision") or {}).get("verdict") or ""
    if first != "APPROVE":
        print(f"EVIDENCE: NONE decision is {first or 'missing'}, needs the human"); sys.exit(1)
    why = saved_answer_problem(job, local=job.get("home") in (None, host()))
    recorded = any("answer_sha" in row for row in job.get("reopens") or [])
    if recorded and job["decision"].get("answers_sha") != saved_answer_set(job):
        why = why or "the home Mac has not verified the saved owner answers for this approval"
    why = why or provisional_problem(job)
    if why:
        print(f"EVIDENCE: NONE {why}"); sys.exit(1)
    res = gh_pr("pr", "view", pr, "--repo", CTX.GH_REPO, "--json", "headRefOid,headRefName,files")
    if res.returncode != 0:
        next_is("retry_next_tick")
        die("gh pr view failed")
    info = json.loads(res.stdout)
    if info["headRefName"] != job["branch"]:
        print("EVIDENCE: NONE PR head branch is not the job branch"); sys.exit(1)
    head_sha = info["headRefOid"]
    why = repair_head_problem(job, head_sha)
    if why:
        print(f"EVIDENCE: NONE {why}"); sys.exit(1)
    dh = (job.get("decision") or {}).get("head")
    if dh and dh != head_sha:  # a decision without HEAD predates the line: accepted
        print(f"EVIDENCE: NONE the approver decided on head {dh[:9]}, not the PR head "
              f"{head_sha[:9]}"); sys.exit(1)
    rnd = str(job.get("round"))
    lenses = job.get("lenses_round", {}).get(rnd) or []
    if not lenses:
        print("EVIDENCE: NONE no recorded review round"); sys.exit(1)
    files = [f.get("path") or "" for f in info.get("files") or []]
    if verify_gated(job) and not job.get("verify_pin"):
        # A Mac left on off or shadow let it through (section 6.6).
        print("EVIDENCE: NONE no verification plan (job created after the gate date)")
        sys.exit(1)
    none_problem = verify_none_problem(job, files)
    if none_problem:
        print(f"EVIDENCE: NONE {none_problem}")
        sys.exit(1)
    repair = authorized_repair_round(job)
    probs = lens_problems(lenses, files, rnd, need_verify=verify_needed(job, files), need_xmodel=repair)
    if probs:
        print(f"EVIDENCE: NONE {probs[0]}"); sys.exit(1)
    shots = str(job.get("screenshots") or "")
    if "ui" in lenses and (not shots or (shots.startswith("waived") and shots != f"waived:{head_sha}")):
        print("EVIDENCE: NONE UI change without before/after screenshots"
              + (" (the waiver covers an older head)" if shots.startswith("waived") else ""))
        sys.exit(1)
    recorded = (job.get("verdicts") or {}).get(rnd) or {}
    waived_here = []
    for lens in lenses:
        v = recorded.get(lens) or {}
        if repair and lens == "xmodel" and v.get("base") != job["base_sha"]:
            print("EVIDENCE: NONE authorized repair needs a cross-model review on the current base")
            sys.exit(1)
        if lens == VERIFY_LENS:
            why = verify_evidence_problem(job, rnd, v, head_sha)
            if why:
                print(f"EVIDENCE: NONE {why}")
                sys.exit(1)
            continue
        dec = job.get("decision") or {}
        if (lens == "xmodel" and v.get("verdict") == "CHANGES" and v.get("head") == head_sha
                and dissent_ok(job, rnd, head_sha, "APPROVE" if dec.get("verdict") == "APPROVE"
                               else "", None)):
            continue  # cross-model dissent at the cap, approved after the owner answered
        if (v.get("verdict") == "CHANGES" and v.get("head") == head_sha
                and lens_waived(job, lens, head_sha, rnd)):
            waived_here.append(lens)   # GOO-827: the owner waived it on this head
            continue
        if v.get("verdict") != "PASS" or v.get("head") != head_sha:
            print(f"EVIDENCE: NONE {lens} review does not PASS on PR head {head_sha[:9]}")
            sys.exit(1)
    why = writers_evidence_problem(job, lenses, recorded)
    if why:
        print(f"EVIDENCE: NONE {why}")
        sys.exit(1)
    # The owner's waiver for this head stands over a review's CHANGES on it.
    waived = job.get("pr_review") == f"waived:{head_sha}"
    if job.get("pr_review_changes") == head_sha and not waived:
        print(f"EVIDENCE: NONE a Claude Code review asked for changes on PR head {head_sha[:9]}")
        sys.exit(1)
    if job.get("pr_review") not in (head_sha, f"waived:{head_sha}"):
        print(f"EVIDENCE: NONE no Claude Code review passed on PR head {head_sha[:9]} yet")
        sys.exit(1)
    ci_check(job, pr, head_sha)   # ci-stale mode off: returns at once, no call
    print(f"EVIDENCE: OK job={job['id']} round={rnd} lenses={','.join(lenses)} head={head_sha}"
          f" pr_review={job['pr_review'][:16]}"
          + (f" waived={','.join(f'{x}@{head_sha[:7]}' for x in waived_here)}" if waived_here else ""))
    return job, head_sha   # for F merge / F ready (GOO-872)


def cmd_merge_gate(action: str, argv: list[str]) -> None:
    """F merge|ready <pr> [--repo NAME] (GOO-872, finding 1): the only way a
    factory PR is merged or marked ready; gh-guard denies raw `gh pr merge`
    and `gh pr ready` of factory PRs. Both run `F evidence` on the PR's
    current head and refuse unless it is OK, then read the PR again through
    pr_view_checked (the job's own head branch, in this repository) and
    refuse when its head is not the one the evidence covers. merge squashes
    with --match-head-commit that head, so GitHub refuses it when someone
    pushed since; it refuses a draft (F ready first). ready marks a draft
    ready for review; a PR that is not a draft is left as it is.
    Exit 0: merged, marked ready, or nothing to mark. 1: refused (the
    `EVIDENCE: NONE` reasons, a PR that is not the job's, a head that
    moved, a closed PR, a draft to merge, or GitHub refused). 2: usage, or
    the evidence's GitHub read failed. 4: Linear unreachable. 5: GitHub did
    not answer: read the PR's state before running it again. 6: a helper
    bug."""
    usage = f"usage: {action} <pr-number> [--repo NAME]"
    if not argv or not re.fullmatch(r"[0-9]+", argv[0]):
        die(usage)
    if argv[1:]:
        if len(argv) != 3 or argv[1] != "--repo":
            die(usage)
        use_repo(argv[2])
    pr, word = argv[0], action.upper()
    job, head_sha = cmd_evidence(pr)   # exits unless EVIDENCE: OK on the PR's head

    def refuse(why: str) -> None:
        print(f"{word}: REFUSED {why}")
        sys.exit(1)
    info = pr_view_checked(job, pr, ("headRefOid", "state", "isDraft"))
    if info.get("state") != "OPEN":
        refuse(f"PR #{pr} is {info.get('state') or 'not open'}")
    if info.get("headRefOid") != head_sha:
        refuse(f"PR #{pr}'s head is {str(info.get('headRefOid') or '?')[:9]}, not {head_sha[:9]} "
               "that the evidence covers: someone pushed; run it again")
    if action == "ready":
        if not info.get("isDraft"):
            next_is("continue")   # nothing stops the merge: go on (GOO-872)
            print(f"READY: #{pr} is not a draft; nothing to do (head={head_sha})")
            return
        res = gh_pr("pr", "ready", pr, "--repo", CTX.GH_REPO)
    else:
        if info.get("isDraft"):
            refuse(f"PR #{pr} is a draft: run F ready {pr} first")
        res = gh_pr("pr", "merge", pr, "--repo", CTX.GH_REPO, "--squash",
                    "--match-head-commit", head_sha)
    if res.returncode == GH_TIMED_OUT:
        die(f"gh pr {action} #{pr} did not answer in time: read the PR's state (gh pr view) "
            "before running it again", 5)
    if res.returncode != 0:
        refuse("GitHub said: " + " ".join((res.stderr or res.stdout or "").split())[-300:])
    print(f"{'MERGED' if action == 'merge' else 'READY'}: #{pr} job={job['id']} head={head_sha}")


# GOO-884: F checks reads a PR's statusCheckRollup, so the loops stop
# parsing `gh pr checks`. A check run is judged by `.status`: one that is
# not COMPLETED is pending (its conclusion is empty while it runs). A
# COMPLETED run is green with one of CHECKS_GREEN and failed with one of
# CHECKS_FAILED. Any other conclusion (CANCELLED, STALE: nothing for the
# branch to fix) reads pending, its name marked with it, so a loop holds the
# PR and never sends it back for it. A status context is judged by `.state`.
CHECKS_USAGE = "usage: checks <pr-number> [--repo NAME] [--json]"
CHECKS_GREEN = ("SUCCESS", "SKIPPED", "NEUTRAL")
CHECKS_FAILED = ("FAILURE", "TIMED_OUT", "STARTUP_FAILURE", "ACTION_REQUIRED")
CHECKS_CONTEXT_FAILED = ("FAILURE", "ERROR")
# The name statusCheckRollup gives NOUS's CI_WORKFLOW (`workflowName`). F
# ci-refresh cancels its run in progress; that run's checks (its Release Gate
# reads FAILURE) are skipped: a run id in `detailsUrl` at or below the job's
# ci_refresh.run (run ids only grow).
CI_REFRESH_WORKFLOW_NAME = "Test Pipeline"
CHECKS_RUN_ID = re.compile(r"/actions/runs/([0-9]+)(?:/|$)")


def check_state(c: dict) -> str:
    """green, pending or failed: one statusCheckRollup entry."""
    if c.get("__typename") == "StatusContext" or ("state" in c and "status" not in c):
        st = str(c.get("state") or "").upper()
        return "green" if st == "SUCCESS" else "failed" if st in CHECKS_CONTEXT_FAILED else "pending"
    if str(c.get("status") or "").upper() != "COMPLETED":
        return "pending"
    concl = str(c.get("conclusion") or "").upper()
    return "green" if concl in CHECKS_GREEN else "failed" if concl in CHECKS_FAILED else "pending"


def checks_summary(rollup, refresh_run: int | None) -> dict:
    """The rollup's check names by state ({green, pending, failed,
    skipped}) and its `state`: FAILED, PENDING, GREEN or NONE (no check
    reported yet). `refresh_run`: the job's ci_refresh.run; every check of
    CI_REFRESH_WORKFLOW_NAME from that run or an older one is skipped, and
    until a newer run of it shows up the checks are pending."""
    out: dict = {"green": [], "pending": [], "failed": [], "skipped": []}
    newer = False
    for c in rollup if isinstance(rollup, list) else []:
        if not isinstance(c, dict):
            continue
        name = str(c.get("name") or c.get("context") or "?")
        m = CHECKS_RUN_ID.search(str(c.get("detailsUrl") or ""))
        if refresh_run is not None and c.get("workflowName") == CI_REFRESH_WORKFLOW_NAME:
            if m and int(m.group(1)) <= refresh_run:
                out["skipped"].append(name)
                continue
            newer = True
        st = check_state(c)
        concl = str(c.get("conclusion") or "").lower()
        if st == "pending" and concl and "state" not in c:
            name = f"{name} ({concl})"   # a completed run that did not finish its job
        out[st].append(name)
    if out["skipped"] and not newer:
        out["pending"].append(f"{CI_REFRESH_WORKFLOW_NAME} (the run after F ci-refresh has not started)")
    out["state"] = ("FAILED" if out["failed"] else "PENDING" if out["pending"]
                    else "GREEN" if out["green"] else "NONE")
    return out


def cmd_checks(pr: str, argv: list[str]) -> None:
    """`F checks <pr> [--repo NAME] [--json]`: the PR's checks as pending,
    green and failed, with the failing names, and `next`: continue (green),
    hold (pending, or none reported yet), rework (failed, on the PR of a
    pr-open factory job) or report (failed, any other PR). Exit 0 green, 1
    otherwise, 2 usage, 4 Linear (a factory PR's job), 5 GitHub unreachable.
    A factory PR (head `factory/...`) is matched to its job, which names the
    run F ci-refresh cancelled; no other PR reads Linear."""
    as_json = "--json" in argv
    rest = [a for a in argv if a != "--json"]
    if rest[:1] == ["--repo"] and len(rest) == 2:
        use_repo(rest[1])
    elif rest:
        die(CHECKS_USAGE)
    if not re.fullmatch(r"[1-9][0-9]*", pr):
        die(CHECKS_USAGE)
    res = gh_pr("pr", "view", pr, "--repo", CTX.GH_REPO, "--json",
                "state,headRefName,headRefOid,headRepository,statusCheckRollup")
    try:
        info = json.loads(res.stdout) if res.returncode == 0 else None
    except ValueError:
        info = None
    if not isinstance(info, dict):
        die(f"could not read PR #{pr} on GitHub ({' '.join((res.stderr or '').split())[-200:]}); "
            "run it again later", 5)
    job = None
    head_ref = str(info.get("headRefName") or "")
    if head_ref.startswith("factory/"):
        hr = info.get("headRepository")
        same = same_gh_repo(hr.get("nameWithOwner") if isinstance(hr, dict) else None)
        job = next((d for d in shared_jobs() if str(d.get("pr")) == pr and job_repo(d) == CTX.REPO_NAME
                    and d.get("branch") == head_ref and same), None)
    run = ((job or {}).get("ci_refresh") or {}).get("run")
    run = int(run) if isinstance(run, int) or (isinstance(run, str) and run.isdigit()) else None
    s = checks_summary(info.get("statusCheckRollup"), run)
    action = {"GREEN": "continue", "PENDING": "hold", "NONE": "hold"}.get(s["state"]) or (
        "rework" if job and job.get("phase") == "pr-open" else "report")
    if as_json:
        print(json.dumps(with_next({"pr": int(pr), "head": info.get("headRefOid"), "pr_state": info.get("state"),
                                    "job": job["id"] if job else None, **s}, action)))
    else:
        next_is(action)
        print(f"CHECKS: {s['state']} green={len(s['green'])} pending={len(s['pending'])} "
              f"failed={len(s['failed'])}" + (f" skipped={len(s['skipped'])}" if s["skipped"] else "")
              + f" head={str(info.get('headRefOid') or '?')[:9]}" + (f" job={job['id']}" if job else ""))
        for k in ("failed", "pending"):
            for name in s[k]:
                print(f"- {k}: {name}")
        for name in s["skipped"]:
            print(f"- skipped: {name} (a run F ci-refresh replaced)")
    sys.exit(0 if s["state"] == "GREEN" else 1)


EXTERNAL_MAX = 2_000_000


def cmd_external(job: str, argv: list[str]) -> None:
    """F external <job> <file> [--source NAME]: keep a review made outside
    the factory's rounds (an independent agent, /code-review, Codex rescue,
    a person's notes) in <job folder>/external/, where the approver and the
    next builder read it, instead of in a session scratchpad that a reboot
    clears. The file is copied (text, at most 2 MB) to
    external/<UTC stamp>-<source>-<name>; the original stays. Local to this
    Mac, like the job folder; never published."""
    src_arg = argv[0] if argv and not argv[0].startswith("-") else None
    source = flag(argv, "--source") or "review"
    if not src_arg or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,39}", source):
        die("usage: external <job> <file> [--source NAME]  (NAME: letters, digits, . _ -)")
    d = load(job)
    folder = JOBS / d["id"]
    if not folder.is_dir():
        die(f"no job folder for {job} on this Mac; save the review on its home Mac", 2)
    src = Path(src_arg).expanduser()
    if src.is_symlink() or not src.is_file():
        die(f"{src_arg} is not a regular file", 2)
    data = src.read_bytes()[:EXTERNAL_MAX + 1]
    if len(data) > EXTERNAL_MAX:
        die(f"{src_arg} is over {EXTERNAL_MAX} bytes; save a summary", 2)
    try:
        data.decode("utf-8")
    except UnicodeDecodeError:
        die(f"{src_arg} is not UTF-8 text", 2)
    name = re.sub(r"[^A-Za-z0-9._-]", "-", src.name)[:80].lstrip(".-") or "review.md"
    out_dir = folder / "external"
    out_dir.mkdir(exist_ok=True)
    stamp_ = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
    dest = out_dir / f"{stamp_}-{source}-{name}"
    k = 1
    while dest.exists():
        k += 1
        dest = out_dir / f"{stamp_}-{source}-{k}-{name}"
    with open(dest, "xb") as f:
        f.write(data)
    print(json.dumps({"id": d["id"], "saved": str(dest), "bytes": len(data)}))


def _outside_head(pr: str) -> str | None:
    row, err = _gh_json("pr", "view", pr, "--repo", CTX.GH_REPO,
                        "--json", "number,state,headRefOid")
    if (not err and isinstance(row, dict) and str(row.get("number")) == pr
            and row.get("state") == "OPEN" and isinstance(row.get("headRefOid"), str)
            and re.fullmatch("[0-9a-f]{40}", row["headRefOid"])):
        return row["headRefOid"]
    return None


def _outside_folder(pr: str) -> list[str]:
    return ["review", "outside", *CTX.GH_REPO.lower().split("/"), pr]


def _outside_review_head(raw: bytes) -> str | None:
    try:
        lines = raw.decode("utf-8").replace("\r\n", "\n").split("\n", 2)
    except UnicodeDecodeError:
        return None
    if (len(lines) >= 2 and lines[0] in ("VERDICT: PASS", "VERDICT: CHANGES")
            and re.fullmatch("HEAD: [0-9a-f]{40}", lines[1])):
        return lines[1][6:]
    return None


def _save_outside_review(fd: int, name: str, raw: bytes) -> None:
    """Publish only a complete review, without replacing a concurrent writer."""
    fcntl.flock(fd, fcntl.LOCK_EX)
    try:
        _publish_outside_review(fd, name, raw)
    finally:
        fcntl.flock(fd, fcntl.LOCK_UN)


def _publish_outside_review(fd: int, name: str, raw: bytes) -> None:
    # Recover an interrupted link/unlink publication from an earlier writer.
    try:
        saved = os.stat(name, dir_fd=fd, follow_symlinks=False)
    except FileNotFoundError:
        saved = None
    if saved and stat.S_ISREG(saved.st_mode) and saved.st_nlink == 2 and not saved.st_mode & 0o077:
        for stage in os.listdir(fd):
            if not re.fullmatch(r"\.review-[0-9a-f]{32}\.tmp", stage):
                continue
            candidate = os.stat(stage, dir_fd=fd, follow_symlinks=False)
            if (candidate.st_dev, candidate.st_ino) != (saved.st_dev, saved.st_ino):
                continue
            check = os.open(stage, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
            try:
                actual = os.fstat(check)
                if (actual.st_dev, actual.st_ino, actual.st_nlink) != (saved.st_dev, saved.st_ino, 2):
                    continue
                with os.fdopen(check, "rb", closefd=False) as stream:
                    if stream.read(len(raw) + 1) != raw:
                        continue
                os.unlink(stage, dir_fd=fd)
            finally:
                os.close(check)
            break
    if _artifact_raw(fd, name, complete=True) == raw:
        return
    tmp = f".review-{os.urandom(16).hex()}.tmp"
    out = os.open(tmp, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW, 0o600, dir_fd=fd)
    try:
        with os.fdopen(out, "wb") as f:
            if f.write(raw) != len(raw):
                raise OSError("short review write")
            f.flush()
            os.fsync(f.fileno())
        try:
            os.link(tmp, name, src_dir_fd=fd, dst_dir_fd=fd, follow_symlinks=False)
        except FileExistsError:
            if _artifact_raw(fd, name, complete=True) != raw:
                die("outside review archive entry is unreadable or changed")
    finally:
        os.unlink(tmp, dir_fd=fd)


def cmd_outside_review(pr: str) -> None:
    """Archive stdin for an outside PR. No writer authentication or evidence credit."""
    if not re.fullmatch("[1-9][0-9]*", pr) or sys.stdin.isatty():
        die("usage: pr-review --outside <pr-number> < review.md")
    limit = 4 * DOC_MAX
    raw = sys.stdin.buffer.read(limit + 1)
    head = _outside_review_head(raw)
    if not head or len(raw) > limit:
        die(f"expected UTF-8 review up to {limit} bytes with VERDICT: PASS|CHANGES and HEAD: <sha>")
    if any(str(j.get("pr")) == pr and job_repo(j) == CTX.REPO_NAME for j in shared_jobs()):
        die("use pr-review <job> for a Factory PR")
    current = _outside_head(pr)
    if not current:
        die("cannot confirm an open PR on GitHub", 5)
    if head != current:
        die("review HEAD is stale, review this revision again")
    parts = [*_outside_folder(pr), head]
    name = hashlib.sha256(raw).hexdigest() + ".md"
    try:
        fd = _dir_chain(FACTORY, parts, create=True)
        try:
            _save_outside_review(fd, name, raw)
        finally:
            os.close(fd)
    except OSError:
        die("cannot save the outside review archive")
    print(f"Archived advisory review at {FACTORY.joinpath(*parts, name)}")


def outside_review_hint(pr: str) -> None:
    """Only query GitHub when this Mac has an archive. Never return a verdict."""
    if not re.fullmatch("[1-9][0-9]*", pr):
        return
    parts = _outside_folder(pr)
    try:
        os.close(_dir_chain(FACTORY, parts))
        head = _outside_head(pr)
        if not head:
            return
        fd = _dir_chain(FACTORY, [*parts, head])
        try:
            with os.scandir(fd) as entries:
                for entry in entries:
                    if re.fullmatch(r"[0-9a-f]{64}\.md", entry.name):
                        raw = _artifact_raw(fd, entry.name, complete=True)
                        if (raw and hashlib.sha256(raw).hexdigest() + ".md" == entry.name
                                and _outside_review_head(raw) == head):
                            print(f"Local advisory reviews for this head in {FACTORY.joinpath(*parts, head)}",
                                  file=sys.stderr)
                            return
        finally:
            os.close(fd)
    except OSError:
        return


def cmd_pr_review(job: str) -> None:
    """Record the Claude Code review of a factory PR, which the review loop's
    factory-pr-reviewer agent writes to <job folder>/pr-review.md:
    `VERDICT: PASS|CHANGES`, `HEAD: <sha>`, then the findings. A PASS on the
    PR's current head sets pr_review, which `evidence` requires. Exit 0: PASS
    recorded. 1: CHANGES. 2: malformed, not the PR's current head, or a PASS
    that is not the factory-pr-reviewer's file, unchanged since its write,
    where the writer check is on (GOO-906). 5: GitHub did not answer in time
    (GOO-876)."""
    d = load(job)
    if d.get("phase") != "pr-open" or not d.get("pr"):
        die(f"job is {d.get('phase')}; only a pr-open job with a PR gets a PR review", 2)
    raw = None
    try:
        fd = _artifact_job_fd(job)
    except (OSError, ValueError):
        pass
    else:
        try:
            raw = _artifact_raw(fd, "pr-review.md")
        finally:
            os.close(fd)
    # GOO-906: read once; the verdict and the writer check are on these bytes.
    review = None if raw is None else _artifact_decode(raw)
    verdict, h, _ = _review_header_lines((review or "").splitlines())
    if review is None or verdict not in ("VERDICT: PASS", "VERDICT: CHANGES"):
        die("pr-review.md must start with `VERDICT: PASS|CHANGES` then `HEAD: <sha>`", 2)
    # GOO-876: with a timeout (gh_pr), so a stalled GitHub never holds the lease.
    res = gh_pr("pr", "view", str(d["pr"]), "--repo", CTX.GH_REPO, "--json", "headRefOid")
    if res.returncode == GH_TIMED_OUT:
        die("gh pr view did not answer in time; nothing was recorded: run it again later", 5)
    if res.returncode != 0:
        die("gh pr view failed", 2)
    pr_head = json.loads(res.stdout)["headRefOid"]
    if h != pr_head:
        die(f"review HEAD {h[:9] or '-'} is not the PR head {pr_head[:9]}; review again", 2)
    if d.get("pr_review") == f"waived:{h}":
        die(f"the owner waived the review on {h[:9]}; nothing is recorded on that head", 1)
    if verdict == "VERDICT: PASS":
        why = pr_review_writer_problem(d, hashlib.sha256(raw).hexdigest())
        if why:
            die(f"the PASS is not recorded: {why}", 2)
    # A CHANGES recorded before reviews were published to Linear left no
    # findings to rework from: that head may be reviewed again.
    legacy = ((d.get("docs") or {}).get("pr-review") or {}).get("head") != h
    if verdict == "VERDICT: PASS" and d.get("pr_review_changes") == h and not legacy:
        # Two review sessions on one head: a CHANGES on it stands.
        die(f"a Claude Code review already asked for changes on {h[:9]}; a PASS on the same "
            "head does not override it", 1)
    if verdict == "VERDICT: CHANGES":
        # Recorded, so the review loop skips this head from now on, even
        # when the rework is refused at the round cap.
        d["pr_review_changes"] = h
        if d.get("pr_review") == h:
            d.pop("pr_review")  # a PASS from a parallel session no longer counts
        save(d, pr_review=(h, review))
        print(f"PR-REVIEW: CHANGES on {h[:9]}")
        sys.exit(1)
    d["pr_review"] = h
    if d.get("pr_review_changes") == h:  # only a legacy CHANGES gets here
        d["pr_review_changes"] = None
    save(d, pr_review=(h, review))
    print(f"PR-REVIEW: PASS recorded on {h[:9]}")


def publish_pr_review(d: dict, h: str, text: str) -> None:
    """Mirror the latest PR review into the job's `pr-review` Linear document,
    from whichever Mac ran it: the home Mac reworks from it (docs.pr-review in
    `show`). A failure warns, never blocks."""
    if not d.get("linear"):
        return
    body = f"## pr-review-{h[:9]}.md\n\n{text.strip()}\n"[:DOC_MAX]
    docs = d.setdefault("docs", {})
    cur = docs.get("pr-review") or {}
    sha = hashlib.sha1(body.encode()).hexdigest()
    if cur.get("sha") == sha:
        return
    try:
        res = STORE.put_doc(d["linear"], cur.get("id"), f"Factory {d['id']} · pr-review", body)
    except StoreError as e:
        print(f"factory: could not publish the pr-review document: {e}", file=sys.stderr)
        return
    docs["pr-review"] = {"id": res["id"], "url": res.get("url"), "sha": sha, "head": h}


def epoch(when: str | None) -> float | None:
    """Seconds since the epoch for an ISO time. A time without an offset is
    this Mac's local time (escalated_at is written that way)."""
    if not when:
        return None
    try:
        t = dt.datetime.fromisoformat(when.replace("Z", "+00:00"))
    except ValueError:
        return None
    return (t if t.tzinfo else t.astimezone()).timestamp()


def cmd_review_target(issue: str, pinned: str = "") -> None:
    """Resolve the implementing PR before the review loop changes Linear state."""
    if not re.fullmatch(r"[A-Z][A-Z0-9]*-[1-9][0-9]*", issue) or (pinned and not re.fullmatch(r"[1-9][0-9]*", pinned)):
        die("usage: review-target ISSUE [factory-pr]")
    fields = "number,state,baseRefName,title,body,headRefName,mergedAt"
    hits, err = _gh_json("pr", "list", "--repo", CTX.GH_REPO, "--state", "all",
                         "--search", f'"{issue}"', "--json", fields, "--limit", "200")
    if err or not isinstance(hits, list) or len(hits) >= 200:
        die("Incomplete PR search. Leave the issue unchanged.", 5)
    if pinned:
        # A job PR need not mention the key. Read its state directly, too.
        job_pr, err = _gh_json("pr", "view", pinned, "--repo", CTX.GH_REPO, "--json", fields)
        if err or not isinstance(job_pr, dict) or job_pr.get("number") != int(pinned):
            die("Cannot verify the job PR. Leave the issue unchanged.", 5)
        hits = [p for p in hits if not isinstance(p, dict) or p.get("number") != int(pinned)] + [job_pr]
    claims = claiming_prs(issue, hits)
    if claims is None or any(p.get("state") not in ("MERGED", "CLOSED", "OPEN")
                             or not isinstance(p.get("baseRefName"), str) or not p["baseRefName"] for p in hits):
        die("Invalid PR search result. Leave the issue unchanged.", 5)
    if pinned and job_pr["baseRefName"] != CTX.BASE_BRANCH:
        die("The job PR targets a different branch. Leave the issue unchanged.", 5)
    candidates = [p for p in hits if p["baseRefName"] == CTX.BASE_BRANCH
                  and (str(p["number"]) == pinned or p["number"] in claims)]
    merged = [p for p in candidates if p["state"] == "MERGED"]
    other = [p for p in candidates if p["state"] != "MERGED"]
    # A passing reference or a follow-up is not evidence of completion.
    def implements(p):
        return (str(p["number"]) == pinned or body_closes_issue(p["body"], issue)
                or (pinned and re.search(rf"(?im)^\s*supersedes[ \t]+#{pinned}(?![\w-])", p["body"])))
    decisive = [p for p in merged if implements(p)]
    choices = decisive or merged or [p for p in other if str(p["number"]) == pinned] or other
    if not choices:
        print(json.dumps({"state": "NONE"}))
    elif len(choices) != 1 or (merged and other and not decisive):
        print(json.dumps({"state": "AMBIGUOUS"}))
    else:
        print(json.dumps({"pr": choices[0]["number"], "state": choices[0]["state"]}))


def review_ci(pr: str, head: str) -> dict:
    """Advisory evidence from the configured isolated GitHub Actions workflow.
    GitHub can update the associated PR's base after a run. Never attest the
    tested merge tree here. F evidence and the reviewer keep their own gates.
    """
    unknown = {"run": None, "passed": []}
    if not CTX.CI_WORKFLOW:
        return unknown
    data, err = _gh_json("api", f"repos/{CTX.GH_REPO}/actions/runs?head_sha={head}&event=pull_request&per_page=50")
    rows = data.get("workflow_runs") if isinstance(data, dict) else None
    if err or not isinstance(rows, list) or data.get("total_count") != len(rows):
        return unknown
    runs = [r for r in rows if isinstance(r, dict) and r.get("event") == "pull_request"
            and r.get("head_sha") == head and ci_run_for_pr(r, pr)]
    if not runs or any(type(r.get("id")) is not int or r["id"] <= 0 for r in runs):
        return unknown
    run = max(runs, key=lambda r: r["id"])
    if (run.get("status") != "completed" or run.get("conclusion") != "success"
            or type(run.get("run_attempt")) is not int or run["run_attempt"] < 1):
        return unknown
    rid = run["id"]
    data, err = _gh_json("api", f"repos/{CTX.GH_REPO}/actions/runs/{rid}/jobs?per_page=100")
    rows = data.get("jobs") if isinstance(data, dict) else None
    if err or not isinstance(rows, list) or data.get("total_count") != len(rows):
        return unknown
    passed = []
    for job in rows:
        if (not isinstance(job, dict) or job.get("run_id") != rid or job.get("head_sha") != head
                or type(job.get("run_attempt")) is not int or job["run_attempt"] != run["run_attempt"]
                or job.get("status") != "completed"):
            return unknown
        if job.get("conclusion") == "success" and isinstance(job.get("name"), str):
            passed.append(job["name"])
    return {"run": rid, "passed": passed}


def cmd_review_context(pr: str, head: str, base: str, blocked: str = "") -> None:
    """A scheduling hint per PR and revision. A delay can never satisfy a gate."""
    if (not re.fullmatch(r"[1-9][0-9]*", pr) or not all(re.fullmatch(r"[0-9a-f]{40}", s) for s in (head, base))
            or blocked not in ("", "hook", "dependency", "runner")):
        die("Expected a PR number, full head and base SHAs and a known failure kind.")
    row, err = _gh_json("pr", "view", pr, "--repo", CTX.GH_REPO,
                        "--json", "number,state,headRefOid,baseRefOid,baseRefName")
    if (err or not isinstance(row, dict) or row.get("number") != int(pr) or row.get("state") != "OPEN"
            or row.get("headRefOid") != head or row.get("baseRefOid") != base
            or row.get("baseRefName") != CTX.BASE_BRANCH):
        die("PR changed or unavailable. Refresh the review before continuing.", 5)
    key = hashlib.sha256(f"{CTX.GH_REPO}/{pr}".encode()).hexdigest()
    path = FACTORY / f".review-delay-{key}"
    previous = {}
    try:
        st = path.lstat()
        if stat.S_ISREG(st.st_mode) and st.st_size <= 1024:
            previous = json.loads(path.read_text())
    except (OSError, ValueError):
        pass
    if not isinstance(previous, dict) or previous.get("head") != head or previous.get("base") != base:
        previous = {}
    t = int(now())
    last = previous.get("at")
    recent = type(last) is int and 0 <= t - last < 86400 and previous.get("reason") in ("hook", "dependency", "runner")
    if blocked:
        repeated = recent and previous.get("reason") == blocked
        previous = dict(at=t, head=head, base=base, reason=blocked, repeated=repeated)
        recent, last = True, t
        try:
            with tempfile.NamedTemporaryFile(mode="w", dir=FACTORY, delete=False) as tmp:
                json.dump(previous, tmp)
            os.replace(tmp.name, path)
        except OSError:
            die("Could not save the local retry time. Leave the review incomplete.", 5)
    retry = last + (7200 if previous.get("repeated") else 1800) if recent else 0
    out = {"pr": int(pr), "head": head, "base": base, "retry_after": retry if retry > t else None,
           "reason": previous.get("reason") if recent else None, "repeated": bool(recent and previous.get("repeated"))}
    if not blocked and not out["retry_after"]:
        out.update(review_ci(pr, head))
    print(json.dumps(out))
