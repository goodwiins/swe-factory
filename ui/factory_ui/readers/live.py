"""The live job list: `F --read-only list --json`, and its merge over the
job.json rows.

The helper prints one JSON object (its usage text documents the shape):

    {"offline": null | "<reason>",
     "jobs": [{"id", "phase", "round", "pr", "home", "linear", "lease", "owner_status"}, ...]}

A job whose values do not each match a closed pattern is skipped and
counted, never guessed at: the values reach the page. An older helper may
omit linear and owner_status, in which case the cached fields still apply.
"""

from __future__ import annotations

import re
from typing import Any

from ..links import issue_id
from ..paths import JOB_RE

_PATHLIKE = re.compile(r"(~|/Users|/home|/private|/var|/tmp)/\S*")
_CONTROL = re.compile(r"[\x00-\x1f\x7f-\x9f]")

_PHASE = re.compile(r"^[a-z][a-z-]{0,29}$")
_HOME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,62}$")
# A lease_state value (free, mine, stale, remote, other): checked by shape,
# not against a copy of the helper's list, so a new state shows as itself.
_LEASE = re.compile(r"^[a-z][a-z-]{0,19}$")
_OWNER_STATES = ("decision", "terminal", "captured", "processing", "checking", "held", "dependency")
_INT = re.compile(r"^[0-9]{1,9}$")
# The fields F list prints, which win over the cached ones.
LIVE_FIELDS = ("phase", "round", "pr", "home", "linear")


def _int_or_none(value: Any) -> int | None:
    """An integer of at most 9 digits (or its digits as a string), or None."""
    if value is None:
        return None
    if isinstance(value, bool):
        raise ValueError("bool")
    if isinstance(value, int) and 0 <= value <= 999_999_999:
        return value
    if isinstance(value, str) and _INT.fullmatch(value):
        return int(value)
    raise ValueError("integer")


def _text_or_none(value: Any, pattern: re.Pattern[str]) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str) or not pattern.fullmatch(value):
        raise ValueError("text")
    return value


def _parse_job(item: Any) -> dict[str, Any]:
    if not isinstance(item, dict):
        raise ValueError("not an object")
    job, phase = item.get("id"), item.get("phase")
    if not isinstance(job, str) or not JOB_RE.fullmatch(job):
        raise ValueError("id")
    if not isinstance(phase, str) or not _PHASE.fullmatch(phase):
        raise ValueError("phase")
    pr = _int_or_none(item.get("pr"))
    row = {
        "id": job,
        "phase": phase,
        "round": _int_or_none(item.get("round")),
        "pr": pr or None,
        "home": _text_or_none(item.get("home") or None, _HOME),
        "lease_state": _text_or_none(item.get("lease") or None, _LEASE),
    }
    if "linear" in item:
        row["linear"] = issue_id(item["linear"])
    if "owner_status" in item:
        state = item["owner_status"]
        row["owner_status"] = state if state is None or state in _OWNER_STATES else "checking"
    return row


def offline_reason(data: Any) -> str | None:
    """`offline: <reason>` from F list's `offline`, cut to 200 characters,
    with control characters dropped and file paths replaced; None when the
    list is not offline."""
    reason = data.get("offline") if isinstance(data, dict) else None
    if not isinstance(reason, str) or not reason.strip():
        return None
    reason = _PATHLIKE.sub("<path>", _CONTROL.sub("", reason[:400]))
    return ("offline: " + reason)[:200]


def parse_list(data: Any) -> dict[str, Any]:
    """{"rows": [...], "skipped": n}: one row per trusted job, in the
    helper's order; a repeated id keeps its first job. Raises ValueError
    when `data` has no `jobs` array."""
    jobs = data.get("jobs") if isinstance(data, dict) else None
    if not isinstance(jobs, list):
        raise ValueError("list output not understood")
    rows: list[dict[str, Any]] = []
    seen: set[str] = set()
    skipped = 0
    for item in jobs:
        try:
            row = _parse_job(item)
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

    - cached and listed: the live phase, round, PR, home, issue and lease state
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
                merged = {**row, **{k: lv[k] for k in LIVE_FIELDS if k in lv}}
                if "owner_status" in lv:
                    # The cache can still show a hold or dependency that ended.
                    merged["owner_status"] = lv["owner_status"]
                    if lv["owner_status"] != "held":
                        merged["hold"] = None
                    if lv["owner_status"] != "dependency":
                        merged["waits_on"] = []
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
