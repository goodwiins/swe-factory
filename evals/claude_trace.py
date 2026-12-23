"""Aggregate SWE Factory helper calls from saved Claude Code transcripts, offline."""
import argparse
from collections import Counter, defaultdict
from datetime import datetime
import hashlib
import json
import math
import os
from pathlib import Path
import re
import stat
from statistics import median


# Direct invocations only. Don't attribute a shell loop, pipeline, or background
# launch to one command, and never use transcript strings as output keys.
HELPER = re.compile(
    r'(?:~|\$HOME|/[^\s;&|]+?)/\.claude/factory/bin/factory[ \t]+'
    r'(?:(?:--read-only|--repo[ \t]+[a-z0-9-]+)[ \t]+)*'
    r'(active|budget|slot|chat-pending|waiting|shortlist|claimable|list|show|'
    r'answers|claim|init|set|checks|evidence|reopen|wake|commit|push|verdicts)'
    r'((?:[ \t]+[A-Za-z0-9_.=:/-]+)*)'
)
# Keep these separate from direct helper calls. Short retries, background
# launches and loops with their own completion conditions are out of scope.
CHILD_WAIT = re.compile(
    r"sleep[ \t]+([1-9][0-9]{0,5})(?:[ \t]*(?:;|&&)[ \t]*(?:tail|cat)[ \t]+[^;&|\n]+)?"
)


def stamp(record):
    try:
        t = datetime.fromisoformat(record["timestamp"].replace("Z", "+00:00"))
        return t if t.tzinfo else None
    except (KeyError, AttributeError, TypeError, ValueError):
        return None


def blocks(path, counts):
    """Never execute transcript commands or emit their text, paths or ids."""
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            return
        for line in stream:
            if b'"tool_use' not in line:
                continue
            try:
                record = json.loads(line)
            except (ValueError, RecursionError):
                counts["invalid_tool_lines"] += 1
                continue
            if not isinstance(record, dict):
                continue
            msg = record.get("message")
            content = msg.get("content") if isinstance(msg, dict) else None
            if not isinstance(content, list):
                continue
            for block in content:
                if isinstance(block, dict):
                    yield record, block


def scan(path, seen, counts, calls, times, *, child=False):
    pending = {}
    previous = None
    matched = False
    clear_slot = False
    for record, block in blocks(path, counts):
        if record.get("type") == "assistant" and block.get("type") == "tool_use":
            key = block.get("id")
            data = block.get("input")
            cmd = data.get("command") if isinstance(data, dict) else None
            follows_slot, clear_slot = clear_slot, False
            if (block.get("name") != "Bash" or not isinstance(cmd, str)
                    or data.get("run_in_background") or not isinstance(key, str) or not key):
                continue
            match = HELPER.fullmatch(cmd.strip())
            if match:
                name, args = match.groups()
            else:
                wait = CHILD_WAIT.fullmatch(cmd.strip()) if child else None
                if not wait or int(wait[1]) < 30:
                    continue
                name, args = "child_waits", ""
            if key in seen:
                counts["duplicate_requests"] += 1
                continue
            matched |= bool(match)
            seen.add(key)
            calls[name] += 1
            pending[key] = name, args.strip(), stamp(record)
            if follows_slot and name == "chat-pending":
                counts["slot_then_chat_pending"] += 1
        elif record.get("type") == "user" and block.get("type") == "tool_result":
            key = block.get("tool_use_id")
            if not isinstance(key, str) or key not in pending:
                continue
            name, args, start = pending.pop(key)
            end = stamp(record)
            if start and end and end >= start:
                times[name].append(round((end - start).total_seconds() * 1000))
            elif name != "child_waits":
                counts["untimed_results"] += 1
            body = block.get("content")
            if name == "slot" and isinstance(body, str) and not block.get("is_error"):
                try:
                    result = json.loads(body)
                except (ValueError, RecursionError):
                    continue
                if isinstance(result, dict) and result.get("mode") == "on" and result.get("go") is True:
                    if isinstance(result.get("pending"), list):
                        counts["slot_with_pending"] += 1
                    elif result.get("wake") == []:
                        clear_slot = True
            if name != "waiting":
                continue
            if (block.get("is_error") or not isinstance(body, str)
                    or not body.startswith("WAITING ON HUMAN:") or "STALE" in body
                    or "truncated" in body or "persisted-output" in body):
                previous = None
                continue
            raw = body.encode("utf-8", "replace")
            if args:
                if args.startswith("--since "):
                    counts["conditional_reports"] += 1
                    counts["conditional_bytes"] += len(raw)
                    if re.fullmatch(r"WAITING ON HUMAN: [0-9]+ \(unchanged\)", body.strip()):
                        counts["unchanged_reports"] += 1
                previous = None
                continue
            digest = hashlib.sha256(raw).digest()
            counts["full_reports"] += 1
            counts["report_bytes"] += len(raw)
            if digest == previous:
                counts["repeated_reports"] += 1
                counts["repeated_bytes"] += len(raw)
            previous = digest
    counts["unmatched_requests"] += sum(name != "child_waits" for name, _, _ in pending.values())
    return matched


def analyze(projects, include_subagents=False):
    if projects.is_symlink() or not projects.is_dir():
        raise ValueError("select the projects directory")
    seen, counts, calls, times = set(), Counter(), Counter(), defaultdict(list)
    for project in sorted(projects.iterdir()):
        if project.is_symlink() or not project.is_dir():
            continue
        for path in sorted(project.glob("*.jsonl")):
            if path.name.startswith("agent-") or path.is_symlink() or not path.is_file():
                continue
            if not scan(path, seen, counts, calls, times):
                continue
            counts["parent_files"] += 1
            agents = path.with_suffix("") / "subagents"
            if (not include_subagents or agents.parent.is_symlink() or agents.is_symlink()
                    or not agents.is_dir()):
                continue
            for child in sorted(agents.glob("agent-*.jsonl")):
                if child.is_symlink() or not child.is_file():
                    continue
                counts["child_files_scanned"] += 1
                if scan(child, seen, counts, calls, times, child=True):
                    counts["subagent_files"] += 1
    commands = {}
    for name, n in calls.items():
        samples = sorted(times[name])
        commands[name] = {"requests": n, "timed": len(samples),
                          "median_ms": median(samples) if samples else None,
                          "p95_ms": samples[math.ceil(.95 * len(samples)) - 1] if samples else None}
    report = {"counts": counts, "commands": commands}
    if "child_waits" in commands:
        report["child_waits"] = commands.pop("child_waits")
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("projects", type=Path, help="Claude projects directory")
    parser.add_argument("--include-subagents", action="store_true")
    options = parser.parse_args()
    try:
        print(json.dumps(analyze(options.projects, options.include_subagents), indent=2, sort_keys=True))
    except (OSError, ValueError):
        parser.error("cannot read the selected transcripts")
