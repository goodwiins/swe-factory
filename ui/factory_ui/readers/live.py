"""The live job list: `F --read-only list` text, and its merge over the
job.json rows.

The helper's cmd_list prints one job per line:

    <id padded to 52> <phase padded to 10> round=<r> pr=<n|-> home=<h|-> lease=<l>

A line that does not match that shape exactly is skipped and counted, never
guessed at: the values reach the page, so each one has a closed pattern.
"""

from __future__ import annotations

import re
from typing import Any

from ..paths import JOB_RE

_STALE = re.compile(r"^STALE \((.{1,400}?)\); showing this Mac's cache$")
_PATHLIKE = re.compile(r"(~|/Users|/home|/private|/var|/tmp)/\S*")
_CONTROL = re.compile(r"[\x00-\x1f\x7f-\x9f]")

_PHASE = re.compile(r"^[a-z][a-z-]{0,29}$")
_HOME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,62}$")
_INT = re.compile(r"^[0-9]{1,9}$")
# The helper's lease_state values; "-" when the job is not active or the
# list is stale.
LEASE_STATES = ("free", "mine", "stale", "remote", "other")
# The fields F list prints, which win over the cached ones.
LIVE_FIELDS = ("phase", "round", "pr", "home")


def _field(token: str, key: str) -> str | None:
    prefix = key + "="
    return token[len(prefix) :] if token.startswith(prefix) else None


def _int_or_none(value: str, none: tuple[str, ...]) -> int | None:
    if value in none:
        return None
    if not _INT.fullmatch(value):
        raise ValueError(value)
    return int(value)


def _parse_line(line: str) -> dict[str, Any]:
    tokens = line.split()
    if len(tokens) != 6:
        raise ValueError("token count")
    job, phase = tokens[0], tokens[1]
    if not JOB_RE.fullmatch(job) or not _PHASE.fullmatch(phase):
        raise ValueError("id or phase")
    values = [_field(t, k) for t, k in zip(tokens[2:], ("round", "pr", "home", "lease"))]
    if any(v is None for v in values):
        raise ValueError("field order")
    rnd, pr, home, lease = (v or "" for v in values)
    if home != "-" and not _HOME.fullmatch(home):
        raise ValueError("home")
    if lease != "-" and lease not in LEASE_STATES:
        raise ValueError("lease")
    return {
        "id": job,
        "phase": phase,
        "round": _int_or_none(rnd, ("None",)),
        "pr": _int_or_none(pr, ("-", "None")),
        "home": None if home == "-" else home,
        "lease_state": None if lease == "-" else lease,
    }


def stale_reason(text: str) -> str | None:
    """The reason on F list's offline first line, cut to 200 characters,
    with control characters dropped and file paths replaced; None when
    the first line is not that line."""
    first = text.splitlines()[0] if text else ""
    m = _STALE.fullmatch(first)
    if not m:
        return None
    reason = _PATHLIKE.sub("<path>", _CONTROL.sub("", m.group(1)))
    return reason[:200]


def parse_list(text: str) -> dict[str, Any]:
    """{"rows": [...], "skipped": n}: one row per trusted line, in the
    helper's order; a repeated id keeps its first line."""
    rows: list[dict[str, Any]] = []
    seen: set[str] = set()
    skipped = 0
    for line in text.splitlines():
        if not line.strip():
            continue
        try:
            row = _parse_line(line)
        except ValueError:
            skipped += 1
            continue
        if row["id"] in seen:
            skipped += 1
            continue
        seen.add(row["id"])
        rows.append(row)
    return {"rows": rows, "skipped": skipped}


def merge(
    file_rows: list[dict[str, Any]], live_rows: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """The job.json rows with the live values on top.

    - cached and listed: the live phase, round, PR, home and lease state
      win; the rest (title, ages, verify runs) stays from the cache.
    - cached, not listed: unchanged, `live` False.
    - listed, with no cache on this Mac (no folder, or a folder without a
      cache): a `live-only` row; `on_disk` says whether the folder exists.
    - listed, with an unreadable job.json: a `live-only` row marked
      `unreadable`, so the live values still show.
    - unreadable and not listed: unchanged.
    """
    live_by_id = {r["id"]: r for r in live_rows}
    out: list[dict[str, Any]] = []
    on_disk: set[str] = set()
    for row in file_rows:
        on_disk.add(row["id"])
        lv = live_by_id.get(row["id"])
        if row.get("group") == "cached":
            if lv is None:
                out.append({**row, "live": False, "lease_state": None})
            else:
                merged = {**row, **{k: lv[k] for k in LIVE_FIELDS}}
                out.append({**merged, "live": True, "lease_state": lv["lease_state"]})
        elif row.get("group") == "no-cache" and lv is not None:
            out.append(_live_only(lv, True))
        elif row.get("group") == "unreadable" and lv is not None:
            out.append({**_live_only(lv, True), "unreadable": True})
        else:
            out.append(row)
    out.extend(_live_only(lv, False) for lv in live_rows if lv["id"] not in on_disk)
    return sorted(out, key=lambda r: r["id"])


def _live_only(lv: dict[str, Any], on_disk: bool) -> dict[str, Any]:
    # F list prints no repo, so a job with no cache here has an unknown one.
    return {**lv, "repo": None, "group": "live-only", "live": True, "on_disk": on_disk}
