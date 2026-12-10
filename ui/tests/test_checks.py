"""The GitHub checks of each job's open PR (gh pr list, one read per repo)."""

from __future__ import annotations

import json
import os
import stat
from pathlib import Path
from typing import Any

import pytest
from conftest import MERGED, PR_OPEN, Factory, start
from dom import render
from factory_ui import runner
from factory_ui.readers import checks, profiles

NOUS = "goodwiins/NOUS-Research-Assistant"


def _run(name: str, conclusion: str | None = None, status: str = "COMPLETED", **kw: Any) -> dict:
    return {
        "__typename": "CheckRun",
        "name": name,
        "status": status,
        "conclusion": conclusion,
        "workflowName": kw.get("workflow", "Test Pipeline"),
        "detailsUrl": kw.get("url", "https://github.com/o/r/actions/runs/1/job/2"),
    }


ROLLUP = [
    _run("lint", "SUCCESS"),
    _run("unit", "FAILURE"),
    _run("e2e", None, status="IN_PROGRESS"),
    _run("docs", "SKIPPED"),
    {"__typename": "StatusContext", "context": "coverage", "state": "SUCCESS", "targetUrl": "https://example.org/x"},
]


def test_a_pr_shows_its_worst_check_first() -> None:
    s = checks.summarize_pr(ROLLUP)
    assert s["state"] == "fail"
    assert s["counts"] == {"fail": 1, "pending": 1, "pass": 2, "skipped": 1}
    assert [x["name"] for x in s["checks"]][:2] == ["unit", "e2e"]
    # A link that is not a GitHub https URL is dropped, the check stays.
    cov = next(x for x in s["checks"] if x["name"] == "coverage")
    assert cov["url"] is None and cov["state"] == "pass"


@pytest.mark.parametrize(
    ("rollup", "state"),
    [
        ([], "none"),
        (None, "none"),
        ([_run("a", "SUCCESS"), _run("b", "SKIPPED")], "pass"),
        ([_run("a", "SUCCESS"), _run("b", None, status="QUEUED")], "pending"),
        ([_run("a", "CANCELLED")], "fail"),
        ([{"__typename": "StatusContext", "context": "c", "state": "ERROR"}], "fail"),
        ([{"__typename": "StatusContext", "context": "c", "state": "PENDING"}], "pending"),
    ],
)
def test_check_states(rollup: Any, state: str) -> None:
    assert checks.summarize_pr(rollup)["state"] == state


def test_hostile_values_are_cleaned() -> None:
    s = checks.summarize_pr(
        [
            _run("a\x1b[31m" + "x" * 500, "FAILURE", url="javascript:alert(1)"),
            _run("b", "SUCCESS", url="https://github.com/o/r/a b"),
            {"__typename": "CheckRun"},  # no name: dropped
            "junk",
        ]
    )
    names = [x["name"] for x in s["checks"]]
    assert len(names) == 2 and "\x1b" not in names[0] and len(names[0]) == 120
    assert all(x["url"] is None for x in s["checks"])


def test_summarize_keys_by_pr_number_and_refuses_odd_answers() -> None:
    out = checks.summarize(
        [
            {"number": 42, "headRefOid": "a" * 40, "statusCheckRollup": ROLLUP},
            {"number": True, "statusCheckRollup": []},
            {"number": -1},
            "junk",
        ]
    )
    assert list(out) == ["42"] and out["42"]["head"] == "a" * 12
    with pytest.raises(ValueError):
        checks.summarize({"number": 1})


@pytest.mark.parametrize(
    "slug", ["o/..", "o/.", "-o/r", "o/-r", "o", "o/r/x", "o/r --web", "../r", ""]
)
def test_gh_takes_only_an_owner_repo_slug(slug: str) -> None:
    assert not profiles.SLUG.fullmatch(slug)
    with pytest.raises(ValueError):
        runner.gh_argv("gh", slug)


def test_gh_argv_is_fixed() -> None:
    assert runner.gh_argv("/bin/gh", NOUS) == (
        "/bin/gh", "pr", "list", "--repo", NOUS, "--state", "open", "--limit", "100",
        "--json", "number,headRefOid,statusCheckRollup",
    )


def _fake_gh(tmp_path: Path, body: str, code: int = 0) -> str:
    gh = tmp_path / "gh"
    gh.write_text(
        "#!/bin/sh\n"
        f'printf "%s\\n" "$*" > "{tmp_path}/argv"\n'
        f'env > "{tmp_path}/env"\n'
        f"cat <<'EOF'\n{body}\nEOF\n"
        f'[ {code} = 0 ] || echo "HTTP 401: Bad credentials" >&2\n'
        f"exit {code}\n"
    )
    gh.chmod(gh.stat().st_mode | stat.S_IXUSR)
    return str(gh)


def test_run_checks_runs_gh_with_a_clean_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SECRET_THING", "x")
    gh = _fake_gh(tmp_path, json.dumps([{"number": 7, "statusCheckRollup": [_run("a", "SUCCESS")]}]))
    res = runner.run_checks(gh, NOUS, 10)
    assert res["status"] == "answer" and res["data"]["7"]["state"] == "pass"
    assert (tmp_path / "argv").read_text().startswith(f"pr list --repo {NOUS} --state open")
    env = (tmp_path / "env").read_text()
    assert "SECRET_THING" not in env and "GH_PROMPT_DISABLED=1" in env


def test_run_checks_reports_gh_failures(tmp_path: Path) -> None:
    res = runner.run_checks(_fake_gh(tmp_path, "", code=1), NOUS, 10)
    assert res["status"] == "error" and res["error"] == "HTTP 401: Bad credentials"
    res = runner.run_checks(_fake_gh(tmp_path, "not json"), NOUS, 10)
    assert res["status"] == "error" and res["error"]
    res = runner.run_checks(str(tmp_path / "missing-gh"), NOUS, 10)
    assert res["error"].startswith("could not start gh")


GH_PATH_ERROR = "failed to read configuration: open /srv/example/home/.config/gh/hosts.yml: permission denied"


def _failing_gh(tmp_path: Path) -> str:
    gh = tmp_path / "gh"
    gh.write_text(f"#!/bin/sh\necho '{GH_PATH_ERROR}' >&2\necho 'second line /srv/example/x' >&2\nexit 1\n")
    gh.chmod(gh.stat().st_mode | stat.S_IXUSR)
    return str(gh)


def test_a_gh_error_names_no_path(factory: Factory, tmp_path: Path) -> None:
    """GOO-828: gh's first stderr line reaches the page as the checks error;
    it is scrubbed of file paths as the helper's stderr is."""
    gh = _failing_gh(tmp_path)
    want = "failed to read configuration: open <path> permission denied"
    assert runner.run_checks(gh, NOUS, 10)["error"] == want
    for running in start(factory, checks=runner.Checks(gh)):
        res = running.get("/api/jobs")
    assert b"/srv/example" not in res.body
    assert res.json()["checks_status"][NOUS]["error"] == want
    assert f"PR checks for {NOUS} not shown: {want}" in render("jobs", res.json(), tmp_path)["text"]


class FakeChecks(runner.Checks):
    def __init__(self, answers: dict[str, dict]) -> None:
        super().__init__("gh", failures=runner.Failures(None))
        self.answers = answers
        self.asked: list[list[str]] = []

    def get(self, slugs: list[str], refresh: bool = False) -> dict[str, dict]:
        self.asked.append(slugs)
        return {s: self.answers[s] for s in slugs if s in self.answers}


def _answer(data: dict) -> dict:
    return {"status": "answer", "exit": 0, "data": data, "stderr": "", "error": None, "as_of": 1.0}


def test_rows_and_detail_carry_their_pr_checks(factory: Factory, tmp_path: Path) -> None:
    fake = FakeChecks({NOUS: _answer({"42": checks.summarize_pr(ROLLUP), "41": checks.summarize_pr([])})})
    for running in start(factory, checks=fake):
        data = running.get("/api/jobs").json()
        rows = {r["id"]: r for r in data["rows"]}
        assert rows[PR_OPEN]["checks"]["state"] == "fail"
        # A merged job's PR is not open: no checks read or shown.
        assert "checks" not in rows[MERGED]
        assert fake.asked[0] == [NOUS]
        assert data["checks_status"][NOUS]["status"] == "answer"
        html = render("jobs", data, tmp_path)["html"]
        assert "1 failing" in html
        assert 'href="https://github.com/goodwiins/NOUS-Research-Assistant/pull/42/checks"' in html

        detail = running.get(f"/api/jobs/{PR_OPEN}").json()
        page = render("job", {"detail": detail, "texts": {}, "open": [], "raw": []}, tmp_path)
        assert "GitHub checks: 1 failing, 1 running, 2 passed, 1 skipped" in page["text"]
        assert '<details class="fold checks" open="">' in page["html"]
        assert 'href="https://github.com/o/r/actions/runs/1/job/2"' in page["html"]


def test_a_repo_gh_cannot_read_says_so(factory: Factory, tmp_path: Path) -> None:
    err = {"status": "error", "exit": 1, "data": None, "stderr": "", "error": "HTTP 401: Bad credentials"}
    for running in start(factory, checks=FakeChecks({NOUS: err})):
        data = running.get("/api/jobs").json()
        assert all("checks" not in r or r["checks"] is None for r in data["rows"])
        text = render("jobs", data, tmp_path)["text"]
        assert f"PR checks for {NOUS} not shown: HTTP 401: Bad credentials" in text


def test_no_gh_means_no_checks_and_no_note(factory: Factory, tmp_path: Path) -> None:
    for running in start(factory, checks=runner.Checks(None)):
        data = running.get("/api/jobs").json()
        assert data["checks_status"] == {}
        assert "PR checks" not in render("jobs", data, tmp_path)["text"]


def test_checks_reads_each_repo_at_most_once_a_minute(tmp_path: Path) -> None:
    gh = _fake_gh(tmp_path, "[]")
    now = [1000.0]
    c = runner.Checks(gh, clock=lambda: now[0])
    c.get([NOUS])
    os.remove(tmp_path / "argv")
    c.get([NOUS], refresh=True)
    assert not (tmp_path / "argv").exists()
    now[0] += 61
    c.get([NOUS], refresh=True)
    assert (tmp_path / "argv").exists()


def test_open_pr_missing_from_github_result_shows_unavailable(factory: Factory, tmp_path: Path) -> None:
    for running in start(factory, checks=FakeChecks({NOUS: _answer({})})):
        data = running.get("/api/jobs").json()
        row = next(r for r in data["rows"] if r["id"] == PR_OPEN)
        assert row["checks"]["state"] == "unavailable"
        assert "checks unavailable" in render("jobs", data, tmp_path)["text"]
        detail = running.get(f"/api/jobs/{PR_OPEN}").json()
        page = render("job", {"detail": detail, "texts": {}, "open": [], "raw": []}, tmp_path)
        assert "checks unavailable" in page["text"]
