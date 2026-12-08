"""A first read that has no cached answer yet never holds a request for the
command's whole timeout: the request answers within the policy's wait, with
this Mac's files or a "loading" state, and a later request gets the answer."""

from __future__ import annotations

import stat
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from conftest import ACTIVE, DOCTOR_OK, LIST_JSON, PR_OPEN, Factory, start
from dom import render
from factory_ui import config, runner
from factory_ui.cache import CommandCache

NOUS = "goodwiins/NOUS-Research-Assistant"
SLOW = 4  # seconds the fake command takes: more than any request may wait


def _until(get: Callable[[], dict], done: Callable[[dict], bool], limit: float = 20) -> dict:
    end = time.monotonic() + limit
    while True:
        data = get()
        if done(data) or time.monotonic() > end:
            return data
        time.sleep(0.2)


def _timed(get: Callable[[], Any]) -> tuple[Any, float]:
    t0 = time.monotonic()
    out = get()
    return out, time.monotonic() - t0


def test_the_waits_are_short() -> None:
    for policy in (config.COMMANDS["doctor"], config.COMMANDS["list"], config.CHECKS):
        assert policy.serve_stale
        assert policy.wait <= 2 < policy.timeout


def test_cache_answers_loading_while_a_first_run_outlasts_the_wait() -> None:
    gate = threading.Event()
    runs = []
    policy = config.Policy(ttl=60, min_interval=60, timeout=30, serve_stale=True, wait=0.1)
    cache = CommandCache(policy, time.monotonic, time.time)

    def produce(launch: Callable[[], None]) -> dict[str, Any]:
        launch()
        runs.append(1)
        gate.wait(10)
        return {"status": "answer", "data": {"n": 1}}

    first, took = _timed(lambda: cache.get(produce))
    assert took < 2
    assert first["status"] == "loading" and first["running"] is True
    assert cache.get(produce, refresh=True)["status"] == "loading"
    gate.set()
    done = _until(lambda: cache.get(produce), lambda d: d["status"] == "answer")
    assert done["data"] == {"n": 1} and done["running"] is False
    assert len(runs) == 1


def test_first_jobs_load_answers_from_the_cache_while_list_runs(
    factory: Factory, tmp_path: Path
) -> None:
    factory.set_control("list", out=LIST_JSON, sleep=SLOW)
    for running in start(factory):
        data, took = _timed(lambda: running.get("/api/jobs").json())
        assert took < SLOW - 0.5
        assert data["source"] == "cache"
        assert data["command"]["status"] == "loading"
        assert {ACTIVE, PR_OPEN} <= {r["id"] for r in data["rows"]}
        text = render("jobs", data, tmp_path)["text"]
        assert "fills in" in text
        assert "F --read-only list --json: loading" not in text
        live = _until(lambda: running.get("/api/jobs").json(), lambda d: d["source"] == "live")
        assert live["source"] == "live"
    assert sum(1 for c in factory.calls() if c["name"] == "list") == 1


def test_first_health_load_says_loading_not_no_problems(
    factory: Factory, tmp_path: Path
) -> None:
    factory.set_control("doctor", out=DOCTOR_OK, sleep=SLOW)
    for running in start(factory):
        data, took = _timed(lambda: running.get("/api/health").json())
        assert took < SLOW - 0.5
        assert data["command"]["status"] == "loading"
        assert data["problems"] == []
        text = render("health", data, tmp_path)["text"]
        problems = text.split("Problems", 1)[1]
        assert "not known yet" in problems
        assert "none" not in problems
        done = _until(
            lambda: running.get("/api/health").json(),
            lambda d: d["command"]["status"] == "answer",
        )
        assert done["problems"] == ["uv is not on PATH (venv builds)"]


def _slow_gh(tmp_path: Path) -> str:
    gh = tmp_path / "gh"
    gh.write_text(f"#!/bin/sh\nsleep {SLOW}\necho '[]'\n")
    gh.chmod(gh.stat().st_mode | stat.S_IXUSR)
    return str(gh)


def test_first_checks_read_does_not_hold_the_jobs_list(
    factory: Factory, tmp_path: Path
) -> None:
    for running in start(factory, checks=runner.Checks(_slow_gh(tmp_path))):
        data, took = _timed(lambda: running.get("/api/jobs").json())
        assert took < SLOW - 0.5
        assert data["source"] == "live"
        assert data["checks_status"][NOUS]["status"] == "loading"
        text = render("jobs", data, tmp_path)["text"]
        assert "not shown" not in text
        done = _until(
            lambda: running.get("/api/jobs").json(),
            lambda d: d["checks_status"][NOUS]["status"] == "answer",
        )
        assert done["checks_status"][NOUS]["status"] == "answer"


def test_the_page_asks_again_until_the_answer_lands(tmp_path: Path) -> None:
    """A "loading" answer makes the page ask again shortly; the answer then
    replaces it, and no further request is scheduled."""
    loading = {
        "command": {"status": "loading", "as_of": None, "next_refresh_at": 1, "running": True},
        "doctor": None,
        "problems": [],
    }
    answered = {
        "command": {"status": "answer", "exit": 0, "as_of": 1, "next_refresh_at": 2, "running": False},
        "doctor": {"host": "mac-fixture-host"},
        "problems": [],
    }
    out = render("pending", {"view": "health", "answers": [loading, answered]}, tmp_path)
    assert out["asked"] == ["/api/health", "/api/health"]
    assert out["timers_left"] == 0
    assert "mac-fixture-host" in out["text"]
    assert "not known yet" not in out["text"]
