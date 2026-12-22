"""Offline, one operator-supplied rollout window per invocation. Print aggregates only."""
import argparse
from collections import Counter, defaultdict
import json
import math
from pathlib import Path
import re
from statistics import median
import sys

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parent))

from claude_trace import CHILD_WAIT, HELPER, blocks, stamp


JOB = r"[A-Za-z0-9][A-Za-z0-9._-]{0,120}"
DIRECT = r"(?:~|\$HOME|/[A-Za-z0-9_./-]+)/\.claude/factory/bin/factory"
PREFIX = DIRECT + r"(?:[ \t]+--repo[ \t]+(?P<repo>[a-z0-9-]+))?[ \t]+"
CLAIM = re.compile(PREFIX + rf"claim[ \t]+(?P<job>{JOB})")
DRAFT = re.compile(PREFIX + rf"pr-create[ \t]+(?P<job>{JOB})[ \t]+--title[ \t]+"
                   r"""(?:'[^'\n]+'|"[^"$`\n]+"|[A-Za-z0-9_.:-]+)""")
CREATED = re.compile(r"PR #([1-9][0-9]*) https://github\.com/[\w.-]+/[\w.-]+/pull/\1")
CHECK = re.compile(DIRECT + rf"-related-tests[ \t]+--check[ \t]+{JOB}")
RAN = re.compile(r"How: ran the checks(?:; waited ([0-9]+)s for a running hook)?")
INVENTORY = {"list", "active", "waiting", "slot", "chat-pending", "shortlist", "claimable"}


def distribution(values):
    rows = sorted(values)
    return {"n": len(rows), "median": median(rows) if rows else None,
            "p95": rows[math.ceil(.95 * len(rows)) - 1] if rows else None}


def claimed(job, body):
    # The helper can print a handoff or stale lease notice on stderr.
    notices = {f"factory: taking the lease handed over on {job}",
               f"factory: taking over the stale lease on {job}"}
    lines = [line for line in body.splitlines() if line not in notices]
    try:
        return len(lines) == 1 and json.loads(lines[0]) == {"id": job, "lease": "mine"}
    except (ValueError, RecursionError):
        return False


def completed(path, start, end, seen, counts, *, child=False, wait_window=None):
    """Never run commands. Pair a direct foreground request with its own result."""
    pending = {}
    earlier = False
    for record, block in blocks(path, counts):
        when = stamp(record)
        if when is None:
            continue
        if when < start:
            earlier = True
            continue
        if when >= end:
            continue
        if record.get("type") == "assistant" and block.get("type") == "tool_use":
            key = block.get("id")
            data = block.get("input")
            cmd = data.get("command") if isinstance(data, dict) else None
            if (block.get("name") != "Bash" or not isinstance(cmd, str)
                    or not isinstance(key, str) or not key or data.get("run_in_background")):
                continue
            cmd = cmd.strip()
            if CHECK.fullmatch(cmd):
                kind, job = "check", None
            elif child:
                if not wait_window or not wait_window[0] <= when < wait_window[1]:
                    continue
                match = CHILD_WAIT.fullmatch(cmd)
                if not match or int(match[1]) < 30:
                    continue
                kind, job = "child_wait", None
            elif match := CLAIM.fullmatch(cmd):
                kind, job = "claim", (match["repo"], match["job"])
            elif match := DRAFT.fullmatch(cmd):
                kind, job = "draft", (match["repo"], match["job"])
            elif (match := HELPER.fullmatch(cmd)) and match[1] in INVENTORY:
                kind, job = "inventory", None
            else:
                continue
            if key in seen:
                counts["duplicate_requests"] += 1
                continue
            seen.add(key)
            pending[key] = kind, job, when, cmd
        elif record.get("type") == "user" and block.get("type") == "tool_result":
            key = block.get("tool_use_id")
            if not isinstance(key, str) or key not in pending:
                continue
            kind, job, begin, cmd = pending.pop(key)
            body = block.get("content")
            if kind == "check":
                counts["child_check_results" if child else "parent_check_results"] += 1
            if kind == "child_wait" and when >= wait_window[1]:
                counts["unmatched_request_child_wait"] += 1
            elif earlier and kind != "child_wait":
                counts["pre_window_session_" + kind] += 1
            elif begin > when or not isinstance(body, str):
                counts["invalid_or_failed_" + kind] += 1
            elif kind == "inventory":
                # Empty queues can exit 1 and are still observed calls.
                if block.get("is_error"):
                    counts["nonzero_inventory"] += 1
                if HELPER.fullmatch(cmd)[1] == "slot":
                    count_slot(body, counts)
                yield kind, job, begin, when, cmd, body
            elif block.get("is_error"):
                counts["invalid_or_failed_" + kind] += 1
            elif kind == "claim" and not claimed(job[1], body):
                counts["unconfirmed_claim"] += 1
            elif kind == "draft" and not CREATED.fullmatch(body.strip()):
                # Recovery and adoption also print "(recorded)" when a draft
                # already exists, so these receipts cannot establish creation.
                counts["unconfirmed_or_recorded_draft"] += 1
            else:
                yield kind, job, begin, when, cmd, body
    for kind, *_ in pending.values():
        counts["unmatched_request_" + kind] += 1


def count_slot(body, counts):
    """Count observations, not distinct jobs. No-go normally exits 1."""
    try:
        slot = json.loads(body.removeprefix("Exit code 1\n"))
    except (ValueError, RecursionError):
        slot = None
    if isinstance(slot, dict) and slot.get("mode") == "on" and type(slot.get("go")) is bool:
        counts["slot_go" if slot["go"] else "slot_no_go"] += 1
    else:
        counts["other_slot_results"] += 1


def child_files(projects):
    """Saved builders can outlive a missing or incomplete parent transcript."""
    for project in sorted(projects.iterdir()):
        if project.is_symlink() or not project.is_dir():
            continue
        for folder in sorted(project.iterdir()):
            if folder.is_symlink() or not folder.is_dir():
                continue
            agents = folder / "subagents"
            if agents.is_symlink() or not agents.is_dir():
                continue
            for path in sorted(agents.glob("agent-*.jsonl")):
                if not path.is_symlink() and path.is_file() and path.stat().st_nlink == 1:
                    yield folder.with_name(folder.name + ".jsonl"), path


def count_check(begin, finish, body, counts, checks, waits):
    lines = body.splitlines()
    ran = RAN.fullmatch(lines[3]) if len(lines) == 4 else None
    if (ran and lines[0] == "RELATED: GREEN" and lines[1].startswith("LINT: CLEAN")
            and lines[2].startswith("Report: ")):
        checks.append(round((finish - begin).total_seconds() * 1000))
        if ran[1]:
            waits.append(int(ran[1]))
    elif ran and lines[0].startswith("RELATED: SKIPPED "):
        counts["skipped_check_results"] += 1
    elif len(lines) == 4 and lines[3].startswith("How: reused "):
        counts["reused_check_results"] += 1
    else:
        counts["other_check_results"] += 1


def analyze(projects, start, end, version):
    if (not re.fullmatch(r"mixed|[0-9]+\.[0-9]+\.[0-9]+", version) or not start or not end or start >= end
            or projects.is_symlink() or not projects.is_dir()):
        raise ValueError("invalid selection")
    counts, seen = Counter(), set()
    claims, drafts, inventories = defaultdict(list), defaultdict(list), defaultdict(list)
    checks, waits = [], []
    for path in sorted(projects.glob("*/*.jsonl")):
        if (path.parent.is_symlink() or path.is_symlink() or path.name.startswith("agent-")
                or not path.is_file()):
            continue
        for kind, job, begin, finish, cmd, body in completed(path, start, end, seen, counts):
            if kind == "claim":
                claims[job].append((path, finish))
            elif kind == "draft":
                drafts[job].append((path, begin, finish))
            elif kind == "inventory":
                inventories[path].append((begin, finish, cmd, len(body.encode("utf-8", "replace"))))
            elif kind == "check":
                count_check(begin, finish, body, counts, checks, waits)

    elapsed, repeats, sizes, pairs = [], [], [], {}
    worker_jobs = Counter(path for rows in claims.values() for path, _ in rows)
    worker_drafts = Counter(path for rows in drafts.values() for path, _, _ in rows)
    counts["successful_claims"] = sum(map(len, claims.values()))
    counts["new_draft_receipts"] = sum(map(len, drafts.values()))
    for job in claims.keys() | drafts.keys():
        if not drafts[job]:
            counts["jobs_without_draft_receipt"] += 1
            continue
        if not claims[job]:
            counts["jobs_without_claim"] += 1
            continue
        if len(claims[job]) != 1 or len(drafts[job]) != 1:
            counts["repeated_claim_or_draft_jobs"] += 1
            continue
        worker, begin = claims[job][0]
        creator, request, finish = drafts[job][0]
        if worker != creator or worker_jobs[worker] != 1 or worker_drafts[worker] != 1 or request < begin:
            counts["ambiguous_or_reordered_jobs"] += 1
            continue
        elapsed.append(round((finish - begin).total_seconds() * 1000))
        calls = [(cmd, size) for a, b, cmd, size in inventories[worker] if begin <= a <= b <= finish]
        repeats.append(len(calls) - len({cmd for cmd, _ in calls}))
        sizes.append(sum(size for _, size in calls))
        pairs[worker] = begin, finish

    # Time builder checks across the rollout. Only count long sleeps inside
    # the matched worker interval and only include pairs with saved children.
    child_waits = Counter()
    for worker, path in child_files(projects):
        window = pairs.get(worker)
        if window:
            child_waits.setdefault(worker, 0)
        for kind, _, begin, finish, _, body in completed(path, start, end, seen, counts,
                                                         child=True, wait_window=window):
            if kind == "check":
                count_check(begin, finish, body, counts, checks, waits)
            elif kind == "child_wait":
                child_waits[worker] += 1

    return {"declared_version": version, "start": start.isoformat(), "end_exclusive": end.isoformat(),
            "counts": counts, "claim_to_new_draft_receipt_ms": distribution(elapsed),
            "repeated_inventory_commands_per_pair": distribution(repeats),
            "inventory_response_bytes_per_pair": distribution(sizes),
            "child_waits_per_pair_with_child_files": distribution(child_waits.values()),
            "fresh_green_standalone_wall_ms": distribution(checks),
            "reported_standalone_lock_wait_seconds": distribution(waits),
            "backend_lane_and_test_time": "unobserved", "model_and_service_time": "unobserved"}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("projects", type=Path)
    parser.add_argument("--start", required=True)
    parser.add_argument("--end", required=True)
    parser.add_argument("--version", required=True, help="declared release X.Y.Z or mixed")
    args = parser.parse_args()
    try:
        print(json.dumps(analyze(args.projects, stamp({"timestamp": args.start}),
                                 stamp({"timestamp": args.end}), args.version), indent=2, sort_keys=True))
    except (ValueError, OSError, OverflowError):
        parser.error("check the selected archive, version and timezone-aware window")
