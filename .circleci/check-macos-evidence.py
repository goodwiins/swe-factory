"""Compare Linux and macOS evidence with HEAD and the fetched origin/main."""

import argparse
import json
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


def read_record(path, expected):
    record = json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=unique_fields,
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


def verify(checkout, macos, full, travis_build=None):
    # Use the producer's path policy even when both artifacts agree.
    producer = runpy.run_path(str(Path(__file__).with_name("checkout-evidence.py")))
    git = producer["git"]
    base = git("rev-parse", "refs/remotes/origin/main")
    if base == git("rev-parse", "HEAD"):
        base = git("rev-parse", "HEAD^")
    expected = producer["checkout_evidence"]("goodwiins/swe-factory", "main", base, "local")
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
    result = read_record(macos, dict(expected, result="passed"))
    suites = ("full",) if full else ("focused", "full")
    if result.get("suite") not in suites:
        raise ValueError(f"{macos}: missing or insufficient macOS suite")
    return f"macOS {result['suite']} passed for {expected['head_sha']} on base {base}."


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("checkout", type=Path, help="Linux checkout-evidence.json")
    parser.add_argument("macos", nargs="?", type=Path, help="macos-result.json from the Mac")
    parser.add_argument("--travis-build", help="Build ID from the successful Travis CI check URL")
    parser.add_argument("--full", action="store_true", help="always require the full macOS suite")
    args = parser.parse_args()
    try:
        print(verify(args.checkout, args.macos, args.full, args.travis_build))
    except (OSError, ValueError, subprocess.CalledProcessError, RecursionError) as error:
        parser.exit(1, f"{error}\n")


if __name__ == "__main__":
    main()
