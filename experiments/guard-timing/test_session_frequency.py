import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from session_frequency import LINEAR_PREFIX, LINEAR_TOOLS, bash_category, ordinary_comment


SCRIPT = Path(__file__).with_name("session_frequency.py")


def tool(name, tool_id, tool_input=None):
    return {"type": "tool_use", "id": tool_id, "name": name, "input": tool_input}


def message(*blocks, kind="assistant"):
    return json.dumps({"type": kind, "message": {"content": blocks}}).encode()


class SessionFrequencyTests(unittest.TestCase):
    def run_report(self, directory, *flags):
        return subprocess.run(
            [sys.executable, str(SCRIPT), "--project-dir", str(directory), *flags],
            capture_output=True,
            check=True,
        )

    def test_counts_and_output_privacy(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            project = root / "project"
            project.mkdir()
            bash = tool("Bash", "tool-secret", {"command": "private-shell-command"})
            eligible = tool(LINEAR_PREFIX + "save_comment", "allowed", {"body": "Private body"})
            other = [tool(LINEAR_PREFIX + suffix, suffix) for suffix in LINEAR_TOOLS[1:]]
            (project / "private-session-id.jsonl").write_bytes(b"\n".join([
                b"",
                b"corrupt-private-line",
                b"\xff",
                b"null",
                message(bash, eligible, *other),
                message(bash, eligible),
                message(tool("Bash", "user-only"), kind="user"),
                message({"type": "tool_result", "name": "Bash"}),
                message(tool(LINEAR_PREFIX + "save_comment", "fallback", {"body": "Owner: yes"})),
                message(tool(LINEAR_PREFIX + "save_comment", "wrong-input", [])),
                message(tool(LINEAR_PREFIX + "save_comment_extended", "unsupported")),
                message(tool("mcp__linear__save_comment", "different-server")),
                message(tool([], "malformed")),
                message(tool("bash", "wrong-case")),
                message(tool("BashExtra", "bash-prefix")),
                message(tool("Bash", None), tool("Bash", "")),
                message({"type": "tool_use", "name": "Bash"}),
            ]))
            (project / "second.jsonl").write_bytes(message(bash))
            (project / "no-tool-uses.jsonl").write_bytes(message(kind="user"))
            nested = project / "session" / "subagents"
            nested.mkdir(parents=True)
            (nested / "agent.jsonl").write_bytes(message(bash))
            outside = root / "outside.jsonl"
            outside.write_bytes(message(bash))
            (project / "linked.jsonl").symlink_to(outside)
            (project / "directory.jsonl").mkdir()
            (project / "notes.txt").write_bytes(message(bash))
            (project / "agent-legacy.jsonl").write_bytes(message(tool("Bash", "ignored-legacy")))
            os.mkfifo(project / "pipe.jsonl")

            result = self.run_report(project)
            self.assertEqual(result.stderr, b"")
            self.assertEqual(json.loads(result.stdout), {
                "transcripts": 3,
                "root_transcripts": 3,
                "subagent_transcripts": 0,
                "malformed_lines": 2,
                "malformed_tool_uses": 1,
                "duplicate_tool_uses": 3,
                "missing_tool_ids": 3,
                "tool_uses": 15,
                "bash": 4,
                "by_scope": {
                    "root": {"bash": 4, "linear": 7, "fast_path_eligible": 1},
                    "subagent": {"bash": 0, "linear": 0, "fast_path_eligible": 0},
                },
                "bash_by_category": {"compound": 0, "git": 0, "read": 0, "other": 1, "missing": 3},
                "fast_path_eligible": 1,
                "linear": 7,
                "linear_by_tool": {
                    "save_comment": 3,
                    "save_diff_comment": 1,
                    "submit_diff_review": 1,
                    "update_diff": 1,
                    "merge_diff": 1,
                },
                "linear_fallback": 6,
                "per_session": {
                    "bash": {"sessions_with_any": 1, "median": 0, "max": 4},
                    "linear": {"sessions_with_any": 1, "median": 0, "max": 7},
                    "fast_path_eligible": {"sessions_with_any": 1, "median": 0, "max": 1},
                },
            })
            for value in (b"tool-secret", b"private", b"Private", b"Owner", b"extended"):
                self.assertNotIn(value, result.stdout + result.stderr)

    def test_optional_subagents_and_session_attribution(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            bash = tool("Bash", "duplicate-root", {"command": "pwd"})
            replayed_agent = tool("Bash", "duplicate-agent", {"command": "git status"})
            (root / "agent-legacy.jsonl").write_bytes(message(tool("Bash", "ignored-legacy")))
            (root / "a.jsonl").write_bytes(message(kind="user"))
            (root / "b.jsonl").write_bytes(message(bash))
            (root / "c.jsonl").write_bytes(message(kind="user"))
            agents = root / "a" / "subagents"
            agents.mkdir(parents=True)
            (agents / "agent-private-one.jsonl").write_bytes(message(
                bash,
                replayed_agent,
                tool("Bash", "agent-compound", {"command": "ls && cat secret-synthetic-path"}),
                tool("Bash", "agent-multiline", {"command": "pwd\nls"}),
                tool("Bash", "agent-other", {"command": "python3 x.py"}),
                tool("Bash", "agent-malformed", {"command": '"unterminated'}),
                tool("Bash", "agent-missing", {"command": " "}),
                tool(LINEAR_PREFIX + "save_comment", "agent-linear", {"body": "Build passed"}),
            ))
            (agents / "agent-replay.jsonl").write_bytes(message(replayed_agent))
            (agents / "misc.jsonl").write_bytes(message(tool("Bash", "ignored")))
            (agents / "agent-link.jsonl").symlink_to(agents / "misc.jsonl")
            (root / "b" / "subagents").mkdir(parents=True)
            (root / "c").symlink_to(root / "a", target_is_directory=True)
            (root / "orphan" / "subagents").mkdir(parents=True)
            (root / "orphan" / "subagents" / "agent-orphan.jsonl").write_bytes(
                message(tool("Bash", "ignored-orphan"))
            )

            root_only = json.loads(self.run_report(root).stdout)
            self.assertEqual(root_only["bash"], 1)
            self.assertEqual(root_only["subagent_transcripts"], 0)

            result = self.run_report(root, "--include-subagents")
            report = json.loads(result.stdout)
            self.assertEqual(report["transcripts"], 5)
            self.assertEqual(report["root_transcripts"], 3)
            self.assertEqual(report["subagent_transcripts"], 2)
            self.assertEqual(report["duplicate_tool_uses"], 2)
            self.assertEqual(report["bash"], 7)
            self.assertEqual(report["linear"], 1)
            self.assertEqual(report["fast_path_eligible"], 1)
            self.assertEqual(report["by_scope"], {
                "root": {"bash": 1, "linear": 0, "fast_path_eligible": 0},
                "subagent": {"bash": 6, "linear": 1, "fast_path_eligible": 1},
            })
            self.assertEqual(report["bash_by_category"], {
                "compound": 2, "git": 1, "read": 1, "other": 2, "missing": 1,
            })
            self.assertEqual(report["per_session"]["bash"], {
                "sessions_with_any": 2, "median": 1, "max": 6,
            })
            self.assertEqual(report["per_session"]["linear"], {
                "sessions_with_any": 1, "median": 0, "max": 1,
            })
            self.assertEqual(result.stderr, b"")
            for value in (b"secret-synthetic-path", b"agent-private", b"duplicate-root", b"git status"):
                self.assertNotIn(value, result.stdout)

    def test_hash_does_not_hide_guard_operators(self):
        self.assertEqual(bash_category({"command": "ls # && pwd"}), "compound")
        self.assertEqual(bash_category({"command": "git show HEAD#part"}), "git")

    def test_ascii_eligibility_edges(self):
        for body in ("A", "z note", "A\nOwner: later"):
            with self.subTest(body=body):
                self.assertTrue(ordinary_comment({"body": body}))
        for body in ("", "o", "Ordinary", " Resume", "1test", "**Review", "Aé", "Ａ", None, 1):
            with self.subTest(body=body):
                self.assertFalse(ordinary_comment({"body": body}))

    def test_empty_directory_has_no_distribution(self):
        with tempfile.TemporaryDirectory() as temporary:
            report = json.loads(self.run_report(temporary).stdout)
        self.assertEqual(report["transcripts"], 0)
        for distribution in report["per_session"].values():
            self.assertEqual(distribution, {"sessions_with_any": 0, "median": None, "max": None})

    def test_invalid_directory_fails_without_path_output(self):
        result = subprocess.run(
            [sys.executable, str(SCRIPT), "--project-dir", "/missing-private-directory"],
            capture_output=True,
        )
        self.assertEqual(result.returncode, 1)
        self.assertEqual(result.stdout, b"")
        self.assertNotIn(b"missing-private-directory", result.stderr)


if __name__ == "__main__":
    unittest.main()
