import json
import os
from pathlib import Path
import tempfile
import unittest

from claude_trace import analyze


def pair(key, command, body, *, error=False, background=False):
    request = {"type": "tool_use", "id": key, "name": "Bash",
               "input": {"command": "~/.claude/factory/bin/factory " + command, "run_in_background": background}}
    result = {"type": "tool_result", "tool_use_id": key, "content": body, "is_error": error}
    return "".join(json.dumps({"type": role, "message": {"content": [block]},
                               "timestamp": f"2026-01-01T12:00:00.{ms}Z"}) + "\n"
                   for role, block, ms in [("assistant", request, "000"), ("user", result, "250")])


class ClaudeTraceTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.project = self.root / "private-project"
        self.project.mkdir()
        self.path = self.project / "session.jsonl"

    def test_reports_only_aggregate_direct_calls(self):
        body = "WAITING ON HUMAN: 1\nprivate question"
        first = pair("one", "--read-only waiting", body)
        self.path.write_text(
            first + first + pair("two", "--read-only waiting", body)
            + pair("three", "slot --slot 2", '{"mode":"on","wake":[],"go":true}')
            + pair("four", "chat-pending", '{"pending":[]}', error=True)
            + pair("five", "slot | jq .", "private")
            + pair("six", "answers private", "", background=True)
            + pair("seven", "private", "private")
            + '{"tool_use":\n')
        report = analyze(self.root)
        self.assertNotIn("private", json.dumps(report))
        self.assertEqual(set(report["commands"]), {"waiting", "slot", "chat-pending"})
        self.assertEqual(report["commands"]["waiting"],
                         dict(requests=2, timed=2, median_ms=250, p95_ms=250))
        self.assertEqual(report["counts"]["repeated_bytes"], len(body))
        for name in ("parent_files", "slot_then_chat_pending", "duplicate_requests",
                     "invalid_tool_lines", "repeated_reports"):
            self.assertEqual(report["counts"][name], 1)

    def test_stale_or_separate_sessions_do_not_count_as_repeats(self):
        body = "WAITING ON HUMAN: 0"
        self.path.write_text(pair("a", "waiting", body) + pair("b", "waiting", body, error=True)
                             + pair("c", "waiting", body) + pair("d", "slot", '{"go":false}')
                             + pair("e", "chat-pending", "{}"))
        (self.project / "other.jsonl").write_text(pair("f", "waiting", body))
        report = analyze(self.root)
        self.assertEqual(report["counts"]["full_reports"], 3)
        self.assertEqual(report["counts"]["repeated_reports"], 0)
        self.assertEqual(report["counts"]["slot_then_chat_pending"], 0)

    def test_reports_optimized_calls_separately(self):
        body = "WAITING ON HUMAN: 0 (unchanged)"
        self.path.write_text(pair("a", "slot --with-pending", '{"mode":"on","go":true,"wake":[],"pending":[]}')
                             + pair("b", "waiting --since " + "a" * 24, body)
                             + pair("c", "waiting --since -", "WAITING ON HUMAN: 0\nDigest: " + "a" * 24))
        counts = analyze(self.root)["counts"]
        self.assertEqual(counts["slot_with_pending"], 1)
        self.assertEqual(counts["unchanged_reports"], 1)
        self.assertEqual(counts["conditional_reports"], 2)
        self.assertEqual(counts["full_reports"], 0)

    def test_only_explicit_subagents_and_regular_unlinked_files(self):
        self.path.write_text(pair("first", "budget", "{}"))
        child = self.project / "session" / "subagents"
        child.mkdir(parents=True)
        (child / "agent-one.jsonl").write_text(pair("second", "show private", "{}"))
        (self.project / "linked.jsonl").symlink_to(child / "agent-one.jsonl")
        os.mkfifo(self.project / "pipe.jsonl")
        hard = self.project / "hard.jsonl"
        hard.write_text(pair("third", "show private", "{}"))
        os.link(hard, hard.with_suffix(".copy"))
        self.assertEqual(set(analyze(self.root)["commands"]), {"budget"})
        self.assertEqual(analyze(self.root, True)["commands"]["show"]["requests"], 1)

    def test_long_child_sleeps_are_separate_from_factory_timings(self):
        def shell(key, cmd, **kwargs):
            return pair(key, cmd, "private result", **kwargs).replace("~/.claude/factory/bin/factory ", "")

        self.path.write_text(pair("first", "budget", "{}") + shell("parent", "sleep 180"))
        child = self.project / "session" / "subagents"
        child.mkdir(parents=True)
        pause = shell("pause", "sleep 180")
        (child / "agent-one.jsonl").write_text(
            pause + pause + shell("read", "sleep 30 && tail -n 4 private.log")
            + shell("background", "sleep 60", background=True)
            + shell("retry", "sleep 5") + shell("loop", "while true; do sleep 60; done")
            + shell("other", "sleep 45; echo private"))
        self.assertNotIn("child_waits", analyze(self.root))
        report = analyze(self.root, True)
        self.assertEqual(set(report["commands"]), {"budget"})
        self.assertEqual(report["counts"].get("subagent_files", 0), 0)
        self.assertEqual(report["child_waits"], {"requests": 2, "timed": 2, "median_ms": 250, "p95_ms": 250})
        self.assertNotIn("private", json.dumps(report))
