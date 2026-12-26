"""`F flow`: flow numbers from the job documents.

Run from the checkout: ./run-tests.sh test_flow.py
"""
import datetime as dt
import json

import pytest

from test_factory import F, call, jobs, make_job  # noqa: F401  (jobs is a fixture)

# A local noon. Every fixture time below is local too, so the suite gives
# the same answer in any time zone.
NOW = dt.datetime(2026, 12, 25, 12, 0, 0).timestamp()


def local(day: int, hour: int = 9, month: int = 12) -> str:
    """A local time without an offset, as F init and F gc write them."""
    return dt.datetime(2026, month, day, hour, 0, 0).isoformat(timespec="seconds")


def utc(seconds_ago: int) -> str:
    """A UTC time with its offset, as F escalate writes escalated_at."""
    return dt.datetime.fromtimestamp(NOW - seconds_ago, dt.timezone.utc).isoformat()


def at(day: int, hour: int = 9, month: int = 12) -> int:
    """A local time as epoch seconds, as the phase history stores `at`."""
    return int(dt.datetime(2026, month, day, hour, 0, 0).timestamp())


def moved(*steps) -> list:
    """A phase history: one (at, from, to) per row."""
    return [{"at": when, "from": before, "to": after} for when, before, after in steps]


def job(jid: str, **fields) -> dict:
    return {"id": jid, "repo": "nous", "phase": "build", "round": 1, "max_rounds": 3, **fields}


def only(report: dict) -> dict:
    assert [g["repository"] for g in report["groups"]] == ["nous"]
    return report["groups"][0]


def test_a_merged_job_counts_on_the_day_it_finished_with_its_lead_time():
    rows = [job("a", phase="merged", created=local(20), finished=local(22)),
            job("b", phase="merged", created=local(21), finished=local(22, hour=21)),
            job("c", phase="merged", created=local(23), finished=local(24))]
    g = only(F.flow_stats(rows, 30, now=NOW))
    assert g["finished"] == {"merged": 3}
    assert [d for d in g["merged_per_day"] if d["count"]] == [
        {"date": "2026-12-22", "count": 2}, {"date": "2026-12-24", "count": 1}]
    # 24 h, 36 h and 48 h: nearest rank gives the middle one and the largest.
    assert g["lead_time"] == {"samples": 3, "p50_seconds": 129600, "p90_seconds": 172800}


def test_days_before_the_oldest_job_are_left_out_of_the_series():
    rows = [job("a", phase="merged", created=local(23), finished=local(24))]
    g = only(F.flow_stats(rows, 30, now=NOW))
    assert g["merged_per_day"] == [{"date": "2026-12-23", "count": 0},
                                   {"date": "2026-12-24", "count": 1},
                                   {"date": "2026-12-25", "count": 0}]


def test_a_merge_with_no_created_stamp_still_shows_in_the_series():
    rows = [job("a", phase="merged", finished=local(21)),
            job("b", phase="build", created=local(23))]
    report = F.flow_stats(rows, 30, now=NOW)
    g = only(report)
    assert g["finished"] == {"merged": 1} and report["undated"] == 1
    assert g["merged_per_day"][0] == {"date": "2026-12-21", "count": 1}
    assert sum(d["count"] for d in g["merged_per_day"]) == g["finished"]["merged"]


def test_a_finish_before_the_window_is_not_counted_and_its_first_day_is():
    rows = [job("before", phase="merged", created=local(1, month=11), finished=local(18)),
            job("first-day", phase="merged", created=local(1, month=11), finished=local(19))]
    report = F.flow_stats(rows, 7, now=NOW)
    assert (report["days"], report["from"], report["to"]) == (7, "2026-12-19", "2026-12-25")
    g = only(report)
    assert g["finished"] == {"merged": 1} and g["lead_time"]["samples"] == 1
    assert g["started"] == 0


def test_a_closed_job_is_finished_but_never_merged_work():
    rows = [job("x", phase="closed", created=local(20), finished=local(21))]
    g = only(F.flow_stats(rows, 30, now=NOW))
    assert g["finished"] == {"closed": 1}
    assert g["lead_time"] == {"samples": 0}
    assert not any(d["count"] for d in g["merged_per_day"])


def test_an_abandoned_job_is_left_out_with_or_without_a_finish_stamp():
    rows = [job("a", phase="abandoned", created=local(20), finished=local(21)),
            job("b", phase="abandoned", created=local(20))]
    report = F.flow_stats(rows, 30, now=NOW)
    g = only(report)
    assert g["finished"] == {} and report["undated"] == 0
    assert g["started"] == 2 and g["in_flight"] == 0


def test_the_state_now_counts_active_parked_and_escalated_jobs():
    rows = [job("a", phase="build"), job("b", phase="review"), job("c", phase="pr-open"),
            job("d", phase="escalated", kind="POLICY", escalated_stage="approve", escalated_at=utc(7200)),
            job("e", phase="escalated", kind="POLICY", escalated_stage="approve", escalated_at=utc(90000)),
            job("f", phase="escalated", kind="DEFECT", escalated_stage="build", escalated_at=utc(7200))]
    g = only(F.flow_stats(rows, 30, now=NOW))
    assert g["in_flight"] == 2
    assert g["parked"] == {"pr-open": 1, "escalated": 3, "blocked": 0}
    assert g["escalated"] == {"jobs": 3, "oldest_seconds": 90000,
                              "by": [{"kind": "DEFECT", "stage": "build", "jobs": 1},
                                     {"kind": "POLICY", "stage": "approve", "jobs": 2}]}


def test_an_escalation_kind_is_read_as_the_rest_of_the_helper_reads_it():
    rows = [job("a", phase="escalated", decision={"kind": "POLICY"}, escalated_stage="approve",
                escalated_at=utc(60)),
            # No kind on the document: never guessed.
            job("b", phase="escalated", escalated_stage="approve", escalated_at=utc(60))]
    g = only(F.flow_stats(rows, 30, now=NOW))
    assert g["escalated"]["by"] == [{"kind": "POLICY", "stage": "approve", "jobs": 1},
                                    {"kind": "unclassified", "stage": "approve", "jobs": 1}]


def test_rounds_and_rework_cover_the_merged_jobs_of_the_window():
    rows = [job("a", phase="merged", created=local(20), finished=local(21), round=1),
            job("b", phase="merged", created=local(20), finished=local(21), round=3,
                reopens=[{"from": "pr-open", "to": "build", "at": local(21, hour=7)}]),
            # An owner's answer sends an escalated job on to approve: not rework.
            job("c", phase="merged", created=local(20), finished=local(21), round=2,
                reopens=[{"from": "escalated", "to": "approve", "at": local(21, hour=7)}]),
            # A reopen to review opens a new round with a rework note, as build does.
            job("d", phase="merged", created=local(20), finished=local(21), round=2,
                reopens=[{"from": "pr-open", "to": "review", "at": local(21, hour=7)}])]
    g = only(F.flow_stats(rows, 30, now=NOW))
    assert g["rounds"] == {"samples": 4, "p50": 2, "max": 3, "at_cap": 1}
    assert g["reworked"] == {"jobs": 2, "rate": 0.5}


def test_missing_or_unreadable_stamps_are_counted_not_guessed():
    rows = [job("a", phase="merged", created=local(20)),                         # no finished stamp
            job("b", phase="merged", created="not a time", finished=local(21)),  # no lead time
            job("c", phase="escalated", kind="surprise", escalated_stage="nowhere"),
            job("d", repo="Not A Profile", phase="build")]
    report = F.flow_stats(rows, 30, now=NOW)
    g = only(report)
    assert report["undated"] == 3 and report["bad"] == 1
    assert g["finished"] == {"merged": 1} and g["lead_time"] == {"samples": 0}
    assert g["escalated"] == {"jobs": 1, "by": [{"kind": "unclassified", "stage": "unknown", "jobs": 1}]}
    assert g["in_flight"] == 0


def test_a_job_in_flight_with_no_created_stamp_is_undated():
    report = F.flow_stats([job("a", phase="build")], 30, now=NOW)
    g = only(report)
    assert g["started"] == 0 and g["in_flight"] == 1
    assert report["undated"] == 1


@pytest.mark.parametrize("fields", [{"phase": "closed", "finished": local(21)}, {"phase": "abandoned"}],
                         ids=["closed", "abandoned"])
def test_an_ended_job_with_no_created_stamp_is_undated(fields):
    report = F.flow_stats([job("a", **fields)], 30, now=NOW)
    assert only(report)["started"] == 0 and report["undated"] == 1


def test_a_finish_before_the_window_needs_no_created_stamp():
    # It did not start in the window either, so no number is unsure of it.
    report = F.flow_stats([job("a", phase="merged", finished=local(18))], 7, now=NOW)
    g = only(report)
    assert g["started"] == 0 and g["finished"] == {}
    assert report["undated"] == 0


def test_a_job_that_two_numbers_leave_out_is_undated_once():
    rows = [job("a", phase="escalated", kind="POLICY", escalated_stage="approve")]
    report = F.flow_stats(rows, 30, now=NOW)
    g = only(report)
    assert g["started"] == 0 and "oldest_seconds" not in g["escalated"]
    assert report["undated"] == 1


# Both parse, and neither has a local date in any time zone.
NO_LOCAL_DATE = ["9999-12-31T23:59:59-23:59", "0001-01-01T00:00:00+23:59"]


@pytest.mark.parametrize("stamp", NO_LOCAL_DATE)
def test_a_created_stamp_with_no_local_date_is_unreadable(stamp):
    report = F.flow_stats([job("a", phase="build", created=stamp)], 30, now=NOW)
    g = only(report)
    assert g["started"] == 0 and g["in_flight"] == 1
    assert report["undated"] == 1


@pytest.mark.parametrize("stamp", NO_LOCAL_DATE)
def test_a_finished_stamp_with_no_local_date_is_unreadable(stamp):
    report = F.flow_stats([job("a", phase="merged", created=local(20), finished=stamp)], 30, now=NOW)
    g = only(report)
    assert g["started"] == 1 and g["finished"] == {}
    assert report["undated"] == 1


def test_an_open_pr_that_asks_the_owner_is_counted_apart_from_escalated_jobs():
    rows = [job("asks", phase="pr-open", created=local(20), asked_at=utc(3600)),
            job("plain", phase="pr-open", created=local(20))]
    report = F.flow_stats(rows, 30, now=NOW)
    g = only(report)
    assert g["needs_decision"] == {"jobs": 1, "oldest_seconds": 3600}
    assert g["parked"]["pr-open"] == 2
    assert g["escalated"] == {"jobs": 0, "by": []}
    assert report["undated"] == 0


def test_the_oldest_question_on_an_open_pr_sets_the_age():
    rows = [job("a", phase="pr-open", created=local(20), asked_at=utc(3600)),
            job("b", phase="pr-open", created=local(20), asked_at=utc(90000))]
    g = only(F.flow_stats(rows, 30, now=NOW))
    assert g["needs_decision"] == {"jobs": 2, "oldest_seconds": 90000}


@pytest.mark.parametrize("fields", [{"decision": {"verdict": "ESCALATE", "kind": "POLICY"}},
                                    {"asked_at": "not a time"}, {"asked_at": utc(-3600)}],
                         ids=["missing", "unreadable", "future"])
def test_an_asking_pr_with_no_usable_asked_at_has_no_age_and_is_undated(fields):
    report = F.flow_stats([job("a", phase="pr-open", created=local(20), **fields)], 30, now=NOW)
    assert only(report)["needs_decision"] == {"jobs": 1}
    assert report["undated"] == 1


def test_no_asking_pr_is_a_zero_count_with_no_age():
    # asked_at on a job that is no longer an open PR asks nothing.
    rows = [job("a", phase="pr-open", created=local(20)),
            job("b", phase="build", created=local(20), asked_at=utc(3600))]
    report = F.flow_stats(rows, 30, now=NOW)
    assert only(report)["needs_decision"] == {"jobs": 0}
    assert report["undated"] == 0


def test_rounds_stored_as_digit_strings_are_sampled_and_can_be_at_the_cap():
    rows = [job("a", phase="merged", created=local(20), finished=local(21), round="3", max_rounds="3"),
            job("b", phase="merged", created=local(20), finished=local(21), round=3, max_rounds="3")]
    g = only(F.flow_stats(rows, 30, now=NOW))
    assert g["rounds"] == {"samples": 2, "p50": 3, "max": 3, "at_cap": 2}


@pytest.mark.parametrize("value", [True, -1, "x", "\u0663", 2.5])
def test_a_round_that_is_no_count_is_not_sampled(value):
    rows = [job("a", phase="merged", created=local(20), finished=local(21), round=value)]
    g = only(F.flow_stats(rows, 30, now=NOW))
    assert g["finished"] == {"merged": 1}
    assert g["rounds"] == {"samples": 0, "at_cap": 0}


@pytest.mark.parametrize("value, count", [(0, 0), (3, 3), ("0", 0), ("03", 3), (True, None), (-1, None),
                                          ("-1", None), (2.5, None), ("", None), ("\u0663", None),
                                          (None, None), ([3], None)])
def test_a_count_is_read_as_the_store_accepts_it(value, count):
    assert F.flow_count(value) == count


def test_a_digit_string_too_long_to_convert_never_raises():
    # A Python with a digit limit refuses it; one without returns the number.
    digits = "9" * 5000
    assert F.flow_count(digits) is None or str(F.flow_count(digits)) == digits


def test_each_repository_gets_its_own_group_and_an_old_job_is_the_default_repo():
    rows = [job("a", repo="swe-factory", phase="build"), {"id": "old", "phase": "spec"}]
    report = F.flow_stats(rows, 30, now=NOW)
    assert [(g["repository"], g["in_flight"]) for g in report["groups"]] == [
        (F.DEFAULT_REPO, 1), ("swe-factory", 1)]


def test_no_jobs_is_an_empty_report_that_still_says_what_it_leaves_out():
    report = F.flow_stats([], 30, now=NOW)
    assert report["groups"] == [] and report["undated"] == 0 and report["bad"] == 0
    assert report["not_measured"] == list(F.FLOW_NOT_MEASURED) and report["not_measured"]


def test_a_stay_counts_under_its_phase_in_the_window_it_ended_in():
    rows = [job("a", phase="review", phase_history=moved(
        (at(20), None, "spec"), (at(20, 10), "spec", "build"), (at(20, 13), "build", "review")))]
    g = only(F.flow_stats(rows, 30, now=NOW))
    # The stay in review is not over, so it is not counted.
    assert g["phase_time"] == {"stays": 2, "gaps": 0, "by": [
        {"phase": "spec", "stays": 1, "p50_seconds": 3600, "p90_seconds": 3600, "total_seconds": 3600},
        {"phase": "build", "stays": 1, "p50_seconds": 10800, "p90_seconds": 10800, "total_seconds": 10800}]}


def test_the_stays_of_a_phase_are_ranked_together_across_jobs_and_visits():
    rows = [job("a", phase="review", phase_history=moved(
                (at(20, 9), "spec", "build"), (at(20, 10), "build", "review"),
                (at(20, 11), "review", "build"), (at(20, 15), "build", "review"))),
            job("b", phase="review", phase_history=moved(
                (at(21, 9), "spec", "build"), (at(21, 11), "build", "review")))]
    g = only(F.flow_stats(rows, 30, now=NOW))
    # Build: 1 h, 4 h and 2 h. Nearest rank gives the middle one and the largest.
    assert g["phase_time"] == {"stays": 4, "gaps": 0, "by": [
        {"phase": "build", "stays": 3, "p50_seconds": 7200, "p90_seconds": 14400, "total_seconds": 25200},
        {"phase": "review", "stays": 1, "p50_seconds": 3600, "p90_seconds": 3600, "total_seconds": 3600}]}


def test_a_stay_or_a_gap_that_ended_before_the_window_is_left_out():
    rows = [job("a", phase="approve", phase_history=moved(
                (at(17), "spec", "build"), (at(18), "build", "review"), (at(19), "review", "approve"))),
            job("b", phase="review", phase_history=moved((at(17), None, "spec"), (at(18), "build", "review")))]
    g = only(F.flow_stats(rows, 7, now=NOW))      # 2026-12-19 to 2026-12-25
    assert g["phase_time"] == {"stays": 1, "gaps": 0, "by": [
        {"phase": "review", "stays": 1, "p50_seconds": 86400, "p90_seconds": 86400, "total_seconds": 86400}]}


def test_a_join_where_the_rows_do_not_meet_is_a_gap_not_a_stay():
    rows = [job("a", phase="review", created=local(1), phase_history=moved(      # an older helper moved it to build
                (at(20), None, "spec"), (at(21), "build", "review"))),
            job("b", phase="build", created=local(1), phase_history=moved(       # no such phase
                (at(20), None, "draft"), (at(21), "draft", "build")))]
    report = F.flow_stats(rows, 30, now=NOW)
    assert only(report)["phase_time"] == {"stays": 0, "gaps": 2, "by": []} and report["undated"] == 0


@pytest.mark.parametrize("bad", ["2026-12-20T09:00:00", True, 1.5, 10 ** 18, -(10 ** 18), None],
                         ids=["text", "bool", "float", "too-large", "too-small", "null"])
def test_a_row_time_that_is_no_epoch_second_is_counted_as_undated(bad):
    rows = [job("a", phase="build", created=local(1), phase_history=[{"at": bad, "from": None, "to": "spec"},
                                                   {"at": at(21), "from": "spec", "to": "build"}])]
    report = F.flow_stats(rows, 30, now=NOW)
    assert report["undated"] == 1 and only(report)["phase_time"] == {"stays": 0, "gaps": 0, "by": []}


def test_rows_out_of_order_are_undated_not_negative_stays():
    rows = [job("a", phase="build", created=local(1),
                phase_history=moved((at(21), None, "spec"), (at(20), "spec", "build")))]
    report = F.flow_stats(rows, 30, now=NOW)
    assert report["undated"] == 1 and only(report)["phase_time"]["stays"] == 0


def test_a_pair_that_ended_outside_the_window_is_not_undated_either():
    rows = [job("a", phase="build", created=local(1), phase_history=[{"at": "x", "from": None, "to": "spec"},
                                                   {"at": at(17), "from": "spec", "to": "build"}]),
            job("b", phase="build", created=local(1),
                phase_history=moved((at(18), None, "spec"), (at(17), "spec", "build")))]
    report = F.flow_stats(rows, 7, now=NOW)       # 2026-12-19 to 2026-12-25
    assert report["undated"] == 0 and only(report)["phase_time"] == {"stays": 0, "gaps": 0, "by": []}


def test_a_pair_with_no_readable_end_is_undated_in_every_window():
    rows = [job("a", phase="build", created=local(1),
                phase_history=[{"at": at(1, month=11), "from": None, "to": "spec"},
                                                   {"at": "x", "from": "spec", "to": "build"}])]
    assert F.flow_stats(rows, 7, now=NOW)["undated"] == 1


@pytest.mark.parametrize("history", ["x", 7, {"at": 1}, None, [], ["x", 3], [{"at": 1}]],
                         ids=["text", "number", "object", "null", "empty", "odd-rows", "one-row"])
def test_a_history_of_another_shape_adds_no_stay_and_breaks_nothing(history):
    report = F.flow_stats([job("a", phase="build", phase_history=history)], 30, now=NOW)
    assert only(report)["phase_time"] == {"stays": 0, "gaps": 0, "by": []} and report["bad"] == 0


def test_the_wait_of_an_answered_escalation_is_its_stay_in_escalated():
    rows = [job("a", phase="approve", phase_history=moved(
        (at(20), "review", "escalated"), (at(21), "escalated", "approve")))]
    g = only(F.flow_stats(rows, 30, now=NOW))
    assert g["phase_time"]["by"] == [
        {"phase": "escalated", "stays": 1, "p50_seconds": 86400, "p90_seconds": 86400, "total_seconds": 86400}]


def test_an_abandoned_job_counts_by_the_time_its_document_holds():
    rows = [job("row", phase="abandoned", created=local(1),
                phase_history=moved((at(20), None, "spec"), (at(22), "spec", "abandoned"))),
            job("stamp", phase="abandoned", created=local(1), finished=local(23)),
            job("early", phase="abandoned", created=local(1), finished=local(1, month=11)),      # before the window
            job("none", phase="abandoned", created=local(1)),
            # Its last row is no move to abandoned: the history holds no time for it.
            job("other", phase="abandoned", created=local(1), phase_history=moved((at(20), None, "spec")))]
    report = F.flow_stats(rows, 30, now=NOW)
    g = only(report)
    assert g["abandoned"] == {"jobs": 2, "unknown_time": 2}
    assert g["finished"] == {} and report["undated"] == 0


def test_a_job_with_no_history_reports_empty_blocks():
    g = only(F.flow_stats([job("a", phase="merged", created=local(20), finished=local(21))], 30, now=NOW))
    assert g["phase_time"] == {"stays": 0, "gaps": 0, "by": []}
    assert g["abandoned"] == {"jobs": 0, "unknown_time": 0}


def test_the_report_no_longer_lists_what_the_history_answers():
    listed = F.flow_stats([], 30, now=NOW)["not_measured"]
    for answered in ("time per step", "how long an answered escalation waited", "when a job was abandoned"):
        assert answered not in listed
    assert "GitHub's own merge time" in listed and "cost" in listed


# ---------------------------------------------------------- the command --

def test_the_command_prints_the_report_and_changes_no_job(jobs, capsys):
    make_job(jobs, "j1", phase="build")
    make_job(jobs, "j2", phase="escalated", kind="DEFECT", escalated_stage="review")
    before = json.dumps(F.STORE.docs, sort_keys=True)
    assert call(F.dispatch, ["flow"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["days"] == F.FLOW_DAYS
    g = only(report)
    assert g["in_flight"] == 1 and g["parked"]["escalated"] == 1
    assert g["escalated"]["by"] == [{"kind": "DEFECT", "stage": "review", "jobs": 1}]
    assert json.dumps(F.STORE.docs, sort_keys=True) == before


def test_the_window_can_be_set_in_days(jobs, capsys):
    assert call(F.dispatch, ["flow", "--days", "7"]) == 0
    assert json.loads(capsys.readouterr().out)["days"] == 7


@pytest.mark.parametrize("rest", [["--days"], ["--days", "0"], ["--days", "367"], ["--days", "x"],
                                  ["--days", "07"], ["--days", "7", "extra"], ["--weeks", "2"], ["7"]],
                         ids=" ".join)
def test_a_bad_window_is_a_usage_error_that_prints_no_report(jobs, capsys, rest):
    assert call(F.dispatch, ["flow", *rest]) == 2
    out = capsys.readouterr()
    assert out.out == "" and "usage: factory flow [--days N]" in out.err


def test_flow_is_a_read_only_command_with_a_usage_line():
    assert "flow" in F.RO_COMMANDS
    assert F.usage_line("flow") == "flow [--days N]"


def test_flow_reads_the_rows_a_real_phase_change_recorded(jobs, monkeypatch):
    make_job(jobs, "j", phase="build")
    clock = {"t": at(20, 9)}
    monkeypatch.setattr(F, "now", lambda: clock["t"])
    for when, phase in ((at(20, 9), "review"), (at(20, 12), "approve")):
        clock["t"] = when
        d = F.load("j")
        d["phase"] = phase
        F.save(d)
    g = only(F.flow_stats(F.all_jobs(), 30, now=NOW))
    assert g["phase_time"] == {"stays": 1, "gaps": 0, "by": [
        {"phase": "review", "stays": 1, "p50_seconds": 10800, "p90_seconds": 10800, "total_seconds": 10800}]}
