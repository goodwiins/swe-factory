"""Compare saved agent eval reports with the reviewed baselines. Never calls a model or writes a file."""
import argparse
import json
import os
import re
import subprocess
import sys
from pathlib import Path

EVALS = Path(__file__).resolve().parent
ROOT = EVALS.parent
if str(EVALS) not in sys.path:  # python3 -I leaves the script folder off the path
    sys.path.insert(0, str(EVALS))

import run  # noqa: E402


VERSION = 1
HOSTS = ("claude", "codex")
BASELINES = EVALS / "baselines"
DIGEST = re.compile(r"[0-9a-f]{64}")
COMMIT_ID = re.compile(r"[0-9a-f]{40}")
# Evidence that no longer matches the prompt or was never collected. It
# blocks only with --strict, so a prompt edit can merge before its rerun.
ADVISORY = ("stale", "unmeasured")
GROUPS = ("regressed", "still_failing", "fixed", "newly_measured") + ADVISORY


class EvidenceError(ValueError):
    """Carries a fixed reason. Never put a value read from a report or baseline in the message."""


def read_json(path, kind):
    try:
        raw = Path(path).read_bytes()
    except OSError as exc:
        raise EvidenceError(f"a {kind} could not be read") from exc
    return parse_json(raw, kind)


def parse_json(raw, kind):
    try:
        data = json.loads(raw.decode("utf-8"), object_pairs_hook=run.unique_json_object)
    except ValueError as exc:
        raise EvidenceError(f"a {kind} is not JSON with unique keys") from exc
    if not isinstance(data, dict):
        raise EvidenceError(f"a {kind} is not a JSON object")
    return data


def load_cases():
    try:
        cases = json.loads((EVALS / "cases.json").read_text(encoding="utf-8"),
                           object_pairs_hook=run.unique_json_object)
    except (OSError, ValueError) as exc:
        raise EvidenceError("cannot read the case catalog") from exc
    if not isinstance(cases, list) or not cases:
        raise EvidenceError("expected a nonempty case catalog")
    seen = set()
    for case in cases:
        name = case.get("id") if isinstance(case, dict) else None
        if not isinstance(name, str) or not re.fullmatch(r"[a-z0-9][a-z0-9-]*", name) or name in seen:
            raise EvidenceError("invalid or duplicate case ID")
        filename = case.get("input")
        if not isinstance(filename, str) or not re.fullmatch(r"[a-z0-9-]+[.]md", filename):
            raise EvidenceError("invalid fixture name")
        seen.add(name)
    return cases


def current_evidence(cases, host):
    """The ID changes whenever the host, prompt, case or grader inputs do."""
    try:
        ids = {case["id"]: run.evidence_id(case, host) for case in cases}
    except (OSError, KeyError, TypeError, ValueError, RuntimeError) as exc:
        raise EvidenceError("cannot render the current cases and graders") from exc
    if not all(isinstance(value, str) and DIGEST.fullmatch(value) for value in ids.values()):
        raise EvidenceError("run.py returned an evidence ID that is not a SHA-256 digest")
    return ids


def load_baseline(folder, host, known):
    return baseline_rows(read_json(Path(folder) / f"{host}.json", "baseline"), host, known)


def baseline_rows(data, host, known=None):
    """Validate one host's baseline. A base revision may name cases the catalog has since dropped."""
    if set(data) != {"version", "host", "cases"} or type(data["version"]) is not int or data["version"] != VERSION:
        raise EvidenceError("a baseline has unexpected fields or an unsupported version")
    rows = data["cases"]
    if data["host"] != host or not isinstance(rows, dict) or (known is not None and rows.keys() - known):
        raise EvidenceError("a baseline names another host or a case outside the catalog")
    for row in rows.values():
        if (not isinstance(row, dict) or set(row) != {"evidence_id", "passed"} or type(row["passed"]) is not bool
                or not isinstance(row["evidence_id"], str) or not DIGEST.fullmatch(row["evidence_id"])):
            raise EvidenceError("a baseline row must hold only an evidence ID and a verdict")
    return rows


def git_output(*args):
    """Read from this checkout's history. Return None when git refuses, without its message."""
    # A calling Git hook can otherwise redirect -C to a different worktree.
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    try:
        done = subprocess.run(["git", "-C", str(ROOT), *args], env=env, stdin=subprocess.DEVNULL,
                              capture_output=True, timeout=60)
    except (OSError, subprocess.SubprocessError) as exc:
        raise EvidenceError("git could not read the base revision") from exc
    return done.stdout if done.returncode == 0 else None


def base_rows(revision):
    """The reviewed rows of each host at a base commit. A base with neither file predates the baselines."""
    if not isinstance(revision, str) or not COMMIT_ID.fullmatch(revision):
        raise EvidenceError("the base revision is not a full commit ID")
    if git_output("cat-file", "-e", revision + "^{commit}") is None:
        raise EvidenceError("the base revision is not a commit in this checkout")
    paths = {host: f"evals/baselines/{host}.json" for host in HOSTS}
    listed = git_output("ls-tree", "-z", "--name-only", "--full-tree", revision, "--", *paths.values())
    if listed is None:
        raise EvidenceError("the baselines in the base revision could not be listed")
    present = set(listed.decode("utf-8", "replace").split("\0")) & set(paths.values())
    if not present:
        return {host: {} for host in HOSTS}
    if len(present) != len(HOSTS):
        raise EvidenceError("the base revision holds a baseline for only one host")
    rows = {}
    for host, path in paths.items():
        blob = git_output("cat-file", "blob", f"{revision}:{path}")
        if blob is None:
            raise EvidenceError("a base baseline could not be read")
        rows[host] = baseline_rows(parse_json(blob, "base baseline"), host)
    return rows


def require_base_rows(folder, revision, cases):
    """Refuse a change that drops or renames a reviewed row. Verdicts and fingerprints may still change."""
    known = {case["id"] for case in cases}
    for host, before in base_rows(revision).items():
        if before.keys() - load_baseline(folder, host, known).keys():
            raise EvidenceError("a baseline row reviewed in the base revision is missing")


def load_report(path, evidence):
    """Return the host and its artifacts. Verdicts, checks and metadata in the report are ignored."""
    data = read_json(path, "report")
    host, rows = data.get("source"), data.get("results")
    if not isinstance(host, str) or host not in HOSTS:
        raise EvidenceError("a report is not a live run for a supported host")
    if not isinstance(rows, list) or not rows:
        raise EvidenceError("a report has no results")
    artifacts = {}
    for row in rows:
        name = row.get("case") if isinstance(row, dict) else None
        if not isinstance(name, str) or name not in evidence[host] or name in artifacts:
            raise EvidenceError("a report row repeats a case or names one outside the catalog")
        if row.get("host") != host or "error" in row or row.get("status") not in ("pass", "fail"):
            raise EvidenceError("a report row did not complete on the report's host")
        if row.get("evidence_id") != evidence[host][name]:
            raise EvidenceError("a report row was produced from a different prompt, case or grader")
        if not isinstance(row.get("artifact"), str) or not row["artifact"].strip():
            raise EvidenceError("a report row has no artifact")
        artifacts[name] = row["artifact"]
    return host, artifacts


def grade(cases, artifacts):
    """Score with this checkout's graders. A case that cannot be graded is missing evidence, never a verdict."""
    selected = [case for case in cases if case["id"] in artifacts]
    try:
        rows = run.evaluate(selected, None, None, artifacts)
    except Exception as exc:
        # A grader error may contain private input. It must never count as a model failure.
        raise EvidenceError("the grader could not score a reported artifact") from exc
    verdicts = {row["case"]: row["status"] == "pass" for row in rows if row.get("status") in ("pass", "fail")}
    if verdicts.keys() != artifacts.keys():
        raise EvidenceError("a reported artifact could not be graded")
    return verdicts


def compare(host, order, baseline, evidence, measured):
    """Classify every catalog case. A case absent from the reports keeps its baseline state."""
    result = {group: [] for group in GROUPS}
    failed, passed = [], 0
    for name in order:
        before = baseline.get(name)
        if name in measured:
            now = measured[name]
            if before is None:
                result["newly_measured"].append(name)
            elif not now:
                result["still_failing" if not before["passed"] else "regressed"].append(name)
            elif not before["passed"]:
                result["fixed"].append(name)
        elif before is None:
            result["unmeasured"].append(name)
            continue
        elif before["evidence_id"] != evidence[name]:
            result["stale"].append(name)
            # Changing a prompt cannot clear a known failure without a fresh pass.
            if not before["passed"]:
                failed.append(name)
            continue
        else:
            now = before["passed"]
            if not now:
                result["still_failing"].append(name)
        passed += now
        if not now:
            failed.append(name)
    # Keep paid runs focused. Expand coverage one case at a time when current.
    unresolved = failed or result["stale"] or result["unmeasured"][:1]
    command = None
    if unresolved:
        selected = " ".join(f"--case {name}" for name in unresolved)
        command = f"python3 evals/run.py --host {host} {selected} --json"
    return {"total": len(order), "passed": passed, "failed": failed, **result, "next": command}


def check(folder, report_paths, cases):
    order = [case["id"] for case in cases]
    evidence = {host: current_evidence(cases, host) for host in HOSTS}
    artifacts = {host: {} for host in HOSTS}
    for path in report_paths:
        host, rows = load_report(path, evidence)
        if artifacts[host].keys() & rows.keys():
            raise EvidenceError("two reports cover the same case on one host")
        artifacts[host].update(rows)
    return {host: compare(host, order, load_baseline(folder, host, set(order)), evidence[host],
                          grade(cases, artifacts[host]) if artifacts[host] else {})
            for host in HOSTS}


def record(folder, report_path, cases):
    """Build the replacement baseline for the report's host. Rows the report does not cover are kept."""
    evidence = {host: current_evidence(cases, host) for host in HOSTS}
    host, artifacts = load_report(report_path, evidence)
    rows = dict(load_baseline(folder, host, {case["id"] for case in cases}))
    for name, passed in grade(cases, artifacts).items():
        rows[name] = {"evidence_id": evidence[host][name], "passed": passed}
    return {"version": VERSION, "host": host, "cases": rows}


def print_summary(hosts, strict):
    for host, result in hosts.items():
        print(f"{host}: {result['passed']}/{result['total']} passing, {len(result['failed'])} failing")
        if result["failed"]:
            print(f"  blocking: {', '.join(result['failed'])}")
        for group in GROUPS:
            if result[group]:
                label = group.replace("_", " ") + (" (advisory)" if group in ADVISORY and not strict else "")
                names = result[group]
                display = ", ".join(names) if len(names) <= 5 else f"{len(names)} cases (list with --json)"
                print(f"  {label}: {display}")
        if result["next"]:
            print(f"  next: {result['next']}")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="compare both hosts with their baselines (default)")
    parser.add_argument("--report", type=Path, action="append", default=[], metavar="PATH",
                        help="a live `run.py --json` report to rescore and compare (repeatable, may be partial)")
    parser.add_argument("--strict", action="store_true", help="also fail on stale or unmeasured cases")
    parser.add_argument("--json", action="store_true", help="print case names by group instead of the summary")
    parser.add_argument("--against", metavar="REV",
                        help="full ID of a local base commit. Stop if a baseline row it holds is no longer present")
    parser.add_argument("--record", type=Path, metavar="REPORT_PATH",
                        help="print a replacement baseline for the report's host. Save it to a temporary file, "
                             "review it, then replace the baseline. Redirecting onto the baseline would empty it "
                             "before it is read")
    parser.add_argument("--baseline-dir", type=Path, default=BASELINES, help="folder holding claude.json and codex.json")
    args = parser.parse_args(argv)
    if args.record and (args.check or args.report or args.strict or args.json or args.against is not None):
        parser.error("--record cannot be combined with --check, --report, --strict, --json or --against")
    try:
        cases = load_cases()
        if args.record:
            print(json.dumps(record(args.baseline_dir, args.record, cases), indent=2, sort_keys=True))
            return 0
        if args.against is not None:
            require_base_rows(args.baseline_dir, args.against, cases)
        hosts = check(args.baseline_dir, args.report, cases)
    except EvidenceError as exc:
        print(f"Incomplete evidence: {exc}. Nothing was compared or recorded.", file=sys.stderr)
        return 2
    if args.json:
        print(json.dumps({"version": VERSION, "strict": args.strict, "hosts": hosts}, indent=2, sort_keys=True))
    else:
        print_summary(hosts, args.strict)
    if any(result["failed"] for result in hosts.values()):
        return 1
    return int(args.strict and any(result[group] for result in hosts.values() for group in ADVISORY))


if __name__ == "__main__":
    sys.exit(main())
