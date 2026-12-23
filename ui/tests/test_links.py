"""Links to the GitHub PR and the Linear issue of each job."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from conftest import ACTIVE, MERGED, PR_OPEN, Factory, Running, start
from dom import render
from factory_ui import config, links
from factory_ui.readers import profiles

PR = "https://github.com/goodwiins/NOUS-Research-Assistant/pull/"
ISSUE = "https://linear.app/goodwiinz/issue/"
ODD = "2026-01-22-example-odd-links"


NOUS = {"nous": "goodwiins/NOUS-Research-Assistant"}


def test_bases_are_fixed() -> None:
    assert config.LINEAR_ISSUE_URL == ISSUE
    assert not hasattr(config, "PR_URL")  # GOO-891: from the profile only


def test_the_default_profile_links_only_from_its_profile() -> None:
    """GOO-891: a NOUS job links to the repo its profile names, and gets no
    PR link when profiles.read has no entry for it (a nous.json that does
    not read; a missing one is the built-in repo, GOO-899)."""
    other = {"nous": "someone/fork"}
    assert links.add({"id": ACTIVE, "pr": 7}, other)["pr_url"] == "https://github.com/someone/fork/pull/7"
    assert links.add({"id": ACTIVE, "pr": 7}, {})["pr_url"] is None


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
    row = links.add({"id": ACTIVE, "pr": pr, "linear": linear}, NOUS)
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


def test_file_text_links_only_to_github_and_linear(tmp_path: Path) -> None:
    """Spec, review and PR-body text is written by agents: only a GitHub or a
    Linear https link becomes a link, opened in a new tab. Any other URL shows
    as text, in full, so the owner sees where it points."""
    text = (
        "[pr](https://github.com/o/r/pull/1) "
        "[issue](https://linear.app/t/issue/GOO-1) "
        "[other](https://example.org/x) "
        "[plain](http://github.com/o/r) "
        "[lookalike](https://github.com.evil.example/o) "
        "[userinfo](https://github.com@evil.example/o) "
        "[section](#notes)"
    )
    out = render("markdown", {"text": text}, tmp_path)
    assert out["hrefs"] == [
        "https://github.com/o/r/pull/1",
        "https://linear.app/t/issue/GOO-1",
        "#notes",
    ]
    html = out["html"]
    new_tab = 'target="_blank" rel="noopener noreferrer"'
    assert f'<a href="https://github.com/o/r/pull/1" {new_tab}>pr</a>' in html
    assert f'<a href="https://linear.app/t/issue/GOO-1" {new_tab}>issue</a>' in html
    # An in-page anchor stays on the page.
    assert '<a href="#notes">section</a>' in html
    for url in (
        "https://example.org/x",
        "http://github.com/o/r",
        "https://github.com.evil.example/o",
        "https://github.com@evil.example/o",
    ):
        assert url in out["text"]


SWE = "https://github.com/goodwiins/swe-factory"
OTHER = "2026-01-23-example-other-repo"


def _profile(root: Path, name: str, slug: object) -> None:
    folder = root / "repos"
    folder.mkdir(exist_ok=True)
    (folder / f"{name}.json").write_text(json.dumps({"name": name, "gh_repo": slug}))


def _other_repo_job(factory: Factory, repo: object, pr: int = 7) -> None:
    folder = factory.root / "jobs" / OTHER
    folder.mkdir()
    cache = {"id": OTHER, "phase": "pr-open", "pr": pr, "repo": repo, "linear": "GOO-7"}
    (folder / "job.json").write_text(json.dumps({"id": OTHER, "cache": cache}))


def test_a_job_links_its_pr_in_its_own_repo(factory: Factory, tmp_path: Path) -> None:
    _profile(factory.root, "swe-factory", "goodwiins/swe-factory")
    _other_repo_job(factory, "swe-factory")
    for running in start(factory):
        rows = {r["id"]: r for r in running.get("/api/jobs").json()["rows"]}
        assert rows[OTHER]["repo"] == "swe-factory"
        assert rows[OTHER]["repo_url"] == SWE
        assert rows[OTHER]["pr_url"] == SWE + "/pull/7"
        # A job with no `repo` in its cache is NOUS, as in the helper.
        assert rows[PR_OPEN]["repo"] == "nous"
        assert rows[PR_OPEN]["pr_url"] == PR + "42"
        detail = running.get(f"/api/jobs/{OTHER}").json()
        assert detail["row"]["pr_url"] == SWE + "/pull/7"


@pytest.mark.parametrize(
    ("repo", "slug"),
    [
        ("swe-factory", None),  # no profile on this Mac
        ("swe-factory", "https://evil.example/x"),  # a slug that is not owner/repo
        ("../nous", "goodwiins/swe-factory"),  # a repo value that is not a name
        (["swe-factory"], "goodwiins/swe-factory"),
    ],
)
def test_an_unknown_repo_gets_no_pr_link(
    factory: Factory, repo: object, slug: object
) -> None:
    if slug is not None:
        _profile(factory.root, "swe-factory", slug)
    _other_repo_job(factory, repo)
    for running in start(factory):
        rows = {r["id"]: r for r in running.get("/api/jobs").json()["rows"]}
        row = rows[OTHER]
        # Never a link into another repo's PR with the same number.
        assert row.get("pr_url") is None
        assert row.get("linear_url") in (None, ISSUE + "GOO-7")


def test_a_job_only_linear_knows_has_an_unknown_repo() -> None:
    row = links.add({"id": ACTIVE, "repo": None, "pr": 5, "linear": "GOO-5"})
    assert row["repo_url"] is None and row["pr_url"] is None
    assert row["linear_url"] == ISSUE + "GOO-5"


def test_with_no_nous_json_nous_is_the_builtin_repo(tmp_path: Path) -> None:
    """GOO-899: as the helper's read_profile: no repos/nous.json (or no
    repos folder) is NOUS's built-in profile; a nous.json that does not read
    or names another repo wins over it."""
    root = tmp_path / "factory"
    root.mkdir()
    builtin = {"nous": profiles.DEFAULT_GH_REPO}
    assert profiles.read(root) == builtin
    _profile(root, "swe-factory", "goodwiins/swe-factory")
    assert profiles.read(root) == {**builtin, "swe-factory": "goodwiins/swe-factory"}
    _profile(root, "nous", "someone/fork")
    assert profiles.read(root)["nous"] == "someone/fork"
    for bad in ("{not json", json.dumps({"name": "nous", "gh_repo": "https://evil.example/x"}),
                json.dumps({"name": "other", "gh_repo": "goodwiins/swe-factory"})):
        (root / "repos" / "nous.json").write_text(bad)
        assert "nous" not in profiles.read(root), bad
    assert profiles.SLUG.fullmatch(profiles.DEFAULT_GH_REPO)


def test_a_nous_job_links_its_pr_without_nous_json(factory: Factory) -> None:
    """GOO-899: the helper builds a NOUS job on its built-in profile when
    repos/nous.json is missing; the UI links that job's PR there too. A
    nous.json that does not read still gives no link."""
    (factory.root / "repos" / "nous.json").unlink()
    for running in start(factory):
        rows = {r["id"]: r for r in running.get("/api/jobs").json()["rows"]}
        assert rows[PR_OPEN]["pr_url"] == PR + "42"
        assert rows[MERGED]["pr_url"] == PR + "41"
        assert running.get(f"/api/jobs/{PR_OPEN}").json()["row"]["pr_url"] == PR + "42"
    (factory.root / "repos" / "nous.json").write_text("{not json")
    for running in start(factory):
        rows = {r["id"]: r for r in running.get("/api/jobs").json()["rows"]}
        assert rows[PR_OPEN]["pr_url"] is None
