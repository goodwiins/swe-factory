"""Acceptance criterion 4: cache and rate limit, with an injected clock."""

from __future__ import annotations

import os
import signal
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch

import pytest
from conftest import Factory, FakeClock, start
from factory_ui import config, runner
from factory_ui.cache import CommandCache


@pytest.mark.parametrize("name", ["doctor", "budget"])
@pytest.mark.parametrize("warm", [False, True])
def test_worker_start_failure_keeps_last_answer_and_retries(clock: FakeClock, name: str, warm: bool) -> None:
    policy = config.COMMANDS[name]
    cache = CommandCache(policy, clock, clock)
    runs = []

    def produce(launch):
        launch()
        runs.append(clock())
        return {"status": "answer", "data": len(runs)}

    if warm:
        first = cache.get(produce)
        clock.t += policy.min_interval
    with patch.object(threading.Thread, "start", side_effect=RuntimeError("unavailable")) as start_worker:
        failed = cache.get(produce, refresh=True)
        assert not failed["running"] and failed["error"]
        if warm:
            assert failed["data"] == 1 and failed["as_of"] == first["as_of"]
        else:
            assert failed["status"] == "error"
        assert cache.get(produce, refresh=True) == failed
        start_worker.assert_called_once()

    clock.t += policy.min_interval
    with ThreadPoolExecutor(4) as pool:
        results = list(pool.map(lambda _: cache.get(produce), range(4)))
    assert len(runs) == 1 + int(warm)
    # Concurrent readers may see the prior result during a refresh.
    assert any(not row["running"] and row["data"] == len(runs) for row in results)
    assert not cache.get(produce).get("error")


def _runs(factory: Factory, name: str) -> int:
    return sum(1 for c in factory.calls() if c["name"] == name)


def test_doctor_runs_once_per_minute_and_cache_holds(
    factory: Factory, clock: FakeClock
) -> None:
    factory.set_control("doctor", out={"linear": "ok", "host": "mac-a"}, sleep=0.3)
    for running in start(factory, runner.Runner(factory.root, clock=clock)):
        with ThreadPoolExecutor(20) as pool:
            codes = list(
                pool.map(
                    lambda i: running.get(
                        "/api/health?refresh=1" if i % 2 else "/api/health"
                    ).status,
                    range(20),
                )
            )
        assert codes == [200] * 20
        assert _runs(factory, "doctor") == 1
        for t in (1, 30, 59.9):
            clock.t = 1000 + t
            assert running.get("/api/health?refresh=1").status == 200
            assert running.get("/api/health").status == 200
        assert _runs(factory, "doctor") == 1
        clock.t = 1061
        assert running.get("/api/health?refresh=1").status == 200
        assert _runs(factory, "doctor") == 2
        clock.t = 1120
        body = running.get("/api/health").json()
        assert _runs(factory, "doctor") == 2
        assert body["command"]["status"] == "answer"
        assert body["command"]["as_of"] <= body["command"]["next_refresh_at"] + 60


def test_doctor_cache_expires_after_300s_and_serves_stale_while_running(
    factory: Factory, clock: FakeClock
) -> None:
    r = runner.Runner(factory.root, clock=clock)
    first = r.get("doctor")
    assert _runs(factory, "doctor") == 1
    clock.t += 301
    second = r.get("doctor")
    assert _runs(factory, "doctor") == 2
    assert second["as_of"] >= first["as_of"]


def test_timeout_is_cached_like_a_result(factory: Factory, clock: FakeClock) -> None:
    factory.set_control("doctor", out={"linear": "ok"}, sleep=5)
    policies = dict(config.COMMANDS)
    policies["doctor"] = config.Policy(
        ttl=300, min_interval=60, timeout=0.5, serve_stale=True
    )
    r = runner.Runner(factory.root, clock=clock, policies=policies)
    res = r.get("doctor")
    assert res["status"] == "timeout"
    assert _runs(factory, "doctor") == 1
    clock.t += 30
    assert r.get("doctor", refresh=True)["status"] == "timeout"
    assert r.get("doctor")["status"] == "timeout"
    assert _runs(factory, "doctor") == 1
    clock.t += 31
    factory.set_control("doctor", out={"linear": "ok"})
    assert r.get("doctor", refresh=True)["status"] == "answer"
    assert _runs(factory, "doctor") == 2


def test_budget_at_most_once_per_10s(factory: Factory, clock: FakeClock) -> None:
    for running in start(factory, runner.Runner(factory.root, clock=clock)):
        for _ in range(5):
            running.get("/api/budget?refresh=1")
        assert _runs(factory, "budget") == 1
        clock.t += 9.9
        running.get("/api/budget?refresh=1")
        assert _runs(factory, "budget") == 1
        clock.t += 0.2
        running.get("/api/budget?refresh=1")
        assert _runs(factory, "budget") == 2
        # Without refresh: the 15 s cache answers until it expires.
        clock.t += 14
        running.get("/api/budget")
        assert _runs(factory, "budget") == 2
        clock.t += 2
        running.get("/api/budget")
        assert _runs(factory, "budget") == 3


def test_budget_interval_starts_at_launch_not_before_the_scan(
    factory: Factory, clock: FakeClock
) -> None:
    def slow_scan() -> str | None:
        # The usage scan before the launch takes 11 s of injected time.
        clock.t += 11
        return None

    r = runner.Runner(factory.root, clock=clock)
    r.get("budget", refresh=True, session_id=slow_scan)
    assert _runs(factory, "budget") == 1
    # The helper launched at t=11: a refresh at once must not launch again.
    r.get("budget", refresh=True, session_id=slow_scan)
    assert _runs(factory, "budget") == 1
    clock.t += 9.9
    r.get("budget", refresh=True, session_id=slow_scan)
    assert _runs(factory, "budget") == 1
    clock.t += 0.2
    r.get("budget", refresh=True, session_id=slow_scan)
    assert _runs(factory, "budget") == 2


def test_policies_match_the_spec() -> None:
    d, b = config.COMMANDS["doctor"], config.COMMANDS["budget"]
    assert (d.ttl, d.min_interval, d.timeout, d.serve_stale) == (300, 60, 120, True)
    assert (b.ttl, b.min_interval, b.timeout) == (15, 10, 10)
    # F list reads Linear: at most once a minute (the owner's brief).
    lst = config.COMMANDS["list"]
    assert (lst.ttl, lst.min_interval, lst.timeout, lst.serve_stale) == (60, 60, 30, True)


def test_failures_are_cached(factory: Factory, clock: FakeClock) -> None:
    factory.set_control("doctor", raw="not json", exit=0)
    r = runner.Runner(factory.root, clock=clock)
    assert r.get("doctor")["status"] == "error"
    assert r.get("doctor", refresh=True)["status"] == "error"
    assert _runs(factory, "doctor") == 1
    factory.set_control("doctor", out={"x": 1}, exit=6)
    clock.t += 61
    assert r.get("doctor", refresh=True)["status"] == "helper bug"
    factory.set_control("doctor", out={"linear": "down"}, exit=1)
    clock.t += 61
    assert r.get("doctor", refresh=True)["status"] == "answer"
    assert _runs(factory, "doctor") == 3


def test_doctor_serves_stale_result_while_a_refresh_runs(
    factory: Factory, clock: FakeClock
) -> None:
    r = runner.Runner(factory.root, clock=clock)
    first = r.get("doctor")
    assert _runs(factory, "doctor") == 1
    # The next run hangs until the test lets it finish.
    factory.set_control("doctor", out={"linear": "ok"}, sleep=30)
    clock.t += 301
    refresh = threading.Thread(target=r.get, args=("doctor",), daemon=True)
    refresh.start()
    # GOO-828: bounded, so a refresh that never launches fails the test
    # instead of hanging it.
    deadline = time.monotonic() + 10
    while _runs(factory, "doctor") < 2 and time.monotonic() < deadline:
        refresh.join(0.05)
    assert _runs(factory, "doctor") >= 2, "refresh never started"
    during = r.get("doctor")
    assert refresh.is_alive()
    assert during["as_of"] == first["as_of"]
    assert _runs(factory, "doctor") == 2
    # Let the refresh end: stop the sleeping fake helper's process group.
    for c in factory.calls()[1:]:
        os.killpg(c["pgid"], signal.SIGTERM)
    refresh.join(10)
    assert not refresh.is_alive()


def test_oversize_output_is_cut_and_stops_the_child(
    factory: Factory, clock: FakeClock
) -> None:
    factory.set_control("doctor", raw="x" * (config.STDOUT_CAP + 10), sleep=0)
    res = runner.run("doctor", root=factory.root, timeout=30)
    assert res["status"] == "error"
    assert res["error"] == "output larger than 1 MB"
    assert res["data"] is None


def test_oversize_output_stops_a_child_that_ignores_sigterm(factory: Factory) -> None:
    """GOO-828: a helper that ignores SIGTERM after going over the cap is
    killed TERM_GRACE s later, and the result says oversized, not timeout."""
    factory.set_control(
        "doctor", raw="x" * (config.STDOUT_CAP + 10), ignore_term=True, sleep_after=60
    )
    began = time.monotonic()
    res = runner.run("doctor", root=factory.root, timeout=30)
    took = time.monotonic() - began
    assert res["error"] == "output larger than 1 MB"
    assert res["status"] != "timeout"
    assert took < runner.TERM_GRACE + 5, took
    (call,) = [c for c in factory.calls() if c["name"] == "doctor"]
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        try:
            os.killpg(call["pgid"], 0)
        except ProcessLookupError:
            break
        time.sleep(0.05)
    else:
        raise AssertionError("the helper's process group is still running")


def test_oversize_output_reads_as_oversized_after_a_timeout(factory: Factory) -> None:
    """GOO-828: when the timeout comes first, an output already over the
    cap is still reported as oversized."""
    factory.set_control(
        "doctor", raw="x" * (config.STDOUT_CAP + 10), ignore_term=True, sleep_after=60
    )
    res = runner.run("doctor", root=factory.root, timeout=1)
    assert res["error"] == "output larger than 1 MB"
    assert res["status"] != "timeout"
