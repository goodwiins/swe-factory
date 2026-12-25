"""Exercise the Mini's launch policy and real checkout/result path without a live account."""

import importlib.util
import json
import os
import plistlib
import re
import shutil
import subprocess
from pathlib import Path

import pytest

CI = Path(__file__).resolve().parents[2] / ".circleci"
LABEL = "com.goodwiins.swe-factory-nightly"


def test_daily_agent_runs_only_the_installed_copy():
    with (CI / f"{LABEL}.plist").open("rb") as stream:
        agent = plistlib.load(stream)
    assert agent["Label"] == LABEL
    assert agent["StartCalendarInterval"] == {"Hour": 3, "Minute": 15}
    assert not agent.get("RunAtLoad") and not agent.get("KeepAlive")
    assert agent["ProgramArguments"] == [
        "/usr/bin/python3", "-IS", "__HOME__/Library/Application Support/SWEFactoryNightly/nightly-macos.py"
    ]


def executable(path, contents):
    path.write_text("#!/bin/sh\nset -eu\n" + contents)
    path.chmod(0o755)


@pytest.fixture
def fixture(tmp_path, monkeypatch):
    spec = importlib.util.spec_from_file_location("nightly", CI / "nightly-macos.py")
    nightly = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(nightly)
    home = tmp_path / "home"
    tools = home / ".local/bin"
    tools.mkdir(parents=True)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("GH_TOKEN", "fixture")
    monkeypatch.setenv("FACTORY_HOME", "do-not-use")
    monkeypatch.delenv("FACTORY_LIVE", raising=False)
    source = tmp_path / "source"
    source.mkdir()
    monkeypatch.setattr(nightly, "URL", str(source))
    monkeypatch.setattr(nightly, "GH", str(tools / "gh"))
    executable(tools / "gh", 'echo "$*" >> "$HOME/reports"\n')
    executable(tools / "uname", 'echo Darwin\n')
    executable(tools / "uv", """
for arg; do
    case "$arg" in --junitxml=*)
        echo '<testsuites tests="4" skipped="0"><testsuite>
          <testcase name="test_sandbox_denies_writes_under_claude_and_config"/>
          <testcase name="test_sandbox_denies_through_a_symlinked_claude_dir"/>
          <testcase name="test_sandbox_denies_when_home_is_reached_through_a_symlink"/>
          <testcase name="test_other"/>
        </testsuite></testsuites>' > "${arg#*=}" ;;
    esac
done
""")

    def git(*args):
        return subprocess.check_output(
            ["git", "-c", "core.hooksPath=/dev/null", "-c", "commit.gpgsign=false",
             "-c", "user.name=Test", "-c", "user.email=test@example.invalid", *args],
            cwd=source, text=True, stderr=subprocess.PIPE,
        ).strip()

    git("init", "-b", "main")
    git("commit", "-m", "base", "--allow-empty")
    (source / ".circleci").mkdir()
    for name in ("run-macos-tests.sh", "checkout-evidence.py"):
        shutil.copy(CI / name, source / ".circleci")
    executable(source / "run-tests.sh", """
[ -z "${GH_TOKEN-}${FACTORY_HOME-}${FACTORY_LIVE-}" ]
[ ! -e "$HOME/.local/bin/gh" ]
[ -n "$UV_CACHE_DIR" ] && [ -n "$UV_PYTHON_INSTALL_DIR" ]
[ -n "$TMPDIR" ] && [ "$UV_OFFLINE" = 1 ]
if git symbolic-ref -q HEAD; then exit 97; fi
[ "$#" = 1 ]
{
    echo '<testsuite><testcase classname="test_factory" name="test_fixture"/>'
    for mod in min r31 s2 s3 s4 s5 vfix; do
        echo "<testcase classname='test_verify_$mod' name='test_fixture'/>"
    done
    echo '<testcase classname="test_verify_s4" name="test_live"><skipped/></testcase></testsuite>'
} > "${1#*=}"
""")
    git("add", ".")
    git("commit", "-m", "source")
    return nightly, home, source, git


def latest(home):
    root = home / "Library/Application Support/SWEFactoryNightly"
    return json.loads((root / "latest.json").read_text())


def test_pinned_main_ignores_local_branch_and_working_copy(fixture):
    nightly, home, source, git = fixture
    head = git("rev-parse", "HEAD")
    git("switch", "-c", "pr")
    executable(source / "run-tests.sh", "exit 17")
    git("commit", "-am", "untrusted")
    (source / ".circleci/run-macos-tests.sh").write_text("exit 18")
    assert nightly.run(False) == 0
    record = latest(home)
    assert record["result"] == "passed" and record["head_sha"] == head
    assert (Path(record["directory"]) / "macos-result.json").is_file()
    assert not (home / "reports").exists()
    assert record["exit_code"] == 0 and record["duration_seconds"] >= 0
    assert record["runtime"] == {"executed": 8, "skipped": 1}
    assert record["verifier"] == {"executed": 7, "skipped": 1}
    assert record["sandbox"] == {"executed": 3, "skipped": 0}
    workflow = (CI.parent / ".github/workflows/plugin.yml").read_text()
    assert set(re.findall(r"--ignore=(test_verify_\w+)\.py", workflow)) == nightly.MAC_VERIFIERS


@pytest.mark.parametrize("base_ref", [None, "ci-rehearsal/fixture"])
def test_mac_runner_compares_with_the_named_base_branch(fixture, tmp_path, base_ref):
    _, home, source, git = fixture
    main = git("rev-parse", "main")
    git("switch", "-c", "ci-rehearsal/fixture")
    git("commit", "--allow-empty", "-m", "rehearsal setup")
    rehearsal = git("rev-parse", "HEAD")
    git("switch", "-c", "topic")
    git("commit", "--allow-empty", "-m", "topic")
    checkout, results = tmp_path / "checkout", tmp_path / "results"
    subprocess.run(["git", "clone", "-q", "--branch", "topic", str(source), str(checkout)], check=True)
    subprocess.run(["git", "checkout", "-q", "--detach"], cwd=checkout, check=True)
    isolated = tmp_path / "isolated"
    isolated.mkdir()
    env = {"HOME": str(isolated), "PATH": f"{home}/.local/bin:{os.environ['PATH']}", "TMPDIR": str(tmp_path),
           "UV_OFFLINE": "1", "UV_CACHE_DIR": "cache", "UV_PYTHON_INSTALL_DIR": "python",
           **({"MACOS_BASE_REF": base_ref} if base_ref else {})}

    def run(base):
        return subprocess.run(["/bin/bash", ".circleci/run-macos-tests.sh", base, "full", str(results)],
                              cwd=checkout, env=env, capture_output=True, text=True)
    expected, other = (rehearsal, main) if base_ref else (main, rehearsal)
    assert run(other).returncode == 1
    done = run(expected)
    assert done.returncode == 0, done.stdout + done.stderr
    record = json.loads((results / "macos-result.json").read_text())
    assert (record["base_ref"], record["base_sha"]) == (base_ref or "main", expected)


@pytest.mark.parametrize("replacement", [
    "exit 9",
    "exit 0",
    """echo '{"suite":"full","result":"passed"}' > "$3/macos-result.json" """,
    "sleep 30",
])
def test_failure_cannot_reuse_success(fixture, replacement, monkeypatch):
    nightly, home, source, git = fixture
    assert nightly.run(False) == 0
    first = latest(home)
    (source / ".circleci/run-macos-tests.sh").write_text(replacement)
    git("commit", "-am", "broken")
    monkeypatch.setattr(nightly, "TIMEOUT", 0.5)
    assert nightly.run(True) == 1
    record = latest(home)
    assert record["directory"] != first["directory"]
    assert record["result"] == "failed"
    assert record["duration_seconds"] >= 0
    if replacement == "exit 9":
        assert record["exit_code"] == 9
    assert not (Path(record["directory"]) / "macos-result.json").exists()
    report = (home / "reports").read_text()
    assert "state=failure" in report and git("rev-parse", "HEAD") in report
    assert first["head_sha"] not in report


def test_optional_status_only_credits_the_tested_commit(fixture):
    nightly, home, _, git = fixture
    assert nightly.run(True) == 0
    report = (home / "reports").read_text()
    assert "state=success" in report and "context=macOS/nightly" in report
    assert f"repos/goodwiins/swe-factory/statuses/{git('rev-parse', 'HEAD')}" in report
    assert latest(home)["report"] == "sent"
    executable(Path(nightly.GH), "exit 1")
    assert nightly.run(True) == 1
    record = latest(home)
    assert record["report"] == "failed" and record["result"] == "passed"


def test_live_and_fetch_failures_never_publish(fixture, monkeypatch):
    nightly, home, source, _ = fixture
    monkeypatch.setenv("FACTORY_LIVE", "1")
    assert nightly.run(True) == 1
    assert latest(home)["result"] == "failed"
    monkeypatch.delenv("FACTORY_LIVE")
    shutil.rmtree(source)
    assert nightly.run(True) == 1
    assert latest(home)["result"] == "failed"
    assert not (home / "reports").exists()


@pytest.mark.parametrize("damage", [
    'rm "$results/runtime.xml"',
    'echo broken > "$results/runtime.xml"',
    '''echo "<testsuite><testcase name='test_other'/></testsuite>" > "$results/runtime.xml"''',
    '''echo "<testsuite><testcase name='test_sandbox_denies_one'/></testsuite>" > "$results/dashboard-sandbox.xml"''',
    *[f"""sed 's/<testsuite>/<testsuite {counter}>/' "$results/runtime.xml" > "$results/bad" """
      '&& mv "$results/bad" "$results/runtime.xml"' for counter in ('tests="10"', 'skipped="0"')],
    """sed 's/<testsuites /<testsuites failures="1" /' "$results/dashboard-sandbox.xml" > "$results/bad"
       mv "$results/bad" "$results/dashboard-sandbox.xml" """,
    *[f'sed "/test_verify_s2/s@/>@><{tag}/></testcase>@" "$results/runtime.xml" > "$results/bad" '
      '&& mv "$results/bad" "$results/runtime.xml"' for tag in ("failure", "skipped")],
])
def test_green_exit_requires_complete_reports(fixture, damage):
    nightly, home, source, git = fixture
    with (source / ".circleci/run-macos-tests.sh").open("a") as script:
        script.write("\n" + damage + "\n")
    git("commit", "-am", "incomplete reports")
    assert nightly.run(True) == 1
    record = latest(home)
    assert record["result"] == "failed" and record["exit_code"] == 0
    assert (Path(record["directory"]) / "invalid-result.json").exists()
    assert "state=failure" in (home / "reports").read_text()
