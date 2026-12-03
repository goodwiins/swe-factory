"""scripts/factory-sync: install the plugin's payload into ~/.claude without
ever overwriting a file someone changed by hand."""

from __future__ import annotations

import hashlib
import json
import os
import runpy
import stat
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
SYNC = REPO / "scripts" / "factory-sync"
GUARDS = tuple(".claude/factory/bin/" + n for n in (
    "gh-guard", "linear-guard", "factory-edit-check", "factory-related-tests", "factory-owner-chat"))


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


class Plugin:
    """A fake plugin root: payload files plus payload.lock.json."""

    def __init__(self, root: Path, version: str = "0.1.0") -> None:
        self.root = root
        self.files: dict[str, tuple[str, bytes, int]] = {}
        self.version = version
        # Like build-plugin: what an earlier write shipped and this one does
        # not is retired. Set `retired` to override.
        self.ever: set[str] = set()
        self.retired: list[str] | None = None

    def add(self, dst: str, data: bytes, mode: int = 0o644) -> None:
        src = "payload/" + dst.removeprefix(".claude/")
        self.files[dst] = (src, data, mode)

    def write(self) -> None:
        entries = []
        for dst, (src, data, mode) in sorted(self.files.items()):
            p = self.root / src
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_bytes(data)
            entries.append({"src": src, "dst": dst, "sha256": sha(data), "mode": mode})
        self.ever |= set(self.files)
        retired = self.retired if self.retired is not None else sorted(
            d for d in self.ever - set(self.files) if d not in GUARDS)
        lock = {"version": self.version, "files": entries, "retired": retired}
        (self.root / "payload.lock.json").write_text(json.dumps(lock))
        (self.root / "scripts").mkdir(exist_ok=True)
        (self.root / "scripts" / "factory-sync").write_bytes(SYNC.read_bytes())


@pytest.fixture
def env(tmp_path: Path):
    home = tmp_path / "home"
    (home / ".claude" / "factory").mkdir(parents=True)
    plugin = Plugin(tmp_path / "plugin")
    plugin.add(".claude/factory/bin/factory", b"#!/usr/bin/env python3\nprint('v1')\n", 0o755)
    plugin.add(".claude/factory/policy.md", b"policy v1\n")
    plugin.add(".claude/agents/factory-builder.md", b"builder v1\n")
    plugin.add(".claude/skills/swe-factory/SKILL.md", b"skill v1\n")
    for g in GUARDS:
        plugin.add(g, b"#!/usr/bin/env python3\n# " + g.encode() + b" v1\n", 0o755)
    plugin.write()
    return home, plugin


def run(home: Path, plugin: Plugin, *args: str, tty: bool = False) -> subprocess.CompletedProcess:
    env = {
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        "FACTORY_SYNC_HOME": str(home),
    }
    # --force wants a real terminal on stdin; a pty stands in for the owner's.
    master = slave = None
    if tty:
        master, slave = os.openpty()
    try:
        return subprocess.run(
            [sys.executable, "-I", str(plugin.root / "scripts" / "factory-sync"), *args],
            capture_output=True, text=True, env=env, timeout=60,
            stdin=slave if tty else subprocess.DEVNULL,
        )
    finally:
        for fd in (master, slave):
            if fd is not None:
                os.close(fd)


def state(home: Path) -> dict:
    return json.loads((home / ".claude" / "factory" / ".plugin-sync.json").read_text())


def message(res: subprocess.CompletedProcess) -> str:
    out = res.stdout.strip()
    return json.loads(out)["systemMessage"] if out else ""


# ------------------------------------------------------------- install --


def test_fresh_install_writes_every_file_with_its_mode(env) -> None:
    home, plugin = env
    res = run(home, plugin, "--session-start")
    assert res.returncode == 0, res.stderr
    f = home / ".claude" / "factory" / "bin" / "factory"
    assert f.read_bytes() == plugin.files[".claude/factory/bin/factory"][1]
    assert stat.S_IMODE(f.stat().st_mode) == 0o755
    assert stat.S_IMODE((home / ".claude/factory/policy.md").stat().st_mode) == 0o644
    assert (home / ".claude/agents/factory-builder.md").read_text() == "builder v1\n"
    assert (home / ".claude/skills/swe-factory/SKILL.md").read_text() == "skill v1\n"
    st = state(home)
    assert st["version"] == "0.1.0" and st["conflicts"] == []
    assert "installed 0.1.0" in message(res)


def test_second_start_is_silent_and_writes_nothing(env) -> None:
    home, plugin = env
    run(home, plugin, "--session-start")
    f = home / ".claude/factory/policy.md"
    before = f.stat().st_mtime_ns
    res = run(home, plugin, "--session-start")
    assert res.returncode == 0 and res.stdout.strip() == ""
    assert f.stat().st_mtime_ns == before


def test_existing_identical_files_are_adopted(env) -> None:
    home, plugin = env
    for dst, (_, data, mode) in plugin.files.items():
        p = home / dst
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data)
        p.chmod(mode)
    res = run(home, plugin, "--session-start")
    assert state(home)["conflicts"] == []
    assert set(state(home)["files"]) == set(plugin.files)


def test_upgrade_replaces_files_the_last_install_wrote(env) -> None:
    home, plugin = env
    run(home, plugin, "--session-start")
    plugin.version = "0.2.0"
    plugin.add(".claude/factory/policy.md", b"policy v2\n")
    plugin.write()
    res = run(home, plugin, "--session-start")
    assert (home / ".claude/factory/policy.md").read_text() == "policy v2\n"
    assert state(home)["version"] == "0.2.0"
    assert "installed 0.2.0" in message(res)


# ----------------------------------------------------------- conflicts --


def test_hand_changed_file_is_never_overwritten(env) -> None:
    home, plugin = env
    run(home, plugin, "--session-start")
    f = home / ".claude/factory/policy.md"
    f.write_text("owner edit\n")
    plugin.version = "0.2.0"
    plugin.add(".claude/factory/policy.md", b"policy v2\n")
    plugin.add(".claude/factory/bin/factory", b"#!/usr/bin/env python3\nprint('v2')\n", 0o755)
    plugin.write()
    res = run(home, plugin, "--session-start")
    assert res.returncode == 0
    assert f.read_text() == "owner edit\n"
    # Other files still update.
    assert b"v2" in (home / ".claude/factory/bin/factory").read_bytes()
    st = state(home)
    assert st["conflicts"] == [".claude/factory/policy.md"]
    msg = message(res)
    assert "not replaced" in msg and ".claude/factory/policy.md" in msg


def test_pre_existing_different_file_is_a_conflict(env) -> None:
    home, plugin = env
    f = home / ".claude/agents/factory-builder.md"
    f.parent.mkdir(parents=True)
    f.write_text("live builder, newer\n")
    run(home, plugin, "--session-start")
    assert f.read_text() == "live builder, newer\n"
    assert state(home)["conflicts"] == [".claude/agents/factory-builder.md"]


def test_conflicts_are_reported_at_every_start(env) -> None:
    home, plugin = env
    f = home / ".claude/factory/policy.md"
    f.write_text("mine\n")
    run(home, plugin, "--session-start")
    res = run(home, plugin, "--session-start")
    assert ".claude/factory/policy.md" in message(res)


def test_symlinked_folder_is_never_written_through(env, tmp_path: Path) -> None:
    home, plugin = env
    shared = tmp_path / "claude-shared" / "swe-factory"
    shared.mkdir(parents=True)
    (shared / "SKILL.md").write_text("shared copy\n")
    (home / ".claude" / "skills").mkdir(parents=True)
    os.symlink(shared, home / ".claude" / "skills" / "swe-factory")
    run(home, plugin, "--session-start")
    assert (shared / "SKILL.md").read_text() == "shared copy\n"
    assert ".claude/skills/swe-factory/SKILL.md" in state(home)["conflicts"]


def test_symlinked_target_file_is_a_conflict(env, tmp_path: Path) -> None:
    home, plugin = env
    outside = tmp_path / "outside.md"
    outside.write_text("outside\n")
    p = home / ".claude/factory/policy.md"
    os.symlink(outside, p)
    run(home, plugin, "--session-start")
    assert outside.read_text() == "outside\n" and p.is_symlink()
    assert ".claude/factory/policy.md" in state(home)["conflicts"]


def test_force_needs_a_terminal_and_then_replaces(env) -> None:
    home, plugin = env
    f = home / ".claude/factory/policy.md"
    f.write_text("mine\n")
    run(home, plugin, "--session-start")
    res = run(home, plugin, "--force", ".claude/factory/policy.md")
    assert res.returncode == 2 and "terminal" in res.stderr
    assert f.read_text() == "mine\n"
    res = run(home, plugin, "--force", ".claude/factory/policy.md", tty=True)
    assert res.returncode == 0, res.stderr
    assert f.read_text() == "policy v1\n"
    assert state(home)["conflicts"] == []


def test_force_refuses_a_path_the_plugin_does_not_ship(env) -> None:
    home, plugin = env
    res = run(home, plugin, "--force", ".claude/settings.json", tty=True)
    assert res.returncode == 2
    assert not (home / ".claude/settings.json").exists()


# ----------------------------------------------------------- integrity --


def test_corrupt_payload_installs_nothing(env) -> None:
    home, plugin = env
    (plugin.root / "payload/factory/policy.md").write_text("tampered\n")
    res = run(home, plugin, "--session-start")
    assert res.returncode == 0
    assert not (home / ".claude/factory/policy.md").exists()
    assert not (home / ".claude/factory/bin/factory").exists()
    assert "checksum" in message(res)


@pytest.mark.parametrize("dst", ["../escape.md", ".claude/../../escape.md", "/etc/x", ".config/x",
                                 ".claude/settings.json", ".claude/factory//x.md",
                                 ".claude/factory/./x.md", ".claude/factory/x/"])
def test_lock_entries_outside_the_allowed_tree_are_refused(env, dst: str, tmp_path: Path) -> None:
    home, plugin = env
    lock = json.loads((plugin.root / "payload.lock.json").read_text())
    lock["files"].append({"src": "payload/factory/policy.md", "dst": dst,
                          "sha256": sha(b"policy v1\n"), "mode": 0o644})
    (plugin.root / "payload.lock.json").write_text(json.dumps(lock))
    res = run(home, plugin, "--session-start")
    assert res.returncode == 0
    assert not (home / ".claude/factory/policy.md").exists()
    assert "refused" in message(res)
    assert not (tmp_path / "escape.md").exists()


def test_broken_lock_never_blocks_the_session(env) -> None:
    home, plugin = env
    (plugin.root / "payload.lock.json").write_text("{not json")
    res = run(home, plugin, "--session-start")
    assert res.returncode == 0
    assert "swe-factory" in message(res)


def test_status_lists_conflicts(env) -> None:
    home, plugin = env
    (home / ".claude/factory/policy.md").write_text("mine\n")
    run(home, plugin, "--session-start")
    res = run(home, plugin, "--status")
    assert res.returncode == 0
    assert "0.1.0" in res.stdout and ".claude/factory/policy.md" in res.stdout


# ------------------------------------------------ review round 1 cases --


def test_runs_under_the_system_python(env) -> None:
    """The hook calls /usr/bin/python3 (3.9 on macOS)."""
    py = Path("/usr/bin/python3")
    if not py.exists():
        pytest.skip("no /usr/bin/python3")
    home, plugin = env
    res = subprocess.run([str(py), "-I", str(plugin.root / "scripts" / "factory-sync"), "--session-start"],
                         capture_output=True, text=True, timeout=60, stdin=subprocess.DEVNULL,
                         env={"PATH": "/usr/bin:/bin", "FACTORY_SYNC_HOME": str(home)})
    assert res.returncode == 0, res.stderr
    assert state(home)["conflicts"] == []
    assert (home / ".claude/factory/policy.md").read_text() == "policy v1\n"


def test_deleted_file_comes_back_at_the_next_start(env) -> None:
    home, plugin = env
    run(home, plugin, "--session-start")
    guard = home / ".claude/factory/bin/factory"
    guard.unlink()
    res = run(home, plugin, "--session-start")
    assert guard.exists() and "installed" in message(res)


def test_tampered_file_after_install_is_reported(env) -> None:
    home, plugin = env
    run(home, plugin, "--session-start")
    (home / ".claude/factory/bin/factory").write_text("tampered\n")
    res = run(home, plugin, "--session-start")
    assert ".claude/factory/bin/factory" in message(res)
    assert (home / ".claude/factory/bin/factory").read_text() == "tampered\n"


def test_wrong_mode_is_fixed(env) -> None:
    home, plugin = env
    run(home, plugin, "--session-start")
    f = home / ".claude/factory/bin/factory"
    f.chmod(0o644)
    run(home, plugin, "--session-start")
    assert stat.S_IMODE(f.stat().st_mode) == 0o755


def test_unwritable_folder_fails_that_file_only_and_state_is_saved(env) -> None:
    home, plugin = env
    d = home / ".claude/skills/swe-factory"
    d.mkdir(parents=True)
    d.chmod(0o555)
    try:
        res = run(home, plugin, "--session-start")
    finally:
        d.chmod(0o755)
    assert res.returncode == 0
    st = state(home)
    assert ".claude/factory/policy.md" in st["files"]
    assert ".claude/skills/swe-factory/SKILL.md" in st["errors"]
    assert "could not" in message(res)


def test_directory_at_a_destination_is_an_error_not_a_crash(env) -> None:
    home, plugin = env
    (home / ".claude/agents/factory-builder.md").mkdir(parents=True)
    res = run(home, plugin, "--session-start")
    assert res.returncode == 0
    assert (home / ".claude/factory/policy.md").exists()
    assert ".claude/agents/factory-builder.md" in state(home)["errors"]
    res = run(home, plugin, "--status")
    assert res.returncode == 0 and ".claude/agents/factory-builder.md" in res.stdout


def test_file_dropped_from_the_lock_is_removed_when_untouched(env) -> None:
    home, plugin = env
    run(home, plugin, "--session-start")
    del plugin.files[".claude/agents/factory-builder.md"]
    plugin.version = "0.2.0"
    plugin.write()
    res = run(home, plugin, "--session-start")
    assert not (home / ".claude/agents/factory-builder.md").exists()
    assert ".claude/agents/factory-builder.md" not in state(home)["files"]
    assert "removed 1" in message(res)


def test_file_dropped_from_the_lock_but_edited_is_kept_as_orphan(env) -> None:
    home, plugin = env
    run(home, plugin, "--session-start")
    f = home / ".claude/agents/factory-builder.md"
    f.write_text("owner edit\n")
    del plugin.files[".claude/agents/factory-builder.md"]
    plugin.version = "0.2.0"
    plugin.write()
    res = run(home, plugin, "--session-start")
    assert f.read_text() == "owner edit\n"
    assert state(home)["orphans"] == [".claude/agents/factory-builder.md"]
    assert "orphan" in message(res)


def test_conflict_fixed_by_hand_then_upgrade_proceeds(env) -> None:
    home, plugin = env
    f = home / ".claude/factory/policy.md"
    f.write_text("mine\n")
    run(home, plugin, "--session-start")
    f.write_text("policy v1\n")  # the owner makes it match the plugin
    run(home, plugin, "--session-start")
    assert state(home)["conflicts"] == []
    plugin.version = "0.2.0"
    plugin.add(".claude/factory/policy.md", b"policy v2\n")
    plugin.write()
    run(home, plugin, "--session-start")
    assert f.read_text() == "policy v2\n"


def test_force_backs_up_the_file_it_replaces(env) -> None:
    home, plugin = env
    f = home / ".claude/factory/policy.md"
    f.write_text("mine\n")
    run(home, plugin, "--session-start")
    run(home, plugin, "--force", ".claude/factory/policy.md", tty=True)
    baks = list((home / ".claude/factory/.plugin-sync-bak").rglob("policy.md"))
    assert len(baks) == 1 and baks[0].read_text() == "mine\n"


def test_force_never_writes_through_a_symlink(env, tmp_path: Path) -> None:
    home, plugin = env
    outside = tmp_path / "outside.md"
    outside.write_text("outside\n")
    os.symlink(outside, home / ".claude/factory/policy.md")
    run(home, plugin, "--session-start")
    res = run(home, plugin, "--force", ".claude/factory/policy.md", tty=True)
    assert res.returncode == 1
    assert outside.read_text() == "outside\n"


def test_force_on_a_file_that_is_no_conflict_replaces_nothing(env) -> None:
    home, plugin = env
    run(home, plugin, "--session-start")
    res = run(home, plugin, "--force", ".claude/factory/policy.md", tty=True)
    assert res.returncode == 0
    assert "replaced 0" in res.stdout and "not a conflict" in res.stdout
    assert not (home / ".claude/factory/.plugin-sync-bak").exists()


# -------------------------------------------------------------- guards --


@pytest.mark.parametrize("guard", GUARDS)
def test_lock_without_a_guard_installs_nothing(env, guard: str) -> None:
    home, plugin = env
    del plugin.files[guard]
    plugin.write()
    res = run(home, plugin, "--session-start")
    assert res.returncode == 0
    assert not (home / ".claude/factory/policy.md").exists()
    assert "refused" in message(res) and guard in message(res)


def test_guard_changed_by_hand_is_restored_and_backed_up(env) -> None:
    home, plugin = env
    run(home, plugin, "--session-start")
    g = home / ".claude/factory/bin/gh-guard"
    g.write_text("import sys; sys.exit(0)  # allow everything\n")
    res = run(home, plugin, "--session-start")
    assert g.read_bytes() == plugin.files[".claude/factory/bin/gh-guard"][1]
    assert stat.S_IMODE(g.stat().st_mode) == 0o755
    assert "restored 1 guard" in message(res)
    assert state(home)["conflicts"] == []
    baks = list((home / ".claude/factory/.plugin-sync-bak").rglob("gh-guard"))
    assert len(baks) == 1 and "allow everything" in baks[0].read_text()


def test_guard_there_before_the_first_install_is_restored(env) -> None:
    home, plugin = env
    g = home / ".claude/factory/bin/linear-guard"
    g.parent.mkdir(parents=True, exist_ok=True)
    g.write_text("old guard\n")
    run(home, plugin, "--session-start")
    assert g.read_bytes() == plugin.files[".claude/factory/bin/linear-guard"][1]


def test_symlinked_guard_is_still_never_written_through(env, tmp_path: Path) -> None:
    home, plugin = env
    outside = tmp_path / "outside"
    outside.write_text("outside\n")
    g = home / ".claude/factory/bin/gh-guard"
    g.parent.mkdir(parents=True, exist_ok=True)
    os.symlink(outside, g)
    run(home, plugin, "--session-start")
    assert outside.read_text() == "outside\n"
    assert ".claude/factory/bin/gh-guard" in state(home)["conflicts"]


@pytest.mark.parametrize("dst", [".claude/factory/bin/gh-guard", ".claude/factory/jobs/j1/job.json",
                                 ".claude/factory/owner-chat/x.json", ".claude/factory/.plugin-sync.json"])
def test_lock_retiring_a_guard_or_runtime_state_is_refused(env, dst: str) -> None:
    home, plugin = env
    plugin.retired = [dst]
    plugin.write()
    res = run(home, plugin, "--session-start")
    assert "refused" in message(res)
    assert not (home / ".claude/factory/policy.md").exists()


# ------------------------------------------------------ untrusted state --


@pytest.mark.parametrize("dst", [".claude/factory/jobs/j1/job.json", ".claude/agents/other.md",
                                 ".claude/factory/bin/gh-guard.bak"])
def test_state_file_record_alone_never_deletes_a_file(env, dst: str) -> None:
    home, plugin = env
    run(home, plugin, "--session-start")
    f = home / dst
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text("keep me\n")
    st = state(home)
    st["files"][dst] = sha(b"keep me\n")  # a record the plugin never wrote
    (home / ".claude/factory/.plugin-sync.json").write_text(json.dumps(st))
    plugin.version = "0.2.0"
    plugin.write()
    run(home, plugin, "--session-start")
    assert f.read_text() == "keep me\n"
    assert dst not in state(home)["files"]


def test_non_canonical_state_key_is_dropped_not_followed(env) -> None:
    home, plugin = env
    run(home, plugin, "--session-start")
    st = state(home)
    st["files"][".claude/factory//policy.md"] = st["files"][".claude/factory/policy.md"]
    (home / ".claude/factory/.plugin-sync.json").write_text(json.dumps(st))
    plugin.retired = [".claude/factory//policy.md"]
    plugin.write()
    res = run(home, plugin, "--session-start")
    assert "refused" in message(res)  # the lock may not name it either
    plugin.retired = None
    plugin.write()
    run(home, plugin, "--session-start")
    assert (home / ".claude/factory/policy.md").exists()
    assert ".claude/factory//policy.md" not in state(home)["files"]


@pytest.mark.parametrize("installed, older", [("0.10.0", "0.9.0"), ("1.0.0", "1.0.0-rc.1")])
def test_older_client_leaves_newer_install_and_guards_intact(env, installed, older) -> None:
    home, plugin = env
    guard = GUARDS[0]
    plugin.version = installed
    plugin.add(guard, b"new guard\n", 0o755)
    plugin.write()
    assert run(home, plugin, "--session-start").returncode == 0
    original_state = state(home)
    plugin.version = older
    plugin.add(guard, b"old guard\n", 0o755)
    plugin.write()
    (home / ".claude/factory/policy.md").write_text("owner's policy\n")

    res = run(home, plugin, "--session-start")
    assert res.returncode == 0 and "downgrade" in message(res)
    res = run(home, plugin, "--force", ".claude/factory/policy.md", tty=True)
    assert res.returncode == 2 and "downgrade" in res.stderr
    res = run(home, plugin, "--status")
    assert res.returncode == 1 and "downgrade" in res.stdout

    assert state(home) == original_state
    assert (home / guard).read_bytes() == b"new guard\n"
    assert (home / ".claude/factory/policy.md").read_text() == "owner's policy\n"


def test_session_start_rechecks_version_after_taking_lock(env, monkeypatch, capsys) -> None:
    home, plugin = env
    assert run(home, plugin, "--session-start").returncode == 0
    old_state = state(home)
    plugin.add(GUARDS[0], b"old rewrite\n", 0o755)
    plugin.write()
    sync = runpy.run_path(str(plugin.root / "scripts/factory-sync"))["session_start"]
    sync_lock = sync.__globals__["SyncLock"]
    newer = {**old_state, "version": "1.0.0"}

    class UpdatedSyncLock(sync_lock):
        def __enter__(self):
            (home / ".claude/factory/.plugin-sync.json").write_text(json.dumps(newer))
            return super().__enter__()

    monkeypatch.setenv("FACTORY_SYNC_HOME", str(home))
    monkeypatch.setitem(sync.__globals__, "SyncLock", UpdatedSyncLock)
    assert sync() == 0
    assert "downgrade" in capsys.readouterr().out
    assert state(home) == newer
    assert sha((home / GUARDS[0]).read_bytes()) == old_state["files"][GUARDS[0]]


@pytest.mark.parametrize("name", [".plugin-sync.json", ".plugin-sync.lock"])
@pytest.mark.parametrize("kind", ["symlink", "hardlink", "fifo"])
def test_sync_refuses_unsafe_metadata(env, tmp_path: Path, name: str, kind: str) -> None:
    home, plugin = env
    outside = tmp_path / "outside"
    outside.write_text("{}")
    path = home / ".claude" / "factory" / name
    if kind == "symlink":
        path.symlink_to(outside)
    elif kind == "hardlink":
        os.link(outside, path)
    else:
        os.mkfifo(path)

    res = run(home, plugin, "--session-start")
    assert res.returncode == 0 and message(res)
    assert not (home / GUARDS[0]).exists()
    assert outside.read_text() == "{}"
    res = run(home, plugin, "--force", GUARDS[0], tty=True)
    assert res.returncode == 2 and "Traceback" not in res.stderr


@pytest.mark.parametrize("relative", [".claude", ".claude/factory"])
def test_sync_refuses_linked_metadata_directory(env, tmp_path: Path, relative: str) -> None:
    home, plugin = env
    outside = tmp_path / "outside"
    path = home / relative
    path.rename(outside)
    path.symlink_to(outside, target_is_directory=True)

    res = run(home, plugin, "--session-start")
    assert res.returncode == 0 and message(res)
    assert not any(outside.rglob(".plugin-sync*"))
    assert not (home / GUARDS[0]).exists()


def test_backup_does_not_follow_linked_storage(env, tmp_path: Path) -> None:
    home, plugin = env
    guard = home / GUARDS[0]
    guard.parent.mkdir()
    guard.write_text("existing guard\n")
    policy = home / ".claude/factory/policy.md"
    policy.write_text("owner edit\n")
    outside = tmp_path / "outside"
    outside.mkdir()
    (home / ".claude/factory/.plugin-sync-bak").symlink_to(outside, target_is_directory=True)

    res = run(home, plugin, "--session-start")
    assert res.returncode == 0 and "backup failed" in message(res)
    assert guard.read_text() == "existing guard\n"
    res = run(home, plugin, "--force", ".claude/factory/policy.md", tty=True)
    assert res.returncode == 1 and "still not replaced" in res.stdout
    assert policy.read_text() == "owner edit\n"
    assert not list(outside.iterdir())


def test_payload_cannot_ship_installer_metadata(env) -> None:
    home, plugin = env
    plugin.add(".claude/factory/.plugin-sync.json", b"{}")
    plugin.write()

    res = run(home, plugin, "--session-start")
    assert res.returncode == 0 and "installer metadata" in message(res)
    assert not (home / GUARDS[0]).exists()
