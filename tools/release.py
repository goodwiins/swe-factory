"""Prepare a detached release in a disposable CI checkout, or publish that tested commit."""
import argparse
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from urllib.parse import quote

LOCK = "payload.lock.json"
MANIFESTS = (".claude-plugin/plugin.json", ".codex-plugin/plugin.json")
BASE = "tools/release-base"
REPO = "goodwiins/swe-factory"
TRAVIS_APP = 67
BRANCH_CHECK = "Travis CI - Branch"


def git(*args, **kwargs):
    return subprocess.check_output(["git", *args], text=True, **kwargs).strip()


def require(ok, message):
    if not ok:
        raise ValueError(message)


def prepare():
    source = git("rev-parse", "HEAD")
    previous = git("rev-parse", "--verify", "refs/remotes/origin/release^{commit}")
    base = Path(BASE).read_text().strip()
    require(re.fullmatch("[0-9a-f]{40}", base), "Expected the last versioned main SHA.")
    require(not git("status", "--porcelain", "--untracked-files=no") and
            git("rev-parse", "--is-shallow-repository") == "false", "Need a clean, full checkout.")
    previous_source = previous
    if previous != base:
        previous_source, prior = git("show", "-s", "--format=%P", previous).split()
        require(git("show", f"{previous}:{BASE}") == base, "Release baseline changed.")
        git("merge-base", "--is-ancestor", base, prior)
        git("merge-base", "--is-ancestor", base, previous_source)
        git("diff", "--quiet", previous_source, previous, "--", ".",
            *(f":(exclude){p}" for p in (*MANIFESTS, LOCK)))
        if previous_source == source:  # Rerunning a green workflow must not bump twice.
            git("checkout", "-q", "--detach", previous)
            validate(prior)
            return
    git("merge-base", "--is-ancestor", previous_source, source)
    git("diff", "--quiet", base, source, "--", LOCK)
    old = git("show", f"{previous}:{LOCK}")
    version = json.loads(old)["version"]
    require(re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", version), "Expected a stable release.")
    for name in MANIFESTS:
        require(json.loads(git("show", f"{previous}:{name}"))["version"] == version,
                f"Previous {name} disagrees with the release lock.")
    major, minor, patch = version.split(".")
    new = f"{major}.{minor}.{int(patch) + 1}"
    frozen = json.loads(git("show", f"{base}:{LOCK}"))["version"]
    for name in MANIFESTS:
        text = Path(name).read_text()
        field = f'"version": "{frozen}"'
        require(json.loads(text)["version"] == frozen and text.count('"version"') == 1 and field in text,
                f"Leave {name}'s version at {frozen}.")
        Path(name).write_text(text.replace(field, f'"version": "{new}"'))
    # The previous release (not the source branch's frozen lock) owns all
    # earlier hashes and retired paths. The normal builder carries them forward.
    Path(LOCK).write_text(old + "\n")
    subprocess.check_call([sys.executable, "-I", "scripts/build-plugin"])
    git("diff", "--quiet", "--", "hooks/hooks.json")
    git("add", "--", *MANIFESTS, LOCK)
    # Commit identity and time depend only on the tested source. CI and the
    # publisher generate the same object from the same two parents.
    env = os.environ.copy()
    for who in ("AUTHOR", "COMMITTER"):
        env[f"GIT_{who}_NAME"] = "SWE Factory releases"
        env[f"GIT_{who}_EMAIL"] = "releases@users.noreply.github.com"
        env[f"GIT_{who}_DATE"] = git("show", "-s", "--format=%cI", source)
    candidate = git("commit-tree", git("write-tree"), "-p", source, "-p", previous,
                    "-m", f"Release v{new} from {source}", env=env)
    git("checkout", "-q", "--detach", candidate)
    validate(previous)


def validate(previous):
    subprocess.check_call([sys.executable, "-I", "scripts/build-plugin", "--check"])
    subprocess.check_call([sys.executable, "-I", ".circleci/check-release-version.py", previous])


def github(path):
    return json.loads(subprocess.check_output(["gh", "api", f"repos/{REPO}/{path}"]))


def verify_travis(source, run_id):
    # An event can be delayed or rerun. Re-read the latest branch check,
    # not the PR build or a similarly named check from another app.
    checks = github(f"commits/{source}/check-runs?check_name={quote(BRANCH_CHECK)}"
                    f"&app_id={TRAVIS_APP}&filter=latest")
    require(checks["total_count"] == 1, "Expected exactly one current Travis branch check.")
    run, = checks["check_runs"]
    require(run["app"]["id"] == TRAVIS_APP and run["name"] == BRANCH_CHECK and run["id"] == run_id
            and run["head_sha"] == source and run["status"] == "completed"
            and run["conclusion"] == "success", "Expected the latest green Travis branch run.")
    build = run["external_id"]
    require(isinstance(build, str) and re.fullmatch("[1-9][0-9]*", build)
            and run["details_url"] == f"https://app.travis-ci.com/github/{REPO}/builds/{build}",
            "Expected a Travis build for this repository.")
    suite_id = run["check_suite"]["id"]
    suite = github(f"check-suites/{suite_id}")
    require(suite["id"] == suite_id and suite["repository"]["full_name"] == REPO
            and suite["head_branch"] == "main" and suite["head_sha"] == source
            and suite["app"]["id"] == TRAVIS_APP and suite["status"] == "completed"
            and suite["conclusion"] == "success", "Expected a successful Travis suite for this main commit.")


def publish(source, candidate, run_id):
    require(git("rev-parse", "HEAD") == candidate and git("rev-parse", "HEAD^") == source,
            "Checkout differs from the tested candidate.")
    version = json.loads(git("show", f"HEAD:{LOCK}"))["version"]
    tag = f"refs/tags/v{version}"
    verify_travis(source, run_id)
    refs = git("ls-remote", "--refs", "origin", "refs/heads/main", "refs/heads/release", tag)
    remote = {name: sha for sha, name in (line.split() for line in refs.splitlines())}
    require(remote["refs/heads/main"] == source, "main advanced during validation.")
    if remote["refs/heads/release"] == remote.get(tag) == candidate:
        print(f"Already published {tag}.")
        return
    require(remote["refs/heads/release"] == git("rev-parse", "HEAD^2") and tag not in remote,
            "Release advanced or tag exists.")
    git("push", "--atomic", "origin", f"{candidate}:refs/heads/release", f"{candidate}:{tag}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("prepare")
    push = commands.add_parser("publish")
    push.add_argument("source")
    push.add_argument("candidate")
    push.add_argument("run_id", type=int)
    args = parser.parse_args()
    try:
        if args.command == "prepare":
            prepare()
        else:
            require(os.environ.get("GITHUB_REPOSITORY") == REPO and
                    os.environ.get("GITHUB_EVENT_NAME") == "check_run" and
                    os.environ.get("GITHUB_SHA") == args.source,
                    "Publish only from the repository's check_run workflow.")
            publish(args.source, args.candidate, args.run_id)
    except (KeyError, ValueError, OSError, subprocess.CalledProcessError) as exc:
        parser.exit(1, f"Release refused: {exc}\n")
