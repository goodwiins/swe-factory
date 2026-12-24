"""Compare Linux and macOS evidence with HEAD and the fetched origin/main."""

import argparse
import json
import os
import re
import runpy
import subprocess
from pathlib import Path

REPO = "goodwiins/swe-factory"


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


def github(path):
    reply = subprocess.check_output(
        ["gh", "api", "--hostname", "github.com", "--method", "GET", f"repos/{REPO}/{path}"],
        cwd=Path(__file__).resolve().parent, timeout=30, stderr=subprocess.PIPE)
    return json.loads(reply, object_pairs_hook=unique_fields, parse_constant=reject_constant)


def live_pr(number, head, base, run_id, verify_ci):
    """Match the current GitHub PR and base to the plugin run."""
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
        return verify_ci(github, head, branch, int(run_id), pr)
    except (KeyError, TypeError, IndexError) as exc:
        raise ValueError("Missing or malformed GitHub PR or Actions data.") from exc


def verify(checkout, macos, full, github_run, allowed=None, pr_head=None, pr_base=None, github_pr=None):
    policy = Path(__file__).with_name("checkout-evidence.py")
    if not re.fullmatch("[1-9][0-9]*", github_run):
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
    base = git("rev-parse", "refs/remotes/origin/main")
    if allowed is None and base == git("rev-parse", "HEAD"):
        base = git("rev-parse", "HEAD^")
    expected = producer["checkout_evidence"](REPO, "main", base, "local")
    if allowed is not None and (base != pr_base or base == pr_head or expected["head_sha"] != pr_head):
        raise ValueError("Checkout does not match the supplied PR head and current main base.")
    # The Mac can run independently of the Linux workflow.
    del expected["workflow_id"]
    if github_pr is not None:
        verify_ci = runpy.run_path(str(ci))["verify_ci"]
        before = live_pr(github_pr, pr_head, pr_base, github_run, verify_ci)
    linux = read_record(checkout, expected)
    if linux["workflow_id"] != f"github:{github_run}":
        raise ValueError(f"{checkout}: GitHub Actions run ID mismatch")
    branch, number = linux.get("branch"), linux.get("job_number")
    if (not isinstance(branch, str) or not branch.strip()
            or not isinstance(number, str) or not re.fullmatch(r"[1-9][0-9]*", number)):
        raise ValueError(f"{checkout}: expected a branch and workflow run number")
    if github_pr is not None and (branch, number) != (before.branch, before.number):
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
        message = prefix + f"macOS {result['suite']} passed for {expected['head_sha']} on base {base}."
    if github_pr is not None:
        if before != live_pr(github_pr, pr_head, pr_base, github_run, verify_ci):
            raise ValueError("GitHub PR or Actions check changed during verification.")
        message = "GitHub PR and Actions run rechecked. " + message
    return message


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("checkout", type=Path, help="Linux checkout-evidence.json")
    parser.add_argument("macos", nargs="?", type=Path, help="macos-result.json from the Mac")
    parser.add_argument("--github-run", required=True, help="Run ID from the successful plugin workflow URL")
    parser.add_argument("--full", action="store_true", help="always require the full macOS suite")
    parser.add_argument("--allowed-signers", type=Path, help="External OpenSSH trust file for signed PR checks")
    parser.add_argument("--pr-head", help="Full PR head SHA from GitHub")
    parser.add_argument("--pr-base", help="Full current main SHA from GitHub")
    parser.add_argument("--github-pr", help="Recheck an open PR and its Actions run via gh in signed mode")
    args = parser.parse_args()
    try:
        print(verify(args.checkout, args.macos, args.full, args.github_run,
                     args.allowed_signers, args.pr_head, args.pr_base, args.github_pr))
    except (OSError, ValueError, subprocess.SubprocessError, RecursionError) as error:
        parser.exit(1, f"{error}\n")


if __name__ == "__main__":
    main()
