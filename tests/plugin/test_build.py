"""The plugin's generated files and manifests stay consistent with the repo."""

from __future__ import annotations

import json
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
            assert e in hooks[event]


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
