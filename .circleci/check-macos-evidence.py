"""Compare Linux and macOS evidence with HEAD and the fetched base branch."""

import argparse
import json
import os
import re
import runpy
import subprocess
from pathlib import Path

REPO = "goodwiins/swe-factory"
ACTIONS_APP = 15368
MAC_CHECK = "macOS/trusted"
REHEARSAL_CHECK = "macOS/rehearsal"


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
    if not re.fullmatch("[1-9][0-9]*", value) or int(value) in (67, ACTIONS_APP):
        raise argparse.ArgumentTypeError("Use the dedicated verifier's GitHub App ID.")
    return int(value)


def base_branch(value):
    # The name becomes part of a Git ref and a GitHub API path.
    if not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9._-]*(/[A-Za-z0-9_][A-Za-z0-9._-]*)*", value) or ".." in value:
        raise argparse.ArgumentTypeError("Use a plain base branch name such as main.")
    return value


def mac_check(base_ref):
    # GitHub attaches a check to the commit, not the PR. The same head can open
    # a PR to main, so a rehearsal must never report the name main requires.
    return MAC_CHECK if base_ref == "main" else REHEARSAL_CHECK


def ruleset(app, base_ref):
    name = "SWE Factory trusted PR checks"
    if base_ref != "main":
        name += f" (rehearsal on {base_ref})"
    return {
        "name": name, "target": "branch", "enforcement": "disabled",
        "bypass_actors": [], "conditions": {"ref_name": {"include": [f"refs/heads/{base_ref}"], "exclude": []}},
        "rules": [
            {"type": "pull_request", "parameters": {
                "required_approving_review_count": 0, "dismiss_stale_reviews_on_push": False,
                "require_code_owner_review": False, "require_last_push_approval": False,
                "required_review_thread_resolution": False,
            }},
            {"type": "required_status_checks", "parameters": {
                "strict_required_status_checks_policy": True,
                "required_status_checks": [
                    {"context": "ci", "integration_id": ACTIONS_APP},
                    {"context": mac_check(base_ref), "integration_id": app},
                ],
            }},
        ],
    }


def deliver(app, name, head, external_id, check_id=None, conclusion=None):
    if check_id is None:
        body = dict(name=name, head_sha=head, external_id=external_id, status="in_progress")
        reply = github("check-runs", "POST", body)
    else:
        body = dict(status="completed", conclusion=conclusion)
        reply = github(f"check-runs/{check_id}", "PATCH", body)
    try:
        if (type(reply["id"]) is int and reply["id"] > 0 and check_id in (None, reply["id"])
                and type(reply["app"]["id"]) is int and reply["app"]["id"] == app
                and reply["head_sha"] == head and reply["name"] == name
                and reply["external_id"] == external_id and reply["status"] == body["status"]
                and reply.get("conclusion") == conclusion):
            return reply["id"]
    except (KeyError, TypeError):
        pass
    raise ValueError("GitHub did not confirm the expected verifier check, app and revision.")


def live_pr(number, head, base_ref, base, run_id, verify_ci):
    """Match the current GitHub PR and base to the plugin run."""
    if not re.fullmatch("[1-9][0-9]*", number):
        raise ValueError("Expected a positive GitHub PR number.")
    try:
        pr = github(f"pulls/{number}")
        tip = github(f"git/ref/heads/{base_ref}")
        branch = pr["head"]["ref"]
        if not (type(pr["number"]) is int and pr["number"] == int(number) and pr["state"] == "open"
                and isinstance(branch, str) and branch.strip()
                and pr["base"]["repo"]["full_name"] == pr["head"]["repo"]["full_name"] == REPO
                and pr["base"]["ref"] == base_ref and pr["head"]["sha"] == head and pr["base"]["sha"] == base
                and tip["ref"] == f"refs/heads/{base_ref}" and tip["object"]["type"] == "commit"
                and tip["object"]["sha"] == base):
            raise ValueError(f"Expected the current open PR and {base_ref} in this repository.")
        return verify_ci(github, head, branch, int(run_id), pr)
    except (KeyError, TypeError, IndexError) as exc:
        raise ValueError("Missing or malformed GitHub PR or Actions data.") from exc


def verify(checkout, macos, full, github_run, allowed=None, pr_head=None, pr_base=None,
           github_pr=None, publish=None, base_ref="main"):
    policy = Path(__file__).with_name("checkout-evidence.py")
    if publish is not None and github_pr is None:
        raise ValueError("Publishing requires --github-pr and all signed checks.")
    if github_run is None or not re.fullmatch("[1-9][0-9]*", github_run):
        raise ValueError("Expected a numeric GitHub Actions run ID.")
    if any(value is not None for value in (allowed, pr_head, pr_base, github_pr)):
        if not (allowed and pr_head and pr_base and github_run):
            raise ValueError("Signed checks require --allowed-signers, --pr-head, --pr-base and --github-run.")
        # The PR cannot supply the verifier, its path policy or its trust file.
        os.environ["GIT_NO_REPLACE_OBJECTS"] = "1"
        root = Path(subprocess.check_output(["git", "rev-parse", "--show-toplevel"],
                                            text=True).rstrip("\n")).resolve()
        policy = policy.resolve(strict=True)
        allowed = allowed.resolve(strict=True)
        reviewed = [Path(__file__).resolve(), policy, allowed]
        if github_pr is not None:
            ci = Path(__file__).with_name("github-ci.py").resolve(strict=True)
            reviewed.append(ci)
        for path in reviewed:
            if any(parent.samefile(root) for parent in path.parents):
                raise ValueError(f"Use a reviewed file outside the PR checkout: {path}")
        info = allowed.stat()
        if not allowed.is_file() or info.st_uid not in (0, os.getuid()) or info.st_mode & 0o022:
            raise ValueError("Use a personal or root-owned allowed_signers file writable only by its owner.")

    # Use the producer's path policy even when both artifacts agree.
    producer = runpy.run_path(str(policy))
    git = producer["git"]
    base = git("rev-parse", f"refs/remotes/origin/{base_ref}")
    if allowed is None and base == git("rev-parse", "HEAD"):
        base = git("rev-parse", "HEAD^")
    expected = producer["checkout_evidence"](REPO, base_ref, base, "local")
    if allowed is not None and (base != pr_base or base == pr_head or expected["head_sha"] != pr_head):
        raise ValueError(f"Checkout does not match the supplied PR head and current {base_ref} base.")
    # The Mac can run independently of the Linux workflow.
    del expected["workflow_id"]
    before = None
    if github_pr is not None:
        verify_ci = runpy.run_path(str(ci))["verify_ci"]
        before = live_pr(github_pr, pr_head, base_ref, pr_base, github_run, verify_ci)
    if publish is not None:
        check_name = mac_check(base_ref)
        external_id = f"pr:{github_pr}:base:{pr_base}:actions:{github_run}:attempt:{before.attempt}"
        check_id = deliver(publish, check_name, pr_head, external_id)
    try:
        message = compare_records(checkout, macos, full, expected, github_run, allowed, before)
        if before is not None:
            if before != live_pr(github_pr, pr_head, base_ref, pr_base, github_run, verify_ci):
                raise ValueError("GitHub PR or Actions check changed during verification.")
            message = "GitHub PR and Actions run rechecked. " + message
    except (OSError, ValueError, subprocess.SubprocessError, RecursionError):
        if publish is not None:
            # Never copy local paths, logs or evidence into a public check.
            deliver(publish, check_name, pr_head, external_id, check_id, "failure")
        raise
    if publish is not None:
        deliver(publish, check_name, pr_head, external_id, check_id, "success")
        message += f" Published {check_name} check {check_id}."
    return message


def compare_records(checkout, macos, full, expected, github_run, allowed, before):
    linux = read_record(checkout, expected)
    if linux["workflow_id"] != f"github:{github_run}":
        raise ValueError(f"{checkout}: GitHub Actions run ID mismatch")
    branch, number = linux.get("branch"), linux.get("job_number")
    if (not isinstance(branch, str) or not branch.strip()
            or not isinstance(number, str) or not re.fullmatch(r"[1-9][0-9]*", number)):
        raise ValueError(f"{checkout}: expected a branch and workflow run number")
    if before is not None and (branch, number) != (before.branch, before.number):
        raise ValueError("Evidence does not match the PR source branch and run number.")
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
    parser.add_argument("--github-run", help="Run ID from the successful plugin workflow URL")
    parser.add_argument("--full", action="store_true", help="always require the full macOS suite")
    parser.add_argument("--allowed-signers", type=Path, help="External OpenSSH trust file for signed PR checks")
    parser.add_argument("--pr-head", help="Full PR head SHA from GitHub")
    parser.add_argument("--pr-base", help="Full current base branch SHA from GitHub")
    parser.add_argument("--base-ref", type=base_branch, default="main",
                        help="PR base branch. Any branch except main is a rehearsal and reports " + REHEARSAL_CHECK)
    parser.add_argument("--github-pr", help="Recheck an open PR and its Actions run via gh in signed mode")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--publish-check", type=dedicated_app, metavar="APP_ID",
                      help="Report the signed live PR verdict through the dedicated GitHub App")
    mode.add_argument("--print-ruleset", type=dedicated_app, metavar="APP_ID",
                      help="Print a disabled ruleset for the base branch without accessing GitHub")
    args = parser.parse_args()
    if args.print_ruleset is not None:
        if any(v is not None and v is not False for k, v in vars(args).items()
               if k not in ("print_ruleset", "base_ref")):
            parser.error("Use --print-ruleset on its own or with --base-ref.")
        print(json.dumps(ruleset(args.print_ruleset, args.base_ref), indent=2))
        return
    if args.checkout is None:
        parser.error("Expected the Linux checkout-evidence.json path.")
    try:
        print(verify(args.checkout, args.macos, args.full, args.github_run,
                     args.allowed_signers, args.pr_head, args.pr_base, args.github_pr, args.publish_check,
                     args.base_ref))
    except (OSError, ValueError, subprocess.SubprocessError, RecursionError) as error:
        parser.exit(1, f"{error}\n")


if __name__ == "__main__":
    main()
