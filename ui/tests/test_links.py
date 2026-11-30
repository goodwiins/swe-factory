"""Links to the GitHub PR and the Linear issue of each job."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from conftest import ACTIVE, MERGED, PR_OPEN, Factory, Running, start
from dom import render
from factory_ui import config, links

PR = "https://github.com/goodwiins/NOUS-Research-Assistant/pull/"
ISSUE = "https://linear.app/goodwiinz/issue/"
ODD = "2026-01-22-example-odd-links"


def test_bases_are_fixed() -> None:
    assert config.PR_URL == PR
    assert config.LINEAR_ISSUE_URL == ISSUE


@pytest.mark.parametrize(
    ("pr", "linear", "want"),
    [
        (42, "GOO-1001", (PR + "42", ISSUE + "GOO-1001")),
        (None, None, (None, None)),
        ("42", "goo-1", (PR + "42", None)),
        (0, "GOO-0", (None, ISSUE + "GOO-0")),
        (True, "GOO-1 x", (None, None)),
        (-3, "javascript:alert(1)", (None, None)),
        ("4x2", "GOO-1/../../x", (None, None)),
        (10**12, "GOO-" + "9" * 12, (None, None)),
        (4.2, ["GOO-1"], (None, None)),
    ],
)
def test_link_values_are_validated(pr: object, linear: object, want: tuple) -> None:
    row = links.add({"id": ACTIVE, "pr": pr, "linear": linear})
    assert (row["pr_url"], row["linear_url"]) == want


def test_api_rows_and_detail_carry_links(running: Running) -> None:
    rows = {r["id"]: r for r in running.get("/api/jobs").json()["rows"]}
    assert rows[PR_OPEN]["pr_url"] == PR + "42"
    assert rows[MERGED]["pr_url"] == PR + "41"
    assert rows[ACTIVE]["pr_url"] is None
    assert rows[ACTIVE]["linear_url"] == ISSUE + "GOO-1001"
    detail = running.get(f"/api/jobs/{PR_OPEN}").json()
    assert detail["row"]["pr_url"] == PR + "42"
    assert detail["row"]["linear_url"].startswith(ISSUE + "GOO-")


def test_a_hostile_linear_value_gets_no_link(factory: Factory) -> None:
    folder = factory.root / "jobs" / ODD
    folder.mkdir()
    cache = {"id": ODD, "phase": "build", "pr": "1 onmouseover=x", "linear": "javascript:x"}
    (folder / "job.json").write_text(json.dumps({"id": ODD, "cache": cache}))
    for running in start(factory):
        rows = {r["id"]: r for r in running.get("/api/jobs").json()["rows"]}
        assert rows[ODD]["pr_url"] is None and rows[ODD]["linear_url"] is None


def test_rendered_links_open_in_a_new_tab(running: Running, tmp_path: Path) -> None:
    data = running.get("/api/jobs").json()
    html = render("jobs", data, tmp_path)["html"]
    assert f'href="{PR}42"' in html
    assert f'href="{ISSUE}GOO-1001"' in html
    assert 'target="_blank"' in html
    assert 'rel="noopener noreferrer"' in html
    detail = running.get(f"/api/jobs/{PR_OPEN}").json()
    jhtml = render("job", {"detail": detail}, tmp_path)["html"]
    assert f'href="{PR}42"' in jhtml


def test_page_links_only_https(running: Running, tmp_path: Path) -> None:
    data = running.get("/api/jobs").json()
    for r in data["rows"]:
        if r["id"] == ACTIVE:
            r["linear_url"] = "javascript:alert(1)"
            r["pr_url"] = "http://example.org/pull/1"
    html = render("jobs", data, tmp_path)["html"]
    assert "javascript:" not in html
    assert "http://example.org" not in html
    assert "GOO-1001" in html  # the id still shows, as text
