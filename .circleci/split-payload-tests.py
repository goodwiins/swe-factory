"""Print this container's share of the factory payload test files.

factory-payload-linux runs with `parallelism`, and each container runs whole
test files: several files start processes and hold locks, so a file's tests
stay together in one pytest process. The script lists the files pytest
collects in the tests folder (test_*.py and *_test.py, less each --ignore),
asks `circleci tests split` for the share of every container by file timings,
checks that the shares hold each listed file exactly once, and prints this
container's share, one file per line.

A file with no timing data yet, such as a new file, counts as TIME_DEFAULT.
Each container downloads the timing data itself, so two containers can
compute different shares. --record writes this container's file list and
shares; --verify-records, run after the last container, fails unless every
container recorded the same file list and the same shares.

GitHub Actions has no timing service, so its jobs pass --seconds and --shard.
The split then comes only from the checked-out files, so every job on one
commit computes the same shares and there is nothing to record.
"""

import argparse
import collections
import hashlib
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

PATTERNS = ("test_*.py", "*_test.py")  # pytest's default python_files
DOCTESTS = "test*.txt"  # pytest's default --doctest-glob
# A pytest config file can change what pytest collects (python_files,
# testpaths, ...). The lister knows only pytest's defaults.
CONFIG_FILES = {"pytest.ini": None, ".pytest.ini": None, "pytest.toml": None, ".pytest.toml": None,
                "pyproject.toml": "[tool.pytest", "tox.ini": "[pytest]", "setup.cfg": "[tool:pytest]"}
TIME_DEFAULT = "10s"
SPLIT = ("--split-by=timings", "--timings-type=filename", f"--time-default={TIME_DEFAULT}")


def refuse_unlisted(tests):
    """Fail on anything that would make pytest collect files the lister does not list."""
    doctests = sorted(p.relative_to(tests).as_posix() for p in tests.rglob(DOCTESTS))
    if doctests:
        raise ValueError(f"doctest files: {', '.join(doctests)}. pytest collects them, the split does not.")
    folder = tests.resolve()
    chain = [folder, *folder.parents]
    root = next((d for d in chain if (d / ".git").exists()), None)
    if root is None:
        raise ValueError(f"No repository (.git) contains {tests}.")
    for d in chain[:chain.index(root) + 1]:
        for name, section in CONFIG_FILES.items():
            path = d / name
            if path.is_file() and (section is None or section in path.read_text(encoding="utf-8")):
                raise ValueError(f"{path} configures pytest; the split lists only pytest's default "
                                 "test files. Teach .circleci/split-payload-tests.py about it.")


def selected(tests, ignore):
    refuse_unlisted(tests)
    nested = sorted(p.relative_to(tests).as_posix() for pattern in PATTERNS
                    for p in tests.rglob(pattern) if p.parent != tests)
    if nested:
        raise ValueError(f"test files in a subfolder: {', '.join(nested)}. "
                         "The split lists only the top-level files that pytest collects.")
    names = sorted({p.name for pattern in PATTERNS for p in tests.glob(pattern) if p.is_file()})
    return [name for name in names if name not in ignore]


def shares(names, total, index):
    """Every container's share; the splitter's notes for this container's
    share (such as "No timing found") go to stderr once."""
    split = []
    with tempfile.TemporaryDirectory() as scratch:
        listing = Path(scratch) / "test-files.txt"
        listing.write_text("".join(f"{name}\n" for name in names), encoding="utf-8")
        for number in range(total):
            run = subprocess.run(["circleci", "tests", "split", f"--index={number}", f"--total={total}",
                                  *SPLIT, str(listing)], capture_output=True, text=True)
            if run.returncode or number == index:
                sys.stderr.write(run.stderr)
            if run.returncode:
                raise ValueError(f"circleci tests split exited {run.returncode} for share {number}.")
            split.append(run.stdout.split())
    return split


def shares_by_seconds(names, total, seconds):
    """Every shard's share: the slowest file first, each to the emptiest shard."""
    default = float(TIME_DEFAULT.rstrip("s"))
    cost = {name: seconds.get(name, default) for name in names}
    split, load = [[] for _ in range(total)], [0.0] * total
    for name in sorted(names, key=lambda name: (-cost[name], name)):
        shard = load.index(min(load))
        split[shard].append(name)
        load[shard] += cost[name]
    print("Expected seconds per shard: " + ", ".join(f"{value:.0f}" for value in load), file=sys.stderr)
    if not all(split):  # run-tests.sh with no file would run the whole suite
        raise ValueError(f"{total} shards for {len(names)} test files leave a shard empty.")
    return split


def read_shard(text):
    index, _, total = text.partition("/")
    if not (index.isdecimal() and total.isdecimal() and 1 <= int(index) <= int(total)):
        raise ValueError(f"--shard {text} is not I/N with I from 1 to N.")
    return int(index) - 1, int(total)


def read_seconds(path):
    seconds = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(seconds, dict) or not all(
            type(value) in (int, float) and value >= 0 for value in seconds.values()):
        raise ValueError(f"{path} must map each test file to its seconds.")
    return seconds


def check(names, split):
    counts = collections.Counter(name for share in split for name in share)
    missing = [name for name in names if not counts[name]]
    twice = sorted(name for name, count in counts.items() if count > 1)
    unknown = sorted(set(counts) - set(names))
    problems = [f"{label}: {', '.join(found)}" for label, found in
                (("in no share", missing), ("in more than one share", twice), ("not listed", unknown))
                if found]
    if problems:
        raise ValueError("The test split is not a partition of the listed files. " + "; ".join(problems))


def digest(split):
    return hashlib.sha256("\n".join(" ".join(share) for share in split).encode()).hexdigest()[:12]


def verify_records(folder):
    """Check that every container recorded the same files and shares."""
    records = {}
    for path in sorted(folder.glob("*.json")):
        record = json.loads(path.read_text(encoding="utf-8"))
        if path.name != f"{record['index']}.json":
            raise ValueError(f"{path.name} holds the record of container {record['index']}.")
        records[record["index"]] = record
    if not records:
        raise ValueError(f"No split records in {folder}.")
    total = records[min(records)]["total"]
    missing = sorted(set(range(total)) - set(records))
    if missing or set(records) - set(range(total)):
        raise ValueError(f"Expected records 0 to {total - 1}; found {sorted(records)}.")
    first = records[0]
    differ = [index for index, record in sorted(records.items())
              if (record["total"], record["files"], record["shares"])
              != (first["total"], first["files"], first["shares"])]
    if differ:
        views = "; ".join(f"container {i}: sha256 {digest(records[i]['shares'])}" for i in sorted(records))
        raise ValueError(f"Containers {', '.join(map(str, differ))} split the files differently from "
                         f"container 0, so some files ran twice or not at all. {views}")
    if len(first["shares"]) != total:
        raise ValueError(f"The records hold {len(first['shares'])} shares for {total} containers.")
    check(first["files"], first["shares"])
    print(f"All {total} containers split {len(first['files'])} test files the same way "
          f"(sha256 {digest(first['shares'])}).")


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--ignore", action="append", default=[], metavar="FILE",
                        help="a test file to leave out, as pytest's --ignore names it")
    parser.add_argument("--record", type=Path, metavar="FOLDER",
                        help="write this container's files and shares to FOLDER/<index>.json")
    parser.add_argument("--verify-records", type=Path, metavar="FOLDER",
                        help="check the records every container wrote, and split nothing")
    parser.add_argument("--seconds", type=Path, metavar="FILE",
                        help="split by the seconds per test file in this JSON file, without circleci")
    parser.add_argument("--shard", metavar="I/N", help="with --seconds: print share I of N, from 1")
    parser.add_argument("tests", type=Path, nargs="?", help="the folder the test files are in")
    args = parser.parse_args()
    if (args.verify_records is None) == (args.tests is None):
        parser.error("give either the tests folder or --verify-records")
    if (args.seconds is None) != (args.shard is None) or (args.shard and (args.record or args.verify_records)):
        parser.error("--seconds and --shard go together, without --record or --verify-records")
    try:
        if args.verify_records is not None:
            verify_records(args.verify_records)
            return
        if args.shard is not None:
            index, total = read_shard(args.shard)
        else:
            index = int(os.environ.get("CIRCLE_NODE_INDEX", "0"))
            total = int(os.environ.get("CIRCLE_NODE_TOTAL", "1"))
        if not 0 <= index < total:
            raise ValueError(f"CIRCLE_NODE_INDEX {index} is not below CIRCLE_NODE_TOTAL {total}.")
        names = selected(args.tests, set(args.ignore))
        if not names:
            raise ValueError(f"No test files in {args.tests}.")
        if args.seconds is not None:
            split = shares_by_seconds(names, total, read_seconds(args.seconds))
        else:
            split = shares(names, total, index)
        check(names, split)
        if args.record is not None:
            args.record.mkdir(parents=True, exist_ok=True)
            (args.record / f"{index}.json").write_text(json.dumps(
                {"index": index, "total": total, "files": names, "shares": split}) + "\n", encoding="utf-8")
    except (ValueError, OSError, KeyError, TypeError) as error:
        parser.exit(1, f"{error}\n")
    print(f"{len(names)} test files in {total} shares (sha256 {digest(split)}); "
          f"this is share {index}:", file=sys.stderr)
    for number, share in enumerate(split):
        print(f"  share {number}: {' '.join(share) or '(none)'}", file=sys.stderr)
    print("".join(f"{name}\n" for name in split[index]), end="")


if __name__ == "__main__":
    main()
