"""The plugin's generated files and manifests stay consistent with the repo."""

from __future__ import annotations

import json
import os
import runpy
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]


def test_generated_files_are_current() -> None:
    res = subprocess.run([sys.executable, "-I", str(REPO / "scripts" / "build-plugin"), "--check"],
                         capture_output=True, text=True, timeout=120)
    assert res.returncode == 0, res.stdout + res.stderr


def test_manifests_agree() -> None:
    plugin = json.loads((REPO / ".claude-plugin" / "plugin.json").read_text())
    market = json.loads((REPO / ".claude-plugin" / "marketplace.json").read_text())
    lock = json.loads((REPO / "payload.lock.json").read_text())
    (entry,) = market["plugins"]
    assert entry["name"] == plugin["name"] == "swe-factory"
    assert entry["source"] == "./"
    assert lock["version"] == plugin["version"]


def test_root_ships_no_agents_and_only_plugin_skills() -> None:
    # Agents and the factory skills install at their live paths through the
    # sync; plugin-native copies would add "swe-factory:"-prefixed twins.
    assert not (REPO / "agents").exists()
    assert sorted(p.name for p in (REPO / "skills").iterdir()) == ["factory-setup", "factory-ui"]


def test_hooks_carry_the_sync_first_and_every_factory_hook() -> None:
    hooks = json.loads((REPO / "hooks" / "hooks.json").read_text())["hooks"]
    first = hooks["SessionStart"][0]["hooks"][0]
    assert "scripts/factory-sync" in first["command"] and "--session-start" in first["command"]
    src = json.loads((REPO / "payload" / "settings" / "factory-hooks.json").read_text())["hooks"]
    build = runpy.run_path(str(REPO / "scripts" / "build-plugin"))
    rewritten = [old for old, *_ in build["GUARD_REWRITES"] + build["GATE_REWRITES"]]
    for event, entries in src.items():
        for e in entries:
            cmds = " ".join(k["command"] for k in e["hooks"])
            if any(old in cmds for old in rewritten):
                continue  # rewritten by build-plugin; checked below
            assert e in hooks[event]
    # Every guard and gate is wired, and the write guards fail closed: they
    # run isolated, with the plugin's own copy when ~/.claude has none.
    text = json.dumps(hooks)
    for name in ("gh-guard", "linear-guard", "factory-edit-check", "factory-related-tests",
                 "factory-owner-chat"):
        assert f"/factory/bin/{name}" in text, name
    # GOO-1049: the gh-guard entries keep the source's timeout and onFailure
    # "block" (a hook that times out refuses the call): a plugin update
    # brings both to an installed Mac. GOO-1054: linear-guard's too, so
    # every guard entry in the built hooks.json fails closed on a timeout.
    checked = 0
    for event, entries in src.items():
        for e in entries:
            for k in e["hooks"]:
                if "gh-guard" in k["command"] or "linear-guard" in k["command"]:
                    checked += 1
                    built = [b for b in hooks[event] if b.get("matcher") == e.get("matcher")]
                    assert len(built) == 1 and len(built[0]["hooks"]) == 1, built
                    b = built[0]["hooks"][0]
                    assert k["onFailure"] == b["onFailure"] == "block", (k, b)
                    assert b["timeout"] == k["timeout"], (k, b)
    guard_hooks = [k for e in hooks["PreToolUse"] for k in e["hooks"]
                   if "gh-guard" in k["command"] or "linear-guard" in k["command"]]
    assert checked == len(guard_hooks) == 4  # GOO-1073 (gap 2): gh-guard on Read|Grep|NotebookRead too
    for k in guard_hooks:  # GOO-1054
        assert k.get("onFailure") == "block" and k["timeout"] >= 20, k
    guards = [k["command"] for k in guard_hooks]
    for cmd in guards:
        assert '/usr/bin/python3 -I "$f"' in cmd
        assert 'f="${CLAUDE_PLUGIN_ROOT}/payload/factory/bin/' in cmd
        assert '$HOME/.claude/factory/bin/' not in cmd
        # No fail-open branch for a missing guard, no PATH python3.
        assert '[ -f "$f" ] || exit 0' not in cmd and "cat >/dev/null" not in cmd
        assert " python3 " not in cmd


def test_real_lock_installs_cleanly_into_an_empty_home(tmp_path: Path) -> None:
    # The shipped lock through the shipped sync: nothing refused, no
    # conflict, no error, every file in place.
    home = tmp_path / "home"
    home.mkdir()
    env = {"PATH": "/usr/bin:/bin", "FACTORY_SYNC_HOME": str(home)}
    res = subprocess.run([sys.executable, "-I", str(REPO / "scripts" / "factory-sync"), "--session-start"],
                         capture_output=True, text=True, env=env, timeout=120,
                         stdin=subprocess.DEVNULL)
    assert res.returncode == 0, res.stderr
    msg = json.loads(res.stdout)["systemMessage"]
    lock = json.loads((REPO / "payload.lock.json").read_text())
    assert f"({len(lock['files'])} file(s))" in msg, msg
    assert "differ" not in msg and "could not" not in msg and "refused" not in msg, msg
    st = json.loads((home / ".claude/factory/.plugin-sync.json").read_text())
    assert st["conflicts"] == [] and st["errors"] == {}
    assert len(st["files"]) == len(lock["files"])
    assert not (home / ".claude/factory/tests").exists()


def test_lock_covers_every_exported_file_and_the_ui() -> None:
    lock = json.loads((REPO / "payload.lock.json").read_text())
    dsts = {e["dst"] for e in lock["files"]}
    for must in (".claude/factory/bin/factory", ".claude/factory/bin/gh-guard",
                 ".claude/factory/bin/linear-guard", ".claude/factory/policy.md",
                 ".claude/agents/factory-builder.md", ".claude/skills/swe-factory/SKILL.md",
                 ".claude/factory/ui/run.sh", ".claude/factory/ui/factory_ui/server.py"):
        assert must in dsts
    assert all(d.startswith((".claude/factory/", ".claude/agents/", ".claude/skills/")) for d in dsts)
    assert not any(d.startswith(".claude/factory/ui/tests/") for d in dsts)
    modes = {e["dst"]: e["mode"] for e in lock["files"]}
    assert modes[".claude/factory/bin/factory"] == 0o755
    assert modes[".claude/factory/ui/run.sh"] == 0o755
    assert modes[".claude/factory/policy.md"] == 0o644
    # Never shipped: state, settings, secrets.
    state_dirs = ("jobs", "verify", "verify-private", "venvs", "usage", "owner-chat", "review", "canary", "cache")
    for d in dsts:
        parts = d.split("/")
        assert not d.endswith("settings.json")
        assert parts[2] not in state_dirs, d
        if len(parts) == 3:  # a file directly in ~/.claude/factory/
            assert not d.endswith((".jsonl", ".mode", ".lock", ".json")) or d.endswith("xreview-schema.json"), d


def test_swe_factory_skill_files_install_where_the_skills_read_them(tmp_path: Path) -> None:
    """GOO-881: SKILL.md routes to job.md, loop.md and reference.md, which the
    model reads by their installed path. Every file of the skill folder has a
    MANIFEST row and ships beside SKILL.md, and every swe-factory file a skill
    names (the Claude skill, or the Codex skill that reads the same install)
    is there after a sync into an empty home."""
    import re

    folder = REPO / "payload" / "skills" / "swe-factory"
    lock = json.loads((REPO / "payload.lock.json").read_text())
    shipped = {e["dst"]: e["src"] for e in lock["files"]}
    files = sorted(p.name for p in folder.iterdir())
    assert files == ["SKILL.md", "job.md", "loop.md", "reference.md"]
    for name in files:
        assert shipped.get(f".claude/skills/swe-factory/{name}") == f"payload/skills/swe-factory/{name}", name
    codex = (REPO / "codex" / "skills" / "swe-factory" / "SKILL.md").read_text()
    texts = "\n".join([p.read_text() for p in folder.iterdir()] + [codex])
    # The Codex skill reads the same install, by its folder and file names.
    # Its `next` drives the dispatched job by job.md in the same conversation:
    # the router and loop.md, which otherwise say the loop never reads job.md,
    # name that exception.
    flat_codex = " ".join(codex.split())
    assert "`~/.claude/skills/swe-factory/`" in codex
    for name in ("`SKILL.md`", "`reference.md`", "`job.md`", "`loop.md`"):
        assert name in flat_codex, name
    assert ("through the unattended workflow in `job.md` (the Codex exception that `SKILL.md` and "
            "`loop.md` name)") in flat_codex
    for name in ("SKILL.md", "loop.md"):
        assert "never reads `job.md`. Codex is the one exception: its `next` drives the" in " ".join(
            (folder / name).read_text().split()), name
    named = set(re.findall(r"~/\.claude/skills/swe-factory/([\w.-]+)", texts))
    named |= set(re.findall(r"`((?:SKILL|job|loop|reference)\.md)`", texts))
    assert {"SKILL.md", "job.md", "loop.md", "reference.md"} <= named
    home = tmp_path / "home"
    home.mkdir()
    res = subprocess.run([sys.executable, "-I", str(REPO / "scripts" / "factory-sync"), "--session-start"],
                         capture_output=True, text=True, timeout=120, stdin=subprocess.DEVNULL,
                         env={"PATH": "/usr/bin:/bin", "FACTORY_SYNC_HOME": str(home)})
    assert res.returncode == 0, res.stderr
    for name in named:
        installed = home / ".claude" / "skills" / "swe-factory" / name
        assert installed.read_bytes() == (folder / name).read_bytes(), name


def test_lock_ships_the_repo_profiles() -> None:
    """Phase 2: the guards and helpers read ~/.claude/factory/repos/*.json;
    NOUS and swe-factory ship, each a valid profile naming its own file."""
    lock = json.loads((REPO / "payload.lock.json").read_text())
    shipped = {e["dst"]: e for e in lock["files"] if e["dst"].startswith(".claude/factory/repos/")}
    assert set(shipped) == {".claude/factory/repos/nous.json", ".claude/factory/repos/swe-factory.json"}
    for dst, e in shipped.items():
        prof = json.loads((REPO / e["src"]).read_text())
        assert prof["name"] == Path(dst).stem and e["mode"] == 0o644
    assert json.loads((REPO / "payload/factory/repos/swe-factory.json").read_text())["base"] == "main"
    assert json.loads((REPO / "payload/factory/repos/nous.json").read_text())["base"] == "develop"


# ------------------------------------------------------------ GOO-866 --

import csv  # noqa: E402

import pytest  # noqa: E402

BUILDER_IN = '{"hook_event_name": "SubagentStop", "agent_type": "factory-builder", "agent_id": "a1"}'
GATE_CASES = [
    # (event, matcher or None, gate, stdin, applies)
    ("PreToolUse", "SubagentHandback", "factory-related-tests",
     '{"tool_name": "SubagentHandback", "agent_type": "factory-builder"}', True),
    ("PreToolUse", "SubagentHandback", "factory-related-tests",
     '{"tool_name": "SubagentHandback", "agent_type": "Explore"}', False),
    ("SubagentStop", None, "factory-related-tests", BUILDER_IN, True),
    ("SubagentStop", None, "factory-related-tests", '{"agent_type": "general-purpose"}', False),
    # No agent_type: the gate's own transcript check decides; never closed here.
    ("SubagentStop", None, "factory-related-tests", '{"agent_id": "a1"}', False),
    ("PostToolUse", "Edit|Write|MultiEdit", "factory-edit-check",
     '{"tool_input": {"file_path": "/r/.claude/worktrees/factory-2026-12-01-x/a.py"}}', True),
    ("PostToolUse", "Edit|Write|MultiEdit", "factory-edit-check",
     '{"tool_input": {"file_path": "/r/src/a.py"}}', False),
    ("PreToolUse", "AskUserQuestion", "factory-owner-chat",
     '{"tool_name": "AskUserQuestion", "tool_input": {"questions": [{"question": "Ship? [owner-answer GOO-1]"}]}}',
     True),
    ("PreToolUse", "AskUserQuestion", "factory-owner-chat",
     '{"tool_name": "AskUserQuestion", "tool_input": {"questions": [{"question": "Which color?"}]}}', False),
]


def gate_command(event: str, matcher, gate: str) -> str:
    hooks = json.loads((REPO / "hooks" / "hooks.json").read_text())["hooks"]
    cmds = [k["command"] for e in hooks[event] if e.get("matcher") == matcher
            for k in e["hooks"] if gate in k["command"]]
    assert len(cmds) == 1, (event, matcher, gate, cmds)
    return cmds[0]


def run_gate(cmd: str, stdin: str, home: Path, plugin_root: Path, shell: str):
    env = {"PATH": "/usr/bin:/bin", "HOME": str(home), "CLAUDE_PLUGIN_ROOT": str(plugin_root)}
    return subprocess.run([shell, "-c", cmd], input=stdin, capture_output=True, text=True,
                          env=env, timeout=30)


def gate_path(gate: str, home: Path, plugin_root: Path) -> Path:
    if gate == "factory-owner-chat":  # PreToolUse runs the plugin's own copy
        return plugin_root / "payload/factory/bin" / gate
    return home / ".claude/factory/bin" / gate


@pytest.mark.parametrize("shell", ["/bin/sh", "/bin/bash"])
@pytest.mark.parametrize("event, matcher, gate, stdin, applies", GATE_CASES)
@pytest.mark.parametrize("state", ["missing", "symlink", "folder", "present"])
def test_gate_hooks_fail_closed_only_where_they_apply(tmp_path: Path, shell, event, matcher, gate,
                                                      stdin, applies, state) -> None:
    # GOO-866: a missing gate made its hook exit 0 (fail open). Where the gate
    # applies (a factory builder, an edit in a factory worktree, a marked
    # owner question) a gate that is missing, a symlink or not a regular file
    # now stops the call with exit 2; everywhere else the hook stays out of
    # the way. A gate in place runs as before.
    home, plugin_root = tmp_path / "home", tmp_path / "plugin"
    path = gate_path(gate, home, plugin_root)
    path.parent.mkdir(parents=True)
    real = tmp_path / "real-gate"
    real.write_text("import sys\nsys.stdin.read()\nprint('gate ran')\n")
    if state == "symlink":
        path.symlink_to(real)
    elif state == "folder":
        path.mkdir()
    elif state == "present":
        path.write_text(real.read_text())
    res = run_gate(gate_command(event, matcher, gate), stdin, home, plugin_root, shell)
    if state == "present":
        # The hook's own filter is unchanged: the gate runs wherever it ran
        # before (with no agent_type, or for any question, it decides itself).
        runs = applies or (gate == "factory-related-tests" and '"agent_type"' not in stdin) \
            or gate == "factory-owner-chat"
        assert res.returncode == 0 and ("gate ran" in res.stdout) == runs, res
    elif applies:
        assert res.returncode == 2, res
        assert "missing or not a regular file" in res.stderr and "gate ran" not in res.stdout
    else:
        assert res.returncode == 0 and res.stdout == "" and res.stderr == "", res


GUARD_CASES = [
    # (matcher, guard, stdin): an input each hook hands to its guard
    ("Bash", "gh-guard", '{"tool_name": "Bash", "tool_input": {"command": "ls"}}'),
    ("Write|Edit|MultiEdit|NotebookEdit", "gh-guard",
     '{"tool_name": "Write", "tool_input": {"file_path": "/x/.claude/projects/-p/a.jsonl"}}'),
    ("^mcp__.+_(save_comment|save_diff_comment|submit_diff_review|update_diff|merge_diff)$",
     "linear-guard", '{"tool_name": "mcp__claude_ai_Linear__save_comment", "tool_input": {"body": "x"}}'),
    ("Read|Grep|NotebookRead", "gh-guard",
     '{"tool_name": "Read", "tool_input": {"file_path": "/x/.config/gh/hosts.yml"}}'),
]


READ_PREFILTER = [
    # GOO-1073 (gap 2): (tool_input, cwd, whether the hook runs gh-guard).
    # A read of a credential store, or a Grep over a folder that holds one,
    # reaches the guard; an ordinary read never starts python.
    ({"file_path": "HOME/.config/gh/hosts.yml"}, "/repo", True),
    ({"file_path": "HOME/.Config/GH/config.yml"}, "/repo", True),
    ({"file_path": "HOME/.git-credentials"}, "/repo", True),
    ({"file_path": "HOME/.netrc"}, "/repo", True),
    ({"file_path": "HOME/.config/git/credentials"}, "/repo", True),
    ({"file_path": "/repo/../HOME/x"}, "/repo", True),
    ({"notebook_path": "HOME/.config/gh/n.ipynb"}, "/repo", True),
    ({"pattern": "oauth_token", "path": "HOME"}, "/repo", True),
    ({"pattern": "oauth_token", "path": "HOME/.config"}, "/repo", True),
    ({"pattern": "oauth_token", "path": "/"}, "/repo", True),
    ({"pattern": "oauth_token", "path": "/Users"}, "/repo", True),
    ({"pattern": "oauth_token", "path": "~/.config/gh"}, "/repo", True),
    ({"pattern": "oauth_token"}, "HOME", True),
    ({"pattern": "\\bx\\b", "path": "/repo"}, "/repo", True),  # JSON escapes: python decides
    ({"file_path": "/repo/README.md"}, "/repo", False),
    ({"file_path": "/repo/vite.config.ts"}, "/repo", False),
    ({"file_path": "HOME/proj/README.md"}, "/repo", False),
    # GOO-1073 review round 1: the pre-filter decides nothing about Grep's
    # path (`HOME/.config/.`, a link to ~/.config, a case variant of HOME,
    # /System/Volumes/Data/...): the guard reads every Grep. A Read runs it
    # for any file under ~/.config, a link, a second name, the firmlink, a
    # case variant of HOME, and a path with `/.`, `/..` or `//`.
    ({"pattern": "def main", "path": "/repo/src"}, "/repo", True),
    ({"pattern": "TODO"}, "/repo", True),
    ({"pattern": "oauth_token", "path": "HOME/.config/."}, "/repo", True),
    ({"pattern": "oauth_token", "path": "HOME/./"}, "/repo", True),
    ({"pattern": "oauth_token", "path": "/tmp/c"}, "/repo", True),
    ({"file_path": "HOME/.config/git/config"}, "/repo", True),
    ({"file_path": "/System/Volumes/DataHOME/.config/gh/hosts.yml"}, "/repo", True),
    ({"file_path": "UPHOME/.config/gh/hosts.yml"}, "/repo", True),
    ({"file_path": "HOME/proj/../.config/gh/hosts.yml"}, "/repo", True),
    ({"file_path": "HOME//.netrc"}, "/repo", True),
    ({"file_path": "HOME/link/hosts"}, "/repo", True),
    # GOO-1073 review round 3: a name APFS folds to a credential file's
    # (.git-credentialſ, ſ folds to s) has a byte outside ASCII: the guard runs
    ({"file_path": "HOME/.git-credential\u017f"}, "/repo", True),
    ({"file_path": "HOME/.config/git/credential\u017f"}, "/repo", True),
    ({"file_path": "/repo/caf\u00e9.md"}, "/repo", True),
]


@pytest.mark.parametrize("shell", ["/bin/sh", "/bin/bash"])
@pytest.mark.parametrize("tool_input, cwd, runs", READ_PREFILTER)
def test_read_hook_runs_the_guard_only_on_credential_paths(tmp_path: Path, shell, tool_input,
                                                           cwd, runs) -> None:
    home, plugin_root = tmp_path / "home", tmp_path / "plugin"
    home.mkdir()
    (home / "proj").mkdir()
    (home / ".config/gh").mkdir(parents=True)
    (home / ".config/gh/hosts.yml").write_text("github.com:\n")
    (home / "link").symlink_to(home / ".config/gh")
    path = plugin_root / "payload/factory/bin/gh-guard"
    path.parent.mkdir(parents=True)
    path.write_text("import sys\nsys.stdin.read()\nprint('gh-guard ran')\n")
    ti = {k: v.replace("UPHOME", str(home).upper()).replace("HOME", str(home))
          for k, v in tool_input.items()}
    tool = "NotebookRead" if "notebook_path" in ti else "Grep" if "pattern" in ti else "Read"
    stdin = json.dumps({"session_id": "s", "cwd": cwd.replace("HOME", str(home)),
                        "transcript_path": f"{home}/.claude/projects/-repo/s.jsonl",
                        "hook_event_name": "PreToolUse", "tool_name": tool, "tool_input": ti})
    res = run_gate(gate_command("PreToolUse", "Read|Grep|NotebookRead", "gh-guard"), stdin,
                   home, plugin_root, shell)
    assert res.returncode == 0 and ("gh-guard ran" in res.stdout) == runs, (res, ti)


@pytest.mark.skipif(not Path("/usr/bin/python3").exists(), reason="no /usr/bin/python3")
@pytest.mark.parametrize("shell", ["/bin/sh", "/bin/bash"])
@pytest.mark.parametrize("matcher, guard, stdin", GUARD_CASES)
@pytest.mark.parametrize("body, code", [
    ("raise RuntimeError('guard bug')", 1),
    ("sys.exit(3)", 3),
    ("print('decision')", 0),
    ("sys.exit(2)", 2),
])
def test_guard_hooks_turn_a_crash_into_exit_2(tmp_path: Path, shell, matcher, guard, stdin,
                                              body, code) -> None:
    # GOO-872 finding 9: Claude Code runs the tool call when a PreToolUse hook
    # exits with anything but 0 or 2, so a guard that raised (exit 1) let the
    # call through. Every guard hook now turns a guard's non-zero exit into
    # exit 2 (refused) with a message; exit 0 passes the guard's decision on.
    home, plugin_root = tmp_path / "home", tmp_path / "plugin"
    home.mkdir()
    path = plugin_root / "payload/factory/bin" / guard
    path.parent.mkdir(parents=True)
    path.write_text(f"import sys\nsys.stdin.read()\n{body}\n")
    res = run_gate(gate_command("PreToolUse", matcher, guard), stdin, home, plugin_root, shell)
    if code == 0:
        assert (res.returncode, res.stdout.strip(), res.stderr) == (0, "decision", ""), res
    else:
        assert res.returncode == 2, res
        if code != 2:
            assert f"{guard} failed (exit {code}), so this tool call is refused" in res.stderr, res


def manifest_rows() -> list:
    with open(REPO / "MANIFEST.tsv", newline="") as fh:
        return list(csv.DictReader(fh, delimiter="\t"))


def test_every_tracked_payload_file_has_a_manifest_row() -> None:
    # GOO-866: test_review_text.py had no row, so it was never installed and
    # --check still passed. The build now fails on such a file.
    build = runpy.run_path(str(REPO / "scripts" / "build-plugin"))
    tracked = [t[len("payload/"):] for t in build["git_files"]("payload")]
    assert "factory/tests/test_review_text.py" in tracked
    assert build["unlisted"](manifest_rows(), tracked) == []
    assert build["unlisted"](manifest_rows(), tracked + ["factory/tests/test_new.py", "settings/x.json"]) \
        == ["factory/tests/test_new.py"]
    real = build["git_files"]
    build["build_lock"].__globals__["git_files"] = \
        lambda *p: real(*p) + (["payload/agents/factory-new.md"] if p == ("payload",) else [])
    with pytest.raises(SystemExit, match="no MANIFEST.tsv row.*agents/factory-new.md"):
        build["build_lock"]()
    lock = json.loads((REPO / "payload.lock.json").read_text())
    assert ".claude/factory/tests/test_review_text.py" in lock["retired"]


def test_runtime_suite_stays_in_the_checkout() -> None:
    lock = json.loads((REPO / "payload.lock.json").read_text())
    for row in manifest_rows():
        if row["repo_path"].startswith("factory/tests/"):
            assert row["action"] == "exclude", row
    for entry in lock["files"]:
        assert not entry["src"].startswith("payload/factory/tests/")
        assert not entry["dst"].startswith(".claude/factory/tests/")


def test_draft_fixture_stays_excluded_and_unread() -> None:
    rows = {r["repo_path"]: r for r in manifest_rows()}
    assert rows["factory/tests/fixtures/verify/draft-a6-goo715-r3.md"]["action"] == "exclude"
    text = (REPO / "payload/factory/tests/test_verify_r31.py").read_text()
    assert "draft-a6-goo715-r3" not in text


def committed_locks() -> list:
    revs = subprocess.run(["git", "-C", str(REPO), "log", "--format=%H", "--", "payload.lock.json"],
                          capture_output=True, text=True).stdout.split()
    out = []
    for rev in revs:
        res = subprocess.run(["git", "-C", str(REPO), "show", f"{rev}:payload.lock.json"],
                             capture_output=True, text=True)
        if res.returncode == 0:
            out.append(json.loads(res.stdout))
    return out


def test_lock_history_and_retired_cover_every_earlier_release() -> None:
    # GOO-866: 0.1.0 shipped ui/tests/* and the retired list stayed empty, so
    # they lingered. Every path and hash an earlier lock shipped is in the
    # history; every such path this lock does not ship is retired.
    lock = json.loads((REPO / "payload.lock.json").read_text())
    shipped = {e["dst"] for e in lock["files"]}
    history, retired = lock["history"], set(lock["retired"])
    assert not retired & shipped
    for name in ("conftest.py", "test_server.py", "dom_harness.js"):
        assert f".claude/factory/ui/tests/{name}" in retired
    for name in ("factory.pre-ro", "factory.pre-parallel", "factory-up.pre-parallel"):
        assert f".claude/factory/bin/{name}" in retired
    past = [old for old in committed_locks() if old.get("version") != lock["version"]]
    if len(past) < 2:
        pytest.skip("shallow clone: no lock history to compare")
    for old in past:
        for e in old.get("files", []):
            assert e["sha256"] in history.get(e["dst"], []), (old["version"], e["dst"])
            if e["dst"] not in shipped and e["dst"] not in (
                    ".claude/factory/bin/gh-guard", ".claude/factory/bin/linear-guard"):
                assert e["dst"] in retired, e["dst"]


def test_rebuilding_one_version_never_records_work_in_progress() -> None:
    build = runpy.run_path(str(REPO / "scripts" / "build-plugin"))
    old = {"version": "1.0.0", "history": {".claude/factory/a": ["a" * 64]},
           "files": [{"dst": ".claude/factory/a", "sha256": "b" * 64}]}
    same = {"version": "1.0.0", "files": [{"dst": ".claude/factory/a", "sha256": "c" * 64}]}
    assert build["history"](same, old) == {".claude/factory/a": ["a" * 64]}
    bumped = {"version": "1.0.1", "files": same["files"]}
    assert build["history"](bumped, old) == {".claude/factory/a": ["a" * 64, "b" * 64]}


def test_reference_helpers_are_retired_and_stay_non_executable_in_source() -> None:
    # GOO-866: three old helper copies installed 0755 into ~/.claude/factory/bin
    # for the parity tests alone, and gh-guard took factory.pre-ro for the helper.
    lock = json.loads((REPO / "payload.lock.json").read_text())
    modes = {e["dst"]: e["mode"] for e in lock["files"]}
    for name in ("factory.pre-ro", "factory.pre-parallel", "factory-up.pre-parallel"):
        assert f".claude/factory/bin/{name}" not in modes
        assert f".claude/factory/tests/reference/{name}" in lock["retired"]
        assert (REPO / "payload/factory/tests/reference" / name).stat().st_mode & 0o111 == 0
    assert not [d for d in modes if d.startswith(".claude/factory/bin/") and ".pre-" in d]
    assert not (REPO / "export.py").exists()


def test_old_helper_backups_are_set_aside() -> None:
    # GOO-872: hand-made bin/*.pre-* backups (MANIFEST exclude rows) still sat
    # 0755 in ~/.claude/factory/bin/; the lock names them for the sync to move.
    lock = json.loads((REPO / "payload.lock.json").read_text())
    names = ("factory.pre-docs", "factory.pre-linear", "factory.pre-tests",
             "gh-guard.pre-linear", "gh-guard.pre-review")
    assert lock["set_aside"] == sorted(f".claude/factory/bin/{n}" for n in names)
    assert not set(lock["set_aside"]) & (set(lock["retired"]) | {e["dst"] for e in lock["files"]})


def test_the_helper_installs_with_its_parts_and_runs_from_the_install(tmp_path: Path) -> None:
    """GOO-882: bin/factory runs its parts from bin/helper/ beside it. Every
    part the helper names ships 0644 at that place, and the helper a sync
    installs into an empty home runs from there."""
    import re

    lock = json.loads((REPO / "payload.lock.json").read_text())
    modes = {e["dst"]: e["mode"] for e in lock["files"]}
    helper = (REPO / "payload" / "factory" / "bin" / "factory").read_text()
    names = re.search(r"^HELPER_PARTS = \(([^)]*)\)", helper, re.M).group(1)
    parts = re.findall(r'"([a-z_]+)"', names)
    folder = REPO / "payload" / "factory" / "bin" / "helper"
    assert parts and sorted(parts) == sorted(p.stem for p in folder.glob("*.py"))
    assert sorted(d for d in modes if d.startswith(".claude/factory/bin/helper/")) == sorted(
        f".claude/factory/bin/helper/{p}.py" for p in parts)
    assert all(modes[f".claude/factory/bin/helper/{p}.py"] == 0o644 for p in parts)
    home = tmp_path / "home"
    home.mkdir()
    env = {"PATH": "/usr/bin:/bin", "FACTORY_SYNC_HOME": str(home)}
    res = subprocess.run([sys.executable, "-I", str(REPO / "scripts" / "factory-sync"), "--session-start"],
                         capture_output=True, text=True, env=env, timeout=120, stdin=subprocess.DEVNULL)
    assert res.returncode == 0, res.stderr
    run = subprocess.run([sys.executable, "-I", str(home / ".claude" / "factory" / "bin" / "factory"),
                          "constants"], capture_output=True, text=True, timeout=120,
                         env={"PATH": "/usr/bin:/bin", "HOME": str(home), "PYTHONDONTWRITEBYTECODE": "1"},
                         cwd=str(home), stdin=subprocess.DEVNULL)
    assert run.returncode == 0 and '"job_ports"' in run.stdout, run.stderr[-2000:]


def test_the_installed_helper_checks_its_files_against_the_sync_record(tmp_path: Path) -> None:
    """GOO-911: the helper factory-sync installs checks its own files against
    the record that sync wrote (.plugin-sync.json). A changed part blocks
    commands including read-only calls until the next sync restores it."""
    home = tmp_path / "home"
    home.mkdir()
    sync_env = {"PATH": "/usr/bin:/bin", "FACTORY_SYNC_HOME": str(home)}

    def sync(flag: str) -> str:
        result = subprocess.run([sys.executable, "-I", str(REPO / "scripts" / "factory-sync"), flag],
                                capture_output=True, text=True, timeout=120, stdin=subprocess.DEVNULL, env=sync_env)
        assert result.returncode == 0, result.stderr
        return result.stdout

    sync("--session-start")
    helper = home / ".claude" / "factory" / "bin" / "factory"
    # Its own file, so its first line picks the interpreter where there is
    # /usr/bin/python3 (CI's images have it); else this Python, same flags.
    head = [str(helper)] if os.access("/usr/bin/python3", os.X_OK) else [sys.executable, "-I", "-S", str(helper)]

    def run(*argv: str) -> subprocess.CompletedProcess:
        return subprocess.run([*head, *argv], capture_output=True, text=True, timeout=120, cwd=str(home),
                              env={"PATH": "/usr/bin:/bin", "HOME": str(home), "PYTHONDONTWRITEBYTECODE": "1"},
                              stdin=subprocess.DEVNULL)

    ok = run("session")
    assert ok.returncode == 0 and ok.stderr == "", ok.stderr[-2000:]
    part = helper.parent / "helper" / "store.py"
    part.write_text(part.read_text() + "\n# changed after the install\n")
    status = sync("--status")
    assert "trusted runtime to restore: 1" in status and "  .claude/factory/bin/helper/store.py\n" in status, status
    res = run("session")
    assert (res.returncode, res.stdout) == (1, ""), res.stderr[-2000:]
    assert res.stderr.startswith("factory: refused: the helper's own files are not what factory-sync "
                                 "installed: ~/.claude/factory/bin/helper/store.py (changed). "), res.stderr
    assert "factory-sync --force .claude/factory/bin/helper/store.py`" in res.stderr, res.stderr
    ro = run("--read-only", "session")
    assert (ro.returncode, ro.stdout, ro.stderr) == (1, "", res.stderr)
    assert "restored 1 trusted runtime file" in sync("--session-start")
    restored = run("session")
    assert restored.returncode == 0 and restored.stderr == "", restored.stderr[-2000:]
    assert run("--read-only", "session").returncode == 0


# GOO-882: the helper's parts have bin/factory's protection. Each case runs
# the same check on bin/factory and on a part, and wants the same answer.
PROTECTED_PAIR = (".claude/factory/bin/factory", ".claude/factory/bin/helper/store.py")


@pytest.mark.parametrize("shell", ["/bin/sh", "/bin/bash"])
@pytest.mark.parametrize("state", ["file", "hard-link", "symlink", "new"])
def test_file_tool_hooks_treat_a_part_as_they_treat_the_helper(tmp_path: Path, shell, state) -> None:
    """The Write/Edit hooks: gh-guard's path check (PreToolUse) and
    factory-edit-check (PostToolUse) decide for a path in bin/helper/ what
    they decide for bin/factory."""
    home, plugin_root = tmp_path / "home", tmp_path / "plugin"
    for name in ("gh-guard", "factory-edit-check"):
        p = (plugin_root / "payload/factory/bin" if name == "gh-guard" else home / ".claude/factory/bin") / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(f"import sys\nsys.stdin.read()\nprint('{name} ran')\n")
    answers = []
    for dst in PROTECTED_PAIR:
        path = home / dst
        path.parent.mkdir(parents=True, exist_ok=True)
        if state == "file":
            path.write_text("x\n")
        elif state == "hard-link":
            path.write_text("x\n")
            os.link(path, tmp_path / f"other-name-{path.name}")
        elif state == "symlink":
            (tmp_path / f"target-{path.name}").write_text("x\n")
            path.symlink_to(tmp_path / f"target-{path.name}")
        stdin = json.dumps({"tool_name": "Edit", "tool_input": {"file_path": str(path)}})
        got = []
        for event, matcher, gate in (("PreToolUse", "Write|Edit|MultiEdit|NotebookEdit", "gh-guard"),
                                     ("PostToolUse", "Edit|Write|MultiEdit", "factory-edit-check")):
            res = run_gate(gate_command(event, matcher, gate), stdin, home, plugin_root, shell)
            got.append((res.returncode, res.stdout.strip(), res.stderr))
        answers.append(got)
    assert answers[0] == answers[1], answers
    if state in ("hard-link", "symlink"):   # a link is what gh-guard's path check looks at
        assert answers[0][0] == (0, "gh-guard ran", ""), answers


@pytest.mark.parametrize("dst", PROTECTED_PAIR)
def test_the_sync_reports_a_changed_part_as_it_reports_the_helper(tmp_path: Path, dst: str) -> None:
    """factory-sync, from this repo's own lock: an installed part changed by
    hand is restored at the next session start, as for bin/factory; a deleted
    one comes back."""
    home = tmp_path / "home"
    home.mkdir()
    env = {"PATH": "/usr/bin:/bin", "FACTORY_SYNC_HOME": str(home), "FACTORY_HOST": "mini"}

    def sync(*args: str) -> subprocess.CompletedProcess:
        return subprocess.run([sys.executable, "-I", str(REPO / "scripts" / "factory-sync"), *args],
                              capture_output=True, text=True, env=env, timeout=120,
                              stdin=subprocess.DEVNULL)

    assert sync("--session-start").returncode == 0
    path = home / dst
    shipped = path.read_bytes()
    path.write_text("tampered\n")
    res = sync("--session-start")
    assert res.returncode == 0 and dst in res.stdout, res
    assert path.read_bytes() == shipped
    assert any(p.is_file() and p.read_text() == "tampered\n"
               for p in (home / ".claude/factory/.plugin-sync-bak").rglob(path.name))
    status = sync("--status")
    assert status.returncode == 0 and dst not in status.stdout, status
    path.unlink()
    assert sync("--session-start").returncode == 0
    assert path.read_bytes() == shipped


def test_version_change_records_every_committed_lock_of_the_old_version(monkeypatch) -> None:
    """A branch merged without a squash leaves several locks of one version on
    main; a bump past that version records the files of each of them."""
    mod = runpy.run_path(str(REPO / "scripts" / "build-plugin"), run_name="build_plugin")
    f = lambda sha: [{"dst": ".claude/factory/bin/x", "sha256": sha}]
    locks = [{"version": "1.0.1", "files": f("c")}, {"version": "1.0.1", "files": f("b")},
             {"version": "1.0.0", "files": f("a")}]
    mod["history"].__globals__["committed_locks"] = lambda: locks
    old = {"version": "1.0.1", "files": f("c"), "history": {".claude/factory/bin/x": ["a"]}}
    got = mod["history"]({"version": "1.0.2", "files": f("d")}, old)
    assert got == {".claude/factory/bin/x": ["a", "b", "c"]}
    # Rebuilding one version still records no work-in-progress hash.
    same = mod["history"]({"version": "1.0.1", "files": f("d")}, old)
    assert same == {".claude/factory/bin/x": ["a"]}
