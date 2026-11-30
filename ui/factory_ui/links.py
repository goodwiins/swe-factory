"""Links to a job's GitHub PR and Linear issue.

The server builds each URL from a fixed base (config) and a value that
matched a closed pattern; any other value gets no link. The page only
links URLs that start with https://.
"""

from __future__ import annotations

import re
from typing import Any

from . import config

_PR = re.compile(r"^[1-9][0-9]{0,8}$")
_ISSUE = re.compile(r"^[A-Z][A-Z0-9]{1,9}-[0-9]{1,9}$")


def _pr(value: Any) -> str | None:
    if isinstance(value, bool) or not isinstance(value, (int, str)):
        return None
    text = str(value)
    return config.PR_URL + text if _PR.fullmatch(text) else None


def _issue(value: Any) -> str | None:
    if isinstance(value, str) and _ISSUE.fullmatch(value):
        return config.LINEAR_ISSUE_URL + value
    return None


def add(row: dict[str, Any]) -> dict[str, Any]:
    """`row` with `pr_url` and `linear_url` (None when there is no valid
    value). A row with neither field (unreadable, no cache) is unchanged."""
    if "pr" not in row and "linear" not in row:
        return row
    return {**row, "pr_url": _pr(row.get("pr")), "linear_url": _issue(row.get("linear"))}
