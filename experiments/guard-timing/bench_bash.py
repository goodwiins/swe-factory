"""Measure the shipped Bash guard using synthetic inputs. Commands are data only."""
import json
import math
import os
from pathlib import Path
import random
from statistics import median
import subprocess
import tempfile
from time import perf_counter_ns


CASES = {
    "read": ("head -n 10 README.md", False),
    "git": ("git status --short", False),
    "compound": ("pwd && git status --short", False),
    "other": ("python3 --version", False),
    "denied": ("git push origin refs/heads/topic:refs/heads/factory/synthetic", True),
}


def measure(command, body, denied, env, cwd):
    start = perf_counter_ns()
    result = subprocess.run(["/bin/sh", "-c", command], input=body, env=env, cwd=cwd,
                            capture_output=True, timeout=10, check=True)
    ms = (perf_counter_ns() - start) / 1_000_000
    if result.stderr:
        raise RuntimeError("unexpected benchmark stderr")
    if denied:
        decision = json.loads(result.stdout)["hookSpecificOutput"]
        if (decision.get("permissionDecision") != "deny" or not
                decision.get("permissionDecisionReason", "").startswith("Blocked git push to factory branch factory/synthetic:")):
            raise RuntimeError("expected a deny decision")
    elif result.stdout:
        raise RuntimeError("expected silent success")
    if (Path(cwd) / ".claude/factory/logs/gh-guard.log").exists():
        raise RuntimeError("guard reported an internal error during the benchmark")
    return ms


def main():
    plugin = Path(os.environ["CLAUDE_PLUGIN_ROOT"]).resolve()
    groups = json.loads((plugin / "hooks/hooks.json").read_text())["hooks"]["PreToolUse"]
    bash_hook, = [entry["command"] for group in groups if group["matcher"] == "Bash"
                  for entry in group["hooks"]]
    times = {}
    with tempfile.TemporaryDirectory() as scratch:
        env = {"HOME": scratch, "PATH": "/usr/bin:/bin", "CLAUDE_PLUGIN_ROOT": str(plugin)}
        runs = []
        for name, (sample, denied) in CASES.items():
            body = json.dumps({"tool_name": "Bash", "cwd": scratch,
                               "tool_input": {"command": sample}}).encode()
            runs.append((name, bash_hook, body, denied))
        control_body = runs[0][2]
        runs.extend([("shell", ":", control_body, False),
                     ("python", "/usr/bin/python3 -I -c pass", control_body, False)])
        rng = random.Random(432)
        for round_no in range(61):
            rng.shuffle(runs)
            for name, command, body, denied in runs:
                elapsed = measure(command, body, denied, env, scratch)
                if round_no:
                    times.setdefault(name, []).append(elapsed)
    print(json.dumps({k: {"median_ms": round(median(v), 2),
                          "p95_ms": round(sorted(v)[math.ceil(len(v)*.95)-1], 2),
                          "samples": len(v)}
                      for k, v in sorted(times.items())}, indent=2))


if __name__ == "__main__":
    main()
