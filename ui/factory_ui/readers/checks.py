"""PR checks: `gh pr list --json number,headRefOid,statusCheckRollup` turned
into one summary per open PR.

Every value that reaches the page is checked: names are cut and stripped of
control characters, states come from closed sets, and a link is kept only
when it is an https://github.com/ URL.
"""

from __future__ import annotations

import re
from typing import Any

PR_LIMIT = 100
CHECKS_CAP = 60
_NAME_CHARS = 120
_CONTROL = re.compile(r"[\x00-\x1f\x7f-\x9f]")
_SHA = re.compile(r"^[0-9a-f]{40}$")
_URL = re.compile(r"^https://github\.com/[A-Za-z0-9._/-]{1,300}$")

# CheckRun conclusions (status COMPLETED) and StatusContext states, by what
# they mean for the PR.
_PASS = {"SUCCESS", "NEUTRAL"}
_SKIP = {"SKIPPED"}
_FAIL = {"FAILURE", "TIMED_OUT", "CANCELLED", "ACTION_REQUIRED", "STARTUP_FAILURE", "STALE", "ERROR"}
_PENDING = {"PENDING", "EXPECTED"}
# Worst first: the order the page lists checks in.
ORDER = ("fail", "pending", "pass", "skipped")


def _text(value: Any) -> str | None:
    if not isinstance(value, str) or not value:
        return None
    return _CONTROL.sub("", value)[:_NAME_CHARS]


def _state(c: dict[str, Any]) -> str:
    if c.get("__typename") == "StatusContext":
        st = c.get("state")
        if st in _PASS:
            return "pass"
        if st in _FAIL or st == "FAILURE":
            return "fail"
        return "pending"
    if c.get("status") != "COMPLETED":
        return "pending"
    concl = c.get("conclusion")
    if concl in _PASS:
        return "pass"
    if concl in _SKIP:
        return "skipped"
    if concl in _FAIL:
        return "fail"
    return "pending"


def _check(c: Any) -> dict[str, Any] | None:
    if not isinstance(c, dict):
        return None
    name = _text(c.get("name")) or _text(c.get("context"))
    if name is None:
        return None
    url = c.get("detailsUrl") or c.get("targetUrl")
    return {
        "name": name,
        "workflow": _text(c.get("workflowName")),
        "state": _state(c),
        "url": url if isinstance(url, str) and _URL.fullmatch(url) else None,
    }


def summarize_pr(rollup: Any) -> dict[str, Any]:
    """{"state", "counts", "checks"}: state is the PR's worst check (fail,
    then pending, then pass; "none" with no checks)."""
    items = [x for x in (_check(c) for c in (rollup if isinstance(rollup, list) else [])) if x]
    counts = {k: sum(1 for x in items if x["state"] == k) for k in ORDER}
    state = next((k for k in ("fail", "pending") if counts[k]), "pass" if counts["pass"] else "none")
    if state == "none" and counts["skipped"]:
        state = "pass"
    items.sort(key=lambda x: (ORDER.index(x["state"]), x["workflow"] or "", x["name"]))
    return {"state": state, "counts": counts, "checks": items[:CHECKS_CAP], "more": max(0, len(items) - CHECKS_CAP)}


def summarize(data: Any) -> dict[str, dict[str, Any]]:
    """{PR number as text: summary} for each PR in gh's answer. Raises
    ValueError when the answer is not a list."""
    if not isinstance(data, list):
        raise ValueError("gh answer is not a list")
    out: dict[str, dict[str, Any]] = {}
    for pr in data[:PR_LIMIT]:
        if not isinstance(pr, dict):
            continue
        n = pr.get("number")
        if isinstance(n, bool) or not isinstance(n, int) or not 0 < n < 10**9:
            continue
        s = summarize_pr(pr.get("statusCheckRollup"))
        head = pr.get("headRefOid")
        s["head"] = head[:12] if isinstance(head, str) and _SHA.fullmatch(head) else None
        out[str(n)] = s
    return out
