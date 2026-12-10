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
# The server uses no ctypes, so any ctypes event is recorded, whatever the
# library or function it names: ctypes reaches libc's writes (openat,
# fopen, syscall and the rest) past every audit event above. A list of
# write functions would miss the ones it does not name.
CTYPES_EVENT = "ctypes."


def ctypes_detail(event: str, args: tuple) -> str:
    """What a ctypes event names: the function a dlsym looks up, the
    library a dlopen opens, else the event alone."""
    if event.startswith("ctypes.dlsym") and len(args) > 1:
        return str(args[1])
    if event == "ctypes.dlopen" and args:
        return str(args[0])
    return event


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

    # Every ctypes event (dlopen, dlsym, call_function and the rest), at any
    # time once the hook is installed, not only while a route runs.
    ctypes: list[tuple[str, str]] = []

    @classmethod
    def hook(cls, event: str, args: tuple) -> None:
        if event.startswith(CTYPES_EVENT):
            cls.ctypes.append((event, ctypes_detail(event, args)))
            return
        if not cls.active:
            return
        if event == "open":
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
    assert Audit.ctypes == []
    assert snapshot(factory.root) == before


# Imports every module of each named package under an audit hook installed
# first, so a ctypes event at import time (a module-level CDLL(None).openat,
# or `import ctypes` itself) is seen too. Prints, per package, the modules
# the walk imported and the ctypes events their imports raised. factory_ui
# goes first: a first `import ctypes` raises a dlopen, a later one nothing.
IMPORT_ALL = """
import importlib, json, pkgutil, sys
sys.path[:0] = sys.argv[2:]
events = []
sys.addaudithook(lambda event, args: events.append([event, str(args[1] if len(args) > 1 else args)])
                 if event.startswith("ctypes.") else None)
out = {}
for name in json.loads(sys.argv[1]):
    del events[:]
    pkg = importlib.import_module(name)
    mods = [m.name for m in pkgutil.walk_packages(pkg.__path__, name + ".")]
    for m in mods:
        importlib.import_module(m)  # factory_ui.__main__ starts nothing on import
    out[name] = {"modules": mods, "ctypes": list(events)}
print(json.dumps(out))
"""


def test_no_module_uses_ctypes_when_imported(tmp_path: Path) -> None:
    # The control: a package outside the shipped one, whose one submodule
    # looks up a libc function at import. The walk must find that module
    # and the hook must report the lookup, or an empty answer for
    # factory_ui proves nothing.
    canary = tmp_path / "ctypes_canary"
    canary.mkdir()
    (canary / "__init__.py").write_text("")
    (canary / "inner.py").write_text("import ctypes\n\nctypes.CDLL(None).getpid\n")
    out = subprocess.run(
        [sys.executable, "-I", "-B", "-c", IMPORT_ALL, json.dumps(["factory_ui", "ctypes_canary"]),
         str(tmp_path), str(PKG_ROOT)],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert out.returncode == 0, out.stderr
    res = json.loads(out.stdout)
    assert res["ctypes_canary"]["modules"] == ["ctypes_canary.inner"]
    assert ["ctypes.dlsym", "getpid"] in res["ctypes_canary"]["ctypes"]
    pkg = PKG_ROOT / "factory_ui"
    shipped = [f for f in pkg.rglob("*.py") if f != pkg / "__init__.py"]
    assert len(res["factory_ui"]["modules"]) == len(shipped) > 0
    assert res["factory_ui"]["ctypes"] == []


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
    seen = len(Audit.ctypes)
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
        libc = ctypes.CDLL(None)
        libc.openat  # noqa: B018 - the lookup is what the hook sees
        libc["fopen"]  # noqa: B018 - a write function no list named
        libc.syscall  # noqa: B018
        # _ctypes.call_function (the event's only source: a call through a
        # looked-up function raises none) is recorded whatever it calls.
        _ctypes.call_function(ctypes.cast(libc.getpid, ctypes.c_void_p).value, ())
    finally:
        Audit.active = False
        os.close(jobs)
        # This test's own ctypes events are taken out, so the route test
        # still sees none whatever the order.
        mine = Audit.ctypes[seen:]
        del Audit.ctypes[seen:]
    assert ("ctypes.dlopen", "None") in mine
    assert {d for e, d in mine if e == "ctypes.dlsym"} == {"openat", "fopen", "syscall", "getpid"}
    assert ("ctypes.call_function", "ctypes.call_function") in mine
    events = {e for e, _ in Audit.hits}
    assert events == {
        "open", "os.truncate", "os.mkdir", "os.rename", "os.symlink", "os.chmod",
        "os.utime", "os.remove", "os.rmdir",
    }
    jobs_dir = os.path.join(Audit.root, "jobs")
    assert ("os.mkdir", os.path.join(jobs_dir, "canary-dir")) in Audit.hits
    assert ("os.rename", os.path.join(jobs_dir, "canary-moved")) in Audit.hits
    assert ("open", "<relative>/canary") in Audit.hits
