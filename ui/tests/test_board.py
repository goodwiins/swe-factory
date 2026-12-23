"""The jobs board: which column a job lands in, folding, and what a screen
reader hears. Rendered under node with the DOM harness."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from dom import render


def _row(job: str, phase: str, **kw: Any) -> dict[str, Any]:
    return {"id": job, "group": "cached", "phase": phase, "round": 1, "max_rounds": 3, "home": "mini", "title": "title of " + job, **kw}


ROWS = [
    _row("j-spec", "build"),
    _row("j-hold", "build", hold="waiting on design"),
    _row("j-blocked", "blocked"),
    _row("j-esc", "escalated", kind="POLICY"),
    _row("j-pushed", "pushed"),
    _row("j-pr", "pr-open", pr=7, pr_url="https://github.com/o/r/pull/7"),
    _row("j-merged", "merged"),
    _row("j-closed", "closed"),
]


def _board(tmp_path: Path, **ui: Any) -> str:
    out = render("jobs", {"rows": ROWS, "source": "cache", "ui": {"layout": "board", **ui}}, tmp_path)
    html: str = out["html"]
    return html


def _column(html: str, key: str) -> str:
    m = re.search(r'<section[^>]*data-phase="' + key + r'".*?</section>', html, re.S)
    assert m, key
    return m.group(0)


def test_columns_match_the_chip_buckets(tmp_path: Path) -> None:
    html = _board(tmp_path)
    needs = _column(html, "needs")
    # An older blocked job without dependencies still needs an owner.
    for job in ("j-blocked", "j-esc"):
        assert job in needs
    assert "j-hold" in _column(html, "waiting") and "j-hold" not in needs
    pr = _column(html, "pr")
    assert "j-pushed" in pr and "j-pr" in pr
    assert 'Needs you <span class="count">2<' in html


def test_owner_queue_agrees_across_list_chips_and_board(tmp_path: Path) -> None:
    rows = [
        _row("pr-ask", "pr-open", owner_status="decision"),
        _row("protected", "escalated", owner_status="terminal"),
        _row("collected", "escalated", owner_status="captured"),
        _row("delivery", "pr-open", owner_status="processing"),
        _row("stale", "escalated", owner_status="checking"),
        _row("paused", "build", owner_status="held"),
        _row("dependent", "blocked", owner_status="dependency"),
        _row("cached", "blocked", waits_on=[{"job": "other"}]),
        _row("finished", "merged", hold="old"),
    ]

    def view(**ui: str) -> str:
        return render("jobs", {"rows": rows, "source": "live", "ui": ui}, tmp_path)["html"]

    board = view(layout="board")
    for section in (view(filter="needs"), _column(board, "needs")):
        assert "Owner decision" in section and "Owner terminal required" in section
        assert "collected" not in section and "dependent" not in section
    for section in (view(filter="waiting"), _column(board, "waiting")):
        assert "pr-ask" not in section and "protected" not in section
        for label in ("Reply captured", "Processing reply", "Checking decision", "On hold"):
            assert label in section
        assert section.count("Waiting on jobs") == 2
    assert 'Needs you <span class="count">2<' in board
    assert 'Waiting <span class="count">6<' in board


def test_finished_columns_fold_by_default_and_name_their_count(tmp_path: Path) -> None:
    html = _board(tmp_path)
    merged = _column(html, "merged")
    assert "col-folded" in merged and "j-merged" not in merged
    assert 'aria-label="Merged, 1 job"' in merged
    assert 'aria-expanded="false"' in merged
    # Empty columns stay folded and say so.
    assert 'aria-label="Spec, 0 jobs"' in _column(html, "spec")


def test_a_click_opens_a_finished_column_even_while_searching(tmp_path: Path) -> None:
    html = _board(tmp_path, query="j-", folds={"merged": False})
    merged = _column(html, "merged")
    assert "col-folded" not in merged and "j-merged" in merged


def test_done_filter_opens_finished_columns(tmp_path: Path) -> None:
    html = _board(tmp_path, filter="done")
    assert "j-merged" in _column(html, "merged")
    assert "j-closed" in _column(html, "closed")


def test_card_links_to_the_job_and_keeps_its_text_selectable(tmp_path: Path) -> None:
    html = _board(tmp_path)
    assert 'href="#/jobs/j-pr"' in html
    assert 'href="https://github.com/o/r/pull/7"' in html
    # Title and id are links of their own, so a modified or middle click
    # opens the job in a new tab and their text can still be selected.
    assert '<a class="card-title" href="#/jobs/j-pr" draggable="false"' in html
    assert '<a class="card-id mono" href="#/jobs/j-pr" draggable="false"' in html
