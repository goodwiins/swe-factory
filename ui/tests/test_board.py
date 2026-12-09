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
    # Hold, blocked and escalated all need you, as the Needs you chip says.
    for job in ("j-hold", "j-blocked", "j-esc"):
        assert job in needs
    assert "j-hold" not in _column(html, "build")
    pr = _column(html, "pr")
    assert "j-pushed" in pr and "j-pr" in pr
    assert 'Needs you <span class="count">3<' in html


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
