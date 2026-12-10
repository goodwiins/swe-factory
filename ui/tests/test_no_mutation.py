"""Acceptance criterion 5: the server changes nothing in the factory tree."""

from __future__ import annotations

import _ctypes
import ctypes
import json
import os
import stat
import subprocess
import sys
from pathlib import Path
from typing import Any

from conftest import ALL_ROUTES, PKG_ROOT, Factory, start

WRITE_FLAGS = os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC | os.O_APPEND
# Each write event: the argument positions of a path it changes, each with
# the position of its dir_fd (None: the event carries none). The event holds
# -1 for a call that passed no dir_fd. os.rename stands for os.replace too,
# and os.remove for os.unlink.
WRITE_EVENTS: dict[str, tuple[tuple[int, int | None], ...]] = {
    "os.rename": ((0, 2), (1, 3)),
    "os.replace": ((0, 2), (1, 3)),
    "os.remove": ((0, 1),),
    "os.unlink": ((0, 1),),
    "os.rmdir": ((0, 1),),
    "os.mkdir": ((0, 2),),
    "os.chmod": ((0, 2),),
    "os.chown": ((0, 3),),
    "os.utime": ((0, 3),),
    "os.symlink": ((0, None), (1, 2)),
    "os.link": ((0, 2), (1, 3)),
    "os.truncate": ((0, None),),
    "os.chflags": ((0, None),),
    "os.lchflags": ((0, None),),
    "shutil.copyfile": ((0, None), (1, None)),
    "shutil.copymode": ((0, None), (1, None)),
    "shutil.copystat": ((0, None), (1, None)),
    "shutil.move": ((0, None), (1, None)),
    "shutil.rmtree": ((0, 1),),
}
# libc functions that write, looked up through ctypes (openat and the like
# are reachable no other way from Python).
CTYPES_WRITES = {
    "open", "openat", "creat", "mkdir", "mkdirat", "rename", "renameat", "renameatx_np", "renameat2",
    "unlink", "unlinkat", "rmdir", "symlink", "symlinkat", "link", "linkat", "chmod", "fchmod",
    "fchmodat", "chown", "fchown", "fchownat", "truncate", "ftruncate", "utimes", "futimes",
    "utimensat", "futimens", "write", "pwrite", "writev", "pwritev",
}


def fd_path(fd: int) -> str | None:
    """The path an open descriptor names, or None when there is none."""
    try:
        import fcntl

        getpath = getattr(fcntl, "F_GETPATH", None)
        if getpath is not None:  # macOS
            return os.fsdecode(fcntl.fcntl(fd, getpath, bytes(1024)).rstrip(b"\0"))
        return os.readlink(f"/proc/self/fd/{fd}")  # Linux
    except OSError:
        return None


class Audit:
    """An audit hook stays installed for the life of the process, so it only
    records while `active` is set."""

    active = False
    root = ""
    hits: list[tuple[str, str]] = []

    @classmethod
    def under_root(cls, full: str) -> bool:
        return full == cls.root or full.startswith(cls.root + os.sep)

    @classmethod
    def place(cls, path: Any, dir_fd: Any, open_event: bool = False) -> str | None:
        """The path a write to `path` (relative to `dir_fd`) changes when it
        is under the root, or a description when it cannot be placed; None
        when it is elsewhere."""
        if path is None:
            return None
        if isinstance(path, int):
            # A descriptor: a pipe, socket or terminal is no file in the tree.
            try:
                if not stat.S_ISREG(os.fstat(path).st_mode) and not stat.S_ISDIR(os.fstat(path).st_mode):
                    return None
            except OSError:
                return None
            p = fd_path(path)
            if p is None:
                return f"<descriptor {path}>"
        else:
            p = os.fsdecode(path)
        if not os.path.isabs(p):
            if isinstance(dir_fd, int) and dir_fd >= 0:
                base = fd_path(dir_fd)
                if base is None:
                    return f"<dir_fd {dir_fd}>/{p}"
                p = os.path.join(base, p)
            elif open_event:
                # The open event carries no dir_fd: a relative write may be
                # descriptor-relative, so it cannot be placed.
                return f"<relative>/{p}"
        # The entry itself (a symlink is changed, not its target) and, for a
        # write through it, its target.
        entry = os.path.join(os.path.realpath(os.path.dirname(p) or "."), os.path.basename(p))
        for full in (entry, os.path.realpath(p)):
            if cls.under_root(full):
                return full
        return None

    # Lookups of a libc write function through ctypes, at any time once the
    # hook is installed (the server uses no ctypes at all).
    lookups: list[str] = []

    @classmethod
    def hook(cls, event: str, args: tuple) -> None:
        if event in ("ctypes.dlsym", "ctypes.dlsym/handle"):
            name = args[1] if len(args) > 1 else None
            if isinstance(name, str) and name in CTYPES_WRITES:
                cls.lookups.append(name)
                if cls.active:
                    cls.hits.append((event, name))
            return
        if not cls.active:
            return
        if event == "ctypes.call_function":
            cls.hits.append((event, "a foreign function call"))
        elif event == "open":
            path, mode, flags = args
            writes = (isinstance(mode, str) and any(c in mode for c in "wax+")) or (
                isinstance(flags, int) and flags & WRITE_FLAGS
            )
            hit = cls.place(path, None, open_event=True) if writes else None
            if hit:
                cls.hits.append((event, hit))
        elif event in WRITE_EVENTS:
            for i, fd_i in WRITE_EVENTS[event]:
                if i >= len(args) or not isinstance(args[i], (str, bytes, os.PathLike, int)):
                    continue
                hit = cls.place(args[i], args[fd_i] if fd_i is not None and fd_i < len(args) else None)
                if hit:
                    cls.hits.append((event, hit))


_installed = False


def _install() -> None:
    global _installed
    if not _installed:
        sys.addaudithook(Audit.hook)
        _installed = True


def snapshot(root: Path) -> list[tuple]:
    out = []
    for dirpath, dirnames, filenames in os.walk(root):
        for name in sorted(dirnames + filenames):
            p = os.path.join(dirpath, name)
            st = os.lstat(p)
            out.append((p, st.st_size, st.st_mtime_ns, st.st_ino, st.st_mode))
    return sorted(out)


def test_no_route_changes_the_tree(factory: Factory) -> None:
    _install()
    before = snapshot(factory.root)
    Audit.root = os.path.realpath(factory.root)
    Audit.hits = []
    Audit.active = True
    try:
        for running in start(factory):
            for _ in range(2):
                for path in ALL_ROUTES:
                    assert running.get(path).status == 200, path
                running.get("/api/health?refresh=1")
                running.get("/api/budget?refresh=1")
    finally:
        Audit.active = False
    assert Audit.hits == []
    assert Audit.lookups == []
    assert snapshot(factory.root) == before


# Imports every factory_ui module under an audit hook installed first, so a
# lookup made at import time (a module-level CDLL(None).openat) is seen too.
IMPORT_ALL = """
import importlib, json, pkgutil, sys
names = set(json.loads(sys.argv[1]))
sys.path.insert(0, sys.argv[2])
seen = []
def hook(event, args):
    if event.startswith("ctypes.dlsym") and len(args) > 1 and args[1] in names:
        seen.append(args[1])
    elif event == "ctypes.call_function":
        seen.append("a foreign function call")
sys.addaudithook(hook)
import factory_ui
for m in pkgutil.walk_packages(factory_ui.__path__, "factory_ui."):
    importlib.import_module(m.name)  # __main__ starts nothing on import
print(json.dumps(seen))
"""


def test_no_module_looks_up_a_write_function_when_imported() -> None:
    out = subprocess.run(
        [sys.executable, "-I", "-B", "-c", IMPORT_ALL, json.dumps(sorted(CTYPES_WRITES)), str(PKG_ROOT)],
        cwd=PKG_ROOT,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert out.returncode == 0, out.stderr
    assert json.loads(out.stdout) == []


def test_audit_hook_sees_a_write(factory: Factory) -> None:
    """The hook itself works: a deliberate write under the root is caught."""
    _install()
    Audit.root = os.path.realpath(factory.root)
    Audit.hits = []
    Audit.active = True
    try:
        (factory.root / "canary-write.txt").write_text("x")
        os.remove(factory.root / "canary-write.txt")
    finally:
        Audit.active = False
    assert {e for e, _ in Audit.hits} == {"open", "os.remove"}


def test_audit_hook_sees_descriptor_relative_writes(factory: Factory) -> None:
    """GOO-828: a write relative to a descriptor of a folder under the root
    (dir_fd=, os.open with write flags and dir_fd, openat through ctypes) is
    caught too; reads relative to it, as paths.safe_read does them, are not."""
    _install()
    Audit.root = os.path.realpath(factory.root)
    jobs = os.open(factory.root / "jobs", os.O_RDONLY | os.O_DIRECTORY)
    os.close(os.open("canary", os.O_WRONLY | os.O_CREAT, 0o600, dir_fd=jobs))
    Audit.hits = []
    seen = len(Audit.lookups)
    Audit.active = True
    try:
        os.close(os.open("canary", os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=jobs))
        assert Audit.hits == []  # a read is no hit
        fd = os.open("canary", os.O_WRONLY | os.O_APPEND, dir_fd=jobs)
        os.truncate(fd, 0)
        os.close(fd)
        os.mkdir("canary-dir", dir_fd=jobs)
        os.rename("canary", "canary-moved", src_dir_fd=jobs, dst_dir_fd=jobs)
        os.symlink("canary-moved", "canary-link", dir_fd=jobs)
        os.chmod("canary-moved", 0o644, dir_fd=jobs)
        os.utime("canary-moved", dir_fd=jobs)
        os.unlink("canary-link", dir_fd=jobs)
        os.unlink("canary-moved", dir_fd=jobs)
        os.rmdir("canary-dir", dir_fd=jobs)
        ctypes.CDLL(None).openat  # noqa: B018 - the lookup is what the hook sees
        # _ctypes.call_function (the event's only source: a call through a
        # looked-up function raises none) is a hit whatever it calls.
        _ctypes.call_function(ctypes.cast(ctypes.CDLL(None).getpid, ctypes.c_void_p).value, ())
    finally:
        Audit.active = False
        os.close(jobs)
    # The lookup is recorded whether or not a route is running; this test's
    # own is taken out so the route test still sees none.
    assert Audit.lookups[seen:] == ["openat"]
    del Audit.lookups[seen:]
    events = {e for e, _ in Audit.hits}
    assert events == {
        "open", "os.truncate", "os.mkdir", "os.rename", "os.symlink", "os.chmod",
        "os.utime", "os.remove", "os.rmdir", "ctypes.dlsym", "ctypes.call_function",
    }
    jobs_dir = os.path.join(Audit.root, "jobs")
    assert ("os.mkdir", os.path.join(jobs_dir, "canary-dir")) in Audit.hits
    assert ("os.rename", os.path.join(jobs_dir, "canary-moved")) in Audit.hits
    assert ("open", "<relative>/canary") in Audit.hits
    assert ("ctypes.dlsym", "openat") in Audit.hits
