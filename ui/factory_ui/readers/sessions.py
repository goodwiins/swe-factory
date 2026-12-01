"""The Claude Code sessions that drove a job, with their Remote Control ids.

The helper records each session that takes a job's lease in the job's
`sessions` list (`session`, `host`, `since`, and `rc`, the Remote Control id
`session_...`, when that session had Remote Control on). For a job made
before the helper did that, the session holding the lease stands in, and
after it the short session ids of the parallel log (`parallel-log.jsonl`).
A session with no recorded `rc` is looked up in Claude Code's own session
files (`~/.claude/sessions/<pid>.json`, beside the factory folder), which
exist only while that session runs: only `sessionId` and `bridgeSessionId`
are read, never the `.key` files beside them.

A full local session id never leaves the server: a row carries its first 8
characters, never more than half of it. The Remote Control id is shown as a
link to https://claude.ai/code/<id>, which needs the owner's sign-in.
"""

from __future__ import annotations

import json
import re
import time
from pathlib import Path
from typing import Any

from .. import paths
from . import as_dict, as_list, loads

RC_ID = re.compile(r"^session_[A-Za-z0-9]{8,64}$")
RC_URL = "https://claude.ai/code/"
_SID = re.compile(r"^[A-Za-z0-9-]{8,64}$")
_PREFIX = re.compile(r"^[0-9a-f]{8}$")
_PID_FILE = re.compile(r"^[0-9]{1,10}\.json$")
SHOWN = 8  # characters of a session id shown, at most half of it
LIVE_TTL = 30.0  # seconds a read of the session files is reused
MAX_FILES = 500
_cache: dict[str, tuple[float, dict[str, str]]] = {}


def sessions_dir(root: Path) -> Path:
    """Claude Code's session folder: `sessions` beside the factory folder."""
    return root.parent / "sessions"


def short(sid: str) -> str:
    return sid[: min(SHOWN, len(sid) // 2)]


def rc_url(rc: Any) -> str | None:
    return RC_URL + rc if isinstance(rc, str) and RC_ID.fullmatch(rc) else None


def live_index(root: Path, now: float | None = None) -> dict[str, str]:
    """{session id: Remote Control id} of the sessions running on this Mac,
    read again at most every LIVE_TTL seconds."""
    now = time.time() if now is None else now
    folder = sessions_dir(root)
    hit = _cache.get(str(folder))
    if hit and now - hit[0] < LIVE_TTL:
        return hit[1]
    out: dict[str, str] = {}
    try:
        names = sorted(p.name for p in folder.iterdir())[:MAX_FILES]
    except OSError:
        names = []
    for name in names:
        if not _PID_FILE.fullmatch(name):
            continue
        read = paths.safe_read(folder, folder / name)
        if read is None or read.truncated:
            continue
        try:
            meta = loads(read.text)
        except ValueError:
            continue
        meta = as_dict(meta)
        sid, rc = meta.get("sessionId"), meta.get("bridgeSessionId")
        if isinstance(sid, str) and _SID.fullmatch(sid) and rc_url(rc):
            out[sid] = str(rc)
    _cache[str(folder)] = (now, out)
    return out


def _from_parallel_log(root: Path, job: str) -> list[str]:
    """The short session ids the parallel log names for `job`, oldest first."""
    read = paths.safe_read(root, root / "parallel-log.jsonl", tail=True)
    if read is None:
        return []
    seen: list[str] = []
    for line in read.text.splitlines():
        try:
            row = as_dict(json.loads(line))
        except ValueError:
            continue
        sid = row.get("sid")
        if row.get("job") == job and isinstance(sid, str) and _PREFIX.fullmatch(sid):
            if sid not in seen:
                seen.append(sid)
    return seen


def for_job(root: Path, job: str, cache: dict[str, Any], now: float | None = None) -> list[dict]:
    """The job's sessions, newest first: {short, host, since, url, source}.
    `url` is the Remote Control link, or None when none is known."""
    now = time.time() if now is None else now
    rows: list[dict[str, Any]] = []
    for r in as_list(cache.get("sessions")):
        r = as_dict(r)
        if isinstance(r.get("session"), str) and _SID.fullmatch(r["session"]):
            rows.append({**r, "source": "recorded"})
    lease = as_dict(cache.get("lease"))
    sid = lease.get("session")
    if isinstance(sid, str) and _SID.fullmatch(sid) and all(r["session"] != sid for r in rows):
        rows.append({"session": sid, "host": lease.get("host"), "since": lease.get("since"),
                     "source": "lease"})
    if not rows:
        rows = [{"session": p, "source": "parallel-log"} for p in _from_parallel_log(root, job)]
    if not rows:
        return []
    live = live_index(root, now)
    out = []
    for r in reversed(rows):
        sid = r["session"]
        url = rc_url(r.get("rc")) or rc_url(live.get(sid))
        if url is None and len(sid) == 8:
            # A short id from the parallel log: link only when exactly one
            # running session starts with it.
            hits = [rc for s, rc in live.items() if s.startswith(sid)]
            url = rc_url(hits[0]) if len(hits) == 1 else None
        host = r.get("host")
        since = r.get("since")
        out.append({
            "short": short(sid),
            "host": host if isinstance(host, str) else None,
            "since": since if isinstance(since, (int, float)) and not isinstance(since, bool) else None,
            "url": url,
            "source": r["source"],
        })
    return out
