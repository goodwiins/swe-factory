"""The watchdog's process differential (build step 7; close-out round: moved
into the tests from par-s7/proc_up.py and par-final/upproc/proc_up.py, with
the sandbox guard first).

Real processes: `<bin>/factory-up` (new) and `reference/factory-up.pre-parallel`
(old; GOO-866 moved it out of bin/, so it runs as a copy in <out>/<case>/bin
next to a link to `<bin>/factory`), each run with HOME in a sandbox under
<out>/<case>/home, the real helper beside them (its `parallel` and `gc` read
the sandbox), and the fake
bin of FACTORY_FAKE_BIN first on PATH (sandbox_guard.py make <folder>; its
herdr answers from the case's world). Before anything else, even before
<out> is made, herdr, claude, gh and launchctl must resolve inside that fake
bin, or it exits 97 and runs nothing: a copy without its fake bin can never
reach the live herdr.

The new watchdog's `answers:` lines (the owner's decision of 2026-11-30: it
posts the owner's answers from chat through the real helper, which in the
sandbox refuses for want of a Linear key) are its only lines besides
`factory-2`'s; they are left out of the line comparisons and reported.

Usage: FACTORY_FAKE_BIN=<fake bin> proc_up.py <bin> <out> [case prefix ...]
<out> must not exist yet or be empty. Writes <out>/proc-result.txt; exit 0
when no case differs, 1 otherwise.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import sandbox_guard  # noqa: E402

_FAKE = os.environ.get(sandbox_guard.ENV, "")
RUN_PATH = f"{_FAKE}{os.pathsep}{os.environ.get('PATH', '')}"
sandbox_guard.require({**os.environ, "PATH": RUN_PATH}, who="proc_up")     # first: before any file or run

import copy  # noqa: E402
import datetime as dt  # noqa: E402
import json  # noqa: E402
import re  # noqa: E402
import shutil  # noqa: E402
import subprocess  # noqa: E402
import time  # noqa: E402

if len(sys.argv) < 3:
    print(__doc__.strip().split("\n\n")[-1], file=sys.stderr)
    sys.exit(2)
BIN = Path(sys.argv[1]).resolve()
OLD_UP = Path(__file__).resolve().parent / "reference" / "factory-up.pre-parallel"
OUT = Path(sys.argv[2]).resolve()
ONLY = sys.argv[3:]
if OUT.exists() and any(OUT.iterdir()):
    print(f"proc_up: {OUT} is not empty; give a new folder", file=sys.stderr)
    sys.exit(2)
OUT.mkdir(parents=True, exist_ok=True)
TODAY = dt.date.today().isoformat()
MODES = {"absent": None, "off": "off\n", "shadow": "shadow\n", "on-0": f"on 0 {TODAY}\n",
         "on-1": f"on 1 {TODAY}\n", "on-2": f"on 2 {TODAY}\n", "garbage": "on two\n"}
LOOPS = ("factory", "merge", "review")
EXPECTED_TITLES = {"factory": "Factory - Dispatch 1", "merge": "Factory - Merge", "review": "Factory - Review"}


def ws(n):
    return {"workspace_id": f"w-{n}", "label": n, "panes": [{"pane_id": f"p-{n}", "agent": None}]}


WORLDS = {
    "empty": ({"agents": {}, "workspaces": []}, None),
    "alive": ({"agents": {n: {"state_change_seq": 9, "agent_status": "idle"} for n in LOOPS},
               "workspaces": [ws(n) for n in LOOPS]}, "stale"),
    "lost+f2": ({"agents": {n: {"state_change_seq": 7, "agent_status": "idle"} for n in LOOPS + ("factory-2",)},
                 "workspaces": [ws(n) for n in LOOPS + ("factory-2",)]}, "stale+f2"),
    "down": ({"down": True, "agents": {}, "workspaces": []}, None),
}


def state_for(kind):
    if kind is None:
        return None
    names = LOOPS + (("factory-2",) if kind.endswith("f2") else ())
    return {n: {"seq": 7, "since": time.time() - 3 * 3600} for n in names}


def run(script, case, world, st, mode_text, dry):
    d = OUT / case
    home = d / "home"
    fac = home / ".claude" / "factory"
    fac.mkdir(parents=True)
    if mode_text is not None:
        (fac / "parallel.mode").write_text(mode_text)
    if st is not None:
        (fac / "up-state.json").write_text(json.dumps(st, indent=2) + "\n")
    (d / "world.json").write_text(json.dumps(world))
    (d / "herdr.log").write_text("")
    env = {**os.environ, "HOME": str(home), "PATH": RUN_PATH, sandbox_guard.ENV: _FAKE,
           "HERDR_WORLD": str(d / "world.json"), "HERDR_LOG": str(d / "herdr.log"),
           "PYTHONDONTWRITEBYTECODE": "1"}
    sandbox_guard.require(env, who="proc_up")
    path = BIN / script
    if script == OLD_UP.name:
        # Its `gc` runs the `factory` in its own folder: the real helper,
        # through a shim that drops the `NEXT: {...}` line GOO-884 added to
        # gc's stdout, as the helper of its time printed none.
        path = d / "bin" / script
        path.parent.mkdir()
        shutil.copyfile(OLD_UP, path)
        (path.parent / "factory").write_text(OLD_HELPER_SHIM.format(helper=str(BIN / "factory")))
    before = sorted(str(p.relative_to(home)) for p in home.rglob("*"))
    r = subprocess.run([sys.executable, str(path)] + (["--dry-run"] if dry else []),
                       env=env, capture_output=True, text=True, timeout=120)
    lines = [ln.split(" ", 1)[1] if re.match(r"^\d{4}-\d\d-\d\dT", ln) else ln for ln in r.stdout.splitlines()]
    sf = fac / "up-state.json"
    state = json.loads(sf.read_text()) if sf.exists() else None
    if state:
        state = {k: {"seq": v["seq"], "since": "<t>" if abs(v["since"] - time.time()) < 60 else "<old>"}
                 for k, v in state.items()}
    after = sorted(str(p.relative_to(home)) for p in home.rglob("*"))
    calls = [[x.replace(str(home), "<HOME>") for x in json.loads(ln)]
             for ln in (d / "herdr.log").read_text().splitlines()]
    if script == OLD_UP.name:
        # Require the exact Claude title on each legacy launch. Keep all
        # original Herdr arguments and the actual process trace intact.
        for call in calls:
            if call[:2] == ["agent", "start"]:
                call.extend(["--", "--name", EXPECTED_TITLES[call[2]]])
                if call[2] == "factory":
                    call.extend(["--effort", "low"])
    return {"rc": r.returncode, "lines": lines, "stderr": r.stderr, "state": state, "calls": calls,
            "files_added": sorted(set(after) - set(before)), "lock_left": (fac / ".up.lock").exists()}


OLD_HELPER_SHIM = """import re, subprocess, sys
r = subprocess.run([sys.executable, {helper!r}, *sys.argv[1:]], capture_output=True, text=True)
sys.stdout.write(re.sub(r'NEXT: \\{{"next": "[a-z_]+"\\}}\\n\\Z', "", r.stdout))
sys.stderr.write(r.stderr)
sys.exit(r.returncode)
"""


def acts(calls):
    return [c for c in calls if c[:2] in (["workspace", "create"], ["agent", "start"], ["agent", "prompt"])]


report, bad = [], 0
for mname, mtext in MODES.items():
    for wname, (world, sk) in WORLDS.items():
        for dry in (False, True):
            case = f"{mname}.{wname}.{'dry' if dry else 'real'}"
            if ONLY and not any(case.startswith(x) for x in ONLY):
                continue
            o = run("factory-up.pre-parallel", "old-" + case, copy.deepcopy(world), state_for(sk), mtext, dry)
            n = run("factory-up", "new-" + case, copy.deepcopy(world), state_for(sk), mtext, dry)
            answers = [ln for ln in n["lines"] if ln.startswith("answers:")]
            n["lines"] = [ln for ln in n["lines"] if not ln.startswith("answers:")]
            new_calls = [c for c in n["calls"] if c not in o["calls"]]
            diffs = []
            if mname == "on-2":
                # mode on with 2 slots: the old lines, calls and acts stay, factory-2 is added
                if [ln for ln in n["lines"] if not ln.startswith("factory-2")] != o["lines"]:
                    diffs.append("old lines changed")
                if [a for a in acts(n["calls"]) if "factory-2" not in a] != acts(o["calls"]):
                    diffs.append("old acts changed")
            else:
                if acts(n["calls"]) != acts(o["calls"]):
                    diffs.append("acts")
                if [c for c in n["calls"] if c not in new_calls] != o["calls"]:
                    diffs.append("old calls changed")
                if any(c != ["agent", "get", "factory-2"] for c in new_calls):
                    diffs.append(f"new calls {new_calls}")
                if [ln for ln in n["lines"] if not ln.startswith("factory-2:")] != o["lines"]:
                    diffs.append("old lines changed")
                if not dry and wname != "lost+f2" and n["lines"] != o["lines"]:
                    diffs.append("real run lines not byte-equal")
                so = dict(o["state"] or {})
                if not dry:
                    so.pop("factory-2", None)
                if (n["state"] or {}) != so:
                    diffs.append("state")
            for k in ("rc", "stderr", "files_added", "lock_left"):
                if n[k] != o[k]:
                    diffs.append(k)
            f2 = [ln for ln in n["lines"] if ln.startswith("factory-2")]
            bad += bool(diffs)
            report.append(f"{case:28} {'OK ' if not diffs else 'DIFF'} {'; '.join(diffs)}\n    factory-2 lines: {f2}"
                          f"\n    new herdr calls: {new_calls}\n    answers lines: {answers}")
(OUT / "proc-result.txt").write_text("\n".join(report) + f"\n\n{len(report)} cases, {bad} with a difference\n")
print(f"{len(report)} cases, {bad} with a difference")
sys.exit(1 if bad else 0)
