"""Print this container's share of the factory payload test files.

factory-payload-linux runs with `parallelism`, and each container runs whole
test files: several files start processes and hold locks, so a file's tests
stay together in one pytest process. The script lists the files pytest
collects in the tests folder (test_*.py and *_test.py, less each --ignore),
asks `circleci tests split` for the share of every container by file timings,
checks that the shares hold each listed file exactly once, and prints this
container's share, one file per line.

A file with no timing data yet, such as a new file, counts as TIME_DEFAULT,
so every container computes the same shares.
"""

import argparse
import collections
import hashlib
import os
import subprocess
import sys
import tempfile
from pathlib import Path

PATTERNS = ("test_*.py", "*_test.py")  # pytest's default python_files
TIME_DEFAULT = "10s"
SPLIT = ("--split-by=timings", "--timings-type=filename", f"--time-default={TIME_DEFAULT}")


def selected(tests, ignore):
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


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--ignore", action="append", default=[], metavar="FILE",
                        help="a test file to leave out, as pytest's --ignore names it")
    parser.add_argument("tests", type=Path, help="the folder the test files are in")
    args = parser.parse_args()
    try:
        index = int(os.environ.get("CIRCLE_NODE_INDEX", "0"))
        total = int(os.environ.get("CIRCLE_NODE_TOTAL", "1"))
        if not 0 <= index < total:
            raise ValueError(f"CIRCLE_NODE_INDEX {index} is not below CIRCLE_NODE_TOTAL {total}.")
        names = selected(args.tests, set(args.ignore))
        if not names:
            raise ValueError(f"No test files in {args.tests}.")
        split = shares(names, total, index)
        check(names, split)
    except (ValueError, OSError) as error:
        parser.exit(1, f"{error}\n")
    digest = hashlib.sha256("\n".join(" ".join(share) for share in split).encode()).hexdigest()
    print(f"{len(names)} test files in {total} shares (sha256 {digest[:12]}); "
          f"this is share {index}:", file=sys.stderr)
    for number, share in enumerate(split):
        print(f"  share {number}: {' '.join(share) or '(none)'}", file=sys.stderr)
    print("".join(f"{name}\n" for name in split[index]), end="")


if __name__ == "__main__":
    main()
