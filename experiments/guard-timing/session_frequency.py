"""Count inferred guard opportunities from local Claude Code JSONL transcripts."""

import argparse
from collections import Counter
import json
import os
import shlex
from pathlib import Path
import stat
from statistics import median
import sys


BASH_CATEGORIES = ("compound", "git", "read", "other", "missing")
SHELL_OPERATORS = "();<>|&\n"
READ_COMMANDS = frozenset({
    "cat", "cut", "diff", "du", "file", "find", "grep", "head", "ls", "pwd",
    "rg", "stat", "tail", "tree", "wc", "which",
})

LINEAR_PREFIX = "mcp__claude_ai_Linear__"
LINEAR_TOOLS = (
    "save_comment",
    "save_diff_comment",
    "submit_diff_review",
    "update_diff",
    "merge_diff",
)
LINEAR_MATCHERS = {LINEAR_PREFIX + suffix: suffix for suffix in LINEAR_TOOLS}


def ordinary_comment(tool_input):
    """Mirror the ASCII body predicate in src/main.rs."""
    body = tool_input.get("body") if isinstance(tool_input, dict) else None
    return (
        isinstance(body, str)
        and body.isascii()
        and body[:1].isalpha()
        and body[0].lower() != "o"
    )


def bash_category(tool_input):
    """Approximate the lexical command mix without executing a shell."""
    command = tool_input.get("command") if isinstance(tool_input, dict) else None
    if not isinstance(command, str) or not command.strip():
        return "missing"
    lexer = shlex.shlex(command.strip(), posix=True, punctuation_chars=SHELL_OPERATORS)
    lexer.whitespace = " \t\r"
    lexer.commenters = ""  # Match gh-guard’s shell lexer.
    lexer.whitespace_split = True
    try:
        tokens = list(lexer)
    except ValueError:
        return "other"
    if any(token and all(char in SHELL_OPERATORS for char in token) for token in tokens):
        return "compound"
    executable = Path(tokens[0]).name if tokens else ""
    if executable == "git":
        return "git"
    if executable in READ_COMMANDS:
        return "read"
    return "other"


def count_transcript(lines, counts, linear, bash_mix, seen):
    for line in lines:
        if not line.strip():
            continue
        try:
            record = json.loads(line)
        except (ValueError, RecursionError):
            counts["malformed_lines"] += 1
            continue
        if not isinstance(record, dict) or record.get("type") != "assistant":
            continue
        message = record.get("message")
        content = message.get("content") if isinstance(message, dict) else None
        if not isinstance(content, list):
            continue
        for block in content:
            if not isinstance(block, dict) or block.get("type") != "tool_use":
                continue
            name = block.get("name")
            if not isinstance(name, str) or not name:
                counts["malformed_tool_uses"] += 1
                continue
            tool_id = block.get("id")
            if isinstance(tool_id, str) and tool_id:
                if tool_id in seen:
                    counts["duplicate_tool_uses"] += 1
                    continue
                seen.add(tool_id)
            else:
                counts["missing_tool_ids"] += 1
            counts["tool_uses"] += 1
            if name == "Bash":
                counts["bash"] += 1
                bash_mix[bash_category(block.get("input"))] += 1
            suffix = LINEAR_MATCHERS.get(name)
            if suffix:
                linear[suffix] += 1
                counts["linear"] += 1
                if suffix == "save_comment" and ordinary_comment(block.get("input")):
                    counts["fast_path_eligible"] += 1


def transcript_files(directory, pattern):
    return [
        path for path in sorted(directory.glob(pattern))
        if stat.S_ISREG(path.lstat().st_mode)
    ]


def session_subagents(root):
    parent = root.with_suffix("")
    directory = parent / "subagents"
    if parent.is_symlink() or directory.is_symlink():
        return []
    return transcript_files(directory, "agent-*.jsonl")


def count_file(path, counts, linear, bash_mix, seen):
    # Refuse a symlink even if an entry is replaced after its initial check.
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as transcript:
        if not stat.S_ISREG(os.fstat(transcript.fileno()).st_mode):
            raise ValueError("project contains an invalid transcript")
        count_transcript(transcript, counts, linear, bash_mix, seen)


def analyze(project_dir, include_subagents=False):
    if project_dir.is_symlink() or not project_dir.is_dir():
        raise ValueError("select a project transcript directory")
    counts = Counter(
        malformed_lines=0,
        malformed_tool_uses=0,
        duplicate_tool_uses=0,
        missing_tool_ids=0,
        tool_uses=0,
        bash=0,
        linear=0,
        fast_path_eligible=0,
    )
    linear = Counter(dict.fromkeys(LINEAR_TOOLS, 0))
    bash_mix = Counter(dict.fromkeys(BASH_CATEGORIES, 0))
    roots = {
        path: Counter() for path in transcript_files(project_dir, "*.jsonl")
        if not path.name.startswith("agent-")
    }
    seen = set()
    for path, session in roots.items():
        count_file(path, session, linear, bash_mix, seen)

    metrics = ("bash", "linear", "fast_path_eligible")
    root_totals = {key: sum(session[key] for session in roots.values()) for key in metrics}

    subagent_transcripts = 0
    if include_subagents:
        for root, session in roots.items():
            for path in session_subagents(root):
                count_file(path, session, linear, bash_mix, seen)
                subagent_transcripts += 1
    for session in roots.values():
        counts.update(session)
    samples = {
        key: [session[key] for session in roots.values()]
        for key in metrics
    }
    return {
        "transcripts": len(roots) + subagent_transcripts,
        "root_transcripts": len(roots),
        "subagent_transcripts": subagent_transcripts,
        **counts,
        "by_scope": {
            "root": root_totals,
            "subagent": {key: counts[key] - root_totals[key] for key in metrics},
        },
        "bash_by_category": dict(bash_mix),
        "linear_by_tool": dict(linear),
        "linear_fallback": counts["linear"] - counts["fast_path_eligible"],
        "per_session": {
            key: {
                "sessions_with_any": sum(value > 0 for value in values),
                "median": median(values) if values else None,
                "max": max(values, default=None),
            }
            for key, values in samples.items()
        },
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project-dir", required=True, type=Path)
    parser.add_argument("--include-subagents", action="store_true")
    args = parser.parse_args()
    try:
        report = analyze(args.project_dir, args.include_subagents)
    except (OSError, ValueError):
        print("Unable to read the selected project transcript directory.", file=sys.stderr)
        return 1
    print(json.dumps(report, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
