"""The sandbox guard of the factory's process harnesses (close-out round,
review parfinal-1: a copy of a watchdog harness without its fake bin ran
factory-up against the live herdr).

A harness that runs factory-up, the helper or a loop as a real process
(`par_driver.py`, `proc_up.py`, and the tests that spawn them) calls
`require()` before anything else. It checks that herdr, claude, gh and
launchctl all resolve, on the PATH its processes get, to files inside the
fake bin named by FACTORY_FAKE_BIN, and exits GUARD_EXIT before any call
otherwise: no fake bin named, a fake bin that is not a folder or lacks the
MARKER file (so a real bin folder never passes), a tool missing from it, or
one that resolves (also through a symlink) anywhere else. Tests use
`problems()` and fail instead.

`make_fake_bin(folder)` writes the four fakes. Each appends its argv to
`calls.log` in the folder and exits 1, except herdr when HERDR_WORLD names
a JSON world: then it answers from that world as the step 7 sandbox's fake
herdr did (every call appended to HERDR_LOG). No fake talks to a server.

CLI: `sandbox_guard.py make <folder>` writes a fake bin; `sandbox_guard.py
check` runs `require()` on this process's environment.
"""
from __future__ import annotations

import os
import shutil
import sys
from pathlib import Path

TOOLS = ("herdr", "claude", "gh", "launchctl")
ENV = "FACTORY_FAKE_BIN"
MARKER = ".sandbox-fake-bin"
GUARD_EXIT = 97

_STUB = """#!/bin/sh
printf '%s\\n' "$(basename "$0") $*" >> "$(dirname "$0")/calls.log"
echo "fake $(basename "$0"): no real tool in the sandbox" >&2
exit 1
"""

_HERDR = '''#!/usr/bin/python3
"""Fake herdr (sandbox_guard.py). Without HERDR_WORLD: log the call to
calls.log beside this file and exit 1. With it: state in $HERDR_WORLD
(JSON), every call appended to $HERDR_LOG. Never talks to a server."""
import json, os, sys
a = sys.argv[1:]
here = os.path.dirname(os.path.abspath(__file__))
with open(os.path.join(here, "calls.log"), "a") as f:
    f.write("herdr " + " ".join(a) + "\\n")
world_p = os.environ.get("HERDR_WORLD")
if not world_p:
    print("fake herdr: no real tool in the sandbox", file=sys.stderr)
    sys.exit(1)
with open(os.environ["HERDR_LOG"], "a") as f:
    f.write(json.dumps(a) + "\\n")
w = json.load(open(world_p))
def out(obj, rc=0):
    if obj is not None:
        print(json.dumps(obj))
    sys.exit(rc)
def save():
    json.dump(w, open(world_p, "w"))
if w.get("down"):
    out(None, 1)
if a[:2] == ["workspace", "list"]:
    out({"result": {"workspaces": w["workspaces"]}})
if a[:2] == ["agent", "get"]:
    ag = w["agents"].get(a[2])
    out({"result": {"agent": ag}} if ag else {"error": {"code": "agent_not_found"}}, 0 if ag else 1)
if a[:2] == ["pane", "list"]:
    ws = [x for x in w["workspaces"] if x["workspace_id"] == a[3]][0]
    out({"result": {"panes": ws.get("panes", [])}})
if a[:2] == ["workspace", "create"]:
    label = a[a.index("--label") + 1]
    w["workspaces"].append({"workspace_id": "w-" + label, "label": label, "panes": [{"pane_id": "p-" + label}]})
    save(); out({"result": {"root_pane": {"pane_id": "p-" + label}}})
if a[:2] == ["agent", "start"]:
    w["agents"][a[2]] = {"state_change_seq": 1, "agent_status": "working"}
    save(); out({"result": {}})
if a[:2] == ["agent", "prompt"]:
    out({"result": {}})
out(None, 2)
'''


def problems(env=None) -> list:
    """What keeps `env` (default: this process's) from being safe to run a
    harness under; [] when all four tools resolve inside the fake bin."""
    env = os.environ if env is None else env
    fake = env.get(ENV) or ""
    if not fake:
        return [f"{ENV} is not set"]
    root = os.path.realpath(fake)
    if not os.path.isdir(root):
        return [f"{ENV}={fake} is not a folder"]
    if not os.path.isfile(os.path.join(root, MARKER)):
        return [f"{ENV}={fake} has no {MARKER}: not a fake bin"]
    path = env.get("PATH", "")
    out = []
    for tool in TOOLS:
        hit = shutil.which(tool, path=path)
        if hit is None or os.path.dirname(os.path.realpath(hit)) != root:
            out.append(f"{tool} resolves to {hit or 'nothing'}, not inside {fake}")
    return out


def require(env=None, who: str = "harness") -> None:
    """Exit GUARD_EXIT, before any process run, unless `env` is safe."""
    bad = problems(env)
    if bad:
        print(f"{who}: sandbox guard: " + "; ".join(bad) + "; abort before any process run",
              file=sys.stderr)
        sys.exit(GUARD_EXIT)


def make_fake_bin(folder) -> Path:
    """Write the four fakes into `folder` (made if missing); its path."""
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    for tool in TOOLS:
        p = folder / tool
        p.write_text(_HERDR if tool == "herdr" else _STUB)
        p.chmod(0o755)
    (folder / "calls.log").touch()
    (folder / MARKER).write_text("fake herdr, claude, gh and launchctl for the factory's tests\n")
    return folder


def env_with(folder, base=None) -> dict:
    """`base` (default: this process's environment) with the fake bin first
    on PATH and named by FACTORY_FAKE_BIN."""
    env = dict(os.environ if base is None else base)
    env["PATH"] = f"{folder}{os.pathsep}{env.get('PATH', '')}"
    env[ENV] = str(folder)
    return env


if __name__ == "__main__":
    if sys.argv[1:2] == ["make"] and len(sys.argv) == 3:
        print(make_fake_bin(sys.argv[2]))
    elif sys.argv[1:] == ["check"]:
        require(who="sandbox_guard")
        print("sandbox guard: ok")
    else:
        print("usage: sandbox_guard.py make <folder> | check", file=sys.stderr)
        sys.exit(2)
