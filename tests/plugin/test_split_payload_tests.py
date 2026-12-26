import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SPLIT = ROOT / ".circleci" / "split-payload-tests.py"
PAYLOAD_TESTS = ROOT / "payload" / "factory" / "tests"

# Stands in for `circleci tests split`: deals the listed files round-robin
# over --total shares and prints share --index, with a note on stderr.
# FAKE_SPLIT=drop loses the last file; dup puts the first file in every
# share; fail exits 3; dotslash names each file ./NAME; rotate starts the
# deal at the second file, as a container with other timing data might.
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
if mode == "rotate":
    names = names[1:] + names[:1]
if mode == "dotslash":
    names = ["./" + name for name in names]
share = names[index::total]
if mode == "dup" and names[0] not in share:
    share.insert(0, names[0])
print("\\n".join(share))
"""

# Records every file pytest's own collection starts, without importing a
# test module: python_files matches become empty File nodes.
RECORDER = """
import json, os, pytest

class Listed(pytest.File):
    def collect(self):
        return []

@pytest.hookimpl(tryfirst=True)
def pytest_pycollect_makemodule(module_path, parent):
    return Listed.from_parent(parent, path=module_path)

SEEN = set()

def pytest_collectstart(collector):
    if isinstance(collector, pytest.File):
        SEEN.add(os.path.relpath(collector.path))

def pytest_sessionfinish(session):
    with open(os.environ["RECORDED"], "w") as out:
        json.dump(sorted(SEEN), out)
"""


@pytest.fixture
def tests_dir(tmp_path):
    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    tests = repo / "payload" / "factory" / "tests"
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


def run_split(args, fake, index=0, total=1, mode="", path=None):
    bin_dir, log = fake
    env = {**os.environ, "PATH": path if path is not None else f"{bin_dir}{os.pathsep}{os.environ['PATH']}",
           "FAKE_LOG": str(log), "FAKE_SPLIT": mode,
           "CIRCLE_NODE_INDEX": str(index), "CIRCLE_NODE_TOTAL": str(total)}
    return subprocess.run([sys.executable, "-I", str(SPLIT), *args], env=env, capture_output=True, text=True)


def split(tests, fake, index, total, mode="", ignore=("test_verify_s2.py",), record=None, path=None):
    args = [f"--ignore={name}" for name in ignore]
    if record is not None:
        args += ["--record", str(record)]
    return run_split([*args, str(tests)], fake, index, total, mode, path)


def verify(records, fake):
    return run_split(["--verify-records", str(records)], fake)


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
    ("dotslash", "not listed: ./c_test.py, ./test_a.py, ./test_b.py"),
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


@pytest.mark.parametrize("name", ["test_notes.txt", "fixtures/testdata.txt"])
def test_a_doctest_file_fails(tests_dir, fake_circleci, name):
    (tests_dir / name).write_text("", encoding="utf-8")
    result = split(tests_dir, fake_circleci, 0, 2)
    assert result.returncode == 1
    assert f"doctest files: {name}" in result.stderr
    assert result.stdout == ""


@pytest.mark.parametrize(("where", "name", "text", "refused"), [
    ("tests", "pytest.ini", "", True),
    ("tests", ".pytest.toml", "", True),
    ("factory", "pytest.toml", "", True),
    ("repo", "pyproject.toml", "[tool.pytest.ini_options]\npython_files = ['check_*.py']\n", True),
    ("repo", "pyproject.toml", "[project]\nname = 'x'\n", False),
    ("payload", "tox.ini", "[pytest]\n", True),
    ("payload", "tox.ini", "[tox]\n", False),
    ("factory", "setup.cfg", "[tool:pytest]\n", True),
    ("factory", "setup.cfg", "[metadata]\n", False),
    ("above", "pytest.ini", "", False),
])
def test_a_pytest_config_file_fails(tests_dir, fake_circleci, where, name, text, refused):
    folder = {"tests": tests_dir, "factory": tests_dir.parent, "payload": tests_dir.parents[1],
              "repo": tests_dir.parents[2], "above": tests_dir.parents[3]}[where]
    (folder / name).write_text(text, encoding="utf-8")
    result = split(tests_dir, fake_circleci, 0, 2)
    assert result.returncode == int(refused), result.stderr
    assert (f"{folder / name} configures pytest" in result.stderr) == refused


def test_a_tests_folder_outside_a_repository_fails(tmp_path, fake_circleci):
    tests = tmp_path / "tests"
    tests.mkdir()
    (tests / "test_a.py").write_text("", encoding="utf-8")
    result = split(tests, fake_circleci, 0, 1)
    assert result.returncode == 1
    assert "No repository (.git) contains" in result.stderr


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


def test_a_missing_circleci_fails(tests_dir, fake_circleci, tmp_path):
    empty = tmp_path / "empty-bin"
    empty.mkdir()
    result = split(tests_dir, fake_circleci, 0, 2, path=str(empty))
    assert result.returncode == 1
    assert "circleci" in result.stderr
    assert result.stdout == ""


def test_containers_that_split_alike_pass_the_check(tests_dir, fake_circleci, tmp_path):
    records = tmp_path / "records"
    for index in range(2):
        assert split(tests_dir, fake_circleci, index, 2, record=records).returncode == 0
    assert sorted(p.name for p in records.iterdir()) == ["0.json", "1.json"]
    assert json.loads((records / "1.json").read_text()) == {
        "index": 1, "total": 2, "files": ["c_test.py", "test_a.py", "test_b.py"],
        "shares": [["c_test.py", "test_b.py"], ["test_a.py"]]}
    result = verify(records, fake_circleci)
    assert result.returncode == 0, result.stderr
    assert result.stdout.startswith("All 2 containers split 3 test files the same way")


def test_containers_with_different_timings_fail_the_check(tests_dir, fake_circleci, tmp_path):
    """Each container passes its own check, yet together they run
    test_b.py twice and test_a.py never; the check after them fails."""
    records = tmp_path / "records"
    ran = []
    for index, mode in ((0, ""), (1, "rotate")):
        result = split(tests_dir, fake_circleci, index, 2, mode=mode, record=records)
        assert result.returncode == 0, result.stderr
        ran += result.stdout.split()
    assert sorted(ran) == ["c_test.py", "test_b.py", "test_b.py"]
    result = verify(records, fake_circleci)
    assert result.returncode == 1
    assert "Containers 1 split the files differently from container 0" in result.stderr


@pytest.mark.parametrize(("change", "problem"), [
    (lambda records: (records / "1.json").unlink(), "Expected records 0 to 1; found [0]"),
    (lambda records: (records / "1.json").rename(records / "2.json"), "2.json holds the record of container 1"),
    (lambda records: [(records / f"{i}.json").write_text(json.dumps(
        {"index": i, "total": 2, "files": ["a.py", "b.py"], "shares": [["a.py"], ["a.py"]]}))
        for i in range(2)], "in more than one share: a.py"),
    (lambda records: (records / "0.json").write_text("{"), "Expecting property name"),
])
def test_missing_or_bad_records_fail_the_check(tests_dir, fake_circleci, tmp_path, change, problem):
    records = tmp_path / "records"
    for index in range(2):
        assert split(tests_dir, fake_circleci, index, 2, record=records).returncode == 0
    change(records)
    result = verify(records, fake_circleci)
    assert result.returncode == 1
    assert problem in result.stderr


def test_no_records_fail_the_check(fake_circleci, tmp_path):
    result = verify(tmp_path, fake_circleci)
    assert result.returncode == 1
    assert "No split records" in result.stderr


def shard(tests, tmp_path, text, seconds, *args):
    """Split the way the GitHub Actions jobs do, with no circleci on PATH."""
    path = tmp_path / "seconds.json"
    path.write_text(json.dumps(seconds), encoding="utf-8")
    return subprocess.run(
        [sys.executable, "-I", str(SPLIT), "--seconds", str(path), "--shard", text, *args, str(tests)],
        env={**os.environ, "PATH": str(tmp_path)}, capture_output=True, text=True)


def test_shards_by_seconds_balance_and_cover_every_file(tests_dir, tmp_path):
    # test_b.py has no entry, so it counts as 10 seconds; gone_test.py no longer exists.
    seconds = {"test_a.py": 30, "c_test.py": 12.5, "test_verify_s2.py": 5, "gone_test.py": 99}
    runs = [shard(tests_dir, tmp_path, f"{index}/2", seconds) for index in (1, 2)]
    assert [run.returncode for run in runs] == [0, 0], runs[0].stderr + runs[1].stderr
    assert [run.stdout.split() for run in runs] == [["test_a.py"], ["c_test.py", "test_b.py", "test_verify_s2.py"]]
    assert "Expected seconds per shard: 30, 28" in runs[0].stderr


@pytest.mark.parametrize("text", ["0/2", "3/2", "1", "a/2", "-1/2"])
def test_a_bad_shard_fails(tests_dir, tmp_path, text):
    result = shard(tests_dir, tmp_path, text, {})
    assert result.returncode != 0
    assert result.stdout == ""


@pytest.mark.parametrize("seconds", [["test_a.py"], {"test_a.py": "30"}, {"test_a.py": -1}])
def test_bad_seconds_fail(tests_dir, tmp_path, seconds):
    result = shard(tests_dir, tmp_path, "1/2", seconds)
    assert result.returncode == 1
    assert "must map each test file to its seconds" in result.stderr
    assert result.stdout == ""


@pytest.mark.parametrize(("text", "seconds"), [
    ("1/5", {}),  # five shards for four files
    ("1/2", dict.fromkeys(("test_a.py", "test_b.py", "c_test.py", "test_verify_s2.py"), 0)),
])
def test_an_empty_shard_fails(tests_dir, tmp_path, text, seconds):
    """run-tests.sh with no file arguments would run the whole suite."""
    result = shard(tests_dir, tmp_path, text, seconds)
    assert result.returncode == 1
    assert "leave a shard empty" in result.stderr
    assert result.stdout == ""


def test_reviewed_eval_rows_are_checked_before_shallow_jobs():
    workflow = (ROOT / ".github" / "workflows" / "plugin.yml").read_text(encoding="utf-8")
    checkout = workflow.split("  checkout-base:", 1)[1].split("  packaging:", 1)[0]
    step = checkout.split("  - name: Preserve previously reviewed agent cases", 1)[1].split("  - name:", 1)[0]
    assert 'python3 -IB evals/improve.py --check --against "$BASE"' in step
    assert 'BASE: ${{ steps.evidence.outputs.base }}' in step
    assert "fetch-depth: 0" in checkout


def test_dashboard_and_offline_evals_run_on_linux_and_mac():
    workflow = (ROOT / ".github" / "workflows" / "plugin.yml").read_text(encoding="utf-8")
    job = re.search(r"\n  dashboard:\n(.*?)\n  payload-linux:\n", workflow, re.S).group(1)
    assert "\n    runs-on: ${{ matrix.os }}\n" in job
    # The whole block, so that an exclude or include cannot drop the Mac.
    assert re.search(r"\n    strategy:\n(.*?)\n    \w", job, re.S).group(1).split("\n") == [
        "      fail-fast: false",
        "      matrix:",
        "        os: [ubuntu-latest, macos-latest]",
    ]
    assert "-m pytest ui/tests -q" in job
    assert "python -m unittest discover -s evals" in job
    assert "python -IB evals/improve.py --check" in job
    # The job's one condition is the PR run that tested the same tree. No other
    # condition on the job or a step, wherever its expression is written.
    assert re.findall(r"""^ *(?:- +)?["']?if["']? *:.*""", job, re.M) == [
        "    if: needs.checkout-base.outputs.tested == ''"]


@pytest.mark.skipif(not shutil.which("jq"), reason="the ci job needs jq")
@pytest.mark.parametrize(("results", "macos", "tested", "passes"), [
    ({}, "true", "", True),
    ({"payload-macos": "skipped"}, "false", "", True),
    ({"payload-macos": "skipped"}, "true", "", False),
    ({"payload-linux": "skipped"}, "false", "", False),
    ({"payload-linux": "failure"}, "true", "", False),
    ({"payload-linux": "cancelled"}, "true", "", False),
    (dict.fromkeys(("packaging", "dashboard", "payload-linux", "payload-macos"), "skipped"), "true", "42", True),
    # A reused PR run excuses skipped jobs, never a job that ran and failed.
    ({"payload-linux": "failure"}, "true", "42", False),
    ({"checkout-base": "skipped"}, "true", "42", False),
    ({"checkout-base": "failure", "payload-linux": "skipped"}, "true", "", False),
])
def test_the_ci_job_accepts_only_passed_or_excused_jobs(results, macos, tested, passes):
    workflow = (ROOT / ".github" / "workflows" / "plugin.yml").read_text(encoding="utf-8")
    ci = workflow.split("\n  ci:\n")[1]
    jobs = re.search(r"needs: \[(.*)\]", ci).group(1).split(", ")
    assert jobs == ["checkout-base", "packaging", "dashboard", "payload-linux", "payload-macos"]
    needs = {job: {"result": results.get(job, "success")} for job in jobs}
    script = ci.split("        run: |\n")[1]
    ran = subprocess.run(["bash", "-eo", "pipefail", "-c", script], capture_output=True, text=True, env={
        "PATH": os.environ["PATH"], "RESULTS": json.dumps(needs), "MACOS": macos, "TESTED": tested})
    assert (ran.returncode == 0) is passes, ran.stdout + ran.stderr


def test_only_a_push_to_main_can_reuse_a_pr_run():
    workflow = (ROOT / ".github" / "workflows" / "plugin.yml").read_text(encoding="utf-8")
    step = workflow.split("  - name: Look for a PR run that tested this exact tree\n")[1].split("\n      - ")[0]
    assert "\n        if: github.event_name == 'push' && github.ref == 'refs/heads/main'\n" in step
    assert ".circleci/tested-pr-run.py" in step
    # Every job that runs tests skips on it, and nothing else reads it but ci.
    assert workflow.count("needs.checkout-base.outputs.tested == ''") == 4
    assert workflow.count("needs.checkout-base.outputs.tested") == 5


def test_the_lister_matches_pytest_on_the_payload_tests(fake_circleci, tmp_path):
    """The files the split lists are the files pytest's own collection
    finds in payload/factory/tests, with the exclusions used by the Linux shards."""
    workflow = (ROOT / ".github/workflows/plugin.yml").read_text(encoding="utf-8")
    linux = workflow.split("\n  payload-linux:\n")[1].split("\n  payload-macos:\n")[0]
    ignore = re.findall(r"--ignore=(test_\w+\.py)", linux)
    assert sorted(ignore) == [
        "test_verify_min.py", "test_verify_r31.py", "test_verify_s2.py",
        "test_verify_s3.py", "test_verify_s4.py", "test_verify_s5.py", "test_verify_vfix.py",
    ]
    listed = split(PAYLOAD_TESTS, fake_circleci, 0, 1, ignore=ignore)
    assert listed.returncode == 0, listed.stderr

    (tmp_path / "split_recorder.py").write_text(RECORDER, encoding="utf-8")
    recorded = tmp_path / "recorded.json"
    home = tmp_path / "home"
    home.mkdir()
    env = {**os.environ, "PYTHONPATH": str(tmp_path), "RECORDED": str(recorded), "HOME": str(home),
           "PYTHONDONTWRITEBYTECODE": "1"}
    collected = subprocess.run(
        [sys.executable, "-m", "pytest", "--collect-only", "-q", "-p", "split_recorder", "-p", "no:cacheprovider",
         f"--basetemp={tmp_path / 'basetemp'}", *(f"--ignore={name}" for name in ignore)],
        cwd=PAYLOAD_TESTS, env=env, capture_output=True, text=True)
    assert collected.returncode in (0, 5), collected.stdout + collected.stderr
    assert json.loads(recorded.read_text()) == listed.stdout.split()
