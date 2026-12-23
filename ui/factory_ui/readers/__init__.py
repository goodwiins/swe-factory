"""Readers: pure functions from files under the factory root to dicts."""

from __future__ import annotations

import json
import math
import re
from typing import Any


def as_dict(value: Any) -> dict[str, Any]:
    """`value` when it is a JSON object, else an empty one."""
    return value if isinstance(value, dict) else {}


def as_list(value: Any) -> list[Any]:
    """`value` when it is a JSON array, else an empty one."""
    return value if isinstance(value, list) else []


_ROUND = re.compile(r"[0-9]{1,9}")


def is_round(value: Any) -> bool:
    """A round key: ASCII digits only. str.isdigit() also accepts digits
    int() refuses (superscripts, other scripts), which would raise later."""
    return isinstance(value, (str, int)) and bool(_ROUND.fullmatch(str(value)))


def natural(key: str) -> list[Any]:
    """Sort key that puts round-2 before round-10 and archive 2 before 10."""
    return [int(t) if t.isdigit() else t for t in re.split(r"([0-9]+)", key)]


def _no_constant(name: str) -> Any:
    raise ValueError(f"{name} is not valid JSON")


def _finite(text: str) -> float:
    value = float(text)
    if not math.isfinite(value):
        raise ValueError(f"{text} is out of range")
    return value


def loads(text: str, finite: bool = True) -> Any:
    """json.loads that refuses NaN, Infinity and numbers that overflow to
    them: Python accepts them, but they break age arithmetic and cannot be
    sent back as JSON. Nesting too deep for the decoder is malformed too.
    `finite=False` accepts them as the helper's plain json.loads does, for a
    caller that only counts and returns none of the values."""
    try:
        if finite:
            value = json.loads(text, parse_constant=_no_constant, parse_float=_finite)
        else:
            value = json.loads(text)
    except RecursionError as e:
        raise ValueError("JSON nested too deeply") from e
    _check_depth(value)
    return value


# Far below the encoder's own limit, so whatever a reader returns can always
# be sent back as JSON (json.loads accepts deeper nesting than json.dumps).
MAX_DEPTH = 64


def _check_depth(value: Any) -> None:
    stack = [(value, 1)]
    while stack:
        item, depth = stack.pop()
        if isinstance(item, (dict, list)):
            if depth > MAX_DEPTH:
                raise ValueError("JSON nested too deeply")
            children = item.values() if isinstance(item, dict) else item
            stack.extend((c, depth + 1) for c in children)
