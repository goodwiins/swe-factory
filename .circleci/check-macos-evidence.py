"""Compare Linux and macOS evidence with HEAD and the fetched origin/main."""

import argparse
import json
import os
import re
import runpy
import subprocess
from pathlib import Path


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


def verify(checkout, macos, full, travis_build=None, allowed=None, pr_head=None, pr_base=None):
    policy = Path(__file__).with_name("checkout-evidence.py")
    if any(value is not None for value in (allowed, pr_head, pr_base)):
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
    expected = producer["checkout_evidence"]("goodwiins/swe-factory", "main", base, "local")
    if allowed is not None and (base != pr_base or base == pr_head or expected["head_sha"] != pr_head):
        raise ValueError("Checkout does not match the supplied PR head and current main base.")
    # The Mac can run independently of the Linux workflow.
    del expected["workflow_id"]
    # Both producers write checkout-evidence.json. Only the Linux job records these.
    linux = read_record(checkout, expected)
    if travis_build is not None:
        if not re.fullmatch(r"[1-9][0-9]*", travis_build) or linux["workflow_id"] != f"travis:{travis_build}":
            raise ValueError(f"{checkout}: Travis build ID mismatch")
    elif linux["workflow_id"].startswith("travis:"):
        raise ValueError("Pass --travis-build with the ID from the successful Travis check.")
    branch, job = linux.get("branch"), linux.get("job_number")
    if (not isinstance(branch, str) or not branch.strip() or linux["workflow_id"] == "local"
            or not isinstance(job, str) or not re.fullmatch(r"[1-9][0-9]*", job)):
        raise ValueError(f"{checkout}: expected the Linux branch, workflow and job number")
    if macos is None:
        if full or expected["macos_required"]:
            raise ValueError("Missing required macos-result.json.")
        return "This change does not require a macOS result."
    result = read_record(macos, dict(expected, result="passed"), allowed)
    suites = ("full",) if full else ("focused", "full")
    if result.get("suite") not in suites:
        raise ValueError(f"{macos}: missing or insufficient macOS suite")
    prefix = "macOS signature verified. " if allowed is not None else ""
    return prefix + f"macOS {result['suite']} passed for {expected['head_sha']} on base {base}."


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("checkout", type=Path, help="Linux checkout-evidence.json")
    parser.add_argument("macos", nargs="?", type=Path, help="macos-result.json from the Mac")
    parser.add_argument("--travis-build", help="Build ID from the successful Travis CI check URL")
    parser.add_argument("--full", action="store_true", help="always require the full macOS suite")
    parser.add_argument("--allowed-signers", type=Path, help="External OpenSSH trust file for signed PR checks")
    parser.add_argument("--pr-head", help="Full PR head SHA from GitHub")
    parser.add_argument("--pr-base", help="Full current main SHA from GitHub")
    args = parser.parse_args()
    try:
        print(verify(args.checkout, args.macos, args.full, args.travis_build,
                     args.allowed_signers, args.pr_head, args.pr_base))
    except (OSError, ValueError, subprocess.SubprocessError, RecursionError) as error:
        parser.exit(1, f"{error}\n")


if __name__ == "__main__":
    main()
