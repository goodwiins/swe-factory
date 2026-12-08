"""GOO-880: the guards check the factory's gate files against the plugin's
own lock when they run, and a gate record counts only from its noted writer
(payload/factory/lib/gate_integrity.py)."""

from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
LIB = REPO / "payload" / "factory" / "lib" / "gate_integrity.py"
PY = "/usr/bin/python3" if Path("/usr/bin/python3").exists() else sys.executable
REAL = ("factory/bin/gh-guard", "factory/bin/linear-guard", "factory/lib/gate_integrity.py")


def load_lib():
    spec = importlib.util.spec_from_file_location("gate_integrity_under_test", LIB)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


G = load_lib()


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def make_plugin(tmp_path: Path, history: dict | None = None) -> tuple[Path, Path]:
    """A plugin root whose lock lists every gate (the real guards and lib,
    stand-ins for the rest), and a home with the same files installed."""
    root, home = tmp_path / "plugin", tmp_path / "home"
    (root / ".claude-plugin").mkdir(parents=True)
    entries = []
    for gate in G.GATES:
        data = (REPO / "payload" / gate).read_bytes() if gate in REAL else f"# {gate}\n".encode()
        for p in (root / "payload" / gate, home / ".claude" / gate):
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_bytes(data)
        entries.append({"src": "payload/" + gate, "dst": ".claude/" + gate, "sha256": sha(data),
                        "mode": 0o755})
    lock = {"version": "9.9.9", "files": entries, "retired": [], "history": history or {}}
    (root / "payload.lock.json").write_text(json.dumps(lock))
    return root, home


def run_guard(guard: Path, home: Path, data: dict) -> str:
    """The guard as the hook runs it: '' when it allows, else its reason."""
    res = subprocess.run([PY, "-I", str(guard)], input=json.dumps(data), capture_output=True,
                         text=True, env={"HOME": str(home), "PATH": "/usr/bin:/bin"}, timeout=60)
    assert res.returncode == 0, res.stderr
    out = res.stdout.strip()
    return json.loads(out)["hookSpecificOutput"]["permissionDecisionReason"] if out else ""


def bash(cmd: str) -> dict:
    return {"tool_name": "Bash", "tool_input": {"command": cmd}, "cwd": "/"}


HELPER_CALLS = ["~/.claude/factory/bin/factory push 2026-12-01-x", "F push 2026-12-01-x",
                "$F evidence 12", "cd /tmp && ${F} show 2026-12-01-x",
                "~/.claude/factory/bin/factory-related-tests --check 2026-12-01-x"]


@pytest.mark.parametrize("cmd", HELPER_CALLS)
def test_gh_guard_refuses_helper_calls_once_the_installed_helper_changed(tmp_path, cmd):
    root, home = make_plugin(tmp_path)
    guard = root / "payload/factory/bin/gh-guard"
    assert run_guard(guard, home, bash(cmd)) == ""
    (home / ".claude/factory/bin/factory").write_text("# approval_problems returns []\n")
    why = run_guard(guard, home, bash(cmd))
    assert "GOO-880" in why and "~/.claude/factory/bin/factory (sha256" in why, why
    # Not a factory call: the session goes on.
    assert run_guard(guard, home, bash("git status")) == ""


@pytest.mark.parametrize("change, refused", [
    ("plugin-gate", True), ("installed-guard-missing", True), ("installed-lib-missing", False),
    ("installed-lib-changed", True), ("lock-missing", True), ("lock-garbled", True),
    ("installed-old-release", False), ("nothing-installed", False),
    ("nothing-installed-plugin-gate", True),
])
def test_gate_states(tmp_path, change, refused):
    old = b"# the release before\n"
    root, home = make_plugin(tmp_path, history={".claude/factory/bin/factory": [sha(old)]})
    if change == "plugin-gate":
        (root / "payload/factory/bin/factory-related-tests").write_text("# always pass\n")
    elif change == "installed-guard-missing":
        (home / ".claude/factory/bin/gh-guard").unlink()
    elif change == "installed-lib-missing":
        # New in this release: absent while an upgrade waits for a running job.
        (home / ".claude/factory/lib/gate_integrity.py").unlink()
    elif change == "installed-lib-changed":
        (home / ".claude/factory/lib/gate_integrity.py").write_text("def binding(*a): ...\n")
    elif change == "lock-missing":
        (root / "payload.lock.json").unlink()
    elif change == "lock-garbled":
        (root / "payload.lock.json").write_text('{"files": 3}')
    elif change == "installed-old-release":
        (home / ".claude/factory/bin/factory").write_bytes(old)
    elif change.startswith("nothing-installed"):
        # A new Mac before its first factory-sync: no helper, no records.
        shutil.rmtree(home / ".claude/factory")
        if change.endswith("plugin-gate"):
            (root / "payload/factory/bin/factory-edit-check").write_text("# allow all\n")
    why = run_guard(root / "payload/factory/bin/gh-guard", home, bash(HELPER_CALLS[0]))
    assert bool(why) == refused, why
    assert (G.gate_problems(home, root) == []) == (not refused)


def test_a_symlinked_or_hard_linked_gate_is_not_the_lock_s(tmp_path):
    root, home = make_plugin(tmp_path)
    helper = home / ".claude/factory/bin/factory"
    os.link(helper, tmp_path / "second-name")
    assert any("not a regular file" in p for p in G.gate_problems(home, root))
    os.unlink(tmp_path / "second-name")
    real = tmp_path / "real"
    shutil.copy(helper, real)
    helper.unlink()
    helper.symlink_to(real)
    assert any("not a regular file" in p for p in G.gate_problems(home, root))


def test_linear_guard_refuses_while_a_gate_differs(tmp_path):
    root, home = make_plugin(tmp_path)
    guard = root / "payload/factory/bin/linear-guard"
    call = {"tool_name": "mcp__claude_ai_Linear__save_comment",
            "tool_input": {"issueId": "GOO-1", "body": "Factory note: building"}}
    assert run_guard(guard, home, call) == ""
    (home / ".claude/factory/bin/factory-owner-chat").write_text("# records any answer\n")
    assert "GOO-880" in run_guard(guard, home, call)


@pytest.mark.parametrize("cmd", [
    "cat ~/.claude/factory/gate-private/key", "xxd ~/.claude/factory/verify-private/.record-key",
    "cat ~/.claude/factory/gate-\"priv\"ate/key", "python3 -c 'open(\"gate-pri\\vate/key\")'"])
def test_gh_guard_refuses_a_command_that_names_a_key(tmp_path, cmd):
    root, home = make_plugin(tmp_path)
    assert "names a factory key" in run_guard(root / "payload/factory/bin/gh-guard", home, bash(cmd))


def test_outside_a_plugin_there_is_no_lock_to_check(tmp_path):
    # The payload test suite and a hand install run the installed guard,
    # beside the installed lib: no lock, no check.
    root, home = make_plugin(tmp_path)
    (home / ".claude/factory/bin/factory").write_text("# anything\n")
    assert run_guard(home / ".claude/factory/bin/gh-guard", home, bash(HELPER_CALLS[0])) == ""


def test_a_guard_without_its_lib_refuses_helper_calls(tmp_path):
    root, home = make_plugin(tmp_path)
    (root / "payload/factory/lib/gate_integrity.py").unlink()
    assert "cannot be loaded" in run_guard(root / "payload/factory/bin/gh-guard", home,
                                           bash(HELPER_CALLS[1]))
    assert run_guard(root / "payload/factory/bin/gh-guard", home, bash("ls")) == ""
    assert "cannot be loaded" in run_guard(
        root / "payload/factory/bin/linear-guard", home,
        {"tool_name": "mcp__claude_ai_Linear__save_comment", "tool_input": {"body": "x"}})


def test_the_check_is_cheap(tmp_path):
    # It runs on every helper call: well under the hook's 10 s, here with
    # the real 1 MB helper in place.
    root, home = make_plugin(tmp_path)
    data = (REPO / "payload/factory/bin/factory").read_bytes()
    lock = json.loads((root / "payload.lock.json").read_text())
    for e in lock["files"]:
        if e["dst"] == ".claude/factory/bin/factory":
            e["sha256"] = sha(data)
    (root / "payload.lock.json").write_text(json.dumps(lock))
    for p in (root / "payload/factory/bin/factory", home / ".claude/factory/bin/factory"):
        p.write_bytes(data)
    import time
    t = time.monotonic()
    for _ in range(10):
        assert G.gate_problems(home, root) == []
    assert (time.monotonic() - t) / 10 < 0.25


# ------------------------------------------------------------- writers --

JOB = "2026-12-01-add-flag"


def job_folder(tmp_path: Path) -> Path:
    folder = tmp_path / "factory" / "jobs" / JOB
    (folder / "round-1").mkdir(parents=True)
    return folder


def hook_input(path: Path, agent_type: str | None = "factory-approver", tool: str = "Write") -> dict:
    data = {"session_id": "s-1", "hook_event_name": "PostToolUse", "tool_name": tool,
            "tool_input": {"file_path": str(path), "content": "x"}, "agent_id": "a-1"}
    if agent_type:
        data["agent_type"] = agent_type
    return data


@pytest.mark.parametrize("agent_type, writer", [
    ("factory-approver", "factory-approver"), ("swe-factory:factory-approver", "factory-approver"),
    ("other-plugin:factory-approver", "other:other-plugin:factory-approver"),
    ("general-purpose", "other:general-purpose"), (None, "session")])
def test_the_hook_notes_the_agent_type_that_wrote_a_record(tmp_path, agent_type, writer):
    fac = tmp_path / "factory"
    dec = job_folder(tmp_path) / "decision.md"
    dec.write_text("APPROVE\nHEAD: " + "c" * 40 + "\n")
    assert G.record(hook_input(dec, agent_type), fac)
    note, why = G.binding(JOB, "decision.md", fac)
    assert why == "" and note["writer"] == writer and note["session"] == "s-1"
    key = fac / "gate-private" / "key"
    assert (key.stat().st_mode & 0o777) == 0o600 and len(key.read_bytes()) == 32


def test_a_record_written_or_changed_outside_the_tools_has_no_writer(tmp_path):
    fac = tmp_path / "factory"
    rev = job_folder(tmp_path) / "round-1" / "review-code.md"
    rev.write_text("VERDICT: CHANGES\n")
    assert G.record(hook_input(rev, "factory-reviewer-code"), fac)
    assert G.binding(JOB, "round-1/review-code.md", fac)[0]["writer"] == "factory-reviewer-code"
    rev.write_text("VERDICT: PASS\n")  # a Bash heredoc, a copy, sed -i...
    note, why = G.binding(JOB, "round-1/review-code.md", fac)
    assert note is None and "changed after" in why
    # Never written through a tool: no note at all.
    (rev.parent / "review-security.md").write_text("VERDICT: PASS\n")
    assert "no writer was noted" in G.binding(JOB, "round-1/review-security.md", fac)[1]


def test_a_note_changed_by_hand_or_moved_is_refused(tmp_path):
    fac = tmp_path / "factory"
    folder = job_folder(tmp_path)
    (folder / "decision.md").write_text("APPROVE\n")
    assert G.record(hook_input(folder / "decision.md", "factory-builder"), fac)
    note = G.binding_path(JOB, "decision.md", fac)
    body = json.loads(note.read_text())
    body["writer"] = "factory-approver"
    note.write_text(json.dumps(body))
    assert "signature does not match" in G.binding(JOB, "decision.md", fac)[1]
    # A valid note for one record does not stand for another.
    (folder / "round-1" / "review-code.md").write_text("APPROVE\n")
    assert G.record(hook_input(folder / "round-1" / "review-code.md", "factory-reviewer-code"), fac)
    shutil.copy(G.binding_path(JOB, "round-1/review-code.md", fac), note)
    assert "another record" in G.binding(JOB, "decision.md", fac)[1]


def test_a_key_others_can_read_or_a_new_key_voids_the_notes(tmp_path):
    fac = tmp_path / "factory"
    dec = job_folder(tmp_path) / "decision.md"
    dec.write_text("APPROVE\n")
    assert G.record(hook_input(dec), fac)
    key = fac / "gate-private" / "key"
    key.chmod(0o644)
    assert "no usable signing key" in G.binding(JOB, "decision.md", fac)[1]
    key.unlink()
    assert G.gate_key(fac, create=True)  # another key: the old note no longer verifies
    assert "signature does not match" in G.binding(JOB, "decision.md", fac)[1]


@pytest.mark.parametrize("rel", ["spec.md", "build.md", "round-1/notes.md", "decision.md.bak"])
def test_only_gate_records_are_noted(tmp_path, rel):
    fac = tmp_path / "factory"
    p = job_folder(tmp_path) / rel
    p.write_text("x")
    assert not G.record(hook_input(p), fac)
    assert not G.record(hook_input(tmp_path / "decision.md"), fac)


def test_a_record_reached_through_a_linked_folder_is_noted_at_its_real_path(tmp_path):
    fac = tmp_path / "factory"
    folder = job_folder(tmp_path)
    (tmp_path / "alias").symlink_to(folder)
    (folder / "decision.md").write_text("APPROVE\n")
    assert G.record(hook_input(tmp_path / "alias" / "decision.md"), fac)
    assert G.binding(JOB, "decision.md", fac)[0]["writer"] == "factory-approver"


def test_the_plugin_hook_notes_the_writer(tmp_path):
    # hooks/hooks.json as Claude Code runs it: the plugin's own lib.
    hooks = json.loads((REPO / "hooks" / "hooks.json").read_text())["hooks"]["PostToolUse"]
    (cmd,) = [h["command"] for e in hooks for h in e["hooks"] if "gate_integrity.py" in h["command"]]
    assert '"${CLAUDE_PLUGIN_ROOT}/payload/factory/lib/gate_integrity.py"' in cmd
    home = tmp_path / "home"
    dec = home / ".claude/factory/jobs" / JOB / "decision.md"
    dec.parent.mkdir(parents=True)
    dec.write_text("APPROVE\n")
    env = {"HOME": str(home), "PATH": "/usr/bin:/bin", "CLAUDE_PLUGIN_ROOT": str(REPO)}
    for data in (hook_input(dec, "swe-factory:factory-approver"),
                 {"tool_name": "Write", "tool_input": {"file_path": "/repo/a.py"}}, "not json"):
        res = subprocess.run(["/bin/sh", "-c", cmd], input=json.dumps(data), capture_output=True,
                             text=True, env=env, timeout=30)
        assert (res.returncode, res.stdout) == (0, ""), res
    note, why = G.binding(JOB, "decision.md", home / ".claude/factory")
    assert note["writer"] == "factory-approver", why
