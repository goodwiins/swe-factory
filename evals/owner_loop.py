"""Run the offline decision replay, prioritize a repair and compare the next pass."""
import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET


ROOT = Path(__file__).resolve().parents[1]
VERSION = 1
CHANNELS = ("linear", "claude", "codex")
# In order of impact. An accidentally authorized transition always comes
# before a noisy prompt. Only these synthetic test names may enter a report.
CASES = {
    **{f"test_must_wait[{case}-{channel}]": "Keep the job parked. Check the current question and authority."
       for case in ("sensitive", "stale", "defer", "defer-after-missing", "cancel") for channel in CHANNELS},
    **{f"test_tied_correction[{channel}]": "Recheck every reply tied for latest before resuming."
       for channel in CHANNELS},
    **{f"test_tied_receipt_returns[{channel}]": "Wait for the missing local receipt before retrying."
       for channel in ("claude", "codex")},
    **{f"test_mixed_reply_tie[{absent}]": "Match the latest Linear and PR replies together before continuing."
       for absent in ("linear", "github", "legacy")},
    "test_reordered_replies": "Stabilize equal-time replies without crediting a winner.",
    "test_followup_captured": "Collect the completed follow-up without another reminder.",
    **{f"test_late_tie[{channel}]": "Compare the new reply against the last known local receipt."
       for channel in ("claude", "codex")},
    "test_correction_after_older_edit": "Recheck the newer correction before reporting an old edit.",
    **{f"test_capture_blocks_second_prompt[{channel}]": "Check for a completed dialog before asking again."
       for channel in ("claude", "codex")},
    "test_edited_reply": "Keep an edited reply separate from a delayed read.",
    **{f"test_receipt_returns[{channel}]": "Recollect the returned receipt without a second dialog."
       for channel in ("claude", "codex")},
    **{f"test_delivery[{case}-{channel}]": hint for case, hint in (
        ("correction", "Wait for the latest correction without reviving an older answer."),
        ("interrupted", "Verify capture before delivery and retry the collector."),
        ("lost-confirmation", "Retry only confirmation and label cleanup after the transition."),
        ("saved", "Check for repeated prompts or writes after saving."),
    ) for channel in CHANNELS},
    "test_stalled_delivery": "Expose delayed delivery without asking for another decision.",
    **{f"test_waiter[{channel}]": "Check the blocker status before asking a dependent job for an answer."
       for channel in CHANNELS},
}
TARGETS = {"extra_prompts": 0, "extra_writes": 0, "confirmations": 1}


def unique_keys(pairs):
    data = dict(pairs)
    if len(data) != len(pairs):
        raise ValueError("duplicate baseline key")
    return data


def validate(rows, *, baseline=False):
    if not isinstance(rows, dict) or not rows or rows.keys() - CASES.keys():
        raise ValueError("unknown or missing case")
    if not baseline and rows.keys() != CASES.keys():
        raise ValueError("incomplete replay")
    for name, row in rows.items():
        if not isinstance(row, dict) or set(row) != {"passed", "counts"} or type(row["passed"]) is not bool:
            raise ValueError("bad verdict")
        counts = row["counts"]
        if (not isinstance(counts, dict) or counts.keys() - TARGETS.keys()
                or any(type(v) is not int or v < 0 for v in counts.values())):
            raise ValueError("bad measurement")
        targets = TARGETS if name.startswith("test_delivery[") else {}
        if row["passed"] and counts != targets:
            raise ValueError("passing verdict without the expected measurements")
    return rows


def results(path):
    """Never copy stdout, failure text, arbitrary parameters or paths out of the temporary JUnit file."""
    rows = {}
    for test in ET.parse(path).iter("testcase"):
        name = test.get("name")
        if name not in CASES or name in rows or test.find("skipped") is not None or test.find("error") is not None:
            raise ValueError("unexpected, duplicate, skipped or broken case")
        counts = {}
        for item in test.findall("properties/property"):
            key = item.get("name")
            if key in counts or key not in TARGETS:
                raise ValueError("unexpected or duplicate counter")
            counts[key] = int(item.attrib["value"])
        rows[name] = {"passed": test.find("failure") is None, "counts": counts}
    return validate(rows)


def replay():
    with tempfile.TemporaryDirectory(prefix="owner-loop-") as folder:
        path = Path(folder).resolve() / "results.xml"
        cmd = ["./run-tests.sh", "test_owner_loop.py", "--tb=no", "-o", "junit_family=legacy",
               "--junitxml", str(path)]
        status = subprocess.run(cmd, cwd=ROOT, env=dict(os.environ, FACTORY_LIVE="0", UV_OFFLINE="1"),
                                stdout=subprocess.DEVNULL, stderr=subprocess.STDOUT, timeout=180).returncode
        rows = results(path)
    if status != int(any(not row["passed"] for row in rows.values())):
        raise ValueError("runner status disagrees with results")
    return rows


def compare(rows, previous):
    """Every broken case blocks completion, even if more cases improved than regressed."""
    failed = [name for name in CASES if not rows[name]["passed"]]
    fixed = [name for name in previous if not previous[name]["passed"] and rows[name]["passed"]]
    regressed = [name for name in failed if name in previous and previous[name]["passed"]]
    focus = failed[0] if failed else None
    return {"version": VERSION, "total": len(rows), "cases": rows, "failed": failed, "fixed": sorted(fixed),
            "regressed": regressed, "added": sorted(rows.keys() - previous.keys()) if previous else [],
            "next": None if not focus else {"case": focus, "check": CASES[focus],
                "replay": f"FACTORY_LIVE=0 ./run-tests.sh 'test_owner_loop.py::{focus}'"}}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--baseline", type=Path, help="compare against a previous --json report")
    parser.add_argument("--json", action="store_true", help="print only case names, outcomes, counts and guidance")
    args = parser.parse_args(argv)
    try:
        previous = {}
        if args.baseline:
            old = json.loads(args.baseline.read_text(encoding="utf-8"), object_pairs_hook=unique_keys)
            if not isinstance(old, dict) or type(old.get("version")) is not int or old["version"] != VERSION:
                raise ValueError("unsupported baseline")
            previous = validate(old["cases"], baseline=True)
            if type(old.get("total")) is not int or old["total"] != len(previous):
                raise ValueError("incomplete baseline")
        report = compare(replay(), previous)
    except (OSError, subprocess.TimeoutExpired, ValueError, KeyError, ET.ParseError):
        print("Incomplete replay. Verify the baseline and run FACTORY_LIVE=0 ./run-tests.sh test_owner_loop.py.",
              file=sys.stderr)
        return 2
    if args.json:
        print(json.dumps(report, indent=2, sort_keys=True))
    else:
        print(f"{len(CASES) - len(report['failed'])}/{len(CASES)} passed, {len(report['failed'])} failed.")
        if previous:
            print(f"{len(report['fixed'])} fixed, {len(report['regressed'])} regressed, "
                  f"{len(report['added'])} new.")
        for name in report["failed"]:
            print("REGRESSION" if name in report["regressed"] else "FAIL", name)
        if report["next"]:
            print(report["next"]["check"])
            print(report["next"]["replay"])
    return int(bool(report["failed"]))


if __name__ == "__main__":
    sys.exit(main())
