# CI failure details in the factory UI: implementation plan

> **For Claude:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task.

**Goal:** For each failing GitHub Actions check on a job's PR, the factory
UI shows the first failed step and the failure annotations. A job that never
started (billing, startup or runner failures) is marked "not started".

**Architecture:** A new reader, `ui/factory_ui/readers/failures.py`, parses
two `gh api` answers. A new `Failures` cache in `runner.py` reads each
failed job once, in the background, and keeps the answer. `Checks` owns one
`Failures`. `Server.add_checks` puts a `failure` object on each failing
Actions check. `static/app.js` renders it in three places: the badge, a Why
column and the plain-text summary. Design:
`docs/plans/2026-12-07-ci-failure-details-design.md`.

**Tech Stack:** Python 3.11 standard library only, plain JS (no build),
pytest, node for the DOM tests (`ui/tests/dom.py`).

**Conventions:**
- Keep SWE Factory disabled. Work directly in this worktree.
- Run the UI tests with `cd ui && /usr/bin/python3 -m pytest -q tests/<file>`.
  If pytest is not installed for that Python, use
  `uv run -q --no-project --with pytest python -m pytest -q tests/<file>`.
- Commit messages end with
  `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`.
- The final checks are `./run-tests.sh` and
  `/usr/bin/python3 -I scripts/build-plugin --check`, both from the repo root.

---

### Task 1: The failures reader

**Files:**
- Create: `ui/factory_ui/readers/failures.py`
- Test: `ui/tests/test_failures.py`

**Step 1: Write the failing tests**

```python
"""Why a failing GitHub Actions job failed (gh api annotations + job)."""

from __future__ import annotations

import pytest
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
```

**Step 2: Run them and check they fail**

Run: `cd ui && /usr/bin/python3 -m pytest -q tests/test_failures.py`
Expected: FAIL, `ImportError: cannot import name 'failures'`.

**Step 3: Write the reader**

```python
"""Why a failing GitHub Actions job failed, from two gh api answers:
`repos/{slug}/check-runs/{job}/annotations` and
`repos/{slug}/actions/jobs/{job}`. For Actions the check-run id is the job id.

Every value that reaches the page is checked: messages and step names are
cut and stripped of control characters.
"""

from __future__ import annotations

import re
from typing import Any

MESSAGES = 3
MESSAGE_CHARS = 1000
_STEP_CHARS = 120
_CONTROL = re.compile(r"[\x00-\x1f\x7f-\x9f]")
_JOB_URL = re.compile(
    r"^https://github\.com/([A-Za-z0-9._-]{1,100}/[A-Za-z0-9._-]{1,100})"
    r"/actions/runs/[0-9]{1,20}/job/([0-9]{1,20})$"
)


def _text(value: Any, cap: int) -> str | None:
    if not isinstance(value, str) or not value:
        return None
    return _CONTROL.sub("", value)[:cap] or None


def job_of(url: Any, slug: str | None) -> str | None:
    """The job id of an Actions job URL on `slug`, else None."""
    if not isinstance(url, str) or not slug:
        return None
    m = _JOB_URL.fullmatch(url)
    return m.group(2) if m and m.group(1) == slug else None


def annotations(data: Any) -> list[str]:
    """The failure-level messages, at most MESSAGES. Raises ValueError when
    the answer is not a list."""
    if not isinstance(data, list):
        raise ValueError("annotations answer is not a list")
    out: list[str] = []
    for a in data:
        if isinstance(a, dict) and a.get("annotation_level") == "failure":
            msg = _text(a.get("message"), MESSAGE_CHARS)
            if msg:
                out.append(msg)
        if len(out) == MESSAGES:
            break
    return out


def steps(data: Any) -> tuple[str | None, int]:
    """(name of the first failed step, number of steps). Raises ValueError
    when the answer is not a job."""
    if not isinstance(data, dict) or not isinstance(data.get("steps"), list):
        raise ValueError("job answer has no steps")
    items = [s for s in data["steps"] if isinstance(s, dict)]
    first = next((s for s in items if s.get("conclusion") == "failure"), None)
    return (_text(first.get("name"), _STEP_CHARS) if first else None), len(items)


def summary(messages: list[str], job: tuple[str | None, int] | None) -> dict[str, Any]:
    """{"step", "messages", "not_started"}; `job` is None when its read failed."""
    step, count = job if job is not None else (None, -1)
    return {"step": step, "messages": messages, "not_started": count == 0}
```

**Step 4: Run the tests and check they pass**

Run: `cd ui && /usr/bin/python3 -m pytest -q tests/test_failures.py`
Expected: PASS.

**Step 5: Commit**

```bash
git add ui/factory_ui/readers/failures.py ui/tests/test_failures.py
git commit -m "ui: read why a GitHub Actions job failed (annotations, first failed step)"
```

---

### Task 2: gh api argv and one job's read

**Files:**
- Modify: `ui/factory_ui/runner.py` (the module docstring, plus code after `run_checks`, around line 240)
- Test: `ui/tests/test_failures.py`

**Step 1: Write the failing tests** (append them)

```python
import json
import stat
from pathlib import Path

from factory_ui import runner


@pytest.mark.parametrize("slug", ["o", "o/r/x", "../r", "o/r;ls", "-o/r"])
def test_api_argv_refuses_odd_slugs(slug: str) -> None:
    with pytest.raises(ValueError):
        runner.gh_api_argv("gh", slug, "job", "1")


@pytest.mark.parametrize("job", ["", "1a", "-1", "1/2", "9" * 21])
def test_api_argv_refuses_odd_job_ids(job: str) -> None:
    with pytest.raises(ValueError):
        runner.gh_api_argv("gh", NOUS, "job", job)


def test_api_argv_is_fixed() -> None:
    assert runner.gh_api_argv("/bin/gh", NOUS, "annotations", "7") == (
        "/bin/gh", "api", f"repos/{NOUS}/check-runs/7/annotations",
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
        f"  */annotations) cat <<'EOF'\n{annotations}\nEOF\n;;\n"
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
        f"api repos/{NOUS}/check-runs/145983729867/annotations",
    ]
    assert "SECRET_THING" not in (tmp_path / "env").read_text()
    assert "GH_PROMPT_DISABLED=1" in (tmp_path / "env").read_text()


def test_run_failure_keeps_what_one_read_gave(tmp_path: Path) -> None:
    gh = _fake_api(tmp_path, "not json", json.dumps({"steps": [{"name": "Run tests", "conclusion": "failure"}]}))
    assert runner.run_failure(gh, NOUS, "1", 10) == {"step": "Run tests", "messages": [], "not_started": False}


def test_run_failure_with_both_reads_failing_is_an_error(tmp_path: Path) -> None:
    s = runner.run_failure(_fake_api(tmp_path, "", "", code=1), NOUS, "1", 10)
    assert s == {"error": "HTTP 403: Forbidden"}
    s = runner.run_failure(str(tmp_path / "missing-gh"), NOUS, "1", 10)
    assert s["error"].startswith("could not start gh")
```

**Step 2: Run them and check they fail**

Run: `cd ui && /usr/bin/python3 -m pytest -q tests/test_failures.py`
Expected: FAIL, `AttributeError: module 'factory_ui.runner' has no attribute 'gh_api_argv'`.

**Step 3: Implement**

In `runner.py`:

1. Change the imports to `from .readers import checks, failures, live, loads, profiles`.
2. Rewrite the module docstring's first lines to say: "four fixed helper
   commands, one fixed `gh pr list` read per repo for the PR checks, and two
   fixed `gh api` reads per failed Actions job". The gh sentence should say
   that the reads take only a slug matching the owner/repo pattern and a
   job id made of digits.
3. Move the env building out of `run_checks` and reuse it:

```python
def _gh_env() -> dict[str, str]:
    env = {k: os.environ[k] for k in CHILD_ENV_NAMES + GH_ENV_NAMES if k in os.environ}
    env.update(GH_ENV)
    return env
```

   In `run_checks`, replace the two env lines with `env = _gh_env()`.
4. Add this after `run_checks`:

```python
_JOB_ID = re.compile(r"^[0-9]{1,20}$")
_API_PATHS = {
    "annotations": "repos/{slug}/check-runs/{job}/annotations",
    "job": "repos/{slug}/actions/jobs/{job}",
}


def gh_api_argv(gh: str, slug: str, kind: str, job: str) -> tuple[str, ...]:
    """One of the two fixed reads of a failed Actions job."""
    if not profiles.SLUG.fullmatch(slug):
        raise ValueError(f"repo refused: {slug!r}")
    if not isinstance(job, str) or not _JOB_ID.fullmatch(job):
        raise ValueError(f"job id refused: {job!r}")
    if kind not in _API_PATHS:
        raise ValueError(f"api read refused: {kind!r}")
    return (gh, "api", _API_PATHS[kind].format(slug=slug, job=job))


def _gh_json(argv: tuple[str, ...], timeout: float) -> tuple[Any, str | None]:
    """(parsed answer, None) or (None, error)."""
    out, text = _spawn(argv, _gh_env(), timeout, "gh")
    if out["error"]:
        return None, out["error"]
    if out["exit"] != 0:
        return None, (out["stderr"].strip().splitlines() or ["gh failed"])[0][:200]
    if text is None:
        return None, "output larger than 1 MB"
    try:
        return loads(text), None
    except ValueError as e:
        return None, str(e)[:200]


def run_failure(gh: str, slug: str, job: str, timeout: float) -> dict[str, Any]:
    """Why job `job` of `slug` failed (readers.failures.summary), or
    {"error"} when neither read gave an answer."""
    ann, ann_err = _gh_json(gh_api_argv(gh, slug, "annotations", job), timeout)
    data, job_err = _gh_json(gh_api_argv(gh, slug, "job", job), timeout)
    messages: list[str] | None = None
    if ann_err is None:
        try:
            messages = failures.annotations(ann)
        except ValueError as e:
            ann_err = str(e)
    steps: tuple[str | None, int] | None = None
    if job_err is None:
        try:
            steps = failures.steps(data)
        except ValueError as e:
            job_err = str(e)
    if messages is None and steps is None:
        return {"error": ann_err or job_err or "no answer"}
    return failures.summary(messages or [], steps)
```

Check that `loads` (from `readers`) raises `ValueError` on bad JSON, since
`run_checks` already relies on that. Also check that `re` and `Any` are
already imported in `runner.py`. Both are.

**Step 4: Run the tests and check they pass**

Run: `cd ui && /usr/bin/python3 -m pytest -q tests/test_failures.py tests/test_checks.py`
Expected: PASS.

**Step 5: Commit**

```bash
git add ui/factory_ui/runner.py ui/tests/test_failures.py
git commit -m "ui: two fixed gh api reads for a failed Actions job"
```

---

### Task 3: The Failures cache

**Files:**
- Modify: `ui/factory_ui/config.py` (after `CHECKS`, line ~78)
- Modify: `ui/factory_ui/runner.py` (a new class before `Checks`, and `Checks.__init__`)
- Test: `ui/tests/test_failures.py`

**Step 1: Write the failing tests** (append them)

```python
from factory_ui import config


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
```

**Step 2: Run them and check they fail**

Run: `cd ui && /usr/bin/python3 -m pytest -q tests/test_failures.py`
Expected: FAIL, `AttributeError: ... has no attribute 'Failures'` or `'FAILURES_RETRY'`.

**Step 3: Implement**

In `config.py`, after `CHECKS = ...`:

```python
# Why a failing Actions job failed (two gh api reads per job): an answer is
# kept for good (a finished job does not change), an error for 5 minutes;
# at most 10 jobs per repo read at a time, 500 answers kept.
FAILURES_RETRY = 300
FAILURES_PER_REFRESH = 10
FAILURES_CAP = 500
```

In `runner.py`, add `from collections import OrderedDict` and this class
before `Checks`:

```python
class Failures:
    """Why each failing Actions job failed, read once per job in the
    background (run_failure) and kept. get() never waits for a read: a job
    being read is {"pending": True} until a later call. `gh` None turns it
    off. `fetch` and `start` are for tests."""

    def __init__(
        self,
        gh: str | None,
        clock: Callable[[], float] = time.monotonic,
        fetch: Callable[[str, str, str, float], dict[str, Any]] = run_failure,
        start: Callable[[Callable[[], None]], None] | None = None,
    ) -> None:
        self.gh = gh
        self._clock = clock
        self._fetch = fetch
        self._start = start or (lambda fn: threading.Thread(target=fn, daemon=True).start())
        self._done: OrderedDict[tuple[str, str], tuple[float, dict[str, Any]]] = OrderedDict()
        self._busy: set[tuple[str, str]] = set()
        self._lock = threading.Lock()

    def get(self, slug: str, jobs: list[str]) -> dict[str, dict[str, Any]]:
        """{job id: summary, {"error"} or {"pending": True}}."""
        if self.gh is None:
            return {}
        out: dict[str, dict[str, Any]] = {}
        new: list[str] = []
        with self._lock:
            busy = sum(1 for s, _ in self._busy if s == slug)
            for job in dict.fromkeys(jobs):
                key = (slug, job)
                hit = self._done.get(key)
                if hit and ("error" not in hit[1] or self._clock() - hit[0] < config.FAILURES_RETRY):
                    out[job] = hit[1]
                    continue
                if key not in self._busy and busy < config.FAILURES_PER_REFRESH:
                    self._busy.add(key)
                    busy += 1
                    new.append(job)
                out[job] = {"pending": True}
        for job in new:
            self._start(lambda job=job: self._read(slug, job))
        return out

    def _read(self, slug: str, job: str) -> None:
        assert self.gh is not None
        try:
            res = self._fetch(self.gh, slug, job, config.CHECKS.timeout)
        except Exception as e:  # a bug in a read must not kill the thread silently
            res = {"error": type(e).__name__}
        with self._lock:
            self._busy.discard((slug, job))
            self._done[(slug, job)] = (self._clock(), res)
            self._done.move_to_end((slug, job))
            while len(self._done) > config.FAILURES_CAP:
                self._done.popitem(last=False)
```

Note that `test_a_job_is_read_once_then_kept` expects the first call to
return `pending` even with a synchronous `start`. That works because `out`
is filled before the reads start.

In `Checks.__init__`, add a parameter `failures: Failures | None = None`
and the line `self.failures = failures or Failures(gh, clock)`.

**Step 4: Run the tests and check they pass**

Run: `cd ui && /usr/bin/python3 -m pytest -q tests/test_failures.py tests/test_checks.py`
Expected: PASS.

**Step 5: Commit**

```bash
git add ui/factory_ui/config.py ui/factory_ui/runner.py ui/tests/test_failures.py
git commit -m "ui: cache why each failing Actions job failed, read once in the background"
```

---

### Task 4: Wire failures into add_checks

**Files:**
- Modify: `ui/factory_ui/server.py:152-166` (`add_checks`) and the imports
- Modify: `ui/tests/test_checks.py` (`FakeChecks.__init__`)
- Test: `ui/tests/test_failures.py`

**Step 1: Write the failing test** (append it)

```python
from conftest import PR_OPEN, Factory, start
from factory_ui.readers import checks as checks_reader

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
        assert ff.asked == [(NOUS, ["11", "12"])]
        # The cached rollup is not changed: a second read starts clean.
        assert "failure" not in answer["data"]["42"]["checks"][0]
```

**Step 2: Run it and check it fails**

Run: `cd ui && /usr/bin/python3 -m pytest -q tests/test_failures.py -k only_failing`
Expected: FAIL. No `failure` keys are added; every value in `got` is `None`.

**Step 3: Implement**

In `server.py`, add `failures` to the readers import. Replace the loop at
the end of `add_checks` with:

```python
        got = self.checks.get(slugs, refresh)
        for r in want:
            res = got.get(_slug(r) or "")
            data = res.get("data") if res and res.get("status") == "answer" else None
            if isinstance(data, dict):
                c = data.get(str(r["pr"]), {"state": "unavailable"})
                # A copy: the cached answer stays as GitHub gave it.
                r["checks"] = {**c, "checks": [dict(x) for x in c.get("checks", [])]} if "checks" in c else c
        self.add_failures(want)
        return {s: _command(res) for s, res in got.items()}

    def add_failures(self, rows: list[dict[str, Any]]) -> None:
        """Put `failure` (why it failed) on each failing Actions check of
        `rows`, from Checks.failures. Other checks get none."""
        by_slug: dict[str, list[tuple[dict[str, Any], str]]] = {}
        for r in rows:
            slug = _slug(r)
            for x in (r.get("checks") or {}).get("checks", []):
                job = failures.job_of(x.get("url"), slug) if x.get("state") == "fail" else None
                if slug and job:
                    by_slug.setdefault(slug, []).append((x, job))
        for slug, items in by_slug.items():
            got = self.checks.failures.get(slug, [job for _, job in items])
            for x, job in items:
                if job in got:
                    x["failure"] = got[job]
```

In `ui/tests/test_checks.py`, change `FakeChecks.__init__`'s super call to
`super().__init__("gh", failures=runner.Failures(None))`. Its failing check
URL is on `o/r` and would never be read anyway, but this keeps any test
from spawning a real gh.

**Step 4: Run the tests and check they pass**

Run: `cd ui && /usr/bin/python3 -m pytest -q tests/test_failures.py tests/test_checks.py tests/test_jobs.py tests/test_server.py`
Expected: PASS.

**Step 5: Commit**

```bash
git add ui/factory_ui/server.py ui/tests/test_checks.py ui/tests/test_failures.py
git commit -m "ui: put why each failing Actions check failed on the job's PR checks"
```

---

### Task 5: The allowlist and child env tests cover gh api

**Files:**
- Modify: `ui/tests/test_allowlist.py` (`test_subprocess_only_in_runner_and_no_shell`, line ~102, and the module text it checks)
- Modify: `ui/tests/test_child_env.py`

**Step 1: Read both files**

Run: `sed -n 95,140p ui/tests/test_allowlist.py; sed -n 1,80p ui/tests/test_child_env.py`

Find what they assert about gh: the argv shapes, and the env names a gh
child gets.

**Step 2: Add the tests**

- In `test_allowlist.py`, add a test showing that every argv the runner
  can build for gh is one of exactly three shapes. Feed hostile inputs to
  `gh_api_argv` and `gh_argv` (for example `"o/r\nx"`, `"1 2"`, `"jobs"`)
  and expect ValueError:

```python
@pytest.mark.parametrize(("slug", "kind", "job"), [
    ("o/r\nx", "job", "1"), ("o/r", "job", "1 2"), ("o/r", "jobs", "1"),
    ("o/r", "annotations", "1;rm"), ("o/r", "job", "0x1"),
])
def test_gh_api_argv_refuses_anything_but_the_two_reads(slug: str, kind: str, job: str) -> None:
    with pytest.raises(ValueError):
        runner.gh_api_argv("gh", slug, kind, job)
```

- In `test_child_env.py`, check that `runner._gh_env()` holds only names
  from `CHILD_ENV_NAMES + GH_ENV_NAMES + tuple(GH_ENV)`, with a stray
  variable set through monkeypatch:

```python
def test_gh_env_has_only_allowed_names(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "x")
    monkeypatch.setenv("GH_TOKEN", "t")
    env = runner._gh_env()
    allowed = set(runner.CHILD_ENV_NAMES) | set(runner.GH_ENV_NAMES) | set(runner.GH_ENV)
    assert set(env) <= allowed
    assert env["GH_TOKEN"] == "t" and env["GH_PROMPT_DISABLED"] == "1"
```

  Use whatever import names the file already uses for `runner`.

**Step 3: Run them**

Run: `cd ui && /usr/bin/python3 -m pytest -q tests/test_allowlist.py tests/test_child_env.py`
Expected: PASS. If a test fails, it should be an existing docstring or
text check about "one fixed gh pr list read". Update the text it checks
against the new runner docstring from Task 2.

**Step 4: Commit**

```bash
git add ui/tests/test_allowlist.py ui/tests/test_child_env.py
git commit -m "ui: allowlist and env tests cover the gh api reads"
```

---

### Task 6: The page shows why

**Files:**
- Modify: `ui/static/app.js`: `ciBadge` (~line 182), `checksBlock` (~line 200), the summary lines (~line 772)
- Modify: `ui/static/app.css`, after `.ci a` (~line 265)
- Test: `ui/tests/test_failures.py`

**Step 1: Write the failing DOM tests** (append them)

```python
from dom import render


def _row(checks_list: list[dict]) -> dict:
    fails = sum(1 for x in checks_list if x["state"] == "fail")
    return {
        "id": PR_OPEN, "pr": 42, "pr_url": f"https://github.com/{NOUS}/pull/42", "phase": "pr-open",
        "checks": {"state": "fail", "counts": {"fail": fails, "pending": 0, "pass": 0, "skipped": 0},
                   "checks": checks_list, "more": 0, "head": "abc"},
    }


def _fail(name: str, failure: dict | None) -> dict:
    x = {"name": name, "workflow": "plugin", "state": "fail", "url": JOB_URL.format(1)}
    if failure is not None:
        x["failure"] = failure
    return x


NOT_STARTED = {"step": None, "messages": [BILLING], "not_started": True}


def _jobs_html(tmp_path: Path, row: dict, factory: Factory) -> str:
    # Use a real /api/jobs answer and replace the PR_OPEN row, so the view
    # gets the shape it expects.
    for running in start(factory):
        data = running.get("/api/jobs").json()
    data["rows"] = [dict(r, **row) if r["id"] == PR_OPEN else r for r in data["rows"]]
    return render("jobs", data, tmp_path)["html"]


def test_badge_says_not_started_when_no_failing_job_started(factory: Factory, tmp_path: Path) -> None:
    html = _jobs_html(tmp_path, _row([_fail("a", NOT_STARTED), _fail("b", NOT_STARTED)]), factory)
    assert "✗ not started" in html
    assert "a: not started: The job was not started" in html
    html = _jobs_html(tmp_path, _row([_fail("a", NOT_STARTED), _fail("b", {"step": "Run tests", "messages": [], "not_started": False})]), factory)
    assert "✗ 2 failing" in html
    assert 'b: step "Run tests"' in html


def _job_page(tmp_path: Path, row: dict, factory: Factory) -> dict:
    for running in start(factory):
        detail = running.get(f"/api/jobs/{PR_OPEN}").json()
    detail.update(row)
    return render("job", {"detail": detail, "texts": {}, "open": [], "raw": []}, tmp_path)


def test_why_column(factory: Factory, tmp_path: Path) -> None:
    page = _job_page(tmp_path, _row([
        _fail("a", NOT_STARTED),
        _fail("b", {"step": "Run tests", "messages": ["AssertionError: 1 != 2"], "not_started": False}),
        _fail("c", {"pending": True}),
        _fail("d", {"error": "HTTP 403: Forbidden"}),
        _fail("e", None),
    ]), factory)
    html, text = page["html"], page["text"]
    assert "<th>Why</th>" in html
    assert "not started" in text and "The job was not started because" in text
    assert "step: Run tests" in text and "AssertionError: 1 != 2" in text
    assert "details pending" in text
    assert "details unavailable: HTTP 403: Forbidden" in text


def test_long_or_hostile_messages_are_text_and_cut(factory: Factory, tmp_path: Path) -> None:
    msg = "<img src=x onerror=alert(1)>" + "y" * 900
    page = _job_page(tmp_path, _row([_fail("a", {"step": None, "messages": [msg], "not_started": False})]), factory)
    assert "<img" not in page["html"]
    assert "&lt;img" in page["html"]
    assert "y" * 400 not in page["text"]  # cut on the page
    assert 'title="&lt;img' in page["html"] or "title=" in page["html"]  # full text in the tooltip


def test_summary_lines_say_why(factory: Factory, tmp_path: Path) -> None:
    page = _job_page(tmp_path, _row([_fail("a", NOT_STARTED)]), factory)
    assert "failing: plugin / a" in page["text"]
    assert "— not started: The job was not started" in page["text"]
```

Before you write the tests, check how `start(factory)` and the
`/api/jobs/<id>` detail are used in `tests/test_checks.py`
(`test_rows_and_detail_carry_their_pr_checks`), and copy that pattern. If
`detail` nests the row (for example under `detail["row"]`), put the
`checks` there instead of using `detail.update(row)`. Also check where the
plain-text summary (`app.js` ~765-776) appears in `render("job", ...)`. If
it is in a copy-text block that the harness does not expose as `text`,
assert on `html` instead.

**Step 2: Run them and check they fail**

Run: `cd ui && /usr/bin/python3 -m pytest -q tests/test_failures.py -k "badge or why or hostile or summary_lines"`
Expected: FAIL. The page has no "not started" text and no Why column.

**Step 3: Implement in `app.js`**

Add these after `ciCounts`:

```js
  // Why one failing Actions check failed (readers.failures), or null.
  function failureOf(x) {
    return x && x.state === "fail" && x.failure && typeof x.failure === "object" ? x.failure : null;
  }

  function cut(s, n) {
    return s.length > n ? s.slice(0, n - 1) + "…" : s;
  }

  // One line: `step "Run tests"`, `not started: <message>`, or null.
  function whyText(x) {
    const f = failureOf(x);
    if (!f) return null;
    if (f.pending) return "details pending";
    if (f.error) return "details unavailable: " + f.error;
    const msg = (f.messages || [])[0];
    if (f.not_started) return "not started" + (msg ? ": " + msg : "");
    if (f.step) return 'step "' + f.step + '"';
    return msg || null;
  }

  // The job page's Why cell.
  function whyCell(x) {
    const f = failureOf(x);
    if (!f) return dash(null);
    if (f.pending) return h("span", { class: "v-muted" }, "details pending");
    if (f.error) return h("span", { class: "v-muted" }, "details unavailable: " + f.error);
    const msg = (f.messages || [])[0];
    const note = msg ? h("div", { class: "why-msg", title: msg }, cut(msg, 300)) : null;
    if (f.not_started) return h("div", null, h("span", { class: "badge v-inconclusive" }, "not started"), note);
    return h("div", null, f.step ? "step: " + f.step : null, note);
  }
```

Changes in `ciBadge`:

```js
    const failing = (c.checks || []).filter((x) => x.state === "fail");
    const lines = failing.map((x) => {
      const why = whyText(x);
      return x.name + (why ? ": " + cut(why, 200) : "");
    });
    const notStarted = failing.length > 0 && failing.every((x) => (failureOf(x) || {}).not_started === true);
    const tip = "GitHub checks: " + (ciCounts(c) || word) + (lines.length ? "\nFailing:\n" + lines.join("\n") : "");
    const label = notStarted
      ? mark + " not started"
      : mark + " " + (n == null || c.state === "pass" || c.state === "none" ? word : n + " " + word);
```

(This replaces the existing `failing`, `tip` and `label` lines.)

Changes in `checksBlock`: use headers `["State", "Workflow", "Check", "Why"]`
and add `whyCell(x)` as the fourth cell of each row.

Change in the summary lines (~772): replace the `failing:` push with:

```js
        for (const x of failing) {
          const why = whyText(x);
          lines.push("  failing: " + (x.workflow ? x.workflow + " / " : "") + x.name +
            (why ? " — " + cut(why, 300) : "") + (x.url ? " " + x.url : ""));
        }
```

In `app.css`, after `.ci a { ... }`:

```css
.why-msg {
  color: var(--muted);
  font-size: 0.85em;
  max-width: 48ch;
  overflow-wrap: anywhere;
}
```

The `title` tooltip on `.why-msg` holds the full message, up to the
reader's 1000-character cap.

**Step 4: Run the tests and check they pass**

Run: `cd ui && /usr/bin/python3 -m pytest -q tests/test_failures.py tests/test_checks.py tests/test_static.py tests/test_ux.py`
Expected: PASS. If `test_static.py` or `test_ux.py` pins checks-table
headers or CSS class lists, update them to match.

**Step 5: Commit**

```bash
git add ui/static/app.js ui/static/app.css ui/tests/test_failures.py
git commit -m "ui: show why a failing Actions check failed: badge, Why column, summary"
```

---

### Task 7: README and final verification

**Files:**
- Modify: `ui/README.md`, in the **Jobs** bullet and in the gh or allowlist section, wherever `gh pr list` is described

**Step 1: Update the docs**

Under Jobs, add one sentence: for each failing GitHub Actions check, the
page shows the first failed step and the failure annotations, and marks
jobs that never started (billing, startup or runner failures). Wherever
the README lists what the UI spawns, add the two fixed reads,
`gh api repos/{slug}/check-runs/{job}/annotations` and
`gh api repos/{slug}/actions/jobs/{job}`. Each finished job is read once
and kept. A failed read is retried after 5 minutes. At most 10 jobs per
repo are read at a time.

**Step 2: Run the full checks from the repo root**

```bash
./run-tests.sh
```
Expected: every test passes except the existing live skips.

```bash
/usr/bin/python3 -I scripts/build-plugin --check
```
Expected: exit 0. If it reports that packaged UI files differ, rebuild
with the same script's write mode, as `scripts/build-plugin --help`
describes. Then rerun `--check`.

**Step 3: Live check against GitHub** (by hand, reads only)

```bash
ui/run.sh --port 9420
```

Open `http://127.0.0.1:9420`, Jobs. Any open job PR on
goodwiins/swe-factory with failing `plugin` checks should show
`✗ not started`. Its job page should show the billing annotation in the
Why column. If no open job PR has failing Actions checks, say so in the
report. Don't create a job or PR just for this check.

**Step 4: Commit**

```bash
git add ui/README.md
git commit -m "ui: document the Actions failure details and the gh api reads"
```

Then report the revision, the checks and their results, and any skips.
