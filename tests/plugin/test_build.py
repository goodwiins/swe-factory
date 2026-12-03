"""The plugin's generated files and manifests stay consistent with the repo."""

from __future__ import annotations

import json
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
    for event, entries in src.items():
        for e in entries:
            cmds = " ".join(k["command"] for k in e["hooks"])
            if "gh-guard" in cmds or "linear-guard" in cmds:
                continue  # rewritten by build-plugin; checked below
            assert e in hooks[event]
    # Every guard and gate is wired, and the write guards fail closed: they
    # run isolated, with the plugin's own copy when ~/.claude has none.
    text = json.dumps(hooks)
    for name in ("gh-guard", "linear-guard", "factory-edit-check", "factory-related-tests",
                 "factory-owner-chat"):
        assert f"/factory/bin/{name}" in text, name
    guards = [k["command"] for e in hooks["PreToolUse"] for k in e["hooks"]
              if "gh-guard" in k["command"] or "linear-guard" in k["command"]]
    assert len(guards) == 3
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


def test_export_refuses_once_the_plugin_manages_the_live_files(tmp_path: Path) -> None:
    (tmp_path / ".claude" / "factory").mkdir(parents=True)
    (tmp_path / ".claude" / "factory" / ".plugin-sync.json").write_text("{}")
    env = {"PATH": "/usr/bin:/bin", "HOME": str(tmp_path)}
    res = subprocess.run([sys.executable, "-I", str(REPO / "export.py")],
                         capture_output=True, text=True, env=env, timeout=120)
    assert res.returncode == 2 and "repo is the source" in res.stderr
    res = subprocess.run([sys.executable, "-I", str(REPO / "export.py"), "--check"],
                         capture_output=True, text=True, env=env, timeout=120)
    assert "repo is the source" not in res.stderr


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

def test_export_keeps_only_factory_commands_in_mixed_groups(tmp_path: Path) -> None:
    settings = tmp_path / "settings.json"
    factory = {"type": "command", "command": "$HOME/.claude/factory/bin/gh-guard"}
    unrelated = {"type": "command", "command": "personal-hook"}
    group = {"matcher": "Bash", "hooks": [unrelated, factory]}
    settings.write_text(json.dumps({"hooks": {"PreToolUse": [group]}}))
    export = runpy.run_path(str(REPO / "export.py"))
    result = json.loads(export["factory_hooks"](settings))
    assert result["hooks"]["PreToolUse"] == [{"matcher": "Bash", "hooks": [factory]}]
