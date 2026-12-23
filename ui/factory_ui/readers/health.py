"""The `F doctor` answer, field by field, with the problems first."""

from __future__ import annotations

from typing import Any

from . import as_dict, as_list

TOP_FIELDS = ("host", "key_file", "key", "linear", "jobs_in_linear")
VERIFY_FIELDS = (
    "mode",
    "since",
    "tools",
    "inbound_blocked",
    "residuals",
    "leftovers",
)


def doctor(data: dict[str, Any] | None) -> dict[str, Any] | None:
    if data is None:
        return None
    out: dict[str, Any] = {k: data[k] for k in TOP_FIELDS if k in data}
    verify = data.get("verify")
    if isinstance(verify, dict):
        out["verify"] = {k: verify[k] for k in VERIFY_FIELDS if k in verify}
    return out


def failure(command: dict[str, Any] | None) -> str | None:
    """The doctor run as a problem when it gave no answer: a timeout, an
    error, a helper bug. None when it answered or is still running."""
    if command is None:
        return None
    status = command.get("status")
    if status in ("answer", "loading"):
        return None
    out = f"F doctor failed: {status or 'no answer'}"
    if command.get("error"):
        out += f": {command['error']}"
    if command.get("exit") is not None:
        out += f" (exit {command['exit']})"
    return out


def problems(data: dict[str, Any] | None, command: dict[str, Any] | None = None) -> list[str]:
    """The doctor run's failure (`command`), then `verify.problems`, then a
    Linear status other than ok, then a key that is not present."""
    failed = failure(command)
    out = [failed] if failed else []
    if data is None:
        return out
    verify = as_dict(data.get("verify"))
    out += [str(p) for p in as_list(verify.get("problems")) if p]
    linear = data.get("linear")
    if linear is not None and linear != "ok":
        out.append(str(linear))
    key = data.get("key")
    if key is not None and not str(key).startswith("present"):
        out.append(f"key: {key}")
    return out
