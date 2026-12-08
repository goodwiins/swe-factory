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
