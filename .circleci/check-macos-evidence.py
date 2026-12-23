"""Compare Linux and macOS evidence with HEAD and the fetched origin/main."""

import argparse
import json
import os
import re
import runpy
import subprocess
from pathlib import Path
from urllib.parse import quote

REPO = "goodwiins/swe-factory"
TRAVIS_APP = 67
PR_CHECK = "Travis CI - Pull Request"
MAC_CHECK = "macOS/trusted"


def unique_fields(pairs):
    record = dict(pairs)
    if len(record) != len(pairs):
        raise ValueError("Duplicate evidence field.")
    return record


def reject_constant(value):
    raise ValueError(f"Invalid JSON constant {value}")


def verify_signature(path, data, allowed):
    # Verify the same bytes the JSON parser will consume, including line endings.
    signature = path.with_name(path.name + ".sig")
    if not signature.is_file():
        raise ValueError(f"Missing detached signature: {signature}")
    result = subprocess.run(
        ["/usr/bin/ssh-keygen", "-Y", "verify", "-I", "macos-verifier",
         "-n", "swe-factory-macos-result-v1", "-f", allowed, "-s", signature.absolute()],
        input=data, capture_output=True, timeout=15)
    if result.returncode:
        raise ValueError("Invalid macOS result signature or untrusted signer.")


def read_record(path, expected, allowed=None):
    data = path.read_bytes()
    if allowed is not None:
        verify_signature(path, data, allowed)
    record = json.loads(data.decode("utf-8"), object_pairs_hook=unique_fields,
                        parse_constant=reject_constant)
    if not isinstance(record, dict):
        raise ValueError(f"{path}: expected an evidence object")
    workflow = record.get("workflow_id")
    if not isinstance(workflow, str) or not workflow.strip():
        raise ValueError(f"{path}: missing workflow_id")
    for field, value in expected.items():
        if type(record.get(field)) is not type(value) or record[field] != value:
            raise ValueError(f"{path}: missing or mismatched {field}")
    return record


def github(path, method="GET", body=None):
    payload = [] if body is None else ["--input", "-"]
    reply = subprocess.check_output(
        ["gh", "api", "--hostname", "github.com", "--method", method, *payload, f"repos/{REPO}/{path}"],
        input=None if body is None else json.dumps(body).encode(),
        cwd=Path(__file__).resolve().parent, timeout=30, stderr=subprocess.PIPE)
    return json.loads(reply, object_pairs_hook=unique_fields, parse_constant=reject_constant)


def dedicated_app(value):
    # Neither the Linux provider nor a PR's GitHub Actions workflow is the Mac verifier.
    if not re.fullmatch("[1-9][0-9]*", value) or int(value) in (TRAVIS_APP, 15368):
        raise argparse.ArgumentTypeError("Use the dedicated verifier's GitHub App ID.")
    return int(value)


def ruleset(app):
    return {
        "name": "SWE Factory trusted PR checks", "target": "branch", "enforcement": "disabled",
        "bypass_actors": [], "conditions": {"ref_name": {"include": ["refs/heads/main"], "exclude": []}},
        "rules": [
            {"type": "pull_request", "parameters": {
                "required_approving_review_count": 0, "dismiss_stale_reviews_on_push": False,
                "require_code_owner_review": False, "require_last_push_approval": False,
                "required_review_thread_resolution": False,
            }},
            {"type": "required_status_checks", "parameters": {
                "strict_required_status_checks_policy": True,
                "required_status_checks": [
                    {"context": PR_CHECK, "integration_id": TRAVIS_APP},
                    {"context": MAC_CHECK, "integration_id": app},
                ],
            }},
        ],
    }


def deliver(app, head, external_id, check_id=None, conclusion=None):
    if check_id is None:
        body = dict(name=MAC_CHECK, head_sha=head, external_id=external_id, status="in_progress")
        reply = github("check-runs", "POST", body)
    else:
        body = dict(status="completed", conclusion=conclusion)
        reply = github(f"check-runs/{check_id}", "PATCH", body)
    try:
        if (type(reply["id"]) is int and reply["id"] > 0 and check_id in (None, reply["id"])
                and type(reply["app"]["id"]) is int and reply["app"]["id"] == app
                and reply["head_sha"] == head and reply["name"] == MAC_CHECK
                and reply["external_id"] == external_id and reply["status"] == body["status"]
                and reply.get("conclusion") == conclusion):
            return reply["id"]
    except (KeyError, TypeError):
        pass
    raise ValueError("GitHub did not confirm the expected verifier check, app and revision.")


def live_pr(number, head, base, build):
    """Check the current GitHub association, not the contents of the Travis log."""
    if not re.fullmatch("[1-9][0-9]*", number):
        raise ValueError("Expected a positive GitHub PR number.")
    try:
        pr = github(f"pulls/{number}")
        main = github("git/ref/heads/main")
        branch = pr["head"]["ref"]
        if not (type(pr["number"]) is int and pr["number"] == int(number) and pr["state"] == "open"
                and isinstance(branch, str) and branch.strip()
                and pr["base"]["repo"]["full_name"] == pr["head"]["repo"]["full_name"] == REPO
                and pr["base"]["ref"] == "main" and pr["head"]["sha"] == head and pr["base"]["sha"] == base
                and main["ref"] == "refs/heads/main" and main["object"]["type"] == "commit"
                and main["object"]["sha"] == base):
            raise ValueError("Expected the current open PR and main in this repository.")
        runs = github(f"commits/{head}/check-runs?check_name={quote(PR_CHECK)}&app_id={TRAVIS_APP}&filter=latest")
        if type(runs["total_count"]) is not int or runs["total_count"] != 1 or len(runs["check_runs"]) != 1:
            raise ValueError("Expected exactly one current Travis PR check.")
        run = runs["check_runs"][0]
        if run["status"] in ("queued", "in_progress", "pending", "waiting", "requested"):
            raise ValueError(f"Travis PR check is {run['status']}. Wait for a successful build.")
        suite_id = run["check_suite"]["id"]
        if not (type(suite_id) is int and suite_id > 0 and type(run["id"]) is int and run["id"] > 0
                and isinstance(run["completed_at"], str) and run["completed_at"]
                and run["name"] == PR_CHECK and run["external_id"] == build
                and run["details_url"] == f"https://app.travis-ci.com/github/{REPO}/builds/{build}"):
            raise ValueError("Travis PR build mismatch.")
        suite = github(f"check-suites/{suite_id}")
        if suite["id"] != suite_id or suite["repository"]["full_name"] != REPO or suite["head_branch"] != branch:
            raise ValueError("Travis PR suite or source branch mismatch.")
        for check in (run, suite):
            links = check["pull_requests"]
            if not (check["app"]["id"] == TRAVIS_APP and check["head_sha"] == head
                    and check["status"] == "completed" and check["conclusion"] == "success"
                    and isinstance(links, list) and len(links) == 1 and links[0]["number"] == pr["number"]
                    and all(links[0][side][key] == pr[side][key]
                            for side in ("head", "base") for key in ("ref", "sha"))):
                raise ValueError("Expected a successful Travis check and suite for this PR alone.")
        return branch, run["id"], suite_id, run["completed_at"]
    except (KeyError, TypeError, IndexError) as exc:
        raise ValueError("Missing or malformed GitHub PR or Travis data.") from exc


def verify(checkout, macos, full, travis_build=None, allowed=None, pr_head=None, pr_base=None,
           github_pr=None, publish=None):
    policy = Path(__file__).with_name("checkout-evidence.py")
    if publish is not None and github_pr is None:
        raise ValueError("Publishing requires --github-pr and all signed checks.")
    if travis_build is not None and not re.fullmatch("[1-9][0-9]*", travis_build):
        raise ValueError("Expected a numeric Travis build ID.")
    if any(value is not None for value in (allowed, pr_head, pr_base, github_pr)):
        if not (allowed and pr_head and pr_base and travis_build):
            raise ValueError("Signed checks require --allowed-signers, --pr-head, --pr-base and --travis-build.")
        # The PR cannot supply the verifier, its path policy or its trust file.
        os.environ["GIT_NO_REPLACE_OBJECTS"] = "1"
        root = Path(subprocess.check_output(["git", "rev-parse", "--show-toplevel"],
                                            text=True).rstrip("\n")).resolve()
        policy = policy.resolve(strict=True)
        allowed = allowed.resolve(strict=True)
        for path in (Path(__file__).resolve(), policy, allowed):
            if any(parent.samefile(root) for parent in path.parents):
                raise ValueError(f"Use a reviewed file outside the PR checkout: {path}")
        info = allowed.stat()
        if not allowed.is_file() or info.st_uid not in (0, os.getuid()) or info.st_mode & 0o022:
            raise ValueError("Use a personal or root-owned allowed_signers file writable only by its owner.")

    # Use the producer's path policy even when both artifacts agree.
    producer = runpy.run_path(str(policy))
    git = producer["git"]
    base = git("rev-parse", "refs/remotes/origin/main")
    if allowed is None and base == git("rev-parse", "HEAD"):
        base = git("rev-parse", "HEAD^")
    expected = producer["checkout_evidence"](REPO, "main", base, "local")
    if allowed is not None and (base != pr_base or base == pr_head or expected["head_sha"] != pr_head):
        raise ValueError("Checkout does not match the supplied PR head and current main base.")
    # The Mac can run independently of the Linux workflow.
    del expected["workflow_id"]
    before = live_pr(github_pr, pr_head, pr_base, travis_build) if github_pr is not None else None
    if publish is not None:
        external_id = f"pr:{github_pr}:base:{pr_base}:travis:{travis_build}"
        check_id = deliver(publish, pr_head, external_id)
    try:
        message = compare_records(checkout, macos, full, expected, travis_build, allowed, before)
        if before is not None:
            if before != live_pr(github_pr, pr_head, pr_base, travis_build):
                raise ValueError("GitHub PR or Travis check changed during verification.")
            message = "GitHub PR and Travis build rechecked. " + message
    except (OSError, ValueError, subprocess.SubprocessError, RecursionError):
        if publish is not None:
            # Never copy local paths, logs or evidence into a public check.
            deliver(publish, pr_head, external_id, check_id, "failure")
        raise
    if publish is not None:
        deliver(publish, pr_head, external_id, check_id, "success")
        message += f" Published {MAC_CHECK} check {check_id}."
    return message


def compare_records(checkout, macos, full, expected, travis_build, allowed, before):
    linux = read_record(checkout, expected)
    if travis_build is not None:
        if linux["workflow_id"] != f"travis:{travis_build}":
            raise ValueError(f"{checkout}: Travis build ID mismatch")
    elif linux["workflow_id"].startswith("travis:"):
        raise ValueError("Pass --travis-build with the ID from the successful Travis check.")
    # Both producers write checkout-evidence.json. Only the Linux job records these.
    branch, job = linux.get("branch"), linux.get("job_number")
    if (not isinstance(branch, str) or not branch.strip() or linux["workflow_id"] == "local"
            or not isinstance(job, str) or not re.fullmatch(r"[1-9][0-9]*", job)):
        raise ValueError(f"{checkout}: expected the Linux branch, workflow and job number")
    if before is not None and branch != before[0]:
        raise ValueError("Linux evidence does not match the PR source branch.")
    if macos is None:
        if full or expected["macos_required"]:
            raise ValueError("Missing required macos-result.json.")
        message = "This change does not require a macOS result."
    else:
        result = read_record(macos, dict(expected, result="passed"), allowed)
        suites = ("full",) if full else ("focused", "full")
        if result.get("suite") not in suites:
            raise ValueError(f"{macos}: missing or insufficient macOS suite")
        prefix = "macOS signature verified. " if allowed is not None else ""
        message = prefix + f"macOS {result['suite']} passed for {expected['head_sha']} on base {expected['base_sha']}."
    return message


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("checkout", nargs="?", type=Path, help="Linux checkout-evidence.json")
    parser.add_argument("macos", nargs="?", type=Path, help="macos-result.json from the Mac")
    parser.add_argument("--travis-build", help="Build ID from the successful Travis CI check URL")
    parser.add_argument("--full", action="store_true", help="always require the full macOS suite")
    parser.add_argument("--allowed-signers", type=Path, help="External OpenSSH trust file for signed PR checks")
    parser.add_argument("--pr-head", help="Full PR head SHA from GitHub")
    parser.add_argument("--pr-base", help="Full current main SHA from GitHub")
    parser.add_argument("--github-pr", help="Recheck an open PR and its Travis build via gh in signed mode")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--publish-check", type=dedicated_app, metavar="APP_ID",
                      help="Report the signed live PR verdict through the dedicated GitHub App")
    mode.add_argument("--print-ruleset", type=dedicated_app, metavar="APP_ID",
                      help="Print a disabled main ruleset for review without accessing GitHub")
    args = parser.parse_args()
    if args.print_ruleset is not None:
        if any(v is not None and v is not False for k, v in vars(args).items() if k != "print_ruleset"):
            parser.error("Use --print-ruleset on its own.")
        print(json.dumps(ruleset(args.print_ruleset), indent=2))
        return
    if args.checkout is None:
        parser.error("Expected the Linux checkout-evidence.json path.")
    try:
        print(verify(args.checkout, args.macos, args.full, args.travis_build,
                     args.allowed_signers, args.pr_head, args.pr_base, args.github_pr, args.publish_check))
    except (OSError, ValueError, subprocess.SubprocessError, RecursionError) as error:
        parser.exit(1, f"{error}\n")


if __name__ == "__main__":
    main()
