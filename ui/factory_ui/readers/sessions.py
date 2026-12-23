"""The sessions that drove a job, with Remote Control ids for Claude Code.

The helper records each session that takes a job's lease in the job's
`sessions` list (`session`, `host`, `since`, and `rc`, the Remote Control id
`session_...`, when that session had Remote Control on). For a job made
before the helper did that, the session holding the lease stands in, and
after it the session ids of the parallel log (`parallel-log.jsonl`). The log
does not hold session ids: its `sid` is the first 8 hex characters of
sha1(session id), so a log id is matched by hashing the session ids this Mac
knows, and only when exactly one of them gives that hash.

A session with no recorded `rc` is looked up in Claude Code's own files,
beside the factory folder:

- `~/.claude/sessions/<pid>.json`, which exists only while that session
  runs: only `sessionId` and `bridgeSessionId` are read, never the `.key`
  files beside them.
- for a session that no longer runs, its transcript
  `~/.claude/projects/<project>/<session id>.jsonl`: only the rows
  `{"type": "bridge-session", "sessionId", "bridgeSessionId"}` in the last
  READ_CAP bytes are read, and the last one wins. A transcript writes the id
  as `cse_<x>`; the session files and claude.ai write the same id as
  `session_<x>`.

A full local session id never leaves the server: a row carries its first 8
characters, never more than half of it, or the 8-character log id, which is
a hash and no part of the session id. The Remote Control id is shown as a
link to https://claude.ai/code/<id>, which needs the owner's sign-in.
"""

from __future__ import annotations

import hashlib
import json
import os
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
_TRANSCRIPT = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\.jsonl$")
_BRIDGE_ID = re.compile(r"^(?:cse|session)_([A-Za-z0-9]{8,64})$")
SHOWN = 8  # characters of a session id shown, at most half of it
LIVE_TTL = 30.0  # seconds a read of the session files, or a transcript listing, is reused
ENDED_TTL = 300.0  # seconds a transcript's Remote Control id is reused
MAX_FILES = 500
MAX_PROJECTS = 400  # project folders listed for transcripts
MAX_TRANSCRIPTS = 5000  # transcript names kept from that listing
MAX_COPIES = 2  # transcripts read for one session id (one per project folder)
MAX_READS = 8  # transcripts read for one job page; each read is at most READ_CAP
_cache: dict[str, tuple[float, Any]] = {}


def sessions_dir(root: Path) -> Path:
    """Claude Code's session folder: `sessions` beside the factory folder."""
    return root.parent / "sessions"


def projects_dir(root: Path) -> Path:
    """Claude Code's transcript folder: `projects` beside the factory folder."""
    return root.parent / "projects"


def short(sid: str) -> str:
    return sid[: min(SHOWN, len(sid) // 2)]


def log_id(sid: str) -> str:
    """The id the helper writes in the parallel log for the session `sid`."""
    return hashlib.sha1(sid.encode()).hexdigest()[:8]


def rc_url(rc: Any) -> str | None:
    return RC_URL + rc if isinstance(rc, str) and RC_ID.fullmatch(rc) else None


def running(root: Path, now: float | None = None) -> dict[str, str | None]:
    """{session id: Remote Control id or None} of the sessions running on
    this Mac, read again at most every LIVE_TTL seconds."""
    now = time.time() if now is None else now
    folder = sessions_dir(root)
    key = "live:" + str(folder)
    hit = _cache.get(key)
    if hit and now - hit[0] < LIVE_TTL:
        return hit[1]
    out: dict[str, str | None] = {}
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
        if isinstance(sid, str) and _SID.fullmatch(sid):
            out[sid] = str(rc) if rc_url(rc) else out.get(sid)
    _cache[key] = (now, out)
    return out


def live_index(root: Path, now: float | None = None) -> dict[str, str]:
    """{session id: Remote Control id} of the running sessions that have one."""
    return {sid: rc for sid, rc in running(root, now).items() if rc}


def transcript_index(root: Path, now: float | None = None) -> dict[str, list[str]]:
    """{session id: [project folder names]} of the transcripts on this Mac,
    from file names alone (nothing is opened), listed again at most every
    LIVE_TTL seconds. At most MAX_PROJECTS folders and MAX_TRANSCRIPTS names."""
    now = time.time() if now is None else now
    folder = projects_dir(root)
    key = "names:" + str(folder)
    hit = _cache.get(key)
    if hit and now - hit[0] < LIVE_TTL:
        return hit[1]
    out: dict[str, list[str]] = {}
    try:
        with os.scandir(folder) as it:
            projects = sorted(e.name for e in it if e.is_dir(follow_symlinks=False))[:MAX_PROJECTS]
    except OSError:
        projects = []
    left = MAX_TRANSCRIPTS
    for project in projects:
        try:
            names = sorted(os.listdir(folder / project))
        except OSError:
            continue
        for name in names:
            if left <= 0:
                break
            if _TRANSCRIPT.fullmatch(name):
                out.setdefault(name[: -len(".jsonl")], []).append(project)
                left -= 1
    _cache[key] = (now, out)
    return out


def _transcript_rc(root: Path, sid: str, projects: list[str]) -> str | None:
    """The last Remote Control id the transcript of `sid` names, as
    `session_...`, or None. Reads the tail of at most MAX_COPIES files."""
    folder = projects_dir(root)
    for project in projects[:MAX_COPIES]:
        read = paths.safe_read(folder, folder / project / (sid + ".jsonl"), tail=True)
        if read is None:
            continue
        found = None
        for line in read.text.splitlines():
            if '"bridge-session"' not in line:
                continue
            try:
                row = as_dict(json.loads(line))
            except ValueError:
                continue
            # Top-level rows of this very session only: a row quoted inside
            # a message is a string there, not a row.
            if row.get("type") != "bridge-session" or row.get("sessionId") != sid:
                continue
            rc = row.get("bridgeSessionId")
            m = _BRIDGE_ID.fullmatch(rc) if isinstance(rc, str) else None
            if m and RC_ID.fullmatch("session_" + m.group(1)):
                found = "session_" + m.group(1)
        if found:
            return found
    return None


def _from_parallel_log(root: Path, job: str) -> list[str]:
    """The log ids (see `log_id`) the parallel log names for `job`, oldest first."""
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
    """The job's sessions, newest first: {short, host, since, url, source, why}.
    `url` is the Remote Control link, or None when none is known; `why` then
    says so: "ended" (not running on this Mac, and no id in a transcript
    here), "rc-off" (running here with Remote Control off), "unmatched" (a
    log id no session on this Mac gives) or "ambiguous" (several give it)."""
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
    live = running(root, now)
    ended = transcript_index(root, now)
    reads = 0
    out = []
    for r in reversed(rows):
        sid = r["session"]
        full: str | None = sid
        shown = short(sid)
        why = None
        if r["source"] == "parallel-log":
            # The whole log id is shown: 8 hex characters of a hash of the
            # session id, so it holds no part of the id and stays within
            # "never more than half". Link only when exactly one session
            # known on this Mac hashes to it.
            shown = sid
            hits = sorted(s for s in {*live, *ended} if log_id(s) == sid)
            full = hits[0] if len(hits) == 1 else None
            why = None if full else ("ambiguous" if hits else "unmatched")
        url = rc_url(r.get("rc"))
        if full and full.startswith("codex-"):
            shown, url, why = short(full[len("codex-"):]), None, "codex"
        elif url is None and full is not None:
            if full in live:
                url = rc_url(live[full])
                why = None if url else "rc-off"
            else:
                key = "rc:" + str(projects_dir(root)) + ":" + full
                hit = _cache.get(key)
                if hit and now - hit[0] < ENDED_TTL:
                    rc = hit[1]
                elif full in ended and reads < MAX_READS:
                    reads += 1
                    rc = _transcript_rc(root, full, ended[full])
                    _cache[key] = (now, rc)
                else:
                    rc = None
                url = rc_url(rc)
                why = None if url else "ended"
        host = r.get("host")
        since = r.get("since")
        out.append({
            "short": shown,
            "host": host if isinstance(host, str) else None,
            "since": since if isinstance(since, (int, float)) and not isinstance(since, bool) else None,
            "url": url,
            "source": r["source"],
            "why": why,
        })
    return out
