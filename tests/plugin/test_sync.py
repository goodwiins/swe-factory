"""scripts/factory-sync: install the plugin's payload into ~/.claude while
preserving hand-edited documents and restoring trusted runtime files."""

from __future__ import annotations

import hashlib
import importlib.machinery
import importlib.util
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
        # Like build-plugin: every hash any write shipped, per path.
        self.history: dict[str, set[str]] = {}
        # Hand-made backups in ~/.claude/factory/bin/ the sync moves away.
        self.set_aside: list[str] = []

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
            self.history.setdefault(dst, set()).add(sha(data))
        self.ever |= set(self.files)
        retired = self.retired if self.retired is not None else sorted(
            d for d in self.ever - set(self.files) if d not in GUARDS)
        lock = {"version": self.version, "files": entries, "retired": retired,
                "history": {d: sorted(s) for d, s in sorted(self.history.items())},
                "set_aside": list(self.set_aside)}
        (self.root / "payload.lock.json").write_text(json.dumps(lock))
        (self.root / "scripts").mkdir(exist_ok=True)
        (self.root / "scripts" / "factory-sync").write_bytes(SYNC.read_bytes())


@pytest.fixture
def env(tmp_path: Path):
    home = tmp_path / "home"
    (home / ".claude" / "factory").mkdir(parents=True)
    plugin = Plugin(tmp_path / "plugin")
    plugin.add(".claude/factory/bin/factory", b"#!/usr/bin/env python3\nprint('v1')\n", 0o755)
    plugin.add(".claude/factory/bin/helper/store.py", b"# store v1\n")
    plugin.add(".claude/factory/policy.md", b"policy v1\n")
    plugin.add(".claude/agents/factory-builder.md", b"builder v1\n")
    plugin.add(".claude/skills/swe-factory/SKILL.md", b"skill v1\n")
    for g in GUARDS:
        plugin.add(g, b"#!/usr/bin/env python3\n# " + g.encode() + b" v1\n", 0o755)
    plugin.write()
    return home, plugin


def run(home: Path, plugin: Plugin, *args: str, tty: bool = False,
        env_extra: dict | None = None) -> subprocess.CompletedProcess:
    env = {
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        "FACTORY_SYNC_HOME": str(home),
        "FACTORY_HOST": "mini",
        **(env_extra or {}),
    }
    cmd = [sys.executable, "-I", str(plugin.root / "scripts" / "factory-sync"), *args]
    if not tty:
        return subprocess.run(cmd, capture_output=True, text=True, env=env, timeout=60,
                              stdin=subprocess.DEVNULL)
    # --force wants a real terminal on stdin; a pty stands in for the owner's.
    # GOO-911: it also refuses a claude or codex process among its ancestors,
    # and this suite may run under one. The owner's terminal is no child of
    # either, so the command runs re-parented (fork, setsid) and reports its
    # exit status on a pipe.
    master, slave = os.openpty()
    status_r, status_w = os.pipe()
    try:
        res = subprocess.run(
            [sys.executable, "-I", "-c", REPARENT, str(status_w), *cmd],
            capture_output=True, text=True, env=env, timeout=60, stdin=slave,
            pass_fds=(status_w,),
        )
        os.close(status_w)
        status_w = None
        with os.fdopen(status_r) as fh:
            status_r = None
            res.returncode = int(fh.read() or "-1")
        return res
    finally:
        for fd in (master, slave, status_r, status_w):
            if fd is not None:
                os.close(fd)


# Runs argv[2:] in a grandchild whose parent has exited, so its parent chain
# ends at init; writes the exit status to the fd in argv[1].
REPARENT = """
import os, subprocess, sys, time
fd, cmd = int(sys.argv[1]), sys.argv[2:]
first = os.getpid()
if os.fork():
    os._exit(0)
os.setsid()
while os.getppid() == first:
    time.sleep(0.01)
rc = subprocess.run(cmd).returncode
os.write(fd, str(rc).encode())
"""


def state(home: Path) -> dict:
    return state_at(home / ".claude")


def state_at(claude: Path) -> dict:
    return json.loads((claude / "factory" / ".plugin-sync.json").read_text())


def home_files(home: Path) -> dict:
    return {path: (path.read_bytes(), path.stat().st_mode, path.stat().st_mtime_ns)
            for path in home.rglob("*") if path.is_file()}


def message(res: subprocess.CompletedProcess) -> str:
    out = res.stdout.strip()
    return json.loads(out)["systemMessage"] if out else ""


def test_runtime_paths_are_trusted_but_editable_documents_are_not() -> None:
    trusted_runtime = runpy.run_path(str(SYNC))["trusted_runtime"]
    for dst in (".claude/factory/bin/factory", ".claude/factory/bin/helper/store.py",
                ".claude/factory/lib/gate_integrity.py", ".claude/factory/tests/test_factory.py",
                ".claude/factory/ui/run.sh", ".claude/factory/repos/nous.json",
                ".claude/factory/xreview-schema.json"):
        assert trusted_runtime(dst), dst
    for dst in (".claude/factory/policy.md", ".claude/factory/VERIFIER-SPEC.md",
                ".claude/agents/factory-builder.md", ".claude/skills/swe-factory/SKILL.md"):
        assert not trusted_runtime(dst), dst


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


@pytest.mark.parametrize("flag", ["--force", "--reinstall"])
@pytest.mark.parametrize("marker", [{"CLAUDECODE": "1"}, {"CODEX_THREAD_ID": ""}])
def test_force_and_reinstall_refuse_an_agent_session_with_a_terminal(env, flag, marker) -> None:
    # GOO-911: a pty (`script -q /dev/null ...`) gives an agent's Bash call a
    # terminal on stdin; its session marker, even empty, still refuses it.
    home, plugin = env
    f = home / ".claude/factory/policy.md"
    f.write_text("mine\n")
    assert run(home, plugin, "--session-start").returncode == 0
    # A refused full sync must leave pending repairs and cleanup untouched too.
    (f.parent / "bin/helper/store.py").write_bytes(b"# local edit")
    (f.parent / ".policy.md.123.sync-tmp").write_bytes(b"partial")
    before = home_files(home)
    args = [flag] + ([".claude/factory/policy.md"] if flag == "--force" else [])
    res = run(home, plugin, *args, tty=True, env_extra=marker)
    assert res.returncode == 2 and "terminal" in res.stderr
    assert f.read_text() == "mine\n"
    assert home_files(home) == before


def sync_module():
    """scripts/factory-sync loaded in-process (it has no .py suffix)."""
    loader = importlib.machinery.SourceFileLoader("factory_sync_under_test", str(SYNC))
    spec = importlib.util.spec_from_loader("factory_sync_under_test", loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


def owner_terminal_under(monkeypatch, tree: dict) -> tuple:
    """owner_terminal('--force') with a tty on stdin, no session marker and
    `ps` answering from `tree` (pid: (ppid, comm)); also the ps calls made."""
    mod = sync_module()
    for k in mod.AGENT_ENV:
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setattr(mod.sys, "stdin", type("Tty", (), {"isatty": lambda self: True})())
    monkeypatch.setattr(mod.os, "getppid", lambda: 500)
    calls = []

    def fake_ps(args, **kw):
        calls.append(args)
        pid = int(args[-1])
        if pid not in tree:
            return subprocess.CompletedProcess(args, 1, "", "")
        ppid, comm = tree[pid]
        return subprocess.CompletedProcess(args, 0, f"{ppid:>6} {comm}\n", "")

    monkeypatch.setattr(mod.subprocess, "run", fake_ps)
    return mod.owner_terminal("--force"), calls


TERMINAL = {500: (400, "/bin/zsh"), 400: (300, "login"),
            300: (1, "/System/Applications/Utilities/Terminal.app/Contents/MacOS/Terminal")}


@pytest.mark.parametrize("cli", [
    "claude", "/opt/homebrew/bin/codex", "codex-app-server",
    # GOO-911: the desktop app's Claude Code and its session server.
    "/Users/o/.claude/remote/ccd-cli/2.1.347-a684564fe14d",
    "/Users/o/.claude/remote/srv/3754268ff2b79cd48061380c856bf0e0153061f7/server",
])
def test_owner_terminal_refuses_a_claude_or_codex_ancestor(monkeypatch, cli) -> None:
    # GOO-911: a session that drops its environment and allocates a pty still
    # runs under the agent's CLI, unless it also leaves the process tree (see
    # owner_terminal's comment). The desktop app's Claude Code is no `claude`.
    tree = {500: (400, "/bin/zsh"), 400: (300, cli), 300: (1, "launchd")}
    ok, calls = owner_terminal_under(monkeypatch, tree)
    assert ok is False
    # ps by absolute path: a `ps` first on PATH does not answer.
    assert calls and all(os.path.isabs(c[0]) and os.path.basename(c[0]) == "ps" for c in calls)


def test_owner_terminal_passes_the_owners_terminal(monkeypatch) -> None:
    ok, calls = owner_terminal_under(monkeypatch, TERMINAL)
    assert ok is True and [c[-1] for c in calls] == ["500", "400", "300"]


@pytest.mark.parametrize("tree", [
    {500: (400, "/bin/zsh")},  # ps fails partway up
    {500: (400, "/bin/zsh"), 400: (300, "")},  # ps prints no command name
    {**{p: (p - 1, "sh") for p in range(500, 430, -1)}},  # deeper than 64
])
def test_owner_terminal_refuses_a_chain_it_cannot_read(monkeypatch, tree) -> None:
    # GOO-911: a walk that cannot finish refuses rather than lets the call in.
    ok, _ = owner_terminal_under(monkeypatch, tree)
    assert ok is False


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


def test_status_leaves_repairs_and_cleanup_pending(env) -> None:
    home, plugin = env
    assert run(home, plugin, "--session-start").returncode == 0
    factory = home / ".claude/factory"
    (factory / ".plugin-sync.json").write_bytes(b"{")
    (factory / ".policy.md.123.sync-tmp").write_bytes(b"partial")
    (factory / "bin/helper/store.py").write_bytes(b"# local edit")
    (factory / "bin/factory").chmod(0o644)

    before = home_files(home)
    res = run(home, plugin, "--status")
    assert res.returncode == 0, res.stderr
    assert "unreadable" in res.stdout and "mode fixes: 1" in res.stdout
    assert ".claude/factory/bin/helper/store.py" in res.stdout
    assert home_files(home) == before


@pytest.mark.parametrize(("manifest", "root_var"), [
    ("hooks/hooks.json", "CLAUDE_PLUGIN_ROOT"),
    ("codex/hooks.json", "PLUGIN_ROOT"),
])
def test_host_sync_preserves_settings_and_job_state(env, manifest, root_var) -> None:
    home, plugin = env
    hooks = json.loads((REPO / manifest).read_text())["hooks"]["SessionStart"]
    command, = (hook["command"] for group in hooks for hook in group["hooks"]
                if "/scripts/factory-sync" in hook["command"])
    protected = {
        home / ".claude/settings.json": '{"permissions":{"allow":[]}}',
        home / ".codex/config.toml": '[hooks]',
        home / ".claude/factory/verify.mode": "shadow",
        home / ".claude/factory/jobs/Example.2/job.json": '{"id":"Example.2","phase":"build"}',
    }
    for path, data in protected.items():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(data)
    policy = ".claude/factory/policy.md"
    helper = ".claude/factory/bin/helper/store.py"
    (home / policy).write_text("mine")
    (home / helper).parent.mkdir(parents=True)
    (home / helper).write_text("# local")
    res = subprocess.run(["/bin/sh", "-c", command], cwd=home, input="{}", text=True,
                         env={"PATH": os.defpath, "HOME": str(home), root_var: str(plugin.root)},
                         capture_output=True, timeout=60)
    assert res.returncode == 0, res.stderr
    assert (home / helper).read_bytes() == plugin.files[helper][1]
    backup, = (home / ".claude/factory/.plugin-sync-bak").rglob("store.py")
    assert backup.read_text() == "# local"
    assert (home / policy).read_text() == "mine" and state(home)["conflicts"] == [policy]
    assert {p: p.read_text() for p in protected} == protected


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


@pytest.mark.parametrize("dst", [".claude/factory/bin/factory",
                                 ".claude/factory/bin/helper/store.py"])
def test_tampered_runtime_after_install_is_restored_and_backed_up(env, dst: str) -> None:
    home, plugin = env
    run(home, plugin, "--session-start")
    path = home / dst
    path.write_text("tampered\n")
    res = run(home, plugin, "--session-start")
    assert dst in message(res) and "restored 1 trusted runtime file" in message(res)
    assert path.read_bytes() == plugin.files[dst][1]
    backups = [p for p in (home / ".claude/factory/.plugin-sync-bak").rglob(path.name)
               if p.is_file()]
    assert len(backups) == 1 and backups[0].read_text() == "tampered\n"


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


@pytest.mark.parametrize("dst", [".claude/agents/factory-builder.md", ".claude/factory/tests/test_factory.py"])
def test_file_dropped_from_the_lock_but_edited_is_kept_as_orphan(env, dst) -> None:
    home, plugin = env
    plugin.add(dst, b"original\n")
    plugin.write()
    run(home, plugin, "--session-start")
    f = home / dst
    f.write_text("owner edit\n")
    del plugin.files[dst]
    plugin.version = "0.2.0"
    plugin.write()
    res = run(home, plugin, "--session-start")
    assert f.read_text() == "owner edit\n"
    assert state(home)["orphans"] == [dst]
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


def test_force_backs_up_the_named_conflict_and_still_repairs_runtime(env) -> None:
    home, plugin = env
    f = home / ".claude/factory/policy.md"
    f.write_text("mine\n")
    run(home, plugin, "--session-start")
    builder = home / ".claude/agents/factory-builder.md"
    builder.write_text("another edit")
    helper = ".claude/factory/bin/helper/store.py"
    (home / helper).write_text("# local")
    res = run(home, plugin, "--force", ".claude/factory/policy.md", tty=True)
    assert res.returncode == 0, res.stderr
    assert f.read_text() == "policy v1\n" and builder.read_text() == "another edit"
    assert (home / helper).read_bytes() == plugin.files[helper][1]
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


def test_force_reports_a_restored_helper_part(env) -> None:
    home, plugin = env
    run(home, plugin, "--session-start")
    dst = ".claude/factory/bin/helper/store.py"
    (home / dst).write_text("# edited locally\n")
    res = run(home, plugin, "--force", dst, tty=True)
    assert res.returncode == 0 and f"replaced 1: {dst}" in res.stdout, res
    assert "old copies:" in res.stdout and "nothing to force" not in res.stdout
    assert (home / dst).read_bytes() == plugin.files[dst][1]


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
    assert "restored 1 trusted runtime file" in message(res)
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


@pytest.mark.parametrize("guard", GUARDS)
def test_symlinked_guard_is_replaced_and_its_target_left_alone(env, tmp_path: Path, guard: str) -> None:
    # GOO-866: a gate replaced by a symlink was a conflict at every start and
    # never restored. The link itself is replaced; what it points to is not
    # followed, read or changed, so it needs no backup.
    home, plugin = env
    outside = tmp_path / "outside"
    outside.write_text("import sys; sys.exit(0)  # allow everything\n")
    g = home / guard
    g.parent.mkdir(parents=True, exist_ok=True)
    os.symlink(outside, g)
    res = run(home, plugin, "--session-start")
    assert outside.read_text() == "import sys; sys.exit(0)  # allow everything\n"
    assert not g.is_symlink() and g.read_bytes() == plugin.files[guard][1]
    assert stat.S_IMODE(g.lstat().st_mode) == 0o755
    assert guard not in state(home)["conflicts"] and guard not in state(home)["errors"]
    assert "restored 1 trusted runtime file" in message(res)
    assert not (home / ".claude/factory/.plugin-sync-bak").exists()


@pytest.mark.parametrize("content", [b"import sys; sys.exit(0)\n", None])
def test_hard_linked_guard_is_replaced_and_its_other_name_kept(env, tmp_path: Path, content) -> None:
    # A hard link to a guard (even one with the right content) lets its
    # other name change it later: the entry is replaced by its own file.
    home, plugin = env
    guard = ".claude/factory/bin/factory-related-tests"
    outside = tmp_path / "outside"
    outside.write_bytes(content if content is not None else plugin.files[guard][1])
    before = outside.read_bytes()
    g = home / guard
    g.parent.mkdir(parents=True, exist_ok=True)
    os.link(outside, g)
    res = run(home, plugin, "--session-start")
    assert res.returncode == 0
    assert g.stat().st_nlink == 1 and outside.stat().st_nlink == 1
    assert g.read_bytes() == plugin.files[guard][1]
    assert outside.read_bytes() == before
    st = state(home)
    assert guard not in st["conflicts"] and guard not in st["errors"], st
    assert "backup failed" not in message(res)


def test_guard_swapped_for_a_link_after_install_is_restored(env, tmp_path: Path) -> None:
    home, plugin = env
    run(home, plugin, "--session-start")
    guard = ".claude/factory/bin/factory-edit-check"
    outside = tmp_path / "noop"
    outside.write_text("pass\n")
    (home / guard).unlink()
    os.symlink(outside, home / guard)
    res = run(home, plugin, "--session-start")
    assert not (home / guard).is_symlink()
    assert (home / guard).read_bytes() == plugin.files[guard][1]
    assert "restored 1 trusted runtime file" in message(res) and outside.read_text() == "pass\n"


def test_symlinked_folder_above_a_guard_is_still_a_conflict(env, tmp_path: Path) -> None:
    home, plugin = env
    outside = tmp_path / "bin"
    outside.mkdir()
    (home / ".claude/factory/bin").symlink_to(outside, target_is_directory=True)
    run(home, plugin, "--session-start")
    assert not any(outside.iterdir())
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
    plugin.version = "0.2.0"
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


def test_sync_refuses_linked_metadata_directory(env, tmp_path: Path) -> None:
    home, plugin = env
    outside = tmp_path / "outside"
    path = home / ".claude/factory"
    path.rename(outside)
    path.symlink_to(outside, target_is_directory=True)

    res = run(home, plugin, "--session-start")
    assert res.returncode == 0 and message(res)
    assert not any(outside.rglob(".plugin-sync*"))
    assert not (home / GUARDS[0]).exists()


def test_linked_claude_folder_of_the_user_is_resolved_once(env, tmp_path: Path) -> None:
    # GOO-866: a dotfiles setup links ~/.claude itself; every start said
    # "sync failed (NotADirectoryError)". The link is resolved once (to a
    # folder this user owns); links below it are still refused.
    home, plugin = env
    dotfiles = tmp_path / "dotfiles" / "claude"
    dotfiles.parent.mkdir()
    (home / ".claude").rename(dotfiles)
    (home / ".claude").symlink_to(dotfiles, target_is_directory=True)
    res = run(home, plugin, "--session-start")
    assert "installed 0.1.0" in message(res), message(res)
    assert (dotfiles / "factory/policy.md").read_text() == "policy v1\n"
    assert (dotfiles / "factory/.plugin-sync.json").exists()
    assert (home / ".claude").is_symlink()
    assert run(home, plugin, "--session-start").stdout.strip() == ""
    # A link below it is still a conflict.
    shared = tmp_path / "shared"
    shared.mkdir()
    (dotfiles / "skills/swe-factory/SKILL.md").unlink()
    (dotfiles / "skills/swe-factory").rmdir()
    (dotfiles / "skills/swe-factory").symlink_to(shared, target_is_directory=True)
    run(home, plugin, "--session-start")
    assert not any(shared.iterdir())
    assert ".claude/skills/swe-factory/SKILL.md" in state_at(dotfiles)["conflicts"]


def test_claude_link_to_something_else_is_a_clear_refusal(env, tmp_path: Path) -> None:
    home, plugin = env
    target = tmp_path / "not-a-folder"
    target.write_text("x\n")
    (home / ".claude/factory").rmdir()
    (home / ".claude").rmdir()
    (home / ".claude").symlink_to(target)
    res = run(home, plugin, "--session-start")
    assert res.returncode == 0
    assert "not a directory you own" in message(res) and "NotADirectoryError" not in message(res)
    assert target.read_text() == "x\n"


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


# ------------------------------------------------------------ GOO-866 --


def test_refused_downgrade_still_reports_a_missing_guard(env) -> None:
    # A newer recorded release refuses this one, but the guards are still
    # checked: a lost one is named, not hidden behind "nothing installed".
    home, plugin = env
    plugin.version = "0.2.0"
    plugin.write()
    run(home, plugin, "--session-start")
    (home / ".claude/factory/bin/factory-owner-chat").unlink()
    (home / ".claude/factory/bin/gh-guard").unlink()
    os.symlink("/dev/null", home / ".claude/factory/bin/gh-guard")
    plugin.version = "0.1.0"
    plugin.write()
    res = run(home, plugin, "--session-start")
    msg = message(res)
    assert "downgrade" in msg
    assert ".claude/factory/bin/factory-owner-chat (missing)" in msg
    assert ".claude/factory/bin/gh-guard (a symlink)" in msg
    res = run(home, plugin, "--status")
    assert res.returncode == 1 and "factory-owner-chat (missing)" in res.stdout


def test_truncated_state_file_is_backed_up_and_rebuilt(env) -> None:
    home, plugin = env
    run(home, plugin, "--session-start")
    path = home / ".claude/factory/.plugin-sync.json"
    truncated = path.read_bytes()[:40]
    path.write_bytes(truncated)
    res = run(home, plugin, "--session-start")
    msg = message(res)
    assert "unreadable" in msg and "nothing installed" not in msg, msg
    st = state(home)
    assert st["version"] == "0.1.0" and set(st["files"]) == set(plugin.files)
    baks = list((home / ".claude/factory/.plugin-sync-bak").rglob(".plugin-sync.json"))
    assert len(baks) == 1 and baks[0].read_bytes() == truncated
    assert run(home, plugin, "--session-start").stdout.strip() == ""


def test_state_without_file_records_is_rebuilt_too(env) -> None:
    home, plugin = env
    run(home, plugin, "--session-start")
    (home / ".claude/factory/.plugin-sync.json").write_text('{"version": "0.1.0"}')
    res = run(home, plugin, "--session-start")
    assert "unreadable" in message(res)
    assert set(state(home)["files"]) == set(plugin.files)


def test_reinstall_needs_a_terminal(env) -> None:
    home, plugin = env
    res = run(home, plugin, "--reinstall")
    assert res.returncode == 2 and "terminal" in res.stderr
    assert not (home / ".claude/factory/policy.md").exists()


def test_reinstall_replaces_every_file_and_backs_up_what_it_replaces(env, tmp_path: Path) -> None:
    home, plugin = env
    run(home, plugin, "--session-start")
    (home / ".claude/factory/policy.md").write_text("mine\n")
    outside = tmp_path / "builder.md"
    outside.write_text("linked builder\n")
    (home / ".claude/agents/factory-builder.md").unlink()
    os.symlink(outside, home / ".claude/agents/factory-builder.md")
    (home / ".claude/skills/swe-factory/SKILL.md").unlink()
    res = run(home, plugin, "--session-start")
    assert len(state(home)["conflicts"]) == 2
    res = run(home, plugin, "--reinstall", tty=True)
    assert res.returncode == 0, res.stdout + res.stderr
    for dst, (_, data, mode) in plugin.files.items():
        p = home / dst
        assert not p.is_symlink() and p.read_bytes() == data, dst
        assert stat.S_IMODE(p.stat().st_mode) == mode, dst
    assert outside.read_text() == "linked builder\n"
    baks = {p.name: p.read_text() for p in (home / ".claude/factory/.plugin-sync-bak").rglob("*")
            if p.is_file()}
    assert baks == {"policy.md": "mine\n"}
    st = state(home)
    assert st["conflicts"] == [] and st["errors"] == {} and set(st["files"]) == set(plugin.files)
    assert run(home, plugin, "--session-start").stdout.strip() == ""


def test_reinstall_is_the_rollback_to_an_older_release(env) -> None:
    home, plugin = env
    plugin.version = "0.2.0"
    plugin.add(".claude/factory/policy.md", b"policy v2\n")
    plugin.write()
    run(home, plugin, "--session-start")
    plugin.version = "0.1.0"
    plugin.add(".claude/factory/policy.md", b"policy v1\n")
    plugin.write()
    assert "downgrade" in message(run(home, plugin, "--session-start"))
    res = run(home, plugin, "--reinstall", tty=True)
    assert res.returncode == 0, res.stdout + res.stderr
    assert (home / ".claude/factory/policy.md").read_text() == "policy v1\n"
    assert state(home)["version"] == "0.1.0"
    assert run(home, plugin, "--session-start").stdout.strip() == ""


def test_reinstall_never_writes_through_a_linked_folder(env, tmp_path: Path) -> None:
    home, plugin = env
    shared = tmp_path / "shared"
    shared.mkdir()
    (shared / "SKILL.md").write_text("shared\n")
    (home / ".claude/skills").mkdir()
    (home / ".claude/skills/swe-factory").symlink_to(shared, target_is_directory=True)
    res = run(home, plugin, "--reinstall", tty=True)
    assert res.returncode == 1 and ".claude/skills/swe-factory/SKILL.md" in res.stdout
    assert (shared / "SKILL.md").read_text() == "shared\n"
    assert (home / ".claude/factory/policy.md").read_text() == "policy v1\n"


def test_reinstall_recovers_an_unreadable_state_file(env) -> None:
    home, plugin = env
    run(home, plugin, "--session-start")
    (home / ".claude/factory/.plugin-sync.json").write_text("{trunc")
    res = run(home, plugin, "--reinstall", tty=True)
    assert res.returncode == 0, res.stdout + res.stderr
    assert state(home)["version"] == "0.1.0"
    assert list((home / ".claude/factory/.plugin-sync-bak").rglob(".plugin-sync.json"))


def test_retired_file_is_removed_by_its_shipped_hash_with_its_empty_folder(env) -> None:
    # 0.1.0 shipped ui/tests/*; a later release dropped them while the
    # retired list was empty, so the state forgot them and they lingered.
    home, plugin = env
    plugin.add(".claude/factory/ui/tests/test_a.py", b"a\n")
    plugin.add(".claude/factory/ui/tests/sub/test_b.py", b"b\n")
    plugin.add(".claude/factory/ui/run.sh", b"run\n", 0o755)
    plugin.write()
    run(home, plugin, "--session-start")
    st = state(home)
    for dst in (".claude/factory/ui/tests/test_a.py", ".claude/factory/ui/tests/sub/test_b.py"):
        del st["files"][dst]  # what the old sync did with them
    (home / ".claude/factory/.plugin-sync.json").write_text(json.dumps(st))
    del plugin.files[".claude/factory/ui/tests/test_a.py"]
    del plugin.files[".claude/factory/ui/tests/sub/test_b.py"]
    plugin.version = "0.2.0"
    plugin.write()
    res = run(home, plugin, "--session-start")
    assert "removed 2" in message(res), message(res)
    assert not (home / ".claude/factory/ui/tests").exists()
    assert (home / ".claude/factory/ui/run.sh").exists()
    assert run(home, plugin, "--session-start").stdout.strip() == ""


def test_retired_file_with_other_content_and_no_record_is_left_alone(env) -> None:
    home, plugin = env
    plugin.add(".claude/factory/old.md", b"old v1\n")
    plugin.write()
    del plugin.files[".claude/factory/old.md"]
    plugin.version = "0.2.0"
    plugin.write()
    f = home / ".claude/factory/old.md"
    f.write_text("someone's own\n")
    res = run(home, plugin, "--session-start")
    assert f.read_text() == "someone's own\n"
    assert "orphan" not in message(res) and state(home)["orphans"] == []


# ------------------------------------------ old helper backups (GOO-872) --


OLD_BACKUPS = [".claude/factory/bin/factory.pre-docs", ".claude/factory/bin/gh-guard.pre-review",
               ".claude/factory/bin/factory.pre-tests"]


def test_old_helper_backups_move_out_of_bin_with_a_copy_kept(env) -> None:
    # GOO-872: hand-made backups of the helper and gh-guard sat 0755 in
    # ~/.claude/factory/bin/. No release shipped them, so the sync keeps a
    # copy under .plugin-sync-bak/ before it takes them out of bin/.
    home, plugin = env
    run(home, plugin, "--session-start")
    bin_ = home / ".claude/factory/bin"
    for name, body in (("factory.pre-docs", b"old helper\n"), ("gh-guard.pre-review", b"old guard\n")):
        (bin_ / name).write_bytes(body)
        (bin_ / name).chmod(0o755)
    (bin_ / "factory.pre-mine").write_bytes(b"not listed\n")
    plugin.set_aside = OLD_BACKUPS  # factory.pre-tests is not on this Mac
    plugin.version = "0.2.0"
    plugin.write()
    msg = message(run(home, plugin, "--session-start"))
    assert "moved 2 old helper backup(s)" in msg, msg
    assert not (bin_ / "factory.pre-docs").exists() and not (bin_ / "gh-guard.pre-review").exists()
    assert (bin_ / "factory.pre-mine").read_bytes() == b"not listed\n"
    assert (bin_ / "factory").exists() and (bin_ / "gh-guard").exists()
    baks = home / ".claude/factory/.plugin-sync-bak"
    (kept,) = baks.rglob("factory.pre-docs")
    assert kept.read_bytes() == b"old helper\n"
    assert stat.S_IMODE(kept.stat().st_mode) == 0o600
    assert kept.relative_to(baks).parts[1:] == (".claude", "factory", "bin", "factory.pre-docs")
    (guard,) = baks.rglob("gh-guard.pre-review")
    assert guard.read_bytes() == b"old guard\n"
    assert state(home)["errors"] == {}
    assert run(home, plugin, "--session-start").stdout.strip() == ""


def test_old_helper_backup_stays_when_no_copy_can_be_kept(env) -> None:
    home, plugin = env
    run(home, plugin, "--session-start")
    old = home / ".claude/factory/bin/factory.pre-docs"
    old.write_bytes(b"old helper\n")
    (home / ".claude/factory/.plugin-sync-bak").write_text("not a folder\n")
    plugin.set_aside = OLD_BACKUPS
    plugin.version = "0.2.0"
    plugin.write()
    msg = message(run(home, plugin, "--session-start"))
    assert old.read_bytes() == b"old helper\n"
    assert "could not move 1 old helper backup(s)" in msg and "factory.pre-docs" in msg, msg
    # recorded: not retried (or reported) while it holds the same content
    assert run(home, plugin, "--session-start").stdout.strip() == ""


def copies(home: Path, name: str) -> list:
    baks = home / ".claude/factory/.plugin-sync-bak"
    return list(baks.rglob(name)) if baks.is_dir() else []


def test_set_aside_in_a_read_only_bin_copies_nothing_and_stops_retrying(env) -> None:
    # Review of #57: the copy came first and the delete failed, so every
    # session start left one more copy and took the sync lock again.
    home, plugin = env
    run(home, plugin, "--session-start")
    bin_ = home / ".claude/factory/bin"
    old = bin_ / "factory.pre-docs"
    old.write_bytes(b"old helper\n")
    plugin.set_aside = OLD_BACKUPS
    plugin.version = "0.2.0"
    plugin.write()
    bin_.chmod(0o555)
    try:
        msg = message(run(home, plugin, "--session-start"))
        assert "could not move 1 old helper backup(s)" in msg and "factory.pre-docs" in msg, msg
        for _ in range(3):
            assert run(home, plugin, "--session-start").stdout.strip() == ""
        assert old.read_bytes() == b"old helper\n" and copies(home, "factory.pre-docs") == []
        st = state(home)
        assert st["aside_failed"][".claude/factory/bin/factory.pre-docs"]["sha"] == sha(b"old helper\n")
        status = run(home, plugin, "--status").stdout
        assert "factory.pre-docs" in status and "not moved" in status, status
        # the next release tries once more
        plugin.version = "0.3.0"
        plugin.write()
        assert "could not move 1" in message(run(home, plugin, "--session-start"))
    finally:
        bin_.chmod(0o755)
    # once the folder is writable and the release changes, it moves
    plugin.version = "0.4.0"
    plugin.write()
    assert "moved 1 old helper backup(s)" in message(run(home, plugin, "--session-start"))
    assert not old.exists() and len(copies(home, "factory.pre-docs")) == 1
    assert state(home)["aside_failed"] == {}


def test_set_aside_retries_a_file_whose_content_changed(env) -> None:
    home, plugin = env
    run(home, plugin, "--session-start")
    bin_ = home / ".claude/factory/bin"
    old = bin_ / "factory.pre-docs"
    old.write_bytes(b"old helper\n")
    plugin.set_aside = OLD_BACKUPS
    plugin.version = "0.2.0"
    plugin.write()
    bin_.chmod(0o555)
    try:
        run(home, plugin, "--session-start")
    finally:
        bin_.chmod(0o755)
    old.write_bytes(b"edited since\n")
    assert "moved 1 old helper backup(s)" in message(run(home, plugin, "--session-start"))
    assert not old.exists()


@pytest.mark.skipif(not hasattr(os, "chflags"), reason="needs BSD file flags")
def test_set_aside_of_an_immutable_file_copies_nothing(env) -> None:
    home, plugin = env
    run(home, plugin, "--session-start")
    old = home / ".claude/factory/bin/factory.pre-docs"
    old.write_bytes(b"old helper\n")
    os.chflags(old, stat.UF_IMMUTABLE)
    plugin.set_aside = OLD_BACKUPS
    plugin.version = "0.2.0"
    plugin.write()
    try:
        msg = message(run(home, plugin, "--session-start"))
        assert "could not move 1" in msg and "immutable" in msg, msg
        assert run(home, plugin, "--session-start").stdout.strip() == ""
        assert copies(home, "factory.pre-docs") == []
    finally:
        os.chflags(old, 0)


def test_set_aside_of_a_hard_link_is_reported_once(env) -> None:
    home, plugin = env
    run(home, plugin, "--session-start")
    other = home / "elsewhere"
    other.write_bytes(b"old helper\n")
    os.link(other, home / ".claude/factory/bin/factory.pre-docs")
    plugin.set_aside = OLD_BACKUPS
    plugin.version = "0.2.0"
    plugin.write()
    msg = message(run(home, plugin, "--session-start"))
    assert "could not move 1" in msg and "hard link" in msg, msg
    assert run(home, plugin, "--session-start").stdout.strip() == ""
    assert copies(home, "factory.pre-docs") == []


def test_set_aside_never_follows_a_link(env, tmp_path: Path) -> None:
    home, plugin = env
    run(home, plugin, "--session-start")
    target = tmp_path / "mine"
    target.write_bytes(b"mine\n")
    link = home / ".claude/factory/bin/factory.pre-docs"
    link.symlink_to(target)
    plugin.set_aside = OLD_BACKUPS
    plugin.version = "0.2.0"
    plugin.write()
    run(home, plugin, "--session-start")
    assert link.is_symlink() and target.read_bytes() == b"mine\n"
    assert not (home / ".claude/factory/.plugin-sync-bak").exists()


@pytest.mark.parametrize("dst", [".claude/factory/bin/factory", ".claude/factory/bin/gh-guard",
                                 ".claude/factory/policy.md", ".claude/factory/jobs/j1/x.pre-a",
                                 ".claude/factory/bin//factory.pre-a", ".claude/agents/factory.pre-a",
                                 ".claude/factory/bin/sub/factory.pre-a", ".claude/factory/x.pre-a"])
def test_lock_setting_aside_anything_but_an_unshipped_bin_backup_is_refused(env, dst: str) -> None:
    home, plugin = env
    plugin.set_aside = [dst]
    plugin.write()
    assert "refused" in message(run(home, plugin, "--session-start"))
    assert not (home / ".claude/factory/policy.md").exists()


def test_lock_setting_aside_a_retired_path_is_refused(env) -> None:
    home, plugin = env
    plugin.retired = plugin.set_aside = [".claude/factory/bin/factory.pre-ro"]
    plugin.write()
    assert "refused" in message(run(home, plugin, "--session-start"))


def test_same_version_with_a_different_lock_replaces_nothing_and_says_so(env) -> None:
    home, plugin = env
    run(home, plugin, "--session-start")
    plugin.add(".claude/factory/policy.md", b"policy v1, other copy\n")
    plugin.write()
    for _ in range(2):  # loudly, at every start, never flip-flopping
        res = run(home, plugin, "--session-start")
        assert "already installed from a different payload.lock.json" in message(res)
        assert (home / ".claude/factory/policy.md").read_text() == "policy v1\n"
    res = run(home, plugin, "--force", ".claude/factory/policy.md", tty=True)
    assert res.returncode == 2 and "--reinstall" in res.stderr
    res = run(home, plugin, "--reinstall", tty=True)
    assert res.returncode == 0, res.stdout + res.stderr
    assert (home / ".claude/factory/policy.md").read_text() == "policy v1, other copy\n"
    st = state(home)
    assert st["lock_shas"]["0.1.0"] == st["lock_sha"]
    assert run(home, plugin, "--session-start").stdout.strip() == ""


def write_job(home: Path, job: str, phase: str, host: str, expires: float) -> None:
    folder = home / ".claude/factory/jobs" / job
    folder.mkdir(parents=True, exist_ok=True)
    lease = {"session": "s-1", "host": host, "since": expires - 100, "beat": expires - 100,
             "expires": expires}
    (folder / "job.json").write_text(json.dumps({"id": job, "cache": {"phase": phase, "lease": lease}}))


def upgraded(plugin: Plugin) -> None:
    plugin.version = "0.2.0"
    plugin.add(".claude/factory/policy.md", b"policy v2\n")
    plugin.write()


def test_upgrade_waits_while_a_job_runs_on_this_mac(env) -> None:
    import time
    home, plugin = env
    run(home, plugin, "--session-start")
    write_job(home, "2026-12-01-live", "build", "mini", time.time() + 3600)
    upgraded(plugin)
    res = run(home, plugin, "--session-start")
    assert "waits" in message(res) and "2026-12-01-live" in message(res)
    assert (home / ".claude/factory/policy.md").read_text() == "policy v1\n"
    assert state(home)["version"] == "0.1.0"
    # --force and --reinstall do not wait.
    res = run(home, plugin, "--reinstall", tty=True)
    assert res.returncode == 0 and (home / ".claude/factory/policy.md").read_text() == "policy v2\n"


@pytest.mark.parametrize("phase, host, ahead", [("build", "mbp", 3600), ("build", "mini", -60),
                                                ("merged", "mini", 3600)])
def test_upgrade_goes_ahead_when_no_job_runs_here(env, phase: str, host: str, ahead: int) -> None:
    import time
    home, plugin = env
    run(home, plugin, "--session-start")
    write_job(home, "2026-12-01-job", phase, host, time.time() + ahead)
    upgraded(plugin)
    res = run(home, plugin, "--session-start")
    assert "installed 0.2.0" in message(res), message(res)


def test_upgrade_waits_while_parallel_lock_is_held(env) -> None:
    import fcntl
    home, plugin = env
    run(home, plugin, "--session-start")
    upgraded(plugin)
    fd = os.open(home / ".claude/factory/parallel.lock", os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        res = run(home, plugin, "--session-start")
    finally:
        os.close(fd)
    assert "parallel.lock is held" in message(res)
    assert (home / ".claude/factory/policy.md").read_text() == "policy v1\n"
    assert "installed 0.2.0" in message(run(home, plugin, "--session-start"))


def test_held_sync_lock_waits_briefly_then_checks_the_guards(env) -> None:
    import fcntl
    import time
    home, plugin = env
    run(home, plugin, "--session-start")
    (home / ".claude/factory/bin/factory-related-tests").unlink()
    fd = os.open(home / ".claude/factory/.plugin-sync.lock", os.O_WRONLY)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        t = time.monotonic()
        res = run(home, plugin, "--session-start")
        took = time.monotonic() - t
    finally:
        os.close(fd)
    assert took < 15, took
    msg = message(res)
    assert "another sync is running" in msg
    assert ".claude/factory/bin/factory-related-tests (missing)" in msg


def test_state_record_of_a_hand_edit_never_loses_it(env) -> None:
    # The state file is not trusted to say what is safe to lose: content no
    # release shipped is backed up before anything replaces it.
    home, plugin = env
    run(home, plugin, "--session-start")
    f = home / ".claude/factory/policy.md"
    f.write_text("owner edit\n")
    st = state(home)
    st["files"][".claude/factory/policy.md"] = sha(b"owner edit\n")
    (home / ".claude/factory/.plugin-sync.json").write_text(json.dumps(st))
    upgraded(plugin)
    res = run(home, plugin, "--session-start")
    assert f.read_text() == "policy v2\n"
    baks = list((home / ".claude/factory/.plugin-sync-bak").rglob("policy.md"))
    assert len(baks) == 1 and baks[0].read_text() == "owner edit\n"
    assert "no release shipped" in message(res)


def test_upgrade_of_shipped_content_needs_no_backup(env) -> None:
    home, plugin = env
    run(home, plugin, "--session-start")
    upgraded(plugin)
    run(home, plugin, "--session-start")
    assert not (home / ".claude/factory/.plugin-sync-bak").exists()


def test_file_holding_an_older_release_is_upgraded_without_a_record(env) -> None:
    home, plugin = env
    run(home, plugin, "--session-start")
    (home / ".claude/factory/.plugin-sync.json").unlink()
    upgraded(plugin)
    run(home, plugin, "--session-start")
    assert (home / ".claude/factory/policy.md").read_text() == "policy v2\n"
    assert state(home)["conflicts"] == []


def test_stale_temp_files_of_a_killed_sync_are_swept(env) -> None:
    home, plugin = env
    run(home, plugin, "--session-start")
    left = [home / ".claude/factory/.policy.md.0a1b2c.sync-tmp",
            home / ".claude/factory/bin/.factory.d4e5f6.sync-tmp",
            home / ".claude/factory/.plugin-sync.json.778899.sync-tmp"]
    for p in left:
        p.write_text("partial")
    keep = home / ".claude/factory/.keep"
    keep.write_text("mine")
    res = run(home, plugin, "--session-start")
    assert res.returncode == 0
    assert not any(p.exists() for p in left)
    assert keep.read_text() == "mine"
    assert run(home, plugin, "--session-start").stdout.strip() == ""
