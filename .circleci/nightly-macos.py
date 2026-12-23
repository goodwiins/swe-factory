"""Verify the fetched SWE Factory main commit on a dedicated Mac. Ordinary tests only."""

import argparse
import datetime
import fcntl
import json
import os
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from xml.etree import ElementTree

REPO = "goodwiins/swe-factory"
URL = f"https://github.com/{REPO}.git"
GH = "/opt/homebrew/bin/gh"
TIMEOUT = 4 * 60 * 60
# Reviewed alongside the Linux exclusions and dashboard sandbox probes.
MAC_VERIFIERS = {"test_verify_min", "test_verify_r31", "test_verify_s2", "test_verify_s3",
                 "test_verify_s4", "test_verify_s5", "test_verify_vfix"}
SANDBOX_PROBES = {"test_sandbox_denies_writes_under_claude_and_config",
                  "test_sandbox_denies_through_a_symlinked_claude_dir",
                  "test_sandbox_denies_when_home_is_reached_through_a_symlink"}


def cases(path):
    try:
        report = ElementTree.parse(path)
    except ElementTree.ParseError as error:
        raise ValueError(f"Invalid {path.name}: {error}") from error
    if report.getroot().tag not in ("testsuite", "testsuites"):
        raise ValueError(f"Invalid JUnit root in {path.name}")
    if any(node.tag in ("failure", "error") for node in report.iter()):
        raise ValueError(f"Failed tests in {path.name}")
    for suite in report.iter():
        if suite.tag not in ("testsuite", "testsuites") or not suite.attrib:
            continue
        if any(suite.get(field, "0") != "0" for field in ("errors", "failures")):
            raise ValueError(f"Failed tests in {path.name}")
        tests = list(suite.iter("testcase"))
        for field, value in (("tests", len(tests)), ("skipped", counts(tests)["skipped"])):
            if field in suite.attrib and suite.get(field) != str(value):
                raise ValueError(f"Inconsistent JUnit {field} count in {path.name}")
    return list(report.iter("testcase"))


def counts(tests):
    skipped = sum(test.find("skipped") is not None for test in tests)
    return {"executed": len(tests) - skipped, "skipped": skipped}


def check_reports(directory, record):
    runtime = cases(directory / "runtime.xml")
    dashboard = cases(directory / "dashboard-sandbox.xml")
    verifier = [test for test in runtime if test.get("classname", "").startswith("test_verify_")]
    sandbox = [test for test in dashboard if test.get("name", "").startswith("test_sandbox_denies_")]
    record.update(runtime=counts(runtime), verifier=counts(verifier),
                  dashboard=counts(dashboard), sandbox=counts(sandbox))
    ran = {test.get("classname").split(".")[0] for test in verifier if test.find("skipped") is None}
    missing = MAC_VERIFIERS - ran
    if missing:
        raise ValueError("Missing or skipped verifier modules: " + ", ".join(sorted(missing)))
    if record["sandbox"]["skipped"] or SANDBOX_PROBES - {test.get("name") for test in sandbox}:
        raise ValueError("Missing or skipped macOS sandbox probes")


def verify(work, directory, auth, record, log):
    home = Path(auth["HOME"])
    isolated = work / "home"
    isolated.mkdir()
    # No inherited Git options, account environment, credentials or installed jobs.
    env = dict(HOME=str(isolated), TMPDIR=str(work), PATH=auth["PATH"],
               GIT_TERMINAL_PROMPT="0", GIT_CONFIG_NOSYSTEM="1", UV_OFFLINE="1",
               UV_CACHE_DIR=str(home / ".cache/uv"),
               UV_PYTHON_INSTALL_DIR=str(home / ".local/share/uv/python"))

    def git(*args, cwd=work, config=env):
        return subprocess.check_output(["git", *args], cwd=cwd, env=config, stderr=log,
                                       text=True, timeout=180).strip()

    # Pin main once. The inner runner fetches from this private snapshot, so it
    # needs no network identity and cannot switch to a later main mid-run.
    snapshot = work / "snapshot.git"
    git("init", "--bare", "--template=", "-b", "main", snapshot)
    git("-c", f"credential.helper=!{GH} auth git-credential",
        "fetch", "--no-tags", "--depth=2", URL, "refs/heads/main:refs/heads/main",
        cwd=snapshot, config=auth)
    head = git("rev-parse", "--verify", "refs/heads/main^{commit}", cwd=snapshot)
    record.update(head_sha=head, tree_sha=git("rev-parse", f"{head}^{{tree}}", cwd=snapshot),
                  base_sha=git("rev-parse", f"{head}^", cwd=snapshot))
    repo = work / "checkout"
    git("clone", "--no-checkout", "--template=", "--no-local", "--single-branch",
        "--branch", "main", snapshot, repo)
    git("checkout", "--detach", head, cwd=repo)

    command = ["/bin/bash", ".circleci/run-macos-tests.sh", record["base_sha"], "full", directory]
    with subprocess.Popen(command, cwd=repo, env=env, stdin=subprocess.DEVNULL, stdout=log, stderr=log,
                          start_new_session=True) as suite:
        try:
            if suite.wait(timeout=TIMEOUT):
                raise ValueError(f"macOS tests exited {suite.returncode}")
        except subprocess.TimeoutExpired:
            os.killpg(suite.pid, signal.SIGKILL)
            suite.wait()
            raise
        finally:
            record["exit_code"] = suite.returncode

    check_reports(directory, record)
    evidence = json.loads((directory / "macos-result.json").read_text())
    expected = dict(schema=1, repository=REPO, base_ref="main", suite="full", result="passed",
                    head_sha=head, tree_sha=record["tree_sha"], base_sha=record["base_sha"])
    if (not isinstance(evidence, dict) or type(evidence.get("schema")) is not int
            or any(evidence.get(k) != v for k, v in expected.items())
            or git("rev-parse", "HEAD", cwd=repo) != head):
        raise ValueError("Missing or mismatched full macOS evidence")


def run(report):
    home = Path.home()
    root = home / "Library/Application Support/SWEFactoryNightly"
    root.mkdir(parents=True, mode=0o700, exist_ok=True)
    if root.is_symlink() or root.stat().st_uid != os.getuid() or root.stat().st_mode & 0o077:
        raise ValueError(f"Use a private directory owned by this account (0700): {root}")
    auth = dict(HOME=str(home), GIT_TERMINAL_PROMPT="0", GH_PROMPT_DISABLED="1",
                GIT_CONFIG_GLOBAL="/dev/null", GIT_CONFIG_NOSYSTEM="1",
                PATH=f"/opt/homebrew/opt/node@24/bin:{home}/.local/bin:/opt/homebrew/bin:/usr/bin:/bin:/usr/sbin:/sbin")
    with (root / "lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        stamp = datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%dT%H%M%SZ-")
        directory = Path(tempfile.mkdtemp(dir=root, prefix=stamp))
        record = dict(directory=str(directory), result="running")

        def save():
            data = json.dumps(record, indent=2) + "\n"
            (directory / "status.json").write_text(data)
            (directory / "latest.tmp").write_text(data)
            (directory / "latest.tmp").replace(root / "latest.json")

        save()
        started = time.monotonic()
        with (directory / "run.log").open("w") as log:
            try:
                if os.environ.get("FACTORY_LIVE") not in (None, "", "0"):
                    raise ValueError("Live tests need a separate disposable account.")
                with tempfile.TemporaryDirectory(prefix="swe-nightly-") as work:
                    verify(Path(work), directory, auth, record, log)
                record["result"] = "passed"
            except (OSError, ValueError, subprocess.SubprocessError, RecursionError) as error:
                record.update(result="failed", error=str(error))
                print(error, file=log)
                evidence = directory / "macos-result.json"
                if evidence.exists():
                    evidence.replace(directory / "invalid-result.json")
            record["duration_seconds"] = round(time.monotonic() - started, 3)
            save()
            passed = record["result"] == "passed"
            if report and "head_sha" in record:
                state = "success" if passed else "failure"
                try:
                    subprocess.run([GH, "api", "--hostname", "github.com", "--silent", "--method", "POST",
                                    f"repos/{REPO}/statuses/{record['head_sha']}", "-f", f"state={state}",
                                    "-f", "context=macOS/nightly"], cwd=root, env=auth,
                                   stderr=log, check=True, timeout=60)
                except (OSError, subprocess.SubprocessError) as error:
                    print(error, file=log)
                    record["report"] = "failed"
                    save()
                    return 1
                record["report"] = "sent"
                save()
            return 0 if passed else 1


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--report-status", action="store_true", help="post macOS/nightly to the tested commit")
    args = parser.parse_args()
    os.umask(0o077)
    try:
        sys.exit(run(args.report_status))
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        parser.exit(1, f"{exc}\n")
