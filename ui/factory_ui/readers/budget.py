"""Usage readings (`usage/<session id>.json`) and the `F budget` answer.

A session id is shown by its first 8 characters at most, and never more than
half of it (short()); the full id goes only into the `budget` child's
environment. The windows and the reading ages come from the helper
(`F --read-only constants`, readers.constants), never from a copy here.
"""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Any

from .. import paths
from . import loads

_READING = re.compile(r"^[A-Za-z0-9_-]{1,80}\.json$")
ANSWER_FIELDS = (
    "go",
    "why",
    "wake_at",
    "stale",
    "reading",
    "limits",
    "limits_source",
    "limits_error",
)


def _window(value: Any) -> dict[str, Any] | None:
    if not isinstance(value, dict):
        return None
    pct, resets = value.get("used_percentage"), value.get("resets_at")
    return {
        "used_percentage": pct if isinstance(pct, (int, float)) else None,
        "resets_at": resets if isinstance(resets, (int, float)) else None,
    }


def _readings(root: Path, windows: tuple[str, ...] = ()) -> list[tuple[str, dict[str, Any]]]:
    """(session id, reading) for every readable reading, newest first, with
    the values of `windows`."""
    folder = root / "usage"
    try:
        names = os.listdir(folder)
    except OSError:
        return []
    out: list[tuple[str, dict[str, Any]]] = []
    for name in names:
        if not _READING.fullmatch(name):
            continue
        read = paths.safe_read(root, folder / name)
        if read is None:
            continue
        try:
            data = loads(read.text)
            seen = int(data.get("seen_at") or 0)
            # GOO-828: a seen_at too large for a float (400 digits, say)
            # would overflow the age arithmetic; such a reading is dropped.
            float(seen)
            limits = data.get("rate_limits") or {}
        except (ValueError, AttributeError, TypeError, OverflowError):
            continue
        if not isinstance(limits, dict):
            continue
        values = {w: _window(limits.get(w)) for w in windows}
        out.append((name[: -len(".json")], {"seen_at": seen, "windows": values}))
    out.sort(key=lambda x: int(x[1]["seen_at"]), reverse=True)
    return out


def short(sid: str) -> str:
    """The shown part of a session id: the first 8 characters, at most half
    of the id, so a short id is never shown whole."""
    return sid[: min(8, len(sid) // 2)]


def newest_session(root: Path) -> str | None:
    """The stem of the newest reading by seen_at, from os.listdir."""
    readings = _readings(root)
    return readings[0][0] if readings else None


def recent_readings(root: Path, now: float, rules: dict[str, Any]) -> list[dict[str, Any]] | None:
    """Readings the helper still trusts (younger than its usage_trust_s),
    each with its session shortened and its budget windows; None when the
    helper's constants (readers.constants) lack the windows or the ages."""
    windows, trust, max_age = (rules.get(k) for k in ("budget_limits", "usage_trust_s", "usage_max_age_s"))
    if not windows or trust is None or max_age is None:
        return None
    out = []
    for sid, r in _readings(root, tuple(windows)):
        age = now - r["seen_at"]
        if age > trust:
            continue
        out.append(
            {
                "session": short(sid),
                "seen_at": r["seen_at"],
                "stale": age > max_age,
                "windows": r["windows"],
            }
        )
    return out


# GOO-828: a path starts with /, ~/, ./ or ../. Quoted (as an OSError
# quotes it), it is hidden whole up to the closing quote, spaces and all;
# unquoted, up to the first space or quote.
_PATH = re.compile(r"(?<![\w.])(?:~|\.{1,2})?/[^\s'\"]+")
_QUOTED_PATH = re.compile(r"'(?:~|\.{1,2})?/[^'\n]*'|\"(?:~|\.{1,2})?/[^\"\n]*\"")


def scrub(value: Any, sid: str | None) -> Any:
    """A helper diagnostic without the full session id or a file path (an
    OSError names the usage file, whose name is the session id)."""
    if not isinstance(value, str):
        return value
    if sid:
        value = value.replace(sid, short(sid) + "...")
    value = _QUOTED_PATH.sub(lambda m: m[0][0] + "<path>" + m[0][0], value)
    return _PATH.sub("<path>", value)


def answer(
    data: dict[str, Any] | None, sid: str | None, windows: dict[str, Any] | None
) -> dict[str, Any] | None:
    """The `F budget` answer, field by field. `sid`: the session id the run
    used, removed from every text field. `windows`: the helper's budget
    windows; without them the answer carries no usage values."""
    if data is None:
        return None
    out = {k: scrub(data[k], sid) for k in ANSWER_FIELDS if k in data}
    usage = data.get("usage")
    if isinstance(usage, dict) and windows:
        out["usage"] = {w: _window(usage.get(w)) for w in windows}
    return out
