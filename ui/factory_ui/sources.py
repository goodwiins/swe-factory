"""The one place the server gets the Jobs rows and the backtests block.

The Jobs rows are this Mac's job.json files, with the live values of
`F --read-only list` on top when the server has them. The backtests block
still reads files: `F stats` prints no rows. The server and the frontend use
only the shapes returned here.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from .readers import jobs, live, verifier


def jobs_rows(
    root: Path,
    now: float | None = None,
    live_rows: list[dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """One row per job with the `F list` fields under its names (id, phase,
    round, pr, home, lease) plus the UI's extra fields. With `live_rows`
    (parsed `F --read-only list`), the live values win and jobs only Linear
    knows are added (readers.live.merge)."""
    rows = jobs.read_jobs(root, now=now)
    return rows if live_rows is None else live.merge(rows, live_rows)


def backtests_block(root: Path) -> dict[str, Any]:
    """The `F stats` verify.backtests block, under its key names. It may
    carry one extra key, `listing` ({"rows", "skipped", "truncated"}), the
    rows the Verifier view lists; the server takes it off the block. A source
    without rows (F stats prints none) leaves it out and the list is empty."""
    return verifier.backtests(root)
