import contextlib
import fcntl
import json
import os
import re
import runpy
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
RUNNER = ROOT / ".circleci" / "run-payload-shard.py"
PAYLOAD_TESTS = ROOT / "payload" / "factory" / "tests"
MODULE = runpy.run_path(str(RUNNER))


def jobs():
    """Each payload job of the workflow: its shards, lanes and left-out files."""
    workflow = (ROOT / ".github" / "workflows" / "plugin.yml").read_text(encoding="utf-8")
    found = re.search(r"\n  payload-linux:\n(.*?)\n  payload-macos:\n(.*?)\n  ci:\n", workflow, re.S).groups()
    for job in found:
        lanes, = re.findall(r"run-payload-shard\.py .*--lanes (\d+)", job)
        yield (json.loads(re.search(r"shard: (\[.*\])", job).group(1)), int(lanes),
               re.findall(r"--ignore=(test_\w+\.py)", job))


def test_the_github_jobs_cover_every_payload_test():
    """Only Linux leaves out the macOS verifiers. Over all lanes, each other
    file runs whole, or as every one of its parts exactly once."""
    linux, macos = jobs()
    assert len(linux[2]) == 7 and not macos[2]
    for shards, lanes, left_out in (linux, macos):
        assert shards == [f"{index}/{len(shards)}" for index in range(1, len(shards) + 1)]
        units = []
        for shard in shards:
            ran = subprocess.run([sys.executable, "-I", RUNNER, "--shard", shard, "--lanes", str(lanes), "--plan",
                                  *(f"--ignore={name}" for name in left_out)], capture_output=True, text=True)
            assert ran.returncode == 0, ran.stderr
            shares = [line.split() for line in ran.stdout.splitlines()]
            assert len(shares) == lanes and all(shares), "run-tests.sh with no file would run the whole suite"
            units += [unit for share in shares for unit in share]
        assert len(units) == len(set(units))
        files = {}
        for unit in units:
            name, _, part = unit.partition("#")
            files.setdefault(name, []).append(part)
        assert sorted(files) == sorted(p.name for p in PAYLOAD_TESTS.glob("test_*.py") if p.name not in left_out)
        for name, parts in files.items():
            assert parts == [""] or sorted(parts) == sorted(f"{i}/{len(parts)}" for i in range(1, len(parts) + 1))


def test_a_long_file_is_split_and_the_lanes_stay_even():
    split = MODULE["plan"](["long.py", "a.py", "b.py", "new.py"], 4, {"long.py": 300, "a.py": 40, "b.py": 40})
    cost = {"long.py": 300, "a.py": 40, "b.py": 40, "new.py": 10}
    loads = [sum(cost[name] / int((part or "/1").split("/")[1]) for name, _, part in
                 (unit.partition("#") for unit in share)) for share in split]
    # No unit is longer than a quarter of a fair lane, so no lane exceeds that much more.
    assert sum(loads) == pytest.approx(390) and max(loads) <= 1.25 * 390 / 4


def test_parts_of_one_file_in_a_lane_become_one_option():
    assert MODULE["arguments"](["g.py#1/5", "a.py", "g.py#4/5"]) == ["--part=g.py=1,4/5", "g.py", "a.py"]


def test_files_that_all_took_no_time_are_planned_like_new_files():
    names = ["a.py", "b.py", "c.py"]
    assert MODULE["plan"](names, 2, dict.fromkeys(names, 0)) == MODULE["plan"](names, 2, {})


@pytest.fixture
def suite(tmp_path):
    """The payload's conftest over a small test file."""
    shutil.copyfile(PAYLOAD_TESTS / "conftest.py", tmp_path / "conftest.py")
    (tmp_path / "test_many.py").write_text(
        "import pytest\n@pytest.mark.parametrize('n', range(7))\ndef test_n(n): pass\n", encoding="utf-8")
    (tmp_path / "test_other.py").write_text("def test_one(): pass\n", encoding="utf-8")

    def collect(*args):
        ran = subprocess.run([sys.executable, "-m", "pytest", "--collect-only", "-q", "-p", "no:cacheprovider", *args],
                             cwd=tmp_path, env={**os.environ, "HOME": str(tmp_path / "home")},
                             capture_output=True, text=True)
        return ran.returncode, re.findall(r"^test_\w+\.py::\S+", ran.stdout, re.M)

    return collect


def test_the_parts_of_a_file_hold_each_test_once(suite):
    _, everything = suite()
    assert len(everything) == 8
    _, first = suite("--part=test_many.py=1,3/3", "test_many.py")
    _, second = suite("--part=test_many.py=2/3", "test_many.py", "test_other.py")
    assert sorted(first + second) == sorted(everything)
    assert not set(first) & set(second)


def test_a_part_of_an_absent_file_fails(suite):
    code, _ = suite("--part=test_gone.py=1/2", "test_other.py")
    assert code != 0


@pytest.fixture
def checkout(tmp_path):
    """The lane runner in a small checkout whose run-tests.sh is the given script."""
    ci = tmp_path / ".circleci"
    tests = tmp_path / "payload/factory/tests"
    tests.mkdir(parents=True)
    ci.mkdir()
    (tmp_path / ".git").mkdir()
    for name in ("run-payload-shard.py", "split-payload-tests.py"):
        shutil.copyfile(ROOT / ".circleci" / name, ci / name)
    for name in ("test_a.py", "test_b.py"):
        (tests / name).write_text("", encoding="utf-8")
    (ci / "payload-test-seconds.json").write_text('{"test_a.py": 1, "test_b.py": 1}', encoding="utf-8")

    def write(script):
        runner = tmp_path / "run-tests.sh"
        runner.write_text(f"#!/bin/bash\n{script}\n", encoding="utf-8")
        runner.chmod(0o755)
        return ci / "run-payload-shard.py"

    return write


def run_two_lanes(runner):
    return subprocess.run([sys.executable, "-I", runner, "--shard", "1/1", "--lanes", "2"],
                          capture_output=True, text=True, timeout=60)


def test_a_failed_lane_fails_the_job(checkout):
    for script, code in (('case "$*" in *test_a.py=1*) exit 3 ;; esac', 1), ("exit 0", 0)):
        ran = run_two_lanes(checkout(f'echo ran "$@"\n{script}'))
        assert ran.returncode == code, ran.stdout + ran.stderr
        assert "test_a.py" in ran.stdout and "test_b.py" in ran.stdout
        assert ("Failed lanes: " in ran.stdout) is bool(code)


def test_the_log_gives_the_command_that_repeats_a_lane(checkout):
    ran = run_two_lanes(checkout('echo ran "$@"'))
    logged = re.findall(r"^===== lane \d+: exit 0 after \d+ s: \./run-tests\.sh (.+)$", ran.stdout, re.M)
    received = re.findall(r"^ran -rs --durations=10 (.+)$", ran.stdout, re.M)
    assert len(received) == 2 and all("--part=" in line for line in received)
    assert logged == received


class Lane:
    """The tests of a lane: a child of its run-tests.sh, as in the real one.
    They hold a lock, which ends with them. A PID would stay while nothing reaps it."""

    def __init__(self, folder, on_signal):
        self.started = folder / "started"
        source = folder / "lane.py"
        source.write_text("import fcntl, signal, sys, time\n"
                          f"def clean_up(*_):\n    time.sleep(0.5)\n    open({str(folder / 'cleaned')!r}, 'w')\n    sys.exit()\n"
                          f"{on_signal}\n"
                          f"held = open({str(self.started)!r}, 'w')\n"
                          "fcntl.flock(held, fcntl.LOCK_EX)\n"
                          "print('ready', file=held, flush=True)\n"
                          "time.sleep(40)\n", encoding="utf-8")
        self.command = f'"{sys.executable}" "{source}"'

    def wait(self):
        deadline = time.monotonic() + 30
        while not (self.started.exists() and self.started.read_text(encoding="utf-8")):
            assert time.monotonic() < deadline, "the lane did not start"
            time.sleep(0.01)

    def ended(self):
        with self.started.open(encoding="utf-8") as lock:
            for _ in range(100):
                with contextlib.suppress(BlockingIOError):
                    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    return True
                time.sleep(0.01)
        return False


IGNORE = "for number in (signal.SIGINT, signal.SIGTERM): signal.signal(number, signal.SIG_IGN)"
CLEAN_UP = "signal.signal(signal.SIGINT, clean_up)"


@pytest.mark.parametrize("on_signal", ["", IGNORE], ids=["interrupted", "ignores signals"])
def test_a_failed_start_stops_the_lanes_that_already_run(checkout, tmp_path, on_signal):
    lane = Lane(tmp_path, on_signal)
    run = runpy.run_path(str(checkout(f"{lane.command}\nexit $?")))["run"]

    def shares():
        yield ["test_a.py"]
        lane.wait()
        raise OSError("no process left for the second lane")

    with pytest.raises(OSError, match="second lane"):
        run(shares())
    assert lane.ended()


@pytest.mark.parametrize("second_lane", [False, True], ids=["one lane", "second lane cannot start"])
def test_tests_that_outlive_their_shell_can_clean_up_but_not_stay(checkout, tmp_path, second_lane):
    lane = Lane(tmp_path, CLEAN_UP)
    run = runpy.run_path(str(checkout(f'{lane.command} &\nuntil [ -s "{lane.started}" ]; do sleep 0.01; done')))["run"]

    def shares():
        yield ["test_a.py"]
        lane.wait()
        if second_lane:
            time.sleep(0.3)
            raise OSError("no process left for the second lane")

    with pytest.raises(OSError) if second_lane else contextlib.nullcontext():
        assert run(shares()) == 0
    assert lane.ended() and (tmp_path / "cleaned").exists()


@pytest.mark.parametrize("sent", [["SIGTERM"], ["SIGHUP"], ["SIGINT", "SIGINT"]], ids=" ".join)
def test_a_stopped_runner_stops_its_lanes_and_logs_their_command(checkout, tmp_path, sent):
    lane = Lane(tmp_path, IGNORE if len(sent) > 1 else "")
    runner = checkout(f'echo ran "$@"\n{lane.command}')
    with subprocess.Popen([sys.executable, "-I", runner, "--shard", "1/1", "--lanes", "1"],
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True) as process:
        lane.wait()
        for name in sent:
            process.send_signal(getattr(signal, name))
            time.sleep(0.3)
        out, _ = process.communicate(timeout=30)
    assert lane.ended()
    assert process.returncode == -getattr(signal, sent[0])
    logged, = re.findall(r"^===== lane 1: stopped after \d+ s: \./run-tests\.sh (.+)$", out, re.M)
    assert f"ran -rs --durations=10 {logged}\n" in out


def test_ctrl_c_while_a_lane_starts_stops_that_lane(checkout, tmp_path, monkeypatch):
    lane = Lane(tmp_path, "")
    run = runpy.run_path(str(checkout(lane.command)))["run"]
    start = subprocess.Popen

    def interrupted(*args, **kwargs):
        process = start(*args, **kwargs)
        lane.wait()
        signal.raise_signal(signal.SIGINT)
        return process

    monkeypatch.setattr(subprocess, "Popen", interrupted)
    with pytest.raises(KeyboardInterrupt):
        run([["test_a.py"], ["test_b.py"]])
    assert lane.ended()
