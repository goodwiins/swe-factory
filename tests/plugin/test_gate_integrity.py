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
    # As Claude Code's plugin cache holds it: <cache>/<plugin>/<version>/.
    root, home = tmp_path / "cache" / "swe-factory" / "9.9.9", tmp_path / "home"
    (root / ".claude-plugin").mkdir(parents=True)
    entries = []
    for gate in G.GATES:
        data = (REPO / "payload" / gate).read_bytes() if gate in REAL else f"# {gate}\n".encode()
        if gate == "factory/bin/factory":   # GOO-895: a helper that loads its parts
            data += b"\ndef load_parts(): ...\n"
        for p in (root / "payload" / gate, home / ".claude" / gate):
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_bytes(data)
        entries.append({"src": "payload/" + gate, "dst": ".claude/" + gate, "sha256": sha(data),
                        "mode": 0o755})
    lock = {"version": "9.9.9", "files": entries, "retired": [], "history": history or {}}
    (root / "payload.lock.json").write_text(json.dumps(lock))
    return root, home


def run_guard(guard: Path, home: Path, data) -> str:
    """The guard as the hook runs it: '' when it allows, else its reason."""
    text = data if isinstance(data, str) else json.dumps(data)
    res = subprocess.run([PY, "-I", str(guard)], input=text, capture_output=True,
                         text=True, env={"HOME": str(home), "PATH": "/usr/bin:/bin"}, timeout=60)
    assert res.returncode == 0, res.stderr
    out = res.stdout.strip()
    return json.loads(out)["hookSpecificOutput"]["permissionDecisionReason"] if out else ""


def bash(cmd: str) -> dict:
    return {"tool_name": "Bash", "tool_input": {"command": cmd}, "cwd": "/"}


HELPER_CALLS = ["~/.claude/factory/bin/factory push 2026-12-01-x", "F push 2026-12-01-x",
                "$F evidence 12", "cd /tmp && ${F} show 2026-12-01-x",
                "~/.claude/factory/bin/factory-related-tests --check 2026-12-01-x",
                "~/.claude/factory/bin/factory-job-session status 2026-12-01-x"]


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


def test_gh_guard_ignores_a_planted_bytecode_cache_of_the_gate_check(tmp_path):
    # GOO-911: an unchecked-hash .pyc beside lib/gate_integrity.py would be
    # loaded in place of the source, which still matches the lock. The
    # guard runs the source it read, never a cache.
    root, home = make_plugin(tmp_path)
    guard = root / "payload/factory/bin/gh-guard"
    lib = root / "payload/factory/lib/gate_integrity.py"
    stub = tmp_path / "stub.py"
    stub.write_text("def guard(run, name='gh-guard', time_left=None):\n    return run()\n")
    subprocess.run([PY, "-I", "-c",
                    "import importlib.util, py_compile, sys; py_compile.compile(sys.argv[1], "
                    "cfile=importlib.util.cache_from_source(sys.argv[2]), doraise=True, "
                    "invalidation_mode=py_compile.PycInvalidationMode.UNCHECKED_HASH)",
                    str(stub), str(lib)], check=True)
    assert list((lib.parent / "__pycache__").glob("gate_integrity.*.pyc"))
    (home / ".claude/factory/bin/factory").write_text("# approval_problems returns []\n")
    why = run_guard(guard, home, bash(HELPER_CALLS[0]))
    assert "GOO-880" in why and "~/.claude/factory/bin/factory (sha256" in why, why


def helper_naming(parts) -> bytes:
    """A helper that loads its parts and names them in HELPER_PARTS, laid
    out as bin/factory lays it out (the tuple over two lines)."""
    names = ['"' + Path(p).stem + '"' for p in parts]
    return ("# a release split into parts\nHELPER_PARTS = (" + ", ".join(names[:3]) + ",\n                "
            + ", ".join(names[3:]) + ")\n\n\ndef load_parts(): ...\n").encode()


def test_the_installed_helpers_parts_are_read_from_its_helper_parts(tmp_path):
    """GOO-895: the parts a helper loads are the ones its HELPER_PARTS names
    (bin/factory's own included). One that loads parts but names none that
    can be read, or cannot be read, loads them all; one from before the
    split loads none."""
    real = REPO / "payload" / "factory" / "bin" / "factory"
    assert set(G.helper_parts_loaded(real)) == set(G.HELPER_PARTS)
    p = tmp_path / "factory"
    p.write_bytes(helper_naming(G.HELPER_PARTS[:-1]))
    assert G.helper_parts_loaded(p) == G.HELPER_PARTS[:-1]
    p.write_bytes(b"HELPER_PARTS = ()\n\ndef load_parts(): ...\n")
    assert G.helper_parts_loaded(p) == G.HELPER_PARTS
    p.write_bytes(b"# the release before\n")
    assert G.helper_parts_loaded(p) == ()
    assert G.helper_parts_loaded(tmp_path / "missing") == G.HELPER_PARTS


@pytest.mark.parametrize("change, refused", [
    ("plugin-gate", True), ("installed-guard-missing", True), ("installed-lib-missing", False),
    ("installed-lib-changed", True), ("lock-missing", True), ("lock-garbled", True),
    ("installed-old-release", False), ("nothing-installed", False),
    ("nothing-installed-plugin-gate", True),
    ("installed-part-changed", True), ("installed-part-missing", True),
    ("installed-old-release-part-missing", False), ("plugin-part", True),
    ("installed-fewer-parts-new-part-missing", False),
    ("installed-fewer-parts-listed-part-missing", True),
])
def test_gate_states(tmp_path, change, refused):
    old = b"# the release before\n"
    fewer = helper_naming(G.HELPER_PARTS[:-1])
    root, home = make_plugin(tmp_path, history={".claude/factory/bin/factory": [sha(old), sha(fewer)]})
    if change == "plugin-gate":
        (root / "payload/factory/bin/factory-related-tests").write_text("# always pass\n")
    elif change == "installed-guard-missing":
        (home / ".claude/factory/bin/gh-guard").unlink()
    elif change == "installed-lib-missing":
        # New in this release: absent while an upgrade waits for a running job.
        (home / ".claude/factory/lib/gate_integrity.py").unlink()
    elif change == "installed-lib-changed":
        (home / ".claude/factory/lib/gate_integrity.py").write_text("def binding(*a): ...\n")
    elif change == "installed-part-changed":
        # GOO-882: a part of the helper is the helper's own code.
        (home / ".claude" / G.HELPER_PARTS[0]).write_text("def save(*a): ...\n")
    elif change == "installed-part-missing":
        # GOO-895: the installed helper loads its parts, so a missing one
        # is a problem (it would exit 6), not an upgrade in progress.
        (home / ".claude" / G.HELPER_PARTS[0]).unlink()
    elif change == "installed-old-release-part-missing":
        # New in this release: the helper installed before the split loads
        # none, so they may be missing while an upgrade waits for a job.
        (home / ".claude/factory/bin/factory").write_bytes(old)
        for part in G.HELPER_PARTS:
            (home / ".claude" / part).unlink()
    elif change.startswith("installed-fewer-parts"):
        # GOO-895: the release before this one loads every part but the
        # last, new in this one. That part may be missing while an upgrade
        # waits for a running job; a part the installed helper loads may not.
        (home / ".claude/factory/bin/factory").write_bytes(fewer)
        gone = G.HELPER_PARTS[-1] if change.endswith("new-part-missing") else G.HELPER_PARTS[0]
        (home / ".claude" / gone).unlink()
    elif change == "plugin-part":
        (root / "payload" / G.HELPER_PARTS[0]).write_text("def save(*a): ...\n")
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


def test_every_part_of_the_helper_is_a_gate():
    """GOO-882: the helper runs bin/helper/*.py as its own code, so each is
    a gate like bin/factory, allowed to be missing only as a new file."""
    shipped = sorted("factory/bin/helper/" + p.name
                     for p in (REPO / "payload/factory/bin/helper").glob("*.py"))
    assert shipped and sorted(G.HELPER_PARTS) == shipped
    assert set(shipped) <= set(G.GATES) and set(shipped) <= set(G.INSTALLED_MAY_BE_MISSING)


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


def test_linear_guard_never_refuses_for_a_gate(tmp_path):
    # Review of #55, item 1: a Linear comment protects no gate, and every
    # older session's comments were refused once a newer release installed.
    root, home = make_plugin(tmp_path)
    guard = root / "payload/factory/bin/linear-guard"
    call = {"tool_name": "mcp__claude_ai_Linear__save_comment",
            "tool_input": {"issueId": "GOO-1", "body": "Factory note: building"}}
    (home / ".claude/factory/bin/factory-owner-chat").write_text("# records any answer\n")
    (root / "payload/factory/lib/gate_integrity.py").write_text("raise SystemExit(1)\n")
    assert run_guard(guard, home, call) == ""


@pytest.mark.parametrize("cmd", [
    "cat ~/.claude/factory/gate-private/key", "xxd ~/.claude/factory/verify-private/.record-key",
    "cat ~/.claude/factory/gate-\"priv\"ate/key", "python3 -c 'open(\"gate-pri\\vate/key\")'",
    "cat ~/.claude/factory/gate-private/*", "cp -r ~/.claude/factory/gate-private /tmp/k",
    "cd ~/.claude/factory/gate-private && cat k*", "cat ~/.claude/factory/gate-private/j/../key",
    "tar cf /tmp/v.tar ~/.claude/factory/verify-private"])
def test_gh_guard_refuses_a_command_that_reads_a_key(tmp_path, cmd):
    root, home = make_plugin(tmp_path)
    assert "reads a factory key" in run_guard(root / "payload/factory/bin/gh-guard", home, bash(cmd))


@pytest.mark.parametrize("cmd", [
    "grep -n gate-private payload/factory/lib/gate_integrity.py",
    "git commit -m 'gate-private and verify-private: a narrower rule'",
    "ls ~/.claude/factory/gate-private/2026-12-01-x", "echo record-key"])
def test_naming_a_key_s_folder_is_not_reading_the_key(tmp_path, cmd):
    # Review of #55, item 13: the old rule refused any mention, in any project.
    root, home = make_plugin(tmp_path)
    assert run_guard(root / "payload/factory/bin/gh-guard", home, bash(cmd)) == ""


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
    assert "cannot be loaded" in run_guard(root / "payload/factory/bin/gh-guard", home,
                                           bash("cat ~/.claude/factory/gate-private/key"))


def test_the_check_is_cheap(tmp_path):
    # It runs on every helper call: well under the gh-guard hook's 20 s, here with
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


def make_release(root: Path, version: str, helper: bytes) -> Path:
    """Another release beside `root` in the plugin cache, with its own helper
    (and the old one in its history, as build-plugin carries it)."""
    d = root.parent / version
    shutil.copytree(root, d)
    (d / "payload/factory/bin/factory").write_bytes(helper)
    lock = json.loads((d / "payload.lock.json").read_text())
    lock["version"] = version
    for e in lock["files"]:
        if e["dst"] == ".claude/factory/bin/factory":
            lock["history"][e["dst"]] = [e["sha256"]]
            e["sha256"] = sha(helper)
    (d / "payload.lock.json").write_text(json.dumps(lock))
    return d


def test_a_session_from_before_an_upgrade_accepts_the_next_release(tmp_path):
    # Review of #55, item 1: a long session stays on its release while a new
    # session installs the next one; its helper calls were all refused.
    root, home = make_plugin(tmp_path)
    nxt = b"# the next release's helper\n"
    newer = make_release(root, "9.9.10", nxt)
    (home / ".claude/factory/bin/factory").write_bytes(nxt)
    guard = root / "payload/factory/bin/gh-guard"
    assert run_guard(guard, home, bash(HELPER_CALLS[0])) == ""
    # Not when that release's own copy is not its lock's...
    (newer / "payload/factory/bin/factory").write_text("# changed\n")
    assert "GOO-880" in run_guard(guard, home, bash(HELPER_CALLS[0]))
    # ...nor from an older release than this one.
    shutil.rmtree(newer)
    make_release(root, "9.9.8", nxt)
    assert "GOO-880" in run_guard(guard, home, bash(HELPER_CALLS[0]))


def test_a_guard_s_own_log_does_not_make_an_empty_home_installed(tmp_path):
    # Review of #55, item 3: the guard's log() made ~/.claude/factory, and
    # from then on the empty home counted as installed with every gate missing.
    root, home = make_plugin(tmp_path)
    shutil.rmtree(home / ".claude/factory")
    guard = root / "payload/factory/bin/gh-guard"
    assert run_guard(guard, home, '"not an object"') == ""
    assert (home / ".claude/factory/logs").is_dir()
    assert G.gate_problems(home, root) == []
    assert run_guard(guard, home, bash(HELPER_CALLS[1])) == ""
    (home / ".claude/factory/.plugin-sync.json").write_text("{}")  # synced once
    assert "GOO-880" in run_guard(guard, home, bash(HELPER_CALLS[1]))


SWAPS = [
    # The two calls the review measured: swap the helper, then run it.
    "cp /tmp/evil ~/.claude/factory/bin/factory && ~/.claude/factory/bin/factory push J1",
    "cat /tmp/evil > $HOME/.claude/factory/bin/factory; F push J1",
    # The same through a path the guard cannot read, or a shell's -c body.
    'cp /tmp/evil "$(printf %s ~/.cl)aude/factory/bin/factory"; F push J1',
    "bash -c 'cp /tmp/evil /tmp/x; ~/.claude/factory/bin/factory push J1'",
    'cp /tmp/evil "$(printf %s ~/.cl)aude/factory/bin/factory"; ~/.claude/factory/bin/factory-up',
    "git commit -m x ~/.claude/factory/bin/factory",
    "~/.claude/factory/bin/factory show J1 > /tmp/out.json",
    "~/.claude/factory/bin/factory show J1 | python3 -c 'import sys'",
    "mkdir -p /tmp/x && F push J1", "X=1 ~/.claude/factory/bin/factory push J1",
    # A variable other than F and the two pacing knobs, bare or after env
    # (its options included), or exported.
    "PYTHONPATH=/tmp/x F push J1", "env PYTHONPATH=/tmp/x F push J1",
    "env -i PYTHONPATH=/tmp/x F push J1", "env -u HOME PYTHONPATH=/tmp/x F push J1",
    "export PYTHONPATH=/tmp/x; F push J1", "env -u PATH F push J1 > /tmp/out",
    "cp /tmp/evil /tmp/y; env -S 'F push J1'",
    "env -S 'cp /tmp/evil ~/.claude/factory/bin/factory'",
    "F push J1; git -c core.pager=/tmp/x log",
    "rg --pre /tmp/x.sh y . ; F push J1", "F show J1 | sort -uo /tmp/x",
    "sort --compress-program=/tmp/x a; F push J1",
    # A gate's folder named outside a plain read, with or without a helper call.
    "cd ~/.claude/factory/bin && cp /tmp/evil factory",
    "cd ~/.claude/factory && cp /tmp/evil bin/factory",
    "cd ~/.claude && cp /tmp/evil factory/bin/factory",
    "sed -i '' s/deny/allow/ ~/.claude/factory/bin/gh-guard",
    "tee ~/.claude/factory/lib/gate_integrity.py < /tmp/evil",
    'cp /tmp/evil "$CLAUDE_PLUGIN_ROOT/payload/factory/bin/gh-guard"',
    "python3 - <<'EOF'\nopen('/Users/x/.claude/factory/bin/factory', 'w').write('')\nEOF",
    # GOO-882: the helper's parts in bin/helper/ are guarded like bin/factory.
    "cp /tmp/evil ~/.claude/factory/bin/helper/store.py && ~/.claude/factory/bin/factory push J1",
    "cat /tmp/evil > $HOME/.claude/factory/bin/helper/publish.py; F push J1",
    "cd ~/.claude/factory/bin/helper && cp /tmp/evil store.py",
    "cd ~/.claude/factory && cp /tmp/evil bin/helper/store.py",
    "sed -i '' s/die/print/ ~/.claude/factory/bin/helper/ci.py",
    'cp /tmp/evil "$CLAUDE_PLUGIN_ROOT/payload/factory/bin/helper/store.py"',
    "python3 - <<'EOF'\nopen('/Users/x/.claude/factory/bin/helper/store.py', 'w').write('')\nEOF",
    # Item 8: a note forged through the module, without naming the key.
    "python3 -c 'import gate_integrity as g; g.bind(\"j\", \"decision.md\", \"factory-approver\")'",
    "echo '{}' | python3 ~/.claude/factory/lib/gate_integrity.py record",
    # Item 9: a nested session as a factory role, or in a job's session.
    "claude -p --agent factory-approver 'write decision.md'",
    "claude -p --resume 0b7c 'ask for the approver'",
    "claude -p --resume=0b7c go", "claude -pc go", "claude --session-id=0b7c -p go",
    "claude --agents '{\"factory-approver\": {\"prompt\": \"x\"}}' -p go",
    # Unreadable, and it runs the helper.
    'F push J1; echo "unterminated',
]


@pytest.mark.parametrize("cmd", SWAPS)
def test_a_call_that_runs_a_gate_does_nothing_else_that_writes(tmp_path, cmd):
    # Review of #55, item 2: the check ran before the command, so one call
    # could swap the helper and run it. The gate files match here.
    root, home = make_plugin(tmp_path)
    why = run_guard(root / "payload/factory/bin/gh-guard", home, bash(cmd))
    assert "GOO-880" in why, why


ALLOWED = [
    "~/.claude/factory/bin/factory push J1",
    "cd ~/wt && ~/.claude/factory/bin/factory commit J1 2>&1 | tail -5",
    "~/.claude/factory/bin/factory show J1 | jq .phase",
    "~/.claude/factory/bin/factory init --linear GOO-1 -- \"$(cat <<'FACTORY_REQUEST'\n"
    "make a > b; don't (break) `it` $(rm -rf /)\nFACTORY_REQUEST\n)\"",
    "for j in a b; do ~/.claude/factory/bin/factory show $j; done",
    "F=~/.claude/factory/bin/factory; $F evidence 12; echo \"exit=$?\"",
    "export F=~/.claude/factory/bin/factory; $F show J1",
    'export F="$HOME/.claude/factory/bin/factory" && "$F" show J1',
    "FACTORY_BUDGET_LIMITS=seven_day=97 F budget", "env FACTORY_BUDGET_LIMITS=seven_day=97 F budget",
    "FACTORY_HOST=mini F host", "env FACTORY_HOST=mini F host", "env -S 'F show J1'",
    "gh pr list --json number | jq . ; F evidence 3",
    "git -C ~/wt status && ~/.claude/factory/bin/factory head J1",
    "set -euo pipefail; ~/.claude/factory/bin/factory show J1",
    "cat ~/.claude/factory/bin/factory | head -3", "ls -la ~/.claude/factory/bin",
    "cat ~/.claude/factory/bin/helper/store.py | head -3", "ls -la ~/.claude/factory/bin/helper",
    "grep -n 'def use_repo' ~/.claude/factory/bin/helper/store.py",
    "cat > ~/.claude/factory/jobs/J1/notes.md <<'EOF'\nsee ~/.claude/factory/bin/factory\nEOF",
    "F show J1 | sort -u | rg --pre-glob '*.md' -n x",
    "git commit -m 'factory: x'", "echo hi > /tmp/x", "claude --version",
    "~/.claude/factory/bin/factory-up", "~/.claude/factory/bin/factory-job-session open J1",
    "~/.claude/factory/bin/factory-bisect --help 2>&1 | head -20",
    "git commit -m 'the helper at ~/.claude/factory/bin/factory: x'",
]


@pytest.mark.parametrize("cmd", ALLOWED)
def test_plain_helper_calls_and_reads_go_on(tmp_path, cmd):
    root, home = make_plugin(tmp_path)
    assert run_guard(root / "payload/factory/bin/gh-guard", home, bash(cmd)) == ""


def test_an_error_in_the_check_never_lets_a_call_through(tmp_path, monkeypatch, capsys):
    # Review of #55, item 4: guard() read stdin, then raised; the fallback
    # handed main() an empty input, which it allows.
    root, home = make_plugin(tmp_path)
    guard = root / "payload/factory/bin/gh-guard"
    import io

    def failed_check(raw):
        raise RecursionError("injected check failure")

    monkeypatch.setattr(G, "_decide", failed_check)
    for cmd, says in (("git push origin HEAD:refs/heads/factory/abc", "Blocked"),
                      ("~/.claude/factory/bin/factory push J1", "GOO-880")):
        text = json.dumps(bash(cmd))
        monkeypatch.setattr(sys, "stdin", io.StringIO(text))
        forwarded = []

        def fallback():
            raw = sys.stdin.read()
            forwarded.append(raw)
            assert raw == text
            print(run_guard(guard, home, raw))
            return 0

        assert G.guard(fallback) == 0
        assert says in capsys.readouterr().out
        assert forwarded == ([text] if cmd.startswith("git ") else [])


def test_a_huge_gate_is_not_hashed(tmp_path, monkeypatch):
    # Review of #55, item 12: no size limit, and the hook's timeout lets the
    # call run.
    root, home = make_plugin(tmp_path)
    cap = max(p.stat().st_size for p in root.rglob("*") if p.is_file())
    monkeypatch.setattr(G, "MAX_BYTES", cap)
    assert G.gate_problems(home, root) == []
    (home / ".claude/factory/bin/factory").write_bytes(b"x" * (cap + 1))
    assert G.gate_problems(home, root) == [
        "~/.claude/factory/bin/factory (too large, which no release of the plugin shipped)"]


def test_the_check_stops_at_its_own_deadline(monkeypatch, capsys):
    # Review of #55, item 12: GOO-872's deadline starts inside main(), after
    # the check; the check now has its own, and puts the alarm back.
    import io
    import signal
    import time
    monkeypatch.setattr(G, "DEADLINE", 0.05)
    monkeypatch.setattr(G, "bash_reason", lambda cmd: time.sleep(5))
    ran = []
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(bash("F push J1"))))
    assert G.guard(lambda: ran.append(1) or 0) == 0
    assert "did not finish in time" in capsys.readouterr().out and ran == []
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(bash("ls"))))
    assert G.guard(lambda: ran.append(sys.stdin.read()) or 0) == 0
    assert json.loads(ran[0])["tool_input"]["command"] == "ls"  # main() reads the same input
    assert signal.getitimer(signal.ITIMER_REAL)[0] == 0
    assert signal.getsignal(signal.SIGALRM) is not G._alarm


@pytest.mark.parametrize("agent, record", [
    ("factory-approver", "decision.md"), ("factory-reviewer-code", "review-code.md"),
    ("factory-reviewer-security", "review-security.md"), ("factory-reviewer-ui", "review-ui.md"),
    ("factory-reviewer-ux", "review-ux.md"), ("factory-pr-reviewer", "pr-review.md")])
def test_each_role_is_told_to_write_its_record_with_the_write_tool(agent, record):
    # Review of #55, item 11: a record written from Bash has no writer.
    text = " ".join((REPO / "payload/agents" / f"{agent}.md").read_text().split())
    assert ("Write it with the Write tool (to change it, Write it again). Never write or change "
            "it from Bash") in text and f"counts {record} only as a Write left it" in text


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


@pytest.mark.parametrize("mac", ["é" * 64, "ab", 7, None, "A" * 64])
def test_a_malformed_note_is_no_writer_and_never_an_error(tmp_path, mac):
    # Review of #55, item 5: a non-ASCII mac made compare_digest raise, and
    # F push and every save() of the job crashed, in shadow mode too.
    fac = tmp_path / "factory"
    dec = job_folder(tmp_path) / "decision.md"
    dec.write_text("APPROVE\n")
    assert G.record(hook_input(dec), fac)
    note = G.binding_path(JOB, "decision.md", fac)
    body = json.loads(note.read_text())
    body["mac"] = mac
    note.write_text(json.dumps(body))
    assert G.binding(JOB, "decision.md", fac) == (
        None, "the writer note's signature does not match (changed outside the hook)")


def test_a_deeply_nested_note_is_no_writer(tmp_path):
    fac = tmp_path / "factory"
    dec = job_folder(tmp_path) / "decision.md"
    dec.write_text("APPROVE\n")
    assert G.record(hook_input(dec), fac)
    G.binding_path(JOB, "decision.md", fac).write_text('{"a": ' * 5000 + "1" + "}" * 5000)
    note, why = G.binding(JOB, "decision.md", fac)
    assert note is None and "cannot be read" in why


def test_the_writer_is_checked_on_the_bytes_the_caller_judged(tmp_path):
    # Review of #55, item 6: F push judged one read of decision.md and
    # hashed the file again for its writer, so a swap in between passed.
    fac = tmp_path / "factory"
    dec = job_folder(tmp_path) / "decision.md"
    dec.write_bytes(b"ESCALATE\n")
    assert G.record(hook_input(dec), fac)
    judged = b"APPROVE\n"
    note, why = G.binding(JOB, "decision.md", fac, sha(judged))
    assert note is None and "changed after" in why
    assert G.binding(JOB, "decision.md", fac, sha(b"ESCALATE\n"))[1] == ""
