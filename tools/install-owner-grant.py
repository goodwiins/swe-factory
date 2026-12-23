#!/usr/bin/python3 -IS
"""Owner-run macOS installation of the inactive shadow signer. No privilege rules."""
import fcntl
import os
from pathlib import Path
import pwd
import re
import stat
import subprocess
import sys
import uuid

ROOT = Path("/private/var/db/swe-factory-owner")
LEDGER = Path("/private/var/run/swe-factory-owner")
SOURCE = Path(__file__).parent
TOOLS = ("owner-grant.py", "owner-launch")
ACCOUNT = "_factorysign"
RECORD = "/Users/" + ACCOUNT
KEYGEN = "/usr/bin/ssh-keygen"


def require(ok, reason):
    if not ok:
        raise ValueError(reason)


def run(*args):
    return subprocess.check_output(args, env={}, stdin=subprocess.DEVNULL, timeout=30).decode()


def dscl(*args):
    return run("/usr/bin/dscl", ".", *args)


def local_account():
    return ACCOUNT in dscl("-list", "/Users").splitlines()


def choose_uid():
    require(not local_account(), "existing local signer account")
    try:
        pwd.getpwnam(ACCOUNT)
    except KeyError:
        for uid in range(499, 399, -1):
            try:
                pwd.getpwuid(uid)
            except KeyError:
                return uid
    raise ValueError("existing account or no available service UID")


def create_account(uid, guid):
    require(not local_account(), "existing signer account")
    # Set the rollback identity first. Publish the numeric UID last.
    for key, value in (("GeneratedUID", guid), ("Password", "*"), ("IsHidden", "1"),
                       ("UserShell", "/usr/bin/false"), ("NFSHomeDirectory", "/var/empty"),
                       ("PrimaryGroupID", "12"), ("UniqueID", str(uid))):
        dscl("-create", RECORD, key, value)


def check_account(uid, guid, partial=False):
    require(dscl("-read", RECORD, "GeneratedUID").strip() == "GeneratedUID: " + guid,
            "different signer account")
    if partial:
        return
    user = pwd.getpwnam(ACCOUNT)
    require(user.pw_uid == uid and pwd.getpwuid(uid).pw_name == ACCOUNT
            and user.pw_gid == 12 and user.pw_dir == "/var/empty"
            and user.pw_shell == "/usr/bin/false", "unexpected signer account settings")


def owner(path):
    # Permission bits alone do not exclude inherited macOS ACLs.
    require(len(run("/bin/ls", "-lde", path).splitlines()) == 1, f"ACL on {path}")
    return path.lstat().st_uid


def check(path, uid, mode, directory=False):
    info = path.lstat()
    kind = stat.S_ISDIR(info.st_mode) if directory else stat.S_ISREG(info.st_mode) and info.st_nlink == 1
    require(kind and owner(path) == uid and stat.S_IMODE(info.st_mode) == mode, f"unsafe {path}")


def present(path):
    # A dangling link still counts. An inspection error cannot confirm removal.
    try:
        path.lstat()
    except FileNotFoundError:
        return False
    return True


def write(path, data, mode):
    with path.open("xb") as stream:
        stream.write(data)
    path.chmod(mode)


def source(name):
    path = SOURCE / name
    require(stat.S_ISREG(path.lstat().st_mode) and path.stat().st_size, f"missing or unsafe {name}")
    return path.read_bytes()


def allowed(key):
    fields = run(KEYGEN, "-y", "-P", "", "-f", key).split()
    require(len(fields) >= 2 and fields[0] == "ssh-ed25519", "unexpected signer key")
    return f"owner {fields[0]} {fields[1]}\n".encode()


def identity(base):
    marker = base / "identity"
    check(marker, 0, 0o600)
    uid, guid = marker.read_text().split()
    require(400 <= int(uid) <= 499 and str(uuid.UUID(guid)).upper() == guid, "invalid identity")
    return int(uid), guid


def check_ledger(uid):
    check(LEDGER, uid, 0o700, True)
    entries = list(LEDGER.iterdir())
    for path in entries:
        require(re.fullmatch(r"pending-[0-9]{1,20}-[0-9a-f]{64}", path.name), "unexpected ledger entry")
        check(path, uid, 0o600)
    return entries


def provision_ledger(uid):
    LEDGER.mkdir(mode=0o700)
    os.chown(LEDGER, uid, -1, follow_symlinks=False)
    check_ledger(uid)


def verify(base, *, provision=False, removing=False):
    check(base, 0, 0o755, True)
    uid, guid = identity(base)
    check_account(uid, guid)
    private = base / "private"
    check(private, uid, 0o700, True)
    check(private / "owner", uid, 0o600)
    check(base / "allowed_signers", 0, 0o644)
    require({p.name for p in base.iterdir()} == {*TOOLS, "identity", "private", "allowed_signers"}
            and list(private.iterdir()) == [private / "owner"], "unexpected signer files")
    for name in TOOLS:
        check(base / name, 0, 0o755)
        if not removing:
            require((base / name).read_bytes() == source(name), f"installed {name} differs")
    require((base / "allowed_signers").read_bytes() == allowed(private / "owner"), "trust mismatch")
    if present(LEDGER):
        check_ledger(uid)
    elif provision:
        provision_ledger(uid)
    else:
        require(removing, "missing ledger")


def install(stage):
    require(not present(LEDGER), "existing ledger")
    uid, guid = choose_uid(), str(uuid.uuid4()).upper()
    files = {name: source(name) for name in TOOLS}
    stage.mkdir(mode=0o700)
    write(stage / "identity", f"{uid} {guid}\n".encode(), 0o600)
    for name, data in files.items():
        write(stage / name, data, 0o755)
    private = stage / "private"
    private.mkdir(mode=0o700)
    key = private / "owner"
    run(KEYGEN, "-q", "-t", "ed25519", "-N", "", "-C", ACCOUNT, "-f", key)
    (private / "owner.pub").unlink()
    write(stage / "allowed_signers", allowed(key), 0o644)
    create_account(uid, guid)
    check_account(uid, guid)
    os.chown(key, uid, -1)
    os.chown(private, uid, -1)
    provision_ledger(uid)
    stage.chmod(0o755)
    verify(stage)
    stage.rename(ROOT)


def rollback(stage):
    # Only remove a recognized transaction. Keep the identity until account
    # deletion succeeds so interrupted removals can be retried.
    require(owner(stage) == 0 and stat.S_ISDIR(stage.lstat().st_mode)
            and stat.S_IMODE(stage.lstat().st_mode) in (0o700, 0o755), "unsafe staging directory")
    if not list(stage.iterdir()):
        stage.rmdir()
        return
    uid, guid = identity(stage)
    exists = local_account()
    if exists:
        check_account(uid, guid, partial=True)
    pending = []
    if present(LEDGER):
        if owner(LEDGER) == 0:
            # Interrupted after mkdir and before chown.
            check(LEDGER, 0, 0o700, True)
            require(not list(LEDGER.iterdir()), "unexpected files in partial ledger")
        else:
            pending = check_ledger(uid)
    private = stage / "private"
    require({p.name for p in stage.iterdir()} <= {*TOOLS, "identity", "private", "allowed_signers"},
            "unexpected staging files")
    if present(private):
        require(stat.S_ISDIR(private.lstat().st_mode) and owner(private) in (uid, 0)
                and {p.name for p in private.iterdir()} <= {"owner", "owner.pub"}, "unsafe private files")
    stage.chmod(0o700)
    if present(LEDGER):
        for path in pending:
            path.unlink()
        LEDGER.rmdir()
    if present(private):
        for name in ("owner", "owner.pub"):
            (private / name).unlink(missing_ok=True)
        private.rmdir()
    for name in (*TOOLS, "allowed_signers"):
        (stage / name).unlink(missing_ok=True)
    if exists:
        dscl("-delete", RECORD)
        require(not local_account(), "account removal incomplete")
    (stage / "identity").unlink()
    stage.rmdir()


def manage(action):
    stage = ROOT.with_name("." + ROOT.name + "-install")
    if action == "check-removed":
        require(not any(present(path) for path in (ROOT, stage, LEDGER)), "signer path remains")
        require(not local_account(), "local signer account remains")
        return
    if present(stage):
        require(action == "remove" and not present(ROOT), "incomplete install, inspect and remove first")
        rollback(stage)
    elif present(ROOT):
        verify(ROOT, provision=action == "install", removing=action == "remove")
        if action == "remove":
            ROOT.rename(stage)
            rollback(stage)
    elif action == "install":
        install(stage)
    else:
        require(action == "remove" and not present(LEDGER) and not local_account(), "missing installation")


def main():
    require(sys.platform == "darwin" and os.geteuid() == 0 and sys.flags.isolated and sys.flags.no_site,
            "requires macOS root and /usr/bin/python3 -IS")
    require(len(sys.argv) == 2 and sys.argv[1] in ("install", "check", "remove", "check-removed"),
            "expected install, check, remove or check-removed")
    os.umask(0o077)
    check(ROOT.parent, 0, 0o755, True)
    # macOS grants daemon group write access to /private/var/run.
    run_dir = LEDGER.parent.lstat()
    require(stat.S_ISDIR(run_dir.st_mode) and owner(LEDGER.parent) == 0
            and not run_dir.st_mode & 0o002 and (not run_dir.st_mode & 0o020 or run_dir.st_gid == 1),
            "unsafe run directory")
    fd = os.open(ROOT.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        manage(sys.argv[1])
    finally:
        os.close(fd)


if __name__ == "__main__":
    try:
        main()
    except (OSError, KeyError, ValueError, subprocess.SubprocessError) as exc:
        sys.exit(f"shadow signer installation refused: {exc}")
