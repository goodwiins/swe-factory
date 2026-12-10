import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

SPLIT = Path(__file__).resolve().parents[2] / ".circleci" / "split-payload-tests.py"

# Stands in for `circleci tests split`: deals the listed files round-robin
# over --total shares and prints share --index, with a note on stderr.
# FAKE_SPLIT=drop loses the last file; FAKE_SPLIT=dup puts the first file in
# every share; FAKE_SPLIT=fail exits 3.
FAKE = """
import json, os, sys
args = sys.argv[1:]
with open(os.environ["FAKE_LOG"], "a") as log:
    log.write(json.dumps(args) + "\\n")
assert args[:2] == ["tests", "split"], args
flags = dict(a[2:].split("=", 1) for a in args[2:-1])
names = open(args[-1]).read().split()
index, total = int(flags["index"]), int(flags["total"])
mode = os.environ.get("FAKE_SPLIT", "")
print(f"note for share {index}", file=sys.stderr)
if mode == "fail":
    sys.exit(3)
if mode == "drop":
    names = names[:-1]
share = names[index::total]
if mode == "dup" and names[0] not in share:
    share.insert(0, names[0])
print("\\n".join(share))
"""


@pytest.fixture
def tests_dir(tmp_path):
    tests = tmp_path / "tests"
    (tests / "fixtures").mkdir(parents=True)
    for name in ("test_a.py", "test_b.py", "c_test.py", "test_verify_s2.py", "conftest.py",
                 "helper.py", "fixtures/data.py"):
        (tests / name).write_text("", encoding="utf-8")
    return tests


@pytest.fixture
def fake_circleci(tmp_path):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    script = bin_dir / "circleci"
    script.write_text(f"#!{sys.executable}\n{FAKE}", encoding="utf-8")
    script.chmod(0o755)
    return bin_dir, tmp_path / "circleci.log"


def split(tests, fake, index, total, mode="", ignore=("test_verify_s2.py",)):
    bin_dir, log = fake
    env = {**os.environ, "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}", "FAKE_LOG": str(log),
           "FAKE_SPLIT": mode, "CIRCLE_NODE_INDEX": str(index), "CIRCLE_NODE_TOTAL": str(total)}
    return subprocess.run([sys.executable, "-I", str(SPLIT), *(f"--ignore={name}" for name in ignore),
                           str(tests)], env=env, capture_output=True, text=True)


def test_the_shares_run_each_selected_file_exactly_once(tests_dir, fake_circleci):
    shares = []
    for index in range(2):
        result = split(tests_dir, fake_circleci, index, 2)
        assert result.returncode == 0, result.stderr
        shares.append(result.stdout.split())
    assert sorted(name for share in shares for name in share) == ["c_test.py", "test_a.py", "test_b.py"]
    assert all(shares)
    calls = [json.loads(line) for line in fake_circleci[1].read_text().splitlines()]
    assert {tuple(call[2:-1]) for call in calls} == {
        (f"--index={index}", "--total=2", "--split-by=timings", "--timings-type=filename",
         "--time-default=10s") for index in range(2)}
    assert "share 0:" in result.stderr and "share 1:" in result.stderr
    # The splitter's notes appear for this container's share only.
    assert "note for share 1" in result.stderr and "note for share 0" not in result.stderr


def test_one_container_runs_every_selected_file(tests_dir, fake_circleci):
    result = split(tests_dir, fake_circleci, 0, 1, ignore=())
    assert result.returncode == 0, result.stderr
    assert result.stdout.split() == ["c_test.py", "test_a.py", "test_b.py", "test_verify_s2.py"]


@pytest.mark.parametrize(("mode", "problem"), [
    ("drop", "in no share: test_b.py"),
    ("dup", "in more than one share: c_test.py"),
])
def test_a_split_that_is_not_a_partition_fails(tests_dir, fake_circleci, mode, problem):
    result = split(tests_dir, fake_circleci, 0, 2, mode=mode)
    assert result.returncode == 1
    assert problem in result.stderr
    assert result.stdout == ""


def test_a_test_file_in_a_subfolder_fails(tests_dir, fake_circleci):
    (tests_dir / "fixtures" / "test_nested.py").write_text("", encoding="utf-8")
    result = split(tests_dir, fake_circleci, 0, 2)
    assert result.returncode == 1
    assert "fixtures/test_nested.py" in result.stderr
    assert result.stdout == ""


def test_an_index_outside_the_containers_fails(tests_dir, fake_circleci):
    result = split(tests_dir, fake_circleci, 2, 2)
    assert result.returncode == 1
    assert "CIRCLE_NODE_INDEX 2" in result.stderr


def test_a_failed_split_fails(tests_dir, fake_circleci):
    result = split(tests_dir, fake_circleci, 1, 2, mode="fail")
    assert result.returncode == 1
    assert "circleci tests split exited 3 for share 0" in result.stderr
    assert "note for share 0" in result.stderr
    assert result.stdout == ""
