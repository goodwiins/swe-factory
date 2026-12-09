"""Why a failing GitHub Actions job failed, from two gh api answers:
`repos/{slug}/check-runs/{job}/annotations` and
`repos/{slug}/actions/jobs/{job}`. For Actions the check-run id is the job id.

Every value that reaches the page is checked: messages and step names are
cut and stripped of control characters.
"""

from __future__ import annotations

import re
from typing import Any

MESSAGES = 3
MESSAGE_CHARS = 1000
_STEP_CHARS = 120
_CONTROL = re.compile(r"[\x00-\x1f\x7f-\x9f]")
_JOB_URL = re.compile(
    r"https://github\.com/([A-Za-z0-9._-]{1,100}/[A-Za-z0-9._-]{1,100})"
    r"/actions/runs/[0-9]{1,20}/job/([0-9]{1,20})/?(?:\?[A-Za-z0-9=&_.-]{0,200})?"
)
# When no step failed, the step that stopped the job.
_STOPPED = ("cancelled", "timed_out")


def clean(value: str, cap: int) -> str:
    """`value` without control characters, cut to `cap` characters."""
    return _CONTROL.sub("", value)[:cap]


def _text(value: Any, cap: int) -> str | None:
    if not isinstance(value, str) or not value:
        return None
    return clean(value, cap) or None


def job_of(url: Any, slug: str | None) -> str | None:
    """The job id of an Actions job URL on `slug` (owner/repo compared
    without case), else None."""
    if not isinstance(url, str) or not slug:
        return None
    m = _JOB_URL.fullmatch(url)
    return m.group(2) if m and m.group(1).lower() == slug.lower() else None


def annotations(data: Any) -> list[str]:
    """The failure-level messages, at most MESSAGES. Raises ValueError when
    the answer is not a list."""
    if not isinstance(data, list):
        raise ValueError("annotations answer is not a list")
    out: list[str] = []
    for a in data:
        if isinstance(a, dict) and a.get("annotation_level") == "failure":
            msg = _text(a.get("message"), MESSAGE_CHARS)
            if msg:
                out.append(msg)
        if len(out) == MESSAGES:
            break
    return out


def steps(data: Any) -> tuple[str | None, int]:
    """(name of the first failed step, or else of the first cancelled or
    timed-out step; number of steps). Raises ValueError when the answer is
    not a job."""
    if not isinstance(data, dict) or not isinstance(data.get("steps"), list):
        raise ValueError("job answer has no steps")
    items = [s for s in data["steps"] if isinstance(s, dict)]
    first = next((s for s in items if s.get("conclusion") == "failure"), None)
    if first is None:
        first = next((s for s in items if s.get("conclusion") in _STOPPED), None)
    return (_text(first.get("name"), _STEP_CHARS) if first else None), len(items)


def summary(messages: list[str], job: tuple[str | None, int] | None) -> dict[str, Any]:
    """{"step", "messages", "not_started"}. `messages` comes from
    annotations(), `job` from steps(), or None when its read failed."""
    step, count = job if job is not None else (None, -1)
    return {"step": step, "messages": messages, "not_started": count == 0}
