"""Inactive single-host checkpoint for an independently protected resolve directory."""
from contextlib import contextmanager
from dataclasses import replace
import fcntl
import json
import os
from pathlib import Path
import re
import stat

from owner_consumer import Assignment, canonical

FILE = "checkpoint.json"
STAGING = ".checkpoint.next"
LIMIT = 65536


def _point(target, state_sha256):
    if not isinstance(target, Assignment) or not re.fullmatch("[0-9a-f]{64}", state_sha256):
        raise ValueError("invalid checkpoint")
    return {"assignment": dict(vars(target)), "state_sha256": state_sha256}


class LocalCheckpoint:
    """One canonical directory per assignment. Only trusted provisioning seeds it."""

    def __init__(self, path):
        self.path = Path(path)
        if not self.path.is_absolute() or self.path.resolve() != self.path:
            raise ValueError("expected a canonical checkpoint path")

    def provision(self, target, state_sha256):
        """Explicit first use from independently reconciled state. Never during reload."""
        initial = _point(target, state_sha256)
        self.path.mkdir(mode=0o700)
        parent = os.open(self.path.parent, os.O_DIRECTORY | os.O_RDONLY | os.O_NOFOLLOW)
        try:
            os.fsync(parent)
        finally:
            os.close(parent)
        with self.locked() as journal:
            journal._save({"confirmed": initial})

    @contextmanager
    def locked(self):
        fd = os.open(self.path, os.O_DIRECTORY | os.O_RDONLY | os.O_NOFOLLOW)
        try:
            info = os.fstat(fd)
            if info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) != 0o700:
                raise ValueError("unsafe checkpoint directory")
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            yield _Journal(fd)
        finally:
            os.close(fd)

    def load(self):
        with self.locked() as journal:
            return journal.current()[0]


class _Journal:
    def __init__(self, fd):
        self.fd = fd

    def _read(self):
        if os.listdir(self.fd) != [FILE]:
            raise ValueError("missing or interrupted checkpoint")
        flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
        with os.fdopen(os.open(FILE, flags, dir_fd=self.fd), "rb") as stream:
            info = os.fstat(stream.fileno())
            if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_uid != os.geteuid()
                    or stat.S_IMODE(info.st_mode) != 0o600 or info.st_size > LIMIT):
                raise ValueError("unsafe checkpoint file")
            raw = stream.read(LIMIT + 1)
        record = json.loads(raw)
        if not isinstance(record, dict) or canonical(record) != raw:
            raise ValueError("invalid checkpoint encoding")
        return record

    def _save(self, record):
        raw = canonical(record)
        if len(raw) > LIMIT:
            raise ValueError("oversized checkpoint")
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
        with os.fdopen(os.open(STAGING, flags, 0o600, dir_fd=self.fd), "wb") as stream:
            stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(STAGING, FILE, src_dir_fd=self.fd, dst_dir_fd=self.fd)
        os.fsync(self.fd)

    def current(self):
        record = self._read()
        if "pending" in record:
            raise ValueError("pending shared update requires independent reconciliation")
        try:
            point = record["confirmed"]
            target = Assignment(**point["assignment"])
            state = point["state_sha256"]
            if record != {"confirmed": _point(target, state)}:
                raise ValueError("invalid checkpoint fields")
            return target, state
        except (KeyError, TypeError) as exc:
            raise ValueError("invalid checkpoint") from exc

    @contextmanager
    def updating(self, previous, old_digest, successor, new_digest):
        if (self.current() != (previous, old_digest) or successor.write_token == previous.write_token
                or successor != replace(previous, revision=previous.revision + 1,
                                         write_token=successor.write_token)):
            raise ValueError("wrong checkpoint transition")
        pending = {"confirmed": _point(previous, old_digest), "pending": _point(successor, new_digest)}
        self._save(pending)
        yield  # A crash or exception leaves the pending record in place.
        if canonical(self._read()) != canonical(pending):
            raise ValueError("changed pending checkpoint")
        self._save({"confirmed": pending["pending"]})
