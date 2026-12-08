"""The helper's constants (`F --read-only constants`), field by field.

The UI keeps no copy of the helper's budget limits, reading ages or port
rules (GOO-886): it reads them from the helper. Each key is checked on its
own, and one the helper did not print (an older helper) or printed in
another shape is None, so the view that needs it says so and the rest
still works.
"""

from __future__ import annotations

import re
from typing import Any

_WINDOW = re.compile(r"^[a-z][a-z0-9_]{0,30}$")
MAX_WINDOWS = 8
MAX_PORTS = 1024
# The keys the port check needs.
PORT_KEYS = ("job_ports", "verify_ports", "verify_deny_ports")


def _int(value: Any, lo: int, hi: int) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value if lo <= value <= hi else None


def _limits(value: Any) -> dict[str, int] | None:
    """{window: percent}, every window named and every limit 1..100."""
    if not isinstance(value, dict) or not value or len(value) > MAX_WINDOWS:
        return None
    out: dict[str, int] = {}
    for k, v in value.items():
        pct = _int(v, 1, 100)
        if not isinstance(k, str) or not _WINDOW.fullmatch(k) or pct is None:
            return None
        out[k] = pct
    return out


def _range(value: Any) -> list[int] | None:
    """[lo, hi], two ports with lo <= hi."""
    if not isinstance(value, list) or len(value) != 2:
        return None
    lo, hi = (_int(v, 1, 65535) for v in value)
    if lo is None or hi is None or lo > hi:
        return None
    return [lo, hi]


def _ports(value: Any) -> list[int] | None:
    if not isinstance(value, list) or not value or len(value) > MAX_PORTS:
        return None
    ports = [_int(v, 1, 65535) for v in value]
    if any(p is None for p in ports):
        return None
    return sorted({p for p in ports if p is not None})


def read(data: Any) -> dict[str, Any]:
    """The constants from `data` (the helper's JSON object, or None when it
    gave none); every key present, None where the helper gave no usable
    value."""
    d = data if isinstance(data, dict) else {}
    return {
        "budget_limits": _limits(d.get("budget_limits")),
        "usage_max_age_s": _int(d.get("usage_max_age_s"), 1, 10**9),
        "usage_trust_s": _int(d.get("usage_trust_s"), 1, 10**9),
        "job_ports": _range(d.get("job_ports")),
        "verify_ports": _range(d.get("verify_ports")),
        "verify_deny_ports": _ports(d.get("verify_deny_ports")),
    }


def from_result(res: dict[str, Any]) -> dict[str, Any]:
    """read() of a runner result: no data unless the run answered."""
    return read(res.get("data") if res.get("status") == "answer" else None)


def failure(res: dict[str, Any]) -> str:
    """Why a constants run gave no usable answer, for a note or a warning."""
    status = res.get("status") or "no answer"
    if status == "answer":
        return "the helper printed no usable value (a helper older than the UI?)"
    out = status + (f": {res['error']}" if res.get("error") else "")
    return out + (f" (exit {res['exit']})" if res.get("exit") is not None else "")
