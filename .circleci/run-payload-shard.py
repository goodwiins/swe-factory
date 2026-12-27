"""Run one CI job's shard of the factory payload suite on every core.

A shard is several lanes. Each lane is an ordinary ./run-tests.sh with its own
temporary home, so lanes are as separate as jobs on different runners. Workers
that share one home (pytest-xdist) do not work here: tests check that nothing
else writes to it, and some fork, which is unsafe in xdist's threaded workers.

The expected seconds per file set the lanes. A file that would hold up its lane
is split by test: test_guard.py#2/3 is every third test of it from the second.
The plan comes only from the checked-out files, so all jobs of a commit agree.
"""

import argparse
import contextlib
import math
import os
import runpy
import shlex
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path

CI = Path(__file__).resolve().parent
ROOT = CI.parent
SPLIT = runpy.run_path(str(CI / "split-payload-tests.py"))
# Files whose time is in a few long tests: one part for each of them. This one
# runs all of test_factory.py once per verify mode.
MOST_PARTS = {"test_verify_s3.py": 3}


def plan(names, lanes, seconds):
    """The share of every lane, as file names and FILE#I/N parts."""
    default = float(SPLIT["TIME_DEFAULT"].rstrip("s"))
    cost = {name: seconds.get(name, default) for name in names}
    if not any(cost.values()):  # no timing says anything, so weigh all files alike
        cost = dict.fromkeys(names, default)
    fair = sum(cost.values()) / lanes
    units = {}
    for name in names:
        # Parts of a quarter lane at most leave room to even out the lanes.
        parts = min(max(1, math.ceil(cost[name] / (fair / 4))), MOST_PARTS.get(name, math.inf))
        for index in range(1, parts + 1):
            units[name if parts == 1 else f"{name}#{index}/{parts}"] = cost[name] / parts
    split = SPLIT["shares_by_seconds"](list(units), lanes, units)
    SPLIT["check"](list(units), split)
    return split


def arguments(share):
    """The run-tests.sh arguments for one lane's share."""
    files, parts = [], {}
    for unit in share:
        name, _, part = unit.partition("#")
        if name not in files:
            files.append(name)
        if part:
            index, total = part.split("/")
            parts.setdefault((name, total), []).append(index)
    return [f"--part={name}={','.join(indexes)}/{total}" for (name, total), indexes in parts.items()] + files


def stop(lanes):
    """End the lanes that still run, as Ctrl-C would. Each is a process group,
    because the tests are a child of its run-tests.sh. Some tests catch a signal
    and go on, even after that shell ended, so every group gets all three."""
    for number in (signal.SIGINT, signal.SIGTERM, signal.SIGKILL):
        for process, _, _ in lanes.values():
            with contextlib.suppress(ProcessLookupError, PermissionError):  # nothing of it is left
                os.killpg(process.pid, number)
        deadline = time.monotonic() + 5
        for process, _, _ in lanes.values():
            with contextlib.suppress(subprocess.TimeoutExpired):
                process.wait(timeout=max(0, deadline - time.monotonic()))
    for _, log, _ in lanes.values():
        log.close()


def run(shares):
    """Run every lane at once and print each log when its lane ends. Python
    starts them, not a shell's &, which would make them ignore SIGINT."""
    failed = []
    with tempfile.TemporaryDirectory() as scratch:
        lanes = {}
        try:
            for number, share in enumerate(shares, 1):
                log = open(Path(scratch) / f"{number}.log", "w+", encoding="utf-8", errors="replace")
                command = [str(ROOT / "run-tests.sh"), "-rs", "--durations=10", *arguments(share)]
                lanes[number] = subprocess.Popen(command, stdout=log, stderr=subprocess.STDOUT,
                                                 start_new_session=True), log, share
            start = time.monotonic()
            while lanes:
                time.sleep(0.2)
                for number, (process, log, share) in list(lanes.items()):
                    if process.poll() is None:
                        continue
                    del lanes[number]
                    log.seek(0)
                    took = time.monotonic() - start
                    print(f"===== lane {number}: exit {process.returncode} after {took:.0f} s: "
                          f"./run-tests.sh {shlex.join(arguments(share))}")
                    print(log.read(), flush=True)
                    log.close()
                    if process.returncode:
                        failed.append(number)
        finally:  # a lane that could not start, or Ctrl-C, leaves the others running
            stop(lanes)
    if failed:
        print(f"Failed lanes: {', '.join(map(str, sorted(failed)))}")
    return 1 if failed else 0


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--shard", required=True, metavar="I/N", help="run share I of N jobs, from 1")
    parser.add_argument("--lanes", type=int, required=True, help="lanes on this runner: its number of cores")
    parser.add_argument("--ignore", action="append", default=[], metavar="FILE")
    parser.add_argument("--seconds", type=Path, default=CI / "payload-test-seconds.json", metavar="FILE")
    parser.add_argument("--tests", type=Path, default=ROOT / "payload/factory/tests", metavar="FOLDER")
    parser.add_argument("--plan", action="store_true", help="print each lane's share and run nothing")
    args = parser.parse_args()
    try:
        job, jobs = SPLIT["read_shard"](args.shard)
        if args.lanes < 1:
            raise ValueError("--lanes must be at least 1.")
        names = SPLIT["selected"](args.tests, set(args.ignore))
        split = plan(names, jobs * args.lanes, SPLIT["read_seconds"](args.seconds))
    except (ValueError, OSError) as error:
        parser.exit(1, f"{error}\n")
    mine = split[job::jobs]
    if args.plan:
        print("\n".join(" ".join(share) for share in mine))
        return 0
    return run(mine)


if __name__ == "__main__":
    sys.exit(main())
