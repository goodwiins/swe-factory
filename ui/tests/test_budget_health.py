"""Acceptance criterion 13: Budget and Health views."""

from __future__ import annotations

import json
import time
from pathlib import Path

import pytest
from conftest import (
    BUDGET_GO,
    CONSTANTS,
    BUDGET_NO_DATA,
    BUDGET_WAIT,
    DOCTOR_LINEAR_DOWN,
    DOCTOR_OK,
    NEWEST_SESSION,
    SESSIONS,
    TMP_SESSION,
    Factory,
    Running,
    start,
)
from dom import render
from factory_ui import runner


@pytest.mark.parametrize(
    "out,code,go",
    [(BUDGET_GO, 0, True), (BUDGET_WAIT, 1, False), (BUDGET_NO_DATA, 0, True)],
)
def test_budget_shapes_render_as_answers(
    factory: Factory, tmp_path: Path, out: dict, code: int, go: bool
) -> None:
    factory.set_control("budget", out=out, exit=code)
    for running in start(factory):
        data = running.get("/api/budget").json()
    assert data["command"]["status"] == "answer"
    assert data["command"]["exit"] == code
    assert data["answer"]["go"] is go
    assert data["answer"]["why"] == out["why"]
    assert data["answer"]["reading"] == out["reading"]
    assert data["limits"] == CONSTANTS["budget_limits"]
    assert data["constants_error"] is None
    text = render("budget", data, tmp_path)["text"]
    assert ("GO" if go else "WAIT") in text
    assert out["why"] in text
    assert "refresh available" in text
    if not go:
        assert "wake at" in text


def test_budget_readings(running: Running, tmp_path: Path) -> None:
    data = running.get("/api/budget").json()
    shown = [r["session"] for r in data["readings"]]
    assert shown == [
        SESSIONS["fresh"][:8],
        SESSIONS["onewin"][:8],
        SESSIONS["stale"][:8],
    ]
    assert SESSIONS["old"][:8] not in shown
    assert TMP_SESSION[:8] not in shown
    assert data["session"] == NEWEST_SESSION[:8]
    onewin = data["readings"][1]
    assert onewin["windows"]["five_hour"] is None
    assert onewin["windows"]["seven_day"]["used_percentage"] == 61
    assert data["readings"][2]["stale"] is True
    text = render("budget", data, tmp_path)["text"]
    for s in shown:
        assert s in text
    for path in ("/api/budget", "/api/budget?refresh=1", "/api/jobs", "/api/health"):
        body = running.get(path).body
        for sid in list(SESSIONS.values()) + [TMP_SESSION]:
            assert sid.encode() not in body


def test_budget_without_reading_runs_without_session(factory: Factory) -> None:
    for f in (factory.root / "usage").iterdir():
        f.unlink()
    for running in start(factory):
        data = running.get("/api/budget").json()
    assert data["session"] is None
    (call,) = [c for c in factory.calls() if c["name"] == "budget"]
    assert call["session"] is None


def test_doctor_answers_and_problems_first(factory: Factory, tmp_path: Path) -> None:
    for running in start(factory):
        ok = running.get("/api/health").json()
    assert ok["command"]["status"] == "answer"
    assert ok["problems"] == ["uv is not on PATH (venv builds)"]
    assert ok["doctor"]["verify"]["leftovers"]["worktrees"] == ["verify-wt-1"]
    factory.set_control("doctor", out=DOCTOR_LINEAR_DOWN, exit=1)
    for running in start(factory):
        down = running.get("/api/health").json()
    assert down["command"]["status"] == "answer"
    assert down["command"]["exit"] == 1
    assert down["problems"][0] == "uv is not on PATH (venv builds)"
    assert "Linear: HTTP 503 Service Unavailable" in " ".join(down["problems"])
    assert "key: missing" in down["problems"]
    out = render("health", down, tmp_path)
    text = out["text"]
    assert text.index("Problems") < text.index("Leftovers")
    assert "Linear: HTTP 503" in text
    assert "refresh available" in text
    assert DOCTOR_OK["host"] in text


def test_doctor_helper_bug_and_garbage(factory: Factory, tmp_path: Path) -> None:
    factory.set_control("doctor", out={"x": 1}, exit=6)
    for running in start(factory):
        bug = running.get("/api/health").json()
    assert bug["command"]["status"] == "helper bug"
    assert "helper bug" in render("health", bug, tmp_path)["text"]


def test_short_session_id_is_never_shown_whole(factory: Factory) -> None:
    """An 8-character session name: at most half of it is shown, in the
    current-session field and in the readings list."""
    sid = "abcdefgh"
    (factory.root / "usage" / f"{sid}.json").write_text(
        json.dumps({"seen_at": int(time.time()), "rate_limits": {}})
    )
    for running in start(factory):
        res = running.get("/api/budget")
    data = res.json()
    assert [c["session"] for c in factory.calls() if c["name"] == "budget"] == [sid]
    assert data["session"] == "abcd"
    assert data["readings"][0]["session"] == "abcd"
    assert sid.encode() not in res.body


def test_helper_diagnostic_never_carries_the_session_or_a_path(
    factory: Factory,
) -> None:
    """The helper's `reading` can quote an OSError naming the usage file."""
    reading = (
        "unparsable: [Errno 2] No such file or directory: "
        f"'/srv/example/factory/usage/{NEWEST_SESSION}.json'"
    )
    factory.set_control(
        "budget",
        out={"go": True, "why": "usage data unreadable; starting", "reading": reading},
    )
    for running in start(factory):
        res = running.get("/api/budget")
    assert NEWEST_SESSION.encode() not in res.body
    assert b"/srv/example" not in res.body
    got = res.json()["answer"]["reading"]
    assert got == "unparsable: [Errno 2] No such file or directory: '<path>'"
    assert res.json()["answer"]["why"] == "usage data unreadable; starting"


def test_budget_stderr_is_scrubbed(factory: Factory) -> None:
    factory.set_control(
        "budget",
        out=BUDGET_GO,
        stderr=f"warning: cannot stat /srv/example/usage/{NEWEST_SESSION}.json\n",
    )
    for running in start(factory):
        res = running.get("/api/budget")
    assert NEWEST_SESSION.encode() not in res.body
    assert b"/srv/example" not in res.body
    assert res.json()["command"]["stderr"] == "warning: cannot stat <path>\n"


def test_wait_answer_shows_no_window_values_from_a_reading(
    running: Running, tmp_path: Path
) -> None:
    """WAIT carries no usage. The answer table stays empty, so a newer
    reading cannot contradict the cached answer; readings keep their values."""
    data = running.get("/api/budget").json()
    data["answer"] = dict(BUDGET_WAIT)
    html = render("budget", data, tmp_path)["html"]
    answer_table = html.split("<table")[1]
    assert "Default limit" in answer_table
    assert "<td>five_hour</td><td>-</td><td>-</td><td>75%</td>" in answer_table
    assert "40%" not in answer_table
    assert "40%" in html.split("Readings of the last 6 hours")[1]


@pytest.mark.parametrize("raw", ["", '{"half": '])
def test_exit_6_is_a_helper_bug_whatever_stdout_holds(
    factory: Factory, raw: str
) -> None:
    factory.set_control("doctor", raw=raw, exit=6, stderr="Traceback ...\n")
    for running in start(factory):
        cmd = running.get("/api/health").json()["command"]
    assert cmd["status"] == "helper bug"
    assert cmd["exit"] == 6


# A traceback as a helper crash prints it: file paths and a value.
CRASH = (
    'Traceback (most recent call last):\n  File "/srv/example/bin/factory", line 9\n'
    "ValueError: stderr-value-7d3e\n"
)


def test_doctor_stderr_is_scrubbed_and_never_shown(factory: Factory, tmp_path: Path) -> None:
    """GOO-828: F doctor's stderr loses its file paths, as budget's does, and
    the page shows a fixed note instead of it."""
    factory.set_control("doctor", raw="", exit=6, stderr=CRASH)
    for running in start(factory):
        res = running.get("/api/health")
    assert b"/srv/example" not in res.body
    data = res.json()
    assert data["command"]["stderr"].splitlines()[1] == '  File "<path>", line 9'
    out = render("health", data, tmp_path)
    assert "F --read-only doctor: helper bug (exit 6)" in out["text"]
    assert "It is not shown here: run <code>F --read-only doctor</code> in a terminal to read it." in out["html"]
    assert "stderr-value-7d3e" not in out["html"]
    assert "Traceback" not in out["html"]


def test_budget_stderr_is_never_shown(factory: Factory, tmp_path: Path) -> None:
    factory.set_control("budget", raw="", exit=2, stderr=CRASH)
    for running in start(factory):
        data = running.get("/api/budget").json()
    assert data["command"]["status"] == "error"
    out = render("budget", data, tmp_path)
    assert "stderr-value-7d3e" not in out["html"]
    assert "run <code>F --read-only budget</code> in a terminal" in out["html"]


@pytest.mark.parametrize(
    "spec,want",
    [
        ({"raw": "not json", "exit": 0}, "F --read-only doctor: error: output is not JSON (exit 0)"),
        ({"out": {"x": 1}, "exit": 2}, "F --read-only doctor: error (exit 2)"),
        ({"out": {"x": 1}, "exit": 6}, "F --read-only doctor: helper bug (exit 6)"),
    ],
)
def test_a_failed_run_names_its_command_and_exit(
    factory: Factory, tmp_path: Path, spec: dict, want: str
) -> None:
    """GOO-828: the error line names the command, as typed in a terminal,
    and the helper's exit code."""
    factory.set_control("doctor", **spec)
    for running in start(factory):
        data = running.get("/api/health").json()
    assert want in render("health", data, tmp_path)["text"].split("Problems", 1)[0]


@pytest.mark.parametrize(
    "spec,want",
    [
        ({"raw": "not json", "exit": 0}, "F doctor failed: error: output is not JSON (exit 0)"),
        ({"out": {"x": 1}, "exit": 6}, "F doctor failed: helper bug (exit 6)"),
        ({"out": {"x": 1}, "exit": 2}, "F doctor failed: error (exit 2)"),
    ],
)
def test_a_failed_doctor_is_a_problem(
    factory: Factory, tmp_path: Path, spec: dict, want: str
) -> None:
    """Health never says "no problems" when F doctor gave no answer."""
    factory.set_control("doctor", **spec)
    for running in start(factory):
        data = running.get("/api/health").json()
    assert data["problems"][0] == want
    text = render("health", data, tmp_path)["text"]
    assert want in text.split("Problems", 1)[1]


def test_a_doctor_timeout_is_a_problem(factory: Factory) -> None:
    factory.set_control("doctor", out=DOCTOR_OK, sleep=3)
    r = runner.Runner(factory.root)
    r._timeouts["doctor"] = 0.5
    for running in start(factory, r):
        data = running.get("/api/health").json()
    assert data["command"]["status"] == "timeout"
    assert data["problems"] == ["F doctor failed: timeout: no answer within 0.5 s"]


def test_budget_names_whose_reading_the_answer_used(
    running: Running, tmp_path: Path
) -> None:
    """F budget answers for the session with the newest usage reading on this
    Mac, whichever session that is: the page says so, names the session, and
    marks its row among the readings."""
    data = running.get("/api/budget").json()
    short = NEWEST_SESSION[:8]
    out = render("budget", data, tmp_path)
    answer = out["text"].split("Window", 1)[0]
    assert f"Answer for session {short}" in answer
    assert "not necessarily the factory loop's" in answer
    readings = out["html"].split("Readings of the last 6 hours", 1)[1]
    assert f"<td>{short} (used for the answer)</td>" in readings
    assert f"<td>{SESSIONS['onewin'][:8]}</td>" in readings


def test_budget_without_a_reading_says_so(factory: Factory, tmp_path: Path) -> None:
    for f in (factory.root / "usage").iterdir():
        f.unlink()
    factory.set_control("budget", out=BUDGET_NO_DATA)
    for running in start(factory):
        data = running.get("/api/budget").json()
    text = render("budget", data, tmp_path)["text"]
    assert "No usage reading on this Mac" in text.split("Window", 1)[0]
    assert "Answer for session" not in text


# ---------------------------------------- GOO-886: the helper's constants --


def test_budget_windows_limits_and_ages_come_from_the_helper(
    factory: Factory, tmp_path: Path
) -> None:
    """The windows, default limits and reading ages are what F --read-only
    constants prints, whatever they are: the UI keeps no copy."""
    factory.set_control(
        "constants",
        out={
            **CONSTANTS,
            "budget_limits": {"seven_day": 90, "opus_week": 50},
            "usage_trust_s": 3600,
            "usage_max_age_s": 300,
        },
    )
    for running in start(factory):
        data = running.get("/api/budget").json()
    assert data["limits"] == {"seven_day": 90, "opus_week": 50}
    assert data["constants_error"] is None and data["usage_trust_s"] == 3600
    assert set(data["answer"]["usage"]) == {"seven_day", "opus_week"}
    # Readings of the last hour only (the 2 h one is past usage_trust_s);
    # the 10 min one is stale (past usage_max_age_s).
    assert [r["session"] for r in data["readings"]] == [
        SESSIONS["fresh"][:8],
        SESSIONS["onewin"][:8],
    ]
    assert [r["stale"] for r in data["readings"]] == [False, True]
    assert set(data["readings"][0]["windows"]) == {"seven_day", "opus_week"}
    html = render("budget", data, tmp_path)["html"]
    assert "<td>seven_day</td><td>60%</td>" in html and "<td>90%</td>" in html
    assert "<td>opus_week</td><td>-</td><td>-</td><td>50%</td>" in html
    readings = html.split("Readings of the last 1 hour", 1)[1]
    assert "<th>opus_week resets</th>" in readings and "five_hour" not in readings


@pytest.mark.parametrize(
    "spec",
    [
        # A helper older than `constants`: --read-only refuses the command.
        {"out": {}, "stderr": "factory: read-only: constants changes state\n", "exit": 2},
        {"raw": "not json", "exit": 0},
        {"out": {"x": 1}, "exit": 6},
        # A helper that prints none of the keys the UI reads.
        {"out": {"verify_deny_ports": [5432]}, "exit": 0},
        {"out": {**CONSTANTS, "budget_limits": {"five_hour": "75"}}, "exit": 0},
    ],
)
def test_budget_without_the_helpers_constants_says_why(
    factory: Factory, tmp_path: Path, spec: dict
) -> None:
    """No limits and no readings, never a guess; the F budget answer still
    shows."""
    factory.set_control("constants", **spec)
    for running in start(factory):
        data = running.get("/api/budget").json()
    assert data["command"]["status"] == "answer" and data["answer"]["go"] is True
    assert data["limits"] is None and data["readings"] is None
    assert "usage" not in data["answer"]
    assert data["constants_error"].startswith("F --read-only constants: ")
    text = render("budget", data, tmp_path)["text"]
    assert "GO" in text and BUDGET_GO["why"] in text
    assert "Default limits or readings not shown: F --read-only constants: " in text
    assert "Default limit" not in text.replace("Default limits or readings", "")
    assert "no readings" not in text


def test_budget_without_reading_ages_keeps_the_limits(factory: Factory, tmp_path: Path) -> None:
    out = {k: v for k, v in CONSTANTS.items() if k != "usage_trust_s"}
    factory.set_control("constants", out=out)
    for running in start(factory):
        data = running.get("/api/budget").json()
    assert data["limits"] == CONSTANTS["budget_limits"]
    assert data["readings"] is None and data["usage_trust_s"] is None
    assert data["constants_error"] == (
        "F --read-only constants: the helper printed no usable value (a helper older than the UI?)"
    )
    text = render("budget", data, tmp_path)["text"]
    assert "Default limit" in text and "Readings" in text


def test_a_seen_at_too_large_for_a_float_is_dropped(factory: Factory) -> None:
    """GOO-828: a 400-digit seen_at parses as an int, but its age overflows
    a float. That reading is dropped; /api/budget still answers."""
    huge = "huge-seen-at-0006"
    (factory.root / "usage" / f"{huge}.json").write_text(
        '{"seen_at": ' + "9" * 400 + ', "rate_limits": {}}'
    )
    for running in start(factory):
        res = running.get("/api/budget")
    assert res.status == 200
    data = res.json()
    assert huge[:8] not in [r["session"] for r in data["readings"]]
    assert [c["session"] for c in factory.calls() if c["name"] == "budget"] == [NEWEST_SESSION]


def test_a_bare_session_id_in_the_answer_is_shortened(factory: Factory) -> None:
    """GOO-828: the session id outside any path is shortened by
    budget.scrub itself, not hidden by the path pattern."""
    factory.set_control(
        "budget", out={"go": True, "why": f"session {NEWEST_SESSION} has no reading", "reading": "none"}
    )
    for running in start(factory):
        res = running.get("/api/budget")
    assert NEWEST_SESSION.encode() not in res.body
    assert res.json()["answer"]["why"] == f"session {NEWEST_SESSION[:8]}... has no reading"


@pytest.mark.parametrize(
    "text,want",
    [
        ("[Errno 2] No such file: '/srv/my dir/usage/x.json'", "[Errno 2] No such file: '<path>'"),
        ('open "/srv/my dir/x.json" failed', 'open "<path>" failed'),
        ("cannot read ~/.claude/factory/usage/x.json", "cannot read <path>"),
        ("cannot read ./usage/x.json or ../usage/y.json", "cannot read <path> or <path>"),
        ("cannot read '~/my dir/x.json'", "cannot read '<path>'"),
        ("under limits: 40% < 75%", "under limits: 40% < 75%"),
        ("a 'quoted' word and it's fine", "a 'quoted' word and it's fine"),
    ],
)
def test_scrub_hides_quoted_and_relative_paths(text: str, want: str) -> None:
    """GOO-828: a quoted path is hidden whole, spaces and all, and a path
    starting with ~/, ./ or ../ is hidden too."""
    from factory_ui.readers import budget

    assert budget.scrub(text, None) == want


def test_a_path_with_a_space_never_reaches_the_page(factory: Factory) -> None:
    reading = "[Errno 2] No such file: '/srv/my dir/usage/x.json'"
    factory.set_control("budget", out={"go": True, "why": "starting", "reading": reading})
    for running in start(factory):
        res = running.get("/api/budget")
    assert b"my dir" not in res.body
    assert res.json()["answer"]["reading"] == "[Errno 2] No such file: '<path>'"
