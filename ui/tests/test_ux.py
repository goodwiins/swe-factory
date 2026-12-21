"""UX of the views: grouping, filters, search, round matrix, relative
times and page titles. Rendered under node with the DOM harness."""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import time
from pathlib import Path
from typing import Any

import pytest
from conftest import ACTIVE, ESCALATED, MERGED, PR_OPEN, PKG_ROOT, Running
from dom import render

NODE = shutil.which("node")


def _row(job: str, phase: str, **kw: Any) -> dict[str, Any]:
    return {
        "id": job,
        "group": "cached",
        "phase": phase,
        "round": 1,
        "max_rounds": 3,
        "pr": kw.pop("pr", None),
        "home": "mini",
        "title": kw.pop("title", "title of " + job),
        "linear": kw.pop("linear", None),
        "age_s": 60,
        "cache_age_s": 60,
        "live": True,
        "lease_state": None,
        **kw,
    }


ROWS = [
    _row("2026-01-01-old-build", "build"),
    _row("2026-01-05-new-build", "review"),
    _row("2026-01-02-needs-owner", "escalated", kind="POLICY"),
    _row("2026-01-03-on-hold", "build", hold="waiting on the owner"),
    _row("2026-01-04-open-pr", "pr-open", pr=77, linear="GOO-9"),
    _row("2026-01-06-shipped", "merged", pr=70),
    _row("2026-01-07-dropped", "abandoned"),
]


def _jobs(tmp_path: Path, ui: dict | None = None, rows: list | None = None) -> dict:
    data = {"rows": ROWS if rows is None else rows, "source": "live", "command": {}}
    if ui is not None:
        data["ui"] = ui
    return render("jobs", data, tmp_path)


# ---------------------------------------------------------------- jobs --


def test_jobs_are_grouped_by_what_they_need(tmp_path: Path) -> None:
    html = _jobs(tmp_path)["html"]
    heads = [html.index("<h2>" + x) for x in ("Needs you", "Waiting", "In flight", "PR open", "Done")]
    assert heads == sorted(heads)
    needs = html[heads[0] : heads[1]]
    assert "2026-01-02-needs-owner" in needs and "2026-01-03-on-hold" not in needs
    assert "2026-01-03-on-hold" in html[heads[1] : heads[2]]
    # Done is folded away by default.
    assert '<details class="done">' in html
    assert "Done (2)" in html


def test_newest_job_first_in_a_group(tmp_path: Path) -> None:
    html = _jobs(tmp_path)["html"]
    assert html.index("2026-01-05-new-build") < html.index("2026-01-01-old-build")


def test_filter_chips_carry_counts_and_state(tmp_path: Path) -> None:
    out = _jobs(tmp_path)
    for label in ("All 7", "Needs you 1", "Waiting 1", "In flight 2", "PR open 1", "Done 2"):
        assert label in out["text"], label
    assert 'aria-pressed="true"' in out["html"]
    out = _jobs(tmp_path, {"filter": "pr"})
    assert "2026-01-04-open-pr" in out["text"]
    assert "2026-01-01-old-build" not in out["text"]
    # A single group shows flat, Done included.
    out = _jobs(tmp_path, {"filter": "done"})
    assert "2026-01-06-shipped" in out["text"] and "<details" not in out["html"]


@pytest.mark.parametrize(
    ("query", "want"),
    [
        ("open-pr", "2026-01-04-open-pr"),
        ("GOO-9", "2026-01-04-open-pr"),
        ("#77", "2026-01-04-open-pr"),
        ("title of 2026-01-05", "2026-01-05-new-build"),
        ("REVIEW", "2026-01-05-new-build"),
    ],
)
def test_search_matches_id_title_linear_pr_and_phase(
    tmp_path: Path, query: str, want: str
) -> None:
    text = _jobs(tmp_path, {"query": query})["text"]
    ids = [r["id"] for r in ROWS if r["id"] in text]
    assert ids == [want]


def test_search_box_keeps_its_value_and_has_a_shortcut_hint(tmp_path: Path) -> None:
    html = _jobs(tmp_path, {"query": "GOO-9"})["html"]
    assert 'id="job-search"' in html and 'value="GOO-9"' in html
    assert 'type="search"' in html
    assert "aria-label" in html


def test_no_match_says_so_and_offers_a_clear(tmp_path: Path) -> None:
    out = _jobs(tmp_path, {"query": "zzz-nothing"})
    assert "No jobs match" in out["text"] and "zzz-nothing" in out["text"]
    assert "Clear filter" in out["text"]


def test_no_jobs_at_all(tmp_path: Path) -> None:
    out = _jobs(tmp_path, rows=[])
    assert "No jobs yet" in out["text"]


MULTI = [
    _row("2026-01-01-nous-build", "build", repo="nous"),
    _row("2026-01-02-swe-build", "build", repo="swe-factory"),
    _row("2026-01-03-swe-pr", "pr-open", pr=7, repo="swe-factory"),
    {**_row("2026-01-04-remote", "build"), "group": "live-only", "repo": None},
]


def test_one_repo_shows_no_repo_picker_or_tags(tmp_path: Path) -> None:
    rows = [_row("2026-01-01-a", "build", repo="nous"), {**_row("2026-01-02-b", "build"), "repo": None}]
    out = _jobs(tmp_path, rows=rows)
    assert 'id="job-repo"' not in out["html"]
    assert 'class="repo' not in out["html"]


def test_several_repos_get_a_picker_with_counts_and_tags(tmp_path: Path) -> None:
    out = _jobs(tmp_path, rows=MULTI)
    html, text = out["html"], out["text"]
    assert 'id="job-repo"' in html
    for label in ("All repos (4)", "nous (1)", "swe-factory (2)", "repo unknown (1)"):
        assert label in text, label
    # Unknown sorts last.
    assert text.index("swe-factory (2)") < text.index("repo unknown (1)")
    assert '<span class="repo" title="Repo: swe-factory">swe-factory</span>' in html
    assert "repo ?" in text


def test_the_repo_picker_filters_and_keeps_its_counts(tmp_path: Path) -> None:
    out = _jobs(tmp_path, {"repo": "swe-factory"}, rows=MULTI)
    text = out["text"]
    assert "2026-01-02-swe-build" in text and "2026-01-03-swe-pr" in text
    assert "2026-01-01-nous-build" not in text and "2026-01-04-remote" not in text
    assert "All 2" in text and "nous (1)" in text
    assert '<option value="swe-factory" selected="selected">' in out["html"]
    # Search finds a repo by name too.
    text = _jobs(tmp_path, {"query": "swe-factory"}, rows=MULTI)["text"]
    assert "2026-01-02-swe-build" in text and "2026-01-01-nous-build" not in text


def test_a_repo_with_no_jobs_left_falls_back_to_all(tmp_path: Path) -> None:
    text = _jobs(tmp_path, {"repo": "gone"}, rows=MULTI)["text"]
    assert "2026-01-01-nous-build" in text and "All 4" in text


def test_no_match_in_a_repo_names_it(tmp_path: Path) -> None:
    text = _jobs(tmp_path, {"repo": "nous", "query": "pr"}, rows=MULTI)["text"]
    assert "No jobs match" in text and "in nous" in text and "Clear filters" in text


def test_rendered_fixture_jobs_keep_their_groups(running: Running, tmp_path: Path) -> None:
    data = running.get("/api/jobs").json()
    html = render("jobs", data, tmp_path)["html"]
    assert html.index(ESCALATED) < html.index(ACTIVE) < html.index(PR_OPEN) < html.index(MERGED)


# ----------------------------------------------------------------- job --


def test_rounds_are_one_matrix_with_mismatches_marked(
    running: Running, tmp_path: Path
) -> None:
    detail = running.get(f"/api/jobs/{ACTIVE}").json()
    out = render("job", {"detail": detail, "texts": {}, "open": [], "raw": []}, tmp_path)
    html, text = out["html"], out["text"]
    assert "<th>Round 1</th>" in html
    assert html.count("<th>Lens</th>") == 1
    # security: job.json says CHANGES, the file says PASS.
    assert "mismatch" in text and "file: PASS" in text


def test_artifacts_are_grouped_by_round(running: Running, tmp_path: Path) -> None:
    detail = running.get(f"/api/jobs/{PR_OPEN}").json()
    out = render("job", {"detail": detail, "texts": {}, "open": [], "raw": []}, tmp_path)
    html = out["html"]
    assert html.index("Job files") < html.index("<h3>Round 1</h3>") < html.index("<h3>Round 2</h3>")
    round2 = html[html.index("<h3>Round 2</h3>") :]
    assert "review-code" in round2


def test_job_header_reads_as_facts(running: Running, tmp_path: Path) -> None:
    detail = running.get(f"/api/jobs/{PR_OPEN}").json()
    text = render("job", {"detail": detail, "texts": {}, "open": [], "raw": []}, tmp_path)["text"]
    assert "round 2 of 3" in text
    assert "#42" in text


def test_job_header_links_the_sessions_after_the_cache_age(running: Running, tmp_path: Path) -> None:
    detail = running.get(f"/api/jobs/{PR_OPEN}").json()
    detail["row"]["sessions"] = [
        {"short": "1079d46b", "url": "https://claude.ai/code/session_012ogwfWLgdmySPzzL6tEnqQ"},
        {"short": "ba6a8460", "url": None, "why": "ended"},
        {"short": "c0ffee00", "url": "javascript:alert(1)"},
        {"short": "d00d0000", "url": None},
    ]
    out = render("job", {"detail": detail, "texts": {}, "open": [], "raw": []}, tmp_path)
    html, text = out["html"], out["text"]
    assert text.index("old") < text.index("session 1079d46b")
    assert ('<a href="https://claude.ai/code/session_012ogwfWLgdmySPzzL6tEnqQ" target="_blank" '
            'rel="noopener noreferrer">session 1079d46b</a>') in html
    # A session with no link is muted text that says why, with the reason in full on hover.
    assert "session ba6a8460 (no link: not running here)" in text
    assert re.search(r'<span class="v-muted" title="[^"]*not running on this Mac[^"]*">'
                     r"session ba6a8460 \(no link: not running here\)</span>", html)
    assert "session c0ffee00 (no link)" in text and "javascript:" not in html  # no link without https
    assert "d00d0000" not in text and "+1" in text  # three shown, the rest counted


@pytest.mark.parametrize("why, label, tip", [
    ("ended", "no link: not running here", "not running on this Mac"),
    ("rc-off", "no link: Remote Control off", "Remote Control is off"),
    ("unmatched", "no link: session not found", "No session on this Mac"),
    ("ambiguous", "no link: id not unique", "More than one session"),
    ("made-up", "no link", "No Remote Control link is known"),
    (None, "no link", "No Remote Control link is known"),
])
def test_a_session_without_a_link_says_why(running: Running, tmp_path: Path, why, label, tip) -> None:
    detail = running.get(f"/api/jobs/{PR_OPEN}").json()
    detail["row"]["sessions"] = [{"short": "ba6a8460", "url": None, "why": why}]
    out = render("job", {"detail": detail, "texts": {}, "open": [], "raw": []}, tmp_path)
    assert f"session ba6a8460 ({label})" in out["text"]
    assert tip in out["html"] and "<a href=\"https://claude.ai" not in out["html"]
    assert "\u2014" not in out["text"]


def test_job_json_fields_are_folded(running: Running, tmp_path: Path) -> None:
    detail = running.get(f"/api/jobs/{ACTIVE}").json()
    html = render("job", {"detail": detail, "texts": {}, "open": [], "raw": []}, tmp_path)["html"]
    i = html.index("job.json fields")
    assert html.rfind("<details", 0, i) > html.rfind("</details>", 0, i)


# -------------------------------------------------------- times, titles --


def test_command_freshness_is_relative(running: Running, tmp_path: Path) -> None:
    data = running.get("/api/budget").json()
    text = render("budget", data, tmp_path)["text"]
    assert "updated" in text and "ago" in text
    assert "refresh available" in text


def test_budget_wake_says_how_long(running: Running, tmp_path: Path) -> None:
    data = running.get("/api/budget").json()
    data["answer"] = {"go": False, "why": "x", "wake_at": time.time() + 2 * 86400 + 3600}
    text = render("budget", data, tmp_path)["text"]
    assert "in 2d 1h" in text or "in 2d 0h" in text


def test_backtest_jobs_link_to_their_page(running: Running, tmp_path: Path) -> None:
    data = running.get("/api/verifier").json()
    hrefs = render("verifier", data, tmp_path)["hrefs"]
    jobs = {r["job"] for r in data["rows"] if r.get("job")}
    assert jobs and all(f"#/jobs/{j}" in hrefs for j in jobs)


def _call(expr: str) -> Any:
    if NODE is None:
        pytest.skip("node is not installed")
    assert NODE is not None
    script = (
        "const vm = require('vm'); const fs = require('fs');"
        "const ctx = {}; ctx.globalThis = ctx; vm.createContext(ctx);"
        f"vm.runInContext(fs.readFileSync({json.dumps(str(PKG_ROOT / 'static' / 'app.js'))}, 'utf8'), ctx);"
        f"console.log(JSON.stringify(ctx.FactoryUI.{expr}));"
    )
    out = subprocess.run([NODE, "-e", script], capture_output=True, text=True, timeout=60)
    assert out.returncode == 0, out.stderr
    return json.loads(out.stdout)


def test_page_titles_name_the_view_and_what_needs_you() -> None:
    rows = json.dumps(ROWS + [_row("pr-decision", "pr-open", owner_status="decision")])
    assert _call(f"titleFor({{view: 'jobs'}}, {{rows: {rows}}})") == "Jobs (2 need you) · Factory"
    one = json.dumps(ROWS[2:3])
    assert _call(f"titleFor({{view: 'jobs'}}, {{rows: {one}}})") == "Jobs (1 needs you) · Factory"
    assert _call("titleFor({view: 'jobs'}, {rows: []})") == "Jobs · Factory"
    assert _call("titleFor({view: 'job', id: '2026-01-02-x'}, {})") == "2026-01-02-x · Factory"
    assert _call("titleFor({view: 'health'}, {})") == "Health · Factory"


# ------------------------------------------------------ copy for agent --


def _brief(detail: dict) -> str:
    out: str = _call(f"agentBrief({json.dumps(detail)})")
    return out


def test_job_page_has_a_copy_for_agent_button(running: Running, tmp_path: Path) -> None:
    detail = running.get(f"/api/jobs/{ACTIVE}").json()
    out = render("job", {"detail": detail, "texts": {}, "open": [], "raw": []}, tmp_path)
    assert "Copy for agent" in out["text"]
    assert 'aria-live="polite"' in out["html"]


def test_agent_brief_carries_the_job_facts(running: Running) -> None:
    brief = _brief(running.get(f"/api/jobs/{PR_OPEN}").json())
    assert brief.startswith(f"Factory job {PR_OPEN}\n")
    assert "round 2 of 3" in brief
    assert "https://github.com/goodwiins/NOUS-Research-Assistant/pull/42" in brief
    assert "GOO-1002" in brief
    assert "Round 2: code PASS" in brief
    assert "round-2/review-code" in brief


def test_job_header_and_brief_name_the_repo(running: Running, tmp_path: Path) -> None:
    detail = running.get(f"/api/jobs/{PR_OPEN}").json()
    html = render("job", {"detail": detail, "texts": {}, "open": [], "raw": []}, tmp_path)["html"]
    assert 'href="https://github.com/goodwiins/NOUS-Research-Assistant"' in html
    assert ">nous</a>" in html
    brief = _brief(detail)
    assert "Repo profile: nous https://github.com/goodwiins/NOUS-Research-Assistant" in brief


def test_agent_brief_marks_mismatch_and_verify(running: Running) -> None:
    brief = _brief(running.get(f"/api/jobs/{ACTIVE}").json())
    assert "security CHANGES (file says PASS: mismatch)" in brief
    assert "Round 1 verify (gate): CHANGES" in brief and "diff-finding yes" in brief


def test_agent_brief_quotes_linear_text_and_hides_secrets(running: Running) -> None:
    brief = _brief(running.get(f"/api/jobs/{ESCALATED}").json())
    assert 'Hold (from Linear): "waiting on the owner"' in brief
    for detail_id in (ACTIVE, PR_OPEN, ESCALATED):
        text = _brief(running.get(f"/api/jobs/{detail_id}").json())
        for secret in ("wt-fixture-token-7c1e", "lease-session-fixture-93ab", "docs-fixture-value-41d2"):
            assert secret not in text
        # A brief describes; it never hands the agent an owner command.
        assert "factory/bin" not in text and "F " not in text


SORTABLE = [
    _row("2026-01-01-a", "review", pr=9, linear="GOO-10", age_s=30),
    _row("2026-01-02-b", "build", pr=None, linear="GOO-9", age_s=10),
    _row("2026-01-03-c", "build", pr=12, linear="GOO-100", age_s=20),
]


def _order(out: dict) -> list[str]:
    return [i for i in re.findall(r'href="#/jobs/([0-9a-z-]+)"', out["html"])]


def test_headers_are_sort_buttons_and_mark_the_sorted_one(tmp_path: Path) -> None:
    out = _jobs(tmp_path, {"filter": "flight"}, rows=SORTABLE)
    assert out["html"].count('<button type="button" class="sort"') == 9
    # Newest job first by default.
    assert 'aria-sort="descending"' in out["html"]
    assert _order(out) == ["2026-01-03-c", "2026-01-02-b", "2026-01-01-a"]


@pytest.mark.parametrize(
    ("sort", "want"),
    [
        ({"key": "age_s", "dir": "asc"}, ["2026-01-02-b", "2026-01-03-c", "2026-01-01-a"]),
        # Empty PR last, whichever way round.
        ({"key": "pr", "dir": "asc"}, ["2026-01-01-a", "2026-01-03-c", "2026-01-02-b"]),
        ({"key": "pr", "dir": "desc"}, ["2026-01-03-c", "2026-01-01-a", "2026-01-02-b"]),
        # Linear ids by number, not text: GOO-9 < GOO-10 < GOO-100.
        ({"key": "linear", "dir": "asc"}, ["2026-01-02-b", "2026-01-01-a", "2026-01-03-c"]),
        ({"key": "phase", "dir": "asc"}, ["2026-01-03-c", "2026-01-02-b", "2026-01-01-a"]),
    ],
)
def test_sorting_by_a_column(tmp_path: Path, sort: dict, want: list) -> None:
    out = _jobs(tmp_path, {"filter": "flight", "sort": sort}, rows=SORTABLE)
    assert _order(out) == want
    assert 'aria-sort="' + ("ascending" if sort["dir"] == "asc" else "descending") + '"' in out["html"]


def test_the_phase_picker_filters(tmp_path: Path) -> None:
    out = _jobs(tmp_path, rows=ROWS)
    assert 'id="job-phase"' in out["html"]
    assert "All phases (7)" in out["text"] and "build (2)" in out["text"]
    out = _jobs(tmp_path, {"phase": "build"}, rows=ROWS)
    assert set(_order(out)) == {"2026-01-01-old-build", "2026-01-03-on-hold"}
    text = _jobs(tmp_path, {"phase": "build", "query": "zzz"}, rows=ROWS)["text"]
    assert "in phase build" in text
