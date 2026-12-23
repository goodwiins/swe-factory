"""Black-box reliability probes. Uses the repository's own throwaway job and test doubles."""

import json
import statistics
import time
from concurrent import futures

import pytest
import test_hooks as h

job, root, fake_tools = h.job, h.root, h.fake_tools


def begin(j):
    h.change_foo(j)
    h.set_round(j, 1)


def check(j, rc=0, staged=False, **extra):
    return h.run_check(
        "--check-staged" if staged else "--check",
        h.JOB,
        cwd=j["wt"],
        env=dict(j["env"], FAKE_PYTEST_RC=str(rc), **extra),
    )


def trace(**fields):
    print("AUDIT", json.dumps(fields, sort_keys=True), flush=True)


@pytest.mark.parametrize("width", [2, 8, 16])
@pytest.mark.parametrize("rc", [0, 1])
def test_cli_burst(job, width, rc):
    """All callers must observe one verdict from one test process."""
    begin(job)

    def invoke(i):
        started = time.monotonic()
        res = check(job, rc, FAKE_SLEEP="0.8", FAKE_PIDFILE=str(job["root"] / "pids"))
        return res.returncode, time.monotonic() - started, "reused" in res.stdout

    with futures.ThreadPoolExecutor(max_workers=width) as executor:
        observations = list(executor.map(invoke, range(width)))
    codes, times, reused = zip(*observations)
    trace(
        kind="burst",
        width=width,
        rc=rc,
        calls=h.pytest_calls(job),
        results=list(codes),
        reused=sum(reused),
        median=round(statistics.median(times), 3),
        slowest=round(max(times), 3),
    )
    assert set(codes) == {rc}
    assert h.pytest_calls(job) == 1 and sum(reused) == width - 1
    assert not h.marker(job).exists()


def test_green_then_round_change_normally(job):
    begin(job)
    assert check(job).returncode == 0
    h.set_round(job, 2)
    out = check(job, 1)
    assert out.returncode == 1 and h.pytest_calls(job) == 2


def test_round_changes_while_waiting(job):
    """Pause the first real check in pytest. The other process queues on the job."""
    begin(job)
    pidfile = job["root"] / "first.pid"
    with futures.ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(check, job, 0, FAKE_SLEEP="3", FAKE_PIDFILE=str(pidfile))
        h.wait_file(pidfile)
        waiting = pool.submit(check, job, 1)
        time.sleep(1.0)
        assert not waiting.done()
        h.set_round(job, 2)
        assert first.result().returncode == 0
        second = waiting.result()
    report = h.report(job)
    trace(
        kind="round-while-queued",
        queued_exit=second.returncode,
        calls=h.pytest_calls(job),
        report_round=next(x for x in report.splitlines() if x.startswith("Round:")),
        how=second.stdout.splitlines()[-1],
    )
    assert "Round: 2" in report and second.returncode == 1, "queued caller accepted the prior round"


def test_changed_tree_while_waiting(job):
    begin(job)
    pidfile = job["root"] / "first.pid"
    with futures.ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(check, job, 0, FAKE_SLEEP="2", FAKE_PIDFILE=str(pidfile))
        h.wait_file(pidfile)
        waiting = pool.submit(check, job, 1)
        (job["wt"] / "backend/src/services/foo.py").write_text("X = 3\n")
        first.result()
        second = waiting.result()
    assert second.returncode == 1 and h.pytest_calls(job) == 2


def test_fresh_commit_control(job):
    begin(job)
    h.git(job["wt"], "add", "-u")
    assert check(job).returncode == 0
    assert check(job, 1, staged=True).returncode == 1
    assert h.pytest_calls(job) == 2


def test_changed_merge_base(job):
    """Simulate origin advancing to include the first of two local commits."""
    begin(job)
    w = job["wt"]
    h.git(w, "commit", "-qam", "first")
    first = h.git(w, "rev-parse", "HEAD")
    (w / "backend/src/services/other.py").write_text("Y = 2\n")
    h.git(w, "commit", "-qam", "second")
    assert check(job).returncode == 0
    h.git(w, "update-ref", "refs/remotes/origin/develop", first)
    second = check(job)
    saved = h.report(job)
    trace(
        kind="changed-base",
        expected=first,
        actual=next(x for x in saved.splitlines() if x.startswith("Base:")),
        calls=h.pytest_calls(job),
        reused="reused" in second.stdout,
    )
    assert "Base: " + first in saved, "served a check from the previous merge base"


def test_changed_interpreter(job):
    """The dependency changed without a source edit. An explicit staged run is the control."""
    begin(job)
    assert check(job).returncode == 0
    py = job["venv_py"]
    h.write_exe(py, "import sys\nprint('1 failed in 0.20s')\nsys.exit(1)\n")
    second = check(job)
    staged = check(job, staged=True)
    trace(
        kind="interpreter-replaced",
        cached_exit=second.returncode,
        staged_exit=staged.returncode,
        reused="reused" in second.stdout,
    )
    assert staged.returncode == 1
    assert second.returncode != 0, "cached pass survived replacing the pytest interpreter"


@pytest.mark.parametrize("new_status", ["BLOCKED", "READY"])
def test_handback_during_run(job, new_status):
    begin(job)
    pidfile = job["root"] / "first.pid"
    with futures.ThreadPoolExecutor(max_workers=1) as pool:
        first = pool.submit(check, job, 0, FAKE_SLEEP="1", FAKE_PIDFILE=str(pidfile))
        h.wait_file(pidfile)
        (job["folder"] / "build.md").write_text("STATUS: " + new_status + "\nCOMMIT: updated\n")
        assert first.result().returncode == 0
    second = check(job, 1)
    trace(
        kind="handback-during-run",
        new_status=new_status,
        exit=second.returncode,
        calls=h.pytest_calls(job),
        reused="reused" in second.stdout,
    )
    if new_status == "BLOCKED":
        assert "RELATED: GREEN" not in second.stdout, "returned green even though latest build is BLOCKED"
    else:
        assert second.returncode == 1, "reused result from before new build.md"


def test_stale_venv_is_not_same_as_updated_bash(job):
    begin(job)
    assert check(job).returncode == 0
    h.write_exe(job["venv_py"].parent / "bash", "pass\n")
    assert check(job, 1).returncode == 1
    assert h.pytest_calls(job) == 2


def test_staged_gate_rejects_superseded_run(job):
    begin(job)
    h.git(job["wt"], "add", "-u")
    pidfile = job["root"] / "staged.pid"
    with futures.ThreadPoolExecutor(max_workers=1) as pool:
        first = pool.submit(check, job, 0, True, FAKE_SLEEP="1", FAKE_PIDFILE=str(pidfile))
        h.wait_file(pidfile)
        h.set_round(job, 2)
        result = first.result()
    assert result.returncode == 1 and "inputs changed" in result.stdout
    assert "RELATED: GREEN" not in h.report(job)
    assert check(job).returncode == 0 and h.pytest_calls(job) == 2
