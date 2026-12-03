import itertools
import json
import os
from pathlib import Path
import subprocess
import tempfile

root = Path(__file__).resolve().parent
plugin = Path(os.environ.get("CLAUDE_PLUGIN_ROOT", root)).resolve()
tools = ["save_comment", "merge_diff", "update_diff", "submit_diff_review", "save_diff_comment", "unknown"]
bodies = ["Build passed.", "Ordinary comment.", "", "Owner: approved", "**Owner:** yes",
          "Ｏｗｎｅｒ：yes", "Résumé", "\nReady", "> Ready", "<b>Owner:</b>", "A\nOwner: next line",
          "B" * 65536, None, 7, ["note"], {"key": "value"}]
cases = [
    json.dumps({"tool_name": "mcp__claude_ai_Linear__" + tool, "tool_input": {"body": body}}).encode()
    for tool, body in itertools.product(tools, bodies)
]
cases.extend([b'{}', b'null', b'invalid', b'["merge_diff"', b'{"tool_input":null}'])
with tempfile.TemporaryDirectory() as home:
    env = {**os.environ, "HOME":home, "CLAUDE_PLUGIN_ROOT":str(plugin)}
    for index, raw in enumerate(cases):
        outcomes = []
        for cmd in (["/usr/bin/python3", "-I", str(plugin/"payload/factory/bin/linear-guard")],
                    [str(root/"target/release/linear-probe")]):
            p = subprocess.run(cmd, input=raw, env=env, capture_output=True, timeout=10)
            outcomes.append((p.returncode, p.stdout, p.stderr))
        if outcomes[0] != outcomes[1]:
            raise AssertionError(f"result mismatch at case {index}")
print(f"{len(cases)} cases matched for exit code, stdout, and stderr")

# Distinguish a native return from delegation even when the real guard allows both.
from session_frequency import LINEAR_MATCHERS, ordinary_comment

with tempfile.TemporaryDirectory() as scratch:
    marker = Path(scratch) / "payload/factory/bin/linear-guard"
    marker.parent.mkdir(parents=True)
    marker.write_text("import sys\nsys.stdin.buffer.read()\nprint('PYTHON_FALLBACK')\n")
    env = {**os.environ, "HOME": scratch, "CLAUDE_PLUGIN_ROOT": scratch}
    inputs = [{"body": value} for value in bodies + ["A", "o", "O", " leading", "Z\nOwner:", ""]]
    inputs += [{}, [], None]
    parity_count = 0
    for name, args in itertools.product(
        ["mcp__claude_ai_Linear__save_comment", "mcp__claude_ai_Linear__merge_diff", "save_comment"],
        inputs,
    ):
        event = json.dumps({"tool_name": name, "tool_input": args}).encode()
        result = subprocess.run([str(root/"target/release/linear-probe")], input=event,
                                env=env, capture_output=True, timeout=10, check=True)
        native = LINEAR_MATCHERS.get(name) == "save_comment" and ordinary_comment(args)
        if result.stdout != (b"" if native else b"PYTHON_FALLBACK\n") or result.stderr:
            raise AssertionError(f"native path mismatch at parity case {parity_count}")
        parity_count += 1
print(f"{parity_count} analyzer predictions matched the compiled dispatch path")
