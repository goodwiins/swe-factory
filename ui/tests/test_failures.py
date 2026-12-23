"""Why a failing GitHub Actions job failed (gh api annotations + job)."""

from __future__ import annotations

import json
import re
import shutil
import stat
import subprocess
import threading
import time
from html import unescape
from pathlib import Path

import pytest
from conftest import PKG_ROOT, PR_OPEN, Factory, start
from dom import render
from factory_ui import config, runner, server
from factory_ui.readers import checks as checks_reader
from factory_ui.readers import failures

NOUS = "goodwiins/NOUS-Research-Assistant"
URL = f"https://github.com/{NOUS}/actions/runs/47618416144/job/145983729867"
BILLING = (
    "The job was not started because recent account payments have failed or your "
    "spending limit needs to be increased. Please check the 'Billing & plans' section in your settings"
)
ANNOTATIONS = [
    {"annotation_level": "failure", "message": BILLING, "path": ".github"},
    {"annotation_level": "notice", "message": "Due to capacity constraints, jobs targeting macOS arm64 runners may experience longer queue times."},
]


def test_job_of_takes_the_job_id_of_an_actions_url_on_the_same_repo() -> None:
    assert failures.job_of(URL, NOUS) == "145983729867"
    assert failures.job_of(URL, "o/r") is None
    assert failures.job_of("https://github.com/o/r/runs/2", "o/r") is None
    assert failures.job_of("https://circleci.com/gh/o/r/1", "o/r") is None
    assert failures.job_of(None, "o/r") is None
    assert failures.job_of(URL + "/../x", NOUS) is None


def test_job_of_ignores_case_a_trailing_slash_and_a_query() -> None:
    assert failures.job_of("https://github.com/O/R/actions/runs/1/job/2", "o/r") == "2"
    assert failures.job_of("https://github.com/o/r/actions/runs/1/job/2?pr=5", "o/r") == "2"
    assert failures.job_of("https://github.com/o/r/actions/runs/1/job/2/", "o/r") == "2"


def test_only_failure_annotations_are_kept_and_cleaned() -> None:
    msgs = failures.annotations(ANNOTATIONS)
    assert msgs == [BILLING]
    long = [{"annotation_level": "failure", "message": "a\x1b[31mb" + "x" * 5000}] * 5
    msgs = failures.annotations(long)
    assert len(msgs) == failures.MESSAGES
    assert msgs[0].startswith("a[31mb") and len(msgs[0]) == failures.MESSAGE_CHARS


def test_first_failed_step_and_step_count() -> None:
    job = {"steps": [
        {"name": "Set up job", "conclusion": "success"},
        {"name": "Run tests", "conclusion": "failure"},
        {"name": "Upload", "conclusion": "failure"},
    ]}
    assert failures.steps(job) == ("Run tests", 3)
    assert failures.steps({"steps": []}) == (None, 0)


def test_steps_without_a_failure() -> None:
    ok = {"steps": [{"name": "a", "conclusion": "success"}, {"name": "b", "conclusion": "success"}]}
    assert failures.steps(ok) == (None, 2)
    timed = {"steps": [
        {"name": "a", "conclusion": "success"},
        {"name": "Run tests", "conclusion": "timed_out"},
        {"name": "c", "conclusion": "cancelled"},
    ]}
    assert failures.steps(timed) == ("Run tests", 3)
    assert failures.steps({"steps": [{"name": "c", "conclusion": "cancelled"}]}) == ("c", 1)


def test_a_failed_step_with_no_name() -> None:
    job = {"steps": [{"conclusion": "success", "name": "a"}, {"conclusion": "failure"}]}
    assert failures.steps(job) == (None, 2)


@pytest.mark.parametrize("bad", [None, "x", 3, {"a": 1}])
def test_odd_annotation_answers_raise(bad: object) -> None:
    with pytest.raises(ValueError):
        failures.annotations(bad)


@pytest.mark.parametrize("bad", [None, "x", [], {"steps": "x"}])
def test_odd_job_answers_raise(bad: object) -> None:
    with pytest.raises(ValueError):
        failures.steps(bad)


def test_summary_marks_a_job_that_never_started() -> None:
    s = failures.summary([BILLING], (None, 0))
    assert s == {"step": None, "messages": [BILLING], "not_started": True}
    s = failures.summary([], ("Run tests", 5))
    assert s == {"step": "Run tests", "messages": [], "not_started": False}
    # Annotations alone (the job read failed): not_started unknown, so False.
    assert failures.summary(["boom"], None) == {"step": None, "messages": ["boom"], "not_started": False}


@pytest.mark.parametrize("slug", ["o", "o/r/x", "../r", "o/r;ls", "-o/r", None])
def test_api_argv_refuses_odd_slugs(slug: str) -> None:
    with pytest.raises(ValueError):
        runner.gh_api_argv("gh", slug, "job", "1")
    with pytest.raises(ValueError):
        runner.gh_argv("gh", slug)


@pytest.mark.parametrize("job", ["", "1a", "-1", "1/2", "9" * 21])
def test_api_argv_refuses_odd_job_ids(job: str) -> None:
    with pytest.raises(ValueError):
        runner.gh_api_argv("gh", NOUS, "job", job)


def test_api_argv_is_fixed() -> None:
    assert runner.gh_api_argv("/bin/gh", NOUS, "annotations", "7") == (
        "/bin/gh", "api", f"repos/{NOUS}/check-runs/7/annotations?per_page=100",
    )
    assert runner.gh_api_argv("/bin/gh", NOUS, "job", "7") == ("/bin/gh", "api", f"repos/{NOUS}/actions/jobs/7")
    with pytest.raises(ValueError):
        runner.gh_api_argv("/bin/gh", NOUS, "logs", "7")


def _fake_api(tmp_path: Path, annotations: str, job: str, code: int = 0) -> str:
    """A gh that answers by the api path it is given and records its argv."""
    gh = tmp_path / "gh"
    gh.write_text(
        "#!/bin/sh\n"
        f'printf "%s\\n" "$*" >> "{tmp_path}/argv"\n'
        f'env > "{tmp_path}/env"\n'
        f'[ {code} = 0 ] || {{ echo "HTTP 403: Forbidden" >&2; exit {code}; }}\n'
        'case "$2" in\n'
        f"  */annotations*) cat <<'EOF'\n{annotations}\nEOF\n;;\n"
        f"  *) cat <<'EOF'\n{job}\nEOF\n;;\n"
        "esac\n"
    )
    gh.chmod(gh.stat().st_mode | stat.S_IXUSR)
    return str(gh)


def test_run_failure_reads_both_and_summarizes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SECRET_THING", "x")
    gh = _fake_api(tmp_path, json.dumps(ANNOTATIONS), json.dumps({"steps": []}))
    s = runner.run_failure(gh, NOUS, "145983729867", 10)
    assert s == {"step": None, "messages": [BILLING], "not_started": True}
    argv = (tmp_path / "argv").read_text().splitlines()
    assert sorted(argv) == [
        f"api repos/{NOUS}/actions/jobs/145983729867",
        f"api repos/{NOUS}/check-runs/145983729867/annotations?per_page=100",
    ]
    assert "SECRET_THING" not in (tmp_path / "env").read_text()
    assert "GH_PROMPT_DISABLED=1" in (tmp_path / "env").read_text()


def test_run_failure_keeps_what_one_read_gave(tmp_path: Path) -> None:
    gh = _fake_api(tmp_path, "not json", json.dumps({"steps": [{"name": "Run tests", "conclusion": "failure"}]}))
    assert runner.run_failure(gh, NOUS, "1", 10) == {
        "step": "Run tests", "messages": [], "not_started": False, "partial": True,
    }


def test_run_failure_with_both_reads_failing_is_an_error(tmp_path: Path) -> None:
    s = runner.run_failure(_fake_api(tmp_path, "", "", code=1), NOUS, "1", 10)
    assert s == {"error": "HTTP 403: Forbidden"}
    s = runner.run_failure(str(tmp_path / "missing-gh"), NOUS, "1", 10)
    assert s["error"].startswith("could not start gh")


def test_a_gh_error_line_loses_its_control_characters(tmp_path: Path) -> None:
    gh = _fake_script(tmp_path, "printf 'HTTP 403:\\033[31m bad\\n' >&2; exit 1")
    s = runner.run_failure(gh, NOUS, "1", 10)
    assert s == {"error": "HTTP 403:[31m bad"}
    assert "\x1b" not in s["error"]


def test_a_gh_api_error_names_no_path(tmp_path: Path) -> None:
    """GOO-828: the first stderr line of a failed read is scrubbed of paths."""
    gh = _fake_script(tmp_path, "echo 'open /srv/example/.config/gh/hosts.yml: denied' >&2; exit 1")
    assert runner.run_failure(gh, NOUS, "1", 10) == {"error": "open <path> denied"}


def _fake_script(tmp_path: Path, body: str) -> str:
    """A gh that records its argv, then runs `body`."""
    gh = tmp_path / "gh"
    gh.write_text("#!/bin/sh\n" f'printf "%s\\n" "$*" >> "{tmp_path}/argv"\n' + body + "\n")
    gh.chmod(gh.stat().st_mode | stat.S_IXUSR)
    return str(gh)


def test_run_failure_stops_after_the_first_timeout(tmp_path: Path) -> None:
    gh = _fake_script(tmp_path, "sleep 5")
    start = time.monotonic()
    s = runner.run_failure(gh, NOUS, "1", 0.5)
    assert time.monotonic() - start < 3
    assert s == {"error": "no answer within 0.5 s"}
    assert len((tmp_path / "argv").read_text().splitlines()) == 1


def test_run_failure_reports_an_oversize_answer(tmp_path: Path) -> None:
    gh = _fake_script(tmp_path, "head -c 1100000 /dev/zero | tr '\\0' 'a'")
    assert runner.run_failure(gh, NOUS, "1", 10) == {"error": "output larger than 1 MB"}


def test_run_failure_keeps_the_annotations_when_the_job_read_is_not_json(tmp_path: Path) -> None:
    gh = _fake_api(tmp_path, json.dumps(ANNOTATIONS), "not json")
    assert runner.run_failure(gh, NOUS, "1", 10) == {
        "step": None, "messages": [BILLING], "not_started": False, "partial": True,
    }


class Sync:
    """Runs a Failures fetch on the caller's thread; records the job ids."""

    def __init__(self, answers: dict[str, dict]) -> None:
        self.answers = answers
        self.ran: list[str] = []
        self.held: list = []

    def fetch(self, gh: str, slug: str, job: str, timeout: float) -> dict:
        self.ran.append(job)
        return self.answers.get(job, {"error": "no answer"})


def _failures(sync: Sync, now: list[float], hold: bool = False) -> runner.Failures:
    def start(fn) -> None:
        (sync.held.append if hold else lambda f: f())(fn)

    return runner.Failures("gh", clock=lambda: now[0], fetch=sync.fetch, start=start)


def test_a_job_is_read_once_then_kept() -> None:
    sync, now = Sync({"1": {"step": "Run tests", "messages": [], "not_started": False}}), [0.0]
    f = _failures(sync, now)
    assert f.get(NOUS, ["1"]) == {"1": {"pending": True}}
    for _ in range(3):
        now[0] += 3600
        assert f.get(NOUS, ["1"])["1"]["step"] == "Run tests"
    assert sync.ran == ["1"]


def test_an_error_is_read_again_after_the_retry_interval() -> None:
    sync, now = Sync({}), [0.0]
    f = _failures(sync, now)
    f.get(NOUS, ["1"])
    assert f.get(NOUS, ["1"]) == {"1": {"error": "no answer"}}
    now[0] += config.FAILURES_RETRY - 1
    f.get(NOUS, ["1"])
    assert sync.ran == ["1"]
    now[0] += 2
    f.get(NOUS, ["1"])
    assert sync.ran == ["1", "1"]


def test_a_partial_summary_is_shown_and_read_again_after_the_retry_interval() -> None:
    # One read failed (say the job read timed out): keep what the other gave,
    # show it, and read both again later instead of keeping it for good.
    part = {"step": None, "messages": [BILLING], "not_started": False, "partial": True}
    full = {"step": "Run tests", "messages": [BILLING], "not_started": False}
    sync, now = Sync({"1": part}), [0.0]
    f = _failures(sync, now)
    f.get(NOUS, ["1"])
    now[0] += config.FAILURES_RETRY - 1
    assert f.get(NOUS, ["1"]) == {"1": part}
    assert sync.ran == ["1"]
    sync.answers["1"] = full
    now[0] += 2
    assert f.get(NOUS, ["1"]) == {"1": part}  # shown while the new read runs
    assert sync.ran == ["1", "1"]
    now[0] += 3600
    assert f.get(NOUS, ["1"]) == {"1": full}
    assert sync.ran == ["1", "1"]


def test_at_most_ten_new_jobs_per_repo_at_a_time() -> None:
    sync, now = Sync({}), [0.0]
    f = _failures(sync, now, hold=True)
    jobs = [str(i) for i in range(1, 25)]
    got = f.get(NOUS, jobs)
    assert all(v == {"pending": True} for v in got.values())
    assert len(sync.held) == config.FAILURES_PER_REFRESH
    f.get(NOUS, jobs)  # the first ten are still running: none started
    assert len(sync.held) == config.FAILURES_PER_REFRESH
    f.get("o/r", ["1"])  # another repo has its own ten
    assert len(sync.held) == config.FAILURES_PER_REFRESH + 1


def test_the_cache_drops_its_oldest_answers(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(config, "FAILURES_CAP", 3)
    sync, now = Sync({}), [0.0]
    f = _failures(sync, now)
    for j in ["1", "2", "3", "4"]:
        f.get(NOUS, [j])
    sync.ran.clear()
    f.get(NOUS, ["1", "4"])
    assert sync.ran == ["1"]


def test_a_job_served_from_the_cache_is_kept_over_older_ones(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(config, "FAILURES_CAP", 3)
    sync, now = Sync({}), [0.0]
    f = _failures(sync, now)
    for j in ["1", "2", "3"]:
        f.get(NOUS, [j])
    f.get(NOUS, ["1"])  # served: now the most recent
    f.get(NOUS, ["4"])  # drops "2", the least recently used
    sync.ran.clear()
    f.get(NOUS, ["1", "2"])
    assert sync.ran == ["2"]


def test_no_gh_reads_nothing() -> None:
    sync = Sync({})
    f = runner.Failures(None, fetch=sync.fetch, start=lambda fn: fn())
    assert f.get(NOUS, ["1"]) == {}
    assert sync.ran == []


def test_a_fetch_that_raises_is_an_error() -> None:
    def boom(*_: object) -> dict:
        raise OSError("x")

    f = runner.Failures("gh", clock=lambda: 0.0, fetch=boom, start=lambda fn: fn())
    f.get(NOUS, ["1"])
    assert f.get(NOUS, ["1"]) == {"1": {"error": "OSError"}}


def test_checks_owns_a_failures_on_its_gh() -> None:
    assert runner.Checks(None).failures.gh is None
    assert runner.Checks("/bin/gh").failures.gh == "/bin/gh"



def test_a_start_that_raises_is_an_error_then_read_again() -> None:
    ok = {"step": "Build", "messages": [], "not_started": False}
    sync, now = Sync({"1": ok, "2": ok}), [0.0]

    def refuse(fn) -> None:
        raise RuntimeError("can't start new thread")

    starts = [refuse]
    f = runner.Failures("gh", clock=lambda: now[0], fetch=sync.fetch, start=lambda fn: starts[0](fn))
    assert f.get(NOUS, ["1", "2"]) == {"1": {"pending": True}, "2": {"pending": True}}
    assert f.get(NOUS, ["1", "2"]) == {"1": {"error": "RuntimeError"}, "2": {"error": "RuntimeError"}}
    assert sync.ran == []
    starts[0] = lambda fn: fn()
    now[0] += config.FAILURES_RETRY
    f.get(NOUS, ["1", "2"])
    assert sync.ran == ["1", "2"]
    assert f.get(NOUS, ["1", "2"]) == {"1": ok, "2": ok}


def test_a_job_being_read_in_a_thread_is_not_read_twice() -> None:
    go = threading.Event()
    ran: list[str] = []

    def fetch(gh: str, slug: str, job: str, timeout: float) -> dict:
        ran.append(job)
        go.wait(5)
        return {"step": "Build", "messages": [], "not_started": False}

    f = runner.Failures("gh", fetch=fetch)  # the real start: a daemon thread
    assert f.get(NOUS, ["1"]) == {"1": {"pending": True}}
    assert f.get(NOUS, ["1"]) == {"1": {"pending": True}}
    go.set()
    deadline = time.monotonic() + 2
    got = f.get(NOUS, ["1"])["1"]
    while got == {"pending": True} and time.monotonic() < deadline:
        time.sleep(0.01)
        got = f.get(NOUS, ["1"])["1"]
    assert got.get("step") == "Build"
    assert ran == ["1"]


JOB_URL = f"https://github.com/{NOUS}/actions/runs/9/job/{{}}"


def _check_run(name: str, conclusion: str, url: str) -> dict:
    return {"__typename": "CheckRun", "name": name, "status": "COMPLETED", "conclusion": conclusion,
            "workflowName": "plugin", "detailsUrl": url}


class FakeFailures(runner.Failures):
    def __init__(self, answers: dict[str, dict]) -> None:
        super().__init__("gh")
        self.answers = answers
        self.asked: list[tuple[str, list[str]]] = []

    def get(self, slug: str, jobs: list[str]) -> dict[str, dict]:
        self.asked.append((slug, jobs))
        return {j: self.answers.get(j, {"pending": True}) for j in jobs}


class FakeChecks(runner.Checks):
    def __init__(self, answers: dict[str, dict], failures: runner.Failures) -> None:
        super().__init__("gh", failures=failures)
        self.answers = answers

    def get(self, slugs: list[str], refresh: bool = False) -> dict[str, dict]:
        return {s: self.answers[s] for s in slugs if s in self.answers}


def test_only_failing_actions_checks_get_a_failure(factory: Factory) -> None:
    rollup = [
        _check_run("plugin (3.12)", "FAILURE", JOB_URL.format(11)),
        _check_run("dashboard", "STARTUP_FAILURE", JOB_URL.format(12)),
        _check_run("lint", "SUCCESS", JOB_URL.format(13)),
        _check_run("other repo", "FAILURE", "https://github.com/o/r/actions/runs/1/job/14"),
        _check_run("circle", "FAILURE", "https://github.com/o/r/runs/15"),
    ]
    answer = {"status": "answer", "exit": 0, "data": {"42": checks_reader.summarize_pr(rollup)},
              "stderr": "", "error": None, "as_of": 1.0}
    ff = FakeFailures({"11": {"step": None, "messages": [BILLING], "not_started": True}})
    for running in start(factory, checks=FakeChecks({NOUS: answer}, ff)):
        rows = {r["id"]: r for r in running.get("/api/jobs").json()["rows"]}
        got = {x["name"]: x.get("failure") for x in rows[PR_OPEN]["checks"]["checks"]}
        assert got == {
            "plugin (3.12)": {"step": None, "messages": [BILLING], "not_started": True},
            "dashboard": {"pending": True},
            "lint": None,
            "other repo": None,
            "circle": None,
        }
        # Failing checks sort by workflow then name: the order is not the rollup's.
        assert [(s, sorted(j)) for s, j in ff.asked] == [(NOUS, ["11", "12"])]
        # The cached rollup is not changed: a second read starts clean.
        assert [x for x in answer["data"]["42"]["checks"] if "failure" in x] == []

        detail = running.get(f"/api/jobs/{PR_OPEN}").json()
        by_name = {x["name"]: x for x in detail["row"]["checks"]["checks"]}
        assert by_name["plugin (3.12)"]["failure"] == {"step": None, "messages": [BILLING], "not_started": True}


def test_rows_sharing_a_job_both_get_its_failure_from_one_read(factory: Factory) -> None:
    ff = FakeFailures({"11": {"step": "Build", "messages": [], "not_started": False}})
    app = server.App(factory.root, checks=FakeChecks({}, ff))

    def row() -> dict:
        check = {"name": "plugin", "workflow": "plugin", "state": "fail", "url": JOB_URL.format(11)}
        return {"pr": 42, "repo_url": f"https://github.com/{NOUS}", "checks": {"state": "fail", "checks": [check]}}

    rows = [row(), row()]
    app.add_failures(rows)
    assert [r["checks"]["checks"][0]["failure"] for r in rows] == [ff.answers["11"]] * 2
    assert len(ff.asked) == 1


# ------------------------------------------------- what the page shows --

EVIL = "<img src=x onerror=alert(1)>" + "y" * 900


def _serve(factory: Factory, rollup: list[dict], answers: dict[str, dict]):  # type: ignore[no-untyped-def]
    answer = {"status": "answer", "exit": 0, "data": {"42": checks_reader.summarize_pr(rollup)},
              "stderr": "", "error": None, "as_of": 1.0}
    return start(factory, checks=FakeChecks({NOUS: answer}, FakeFailures(answers)))


def _job_page(running, tmp_path: Path) -> dict:  # type: ignore[no-untyped-def]
    detail = running.get(f"/api/jobs/{PR_OPEN}").json()
    return render("job", {"detail": detail, "texts": {}, "open": [], "raw": []}, tmp_path)


def _brief(detail: dict) -> str:
    node = shutil.which("node")
    if node is None:
        pytest.skip("node is not installed")
    assert node is not None
    script = (
        "const vm = require('vm'); const fs = require('fs');"
        "const ctx = {}; ctx.globalThis = ctx; vm.createContext(ctx);"
        f"vm.runInContext(fs.readFileSync({json.dumps(str(PKG_ROOT / 'static' / 'app.js'))}, 'utf8'), ctx);"
        f"console.log(JSON.stringify(ctx.FactoryUI.agentBrief({json.dumps(detail)})));"
    )
    out = subprocess.run([node, "-e", script], capture_output=True, text=True, timeout=60, check=False)
    assert out.returncode == 0, out.stderr
    brief: str = json.loads(out.stdout)
    return brief


NOT_STARTED = {"step": None, "messages": [BILLING], "not_started": True}
RUN_TESTS = {"step": "Run tests", "messages": ["exit code 1"], "not_started": False}


def test_the_badge_says_not_started_when_no_failing_job_started(factory: Factory, tmp_path: Path) -> None:
    rollup = [_check_run("a", "FAILURE", JOB_URL.format(11)), _check_run("b", "FAILURE", JOB_URL.format(12))]
    for running in _serve(factory, rollup, {"11": NOT_STARTED, "12": NOT_STARTED}):
        html = render("jobs", running.get("/api/jobs").json(), tmp_path)["html"]
        assert "✗ not started" in html
        assert "✗ 2 failing" not in html
        assert "a: not started: The job was not started" in html
        assert "b: not started: The job was not started" in html


def test_the_badge_counts_failures_when_one_job_ran(factory: Factory, tmp_path: Path) -> None:
    rollup = [_check_run("a", "FAILURE", JOB_URL.format(11)), _check_run("b", "FAILURE", JOB_URL.format(12))]
    for running in _serve(factory, rollup, {"11": NOT_STARTED, "12": RUN_TESTS}):
        html = render("jobs", running.get("/api/jobs").json(), tmp_path)["html"]
        assert "✗ 2 failing" in html
        assert "✗ not started" not in html
        assert "a: not started: The job was not started" in html
        assert "b: step &quot;Run tests&quot;: exit code 1" in html


def test_the_badge_tooltip_says_pending_unavailable_or_just_the_name(factory: Factory, tmp_path: Path) -> None:
    rollup = [
        _check_run("a", "FAILURE", JOB_URL.format(11)),
        _check_run("b", "FAILURE", JOB_URL.format(12)),
        _check_run("circle", "FAILURE", "https://github.com/o/r/runs/15"),
    ]
    for running in _serve(factory, rollup, {"12": {"error": "HTTP 403: Forbidden"}}):
        html = render("jobs", running.get("/api/jobs").json(), tmp_path)["html"]
        assert "✗ 3 failing" in html
        assert "a: details pending" in html
        assert "b: details unavailable: HTTP 403: Forbidden" in html
        title = re.search(r'class="ci [^"]*" title="([^"]*)"', html)
        assert title is not None
        assert title.group(1).endswith("\ncircle")


def test_the_job_page_has_a_why_column(factory: Factory, tmp_path: Path) -> None:
    rollup = [
        _check_run("a", "FAILURE", JOB_URL.format(11)),
        _check_run("b", "FAILURE", JOB_URL.format(12)),
        _check_run("c", "FAILURE", JOB_URL.format(13)),
        _check_run("d", "FAILURE", JOB_URL.format(14)),
        _check_run("e", "FAILURE", "https://github.com/o/r/runs/15"),
        _check_run("f", "SUCCESS", JOB_URL.format(16)),
    ]
    answers = {"11": NOT_STARTED, "12": RUN_TESTS, "14": {"error": "HTTP 403: Forbidden"}}
    for running in _serve(factory, rollup, answers):
        page = _job_page(running, tmp_path)
        html = page["html"]
        assert "<th>State</th><th>Workflow</th><th>Check</th><th>Why</th>" in html
        assert '<span class="badge v-inconclusive">not started</span>' in html
        billing = BILLING.replace("&", "&amp;")
        assert f'<div class="why-msg" title="{billing}">{billing}</div>' in html
        assert "step: Run tests" in page["text"]
        assert '<div class="why-msg" title="exit code 1">exit code 1</div>' in html
        assert '<span class="v-muted">details pending</span>' in html
        assert '<span class="v-muted">details unavailable: HTTP 403: Forbidden</span>' in html
        # A failing check that is not an Actions job, and a passing one: no why.
        assert ">e</a></td><td>-</td></tr>" in html
        assert ">f</a></td><td>-</td></tr>" in html


def test_a_failure_message_is_escaped_and_cut_on_the_page(factory: Factory, tmp_path: Path) -> None:
    rollup = [_check_run("a", "FAILURE", JOB_URL.format(11))]
    evil = {"step": "Build", "messages": [EVIL], "not_started": False}
    for running in _serve(factory, rollup, {"11": evil}):
        page = _job_page(running, tmp_path)
        assert "&lt;img" in page["html"]
        assert "<img" not in page["html"]
        assert "y" * 400 not in page["text"]
        assert "<img src=x onerror=alert(1)>" + "y" * 200 in page["text"]
        assert "…" in page["text"]
        esc = EVIL.replace("<", "&lt;").replace(">", "&gt;")
        assert f'title="{esc}"' in page["html"]
        jobs = render("jobs", running.get("/api/jobs").json(), tmp_path)["html"]
        assert "<img" not in jobs
        assert "y" * 400 not in jobs


def test_the_agent_brief_says_why_each_check_failed(factory: Factory) -> None:
    rollup = [
        _check_run("a", "FAILURE", JOB_URL.format(11)),
        _check_run("b", "FAILURE", JOB_URL.format(12)),
        _check_run("c", "FAILURE", JOB_URL.format(13)),
    ]
    for running in _serve(factory, rollup, {"11": NOT_STARTED, "12": RUN_TESTS}):
        brief = _brief(running.get(f"/api/jobs/{PR_OPEN}").json())
        lines = [x for x in brief.splitlines() if x.startswith("  failing: ")]
        # GitHub's text is outside text: quoted as data, like Linear's.
        a = json.dumps("not started: " + BILLING)
        b = json.dumps('step "Run tests": exit code 1')
        assert lines == [
            f"  failing: plugin / a — {a} {JOB_URL.format(11)}",
            f"  failing: plugin / b — {b} {JOB_URL.format(12)}",
            f'  failing: plugin / c — "details pending" {JOB_URL.format(13)}',
        ]


def test_a_cut_message_never_splits_a_surrogate_pair(factory: Factory, tmp_path: Path) -> None:
    rollup = [_check_run("a", "FAILURE", JOB_URL.format(11))]
    emoji = {"step": "Build", "messages": ["\U0001F600" * 400], "not_started": False}
    for running in _serve(factory, rollup, {"11": emoji}):
        page = _job_page(running, tmp_path)
        page["text"].encode("utf-8")
        shown = re.search(r'<div class="why-msg" title="[^"]*">([^<]*)</div>', page["html"])
        assert shown is not None
        assert len(shown.group(1)) <= 300
        assert shown.group(1).endswith("\U0001F600…")
        jobs = render("jobs", running.get("/api/jobs").json(), tmp_path)
        jobs["html"].encode("utf-8")
        title = re.search(r'class="ci [^"]*" title="([^"]*)"', jobs["html"])
        assert title is not None
        assert len(unescape(title.group(1)).split("\n")[-1]) <= 200
        _brief(running.get(f"/api/jobs/{PR_OPEN}").json()).encode("utf-8")


def test_a_failure_with_nothing_to_say_shows_the_dash(factory: Factory, tmp_path: Path) -> None:
    rollup = [_check_run("a", "FAILURE", JOB_URL.format(11))]
    empty = {"step": None, "messages": [], "not_started": False}
    for running in _serve(factory, rollup, {"11": empty}):
        assert ">a</a></td><td>-</td></tr>" in _job_page(running, tmp_path)["html"]
