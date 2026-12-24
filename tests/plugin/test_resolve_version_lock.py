"""Reproduce two release branches in a disposable repository."""
import hashlib
import json
import runpy
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
RESOLVE = REPO / "tools/resolve-version-lock.py"
MANIFESTS = (".claude-plugin/plugin.json", ".codex-plugin/plugin.json")
LOCK = "payload.lock.json"
TEMPLATE = REPO / "tools/release.workflow.yml"
WORKFLOW = Path(".github/workflows/release.yml")


def test_release_workflow_is_installed_only_with_the_baseline():
    active = REPO / WORKFLOW
    assert active.exists() == (REPO / "tools/release-base").exists()
    assert TEMPLATE.is_file()
    workflow = TEMPLATE.read_text()
    assert "workflow_run:" in workflow and "workflows: [plugin]" in workflow
    assert "github.event.workflow_run.event == 'push'" in workflow
    assert "github.event.workflow_run.path == '.github/workflows/plugin.yml'" in workflow
    assert "github.event.workflow_run.head_branch == 'main'" in workflow
    assert "github.event.workflow_run.head_sha == github.sha" in workflow
    assert "github.event.workflow_run.conclusion == 'success'" in workflow
    assert "actions: read" in workflow and "checks: read" in workflow
    if active.exists():
        assert active.read_bytes() == TEMPLATE.read_bytes()


def git(*args):
    return subprocess.check_output(["git", *args], text=True).strip()


@pytest.fixture
def release(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", "/dev/null")
    git("init", "-q")
    git("config", "user.name", "Tests")
    git("config", "user.email", "tests@example.invalid")
    for path in ("scripts/build-plugin", "scripts/factory-sync", "payload/settings/factory-hooks.json"):
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(REPO / path, path)
    rows = ["source\trepo_path\taction"]
    for dst in runpy.run_path("scripts/factory-sync")["REQUIRED"]:
        rel = dst[len(".claude/"):]
        rows.append(f"~/{dst}\t{rel}\tcopy")
        path = Path("payload") / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.touch()
    Path("MANIFEST.tsv").write_text("\n".join(rows) + "\n")
    Path("ui").mkdir()

    def release(version, left, right, name="demo"):
        for manifest in map(Path, MANIFESTS):
            manifest.parent.mkdir(exist_ok=True)
            manifest.write_text(json.dumps(dict(version=version, name=name), indent=2) + "\n")
        body = f"{left}\n1\n2\n3\n4\n{right}\n"
        Path("ui/demo").write_text(body)
        git("add", ".")
        subprocess.check_call([sys.executable, "-I", "scripts/build-plugin"])
        git("add", ".")
        git("commit", "-qm", version)
        return hashlib.sha256(body.encode()).hexdigest()

    return release


@pytest.fixture
def merge(release):
    def start(main="1.0.1", name="demo", overlap=False):
        hashes = [release("1.0.0", "base", "base")]
        base = git("rev-parse", "HEAD")
        hashes.append(release(main, "main", "base", name))
        git("update-ref", "refs/remotes/origin/main", "HEAD")
        git("checkout", "-qb", "topic", base)
        hashes.append(release("1.0.1", "base", "interim"))
        hashes.append(release("1.0.1", "topic" if overlap else "base", "topic"))
        assert subprocess.call(["git", "merge", "--no-commit", "origin/main"]) == 1
        return hashes

    return start


@pytest.mark.parametrize("main", ["1.0.1", "1.0.2"])
def test_merge_both_histories_without_committing(merge, main):
    hashes = merge(main)
    head = git("rev-parse", "HEAD")
    subprocess.check_call([sys.executable, "-I", RESOLVE, "1.0.3"])
    assert git("rev-parse", "HEAD") == head
    assert git("rev-parse", "MERGE_HEAD") == git("rev-parse", "origin/main")
    assert not git("ls-files", "-u")
    assert not git("diff")
    for path in MANIFESTS:
        assert json.loads(git("show", ":" + path)) == {"version": "1.0.3", "name": "demo"}
    lock = json.loads(git("show", ":" + LOCK))
    assert lock["version"] == "1.0.3"
    assert lock["history"][".claude/factory/ui/demo"] == sorted(hashes)
    assert git("show", ":ui/demo") == "main\n1\n2\n3\n4\ntopic"
    subprocess.check_call([sys.executable, "-I", "scripts/build-plugin", "--check"])


@pytest.mark.parametrize(("case", "reason"), [
    ("version", "newer than 1.0.2"),
    ("manifest", "differs beyond its version"),
    ("overlap", "Expected conflicts only"),
    ("markers", "Unexpected local edits"),
    ("edited", "Unexpected local edits"),
    ("staged", "Unexpected local edits"),
    ("advanced", "current origin/main"),
])
def test_refuse_before_touching_index_or_worktree(merge, case, reason):
    merge(main="1.0.2" if case == "version" else "1.0.1",
          name="renamed" if case == "manifest" else "demo", overlap=case in ("overlap", "markers"))
    if case == "markers":
        git("add", "ui/demo")
    if case == "edited":
        Path(LOCK).write_text("manual resolution\n")
    if case == "staged":
        Path("other").write_text("unrelated\n")
        git("add", "other")
    if case == "advanced":
        git("update-ref", "refs/remotes/origin/main", "HEAD")

    def snapshot():
        return git("ls-files", "-s"), git("diff", "AUTO_MERGE")

    before = snapshot()
    version = "1.0.2" if case == "version" else "1.0.3"
    result = subprocess.run([sys.executable, "-I", RESOLVE, version], capture_output=True, text=True)
    assert result.returncode != 0 and reason in result.stderr, result
    assert snapshot() == before


@pytest.fixture
def publish(release, tmp_path, monkeypatch):
    """Only local file transport is allowed, including negative cases."""
    monkeypatch.setenv("GIT_ALLOW_PROTOCOL", "file")
    dest = tmp_path / ".git" / "remote.git"
    git("init", "--bare", "-q", str(dest))
    git("remote", "add", "origin", str(dest))
    git("checkout", "-qb", "source")
    Path("tools").mkdir()
    Path(".circleci").mkdir()
    shutil.copyfile(REPO / ".circleci/check-release-version.py", ".circleci/check-release-version.py")
    release("1.0.0", "base", "base")
    git("push", "-q", "origin", "HEAD:refs/heads/release")
    Path("tools/release-base").write_text(git("rev-parse", "HEAD") + "\n")
    WORKFLOW.parent.mkdir(parents=True)
    shutil.copyfile(TEMPLATE, WORKFLOW)
    git("add", "tools/release-base", WORKFLOW)
    api = runpy.run_path(str(REPO / "tools/release.py"))
    slug = "goodwiins/swe-factory"
    run = dict(id=23, status="completed", conclusion="success", name="ci",
               app=dict(id=15368), check_suite=dict(id=55), completed_at="2026-01-02T00:00:00Z",
               details_url=f"https://github.com/{slug}/actions/runs/44/job/23")
    suite = dict(id=55, head_branch="main", app=dict(id=15368), status="completed",
                 conclusion="success", repository=dict(full_name=slug))
    workflow = dict(id=44, path=".github/workflows/plugin.yml", event="push", head_branch="main",
                    check_suite_id=55, status="completed", conclusion="success", run_attempt=1, run_number=9,
                    repository=dict(full_name=slug), head_repository=dict(full_name=slug))

    def github(path):
        source = git("rev-parse", "HEAD^")
        return {
            f"commits/{source}/check-runs?check_name=ci&app_id=15368&filter=latest":
                dict(total_count=1, check_runs=[run]),
            "check-suites/55": suite,
            f"actions/workflows/plugin.yml/runs?event=push&head_sha={source}&per_page=1":
                dict(workflow_runs=[workflow]),
        }[path]

    monkeypatch.setitem(api["publish"].__globals__, "github", github)

    def build(text):
        git("checkout", "-q", "source")
        Path("ui/demo").write_text(text)
        git("commit", "-qam", "source change")
        git("push", "-q", "origin", "HEAD:refs/heads/main")
        source = git("rev-parse", "HEAD")
        workflow["head_sha"] = suite["head_sha"] = run["head_sha"] = source
        api["prepare"]()
        return source, git("rev-parse", "HEAD")

    return build, api, run, suite, workflow


def test_two_releases_keep_history_and_move_only_release_and_tag(publish):
    build, api, _, _, _ = publish
    source, first = build("first")
    assert WORKFLOW.read_bytes() == TEMPLATE.read_bytes()
    assert git("rev-parse", "HEAD^") == source
    assert git("rev-parse", "HEAD^2") == git("rev-parse", "origin/release")
    git("checkout", "-q", "source")
    api["prepare"]()
    assert git("rev-parse", "HEAD") == first
    api["publish"](source, first, 44)
    assert git("rev-parse", "origin/release") == git("ls-remote", "origin", "refs/tags/v1.0.1").split()[0] == first
    git("checkout", "-q", "source")
    api["prepare"]()
    assert git("rev-parse", "HEAD") == first
    api["publish"](source, first, 44)
    source, second = build("second")
    assert git("rev-parse", "HEAD^2") == first
    api["publish"](source, second, 44)
    assert git("rev-parse", "origin/release") == git("ls-remote", "origin", "refs/tags/v1.0.2").split()[0] == second
    assert git("rev-parse", "origin/main") == source
    for name in MANIFESTS + (LOCK,):
        assert json.loads(git("show", f"HEAD:{name}"))["version"] == "1.0.2"
        assert json.loads(git("show", f"source:{name}"))["version"] == "1.0.0"
    assert hashlib.sha256(b"first").hexdigest() in json.loads(Path(LOCK).read_text())[
        "history"][".claude/factory/ui/demo"]
    git("checkout", "-q", "source")
    git("rm", "tools/release-base", WORKFLOW)
    assert not WORKFLOW.exists() and not Path("tools/release-base").exists()
    assert git("rev-parse", "origin/release") == second


@pytest.mark.parametrize("case", [
    "red", "newer", "app", "branch", "stale", "tag", "different", "pr", "run-head",
    "suite-head", "suite-app", "repository", "pending", "job", "unknown", "superseded",
    "workflow", "dispatch", "workflow-head", "foreign-source", "suite-id", "workflow-failed", "name",
])
def test_publish_fails_closed(publish, case):
    build, api, run, suite, workflow = publish
    source, candidate = build("first")
    previous = git("rev-parse", "origin/release")
    if case == "red":
        run["conclusion"] = "failure"
    if case == "newer":
        workflow["id"] += 1
    if case == "app":
        run["app"]["id"] += 1
    if case == "pr":
        workflow["event"] = "pull_request"
    if case == "dispatch":
        workflow["event"] = "workflow_dispatch"
    if case == "workflow":
        workflow["path"] = ".github/workflows/other.yml"
    if case == "workflow-head":
        workflow["head_sha"] = previous
    if case == "foreign-source":
        workflow["head_repository"]["full_name"] = "other/swe-factory"
    if case == "suite-id":
        workflow["check_suite_id"] += 1
    if case == "workflow-failed":
        workflow["conclusion"] = "cancelled"
    if case == "name":
        run["name"] = "packaging"
    if case == "run-head":
        run["head_sha"] = previous
    if case == "suite-head":
        suite["head_sha"] = previous
    if case == "suite-app":
        suite["app"]["id"] = 18001
    if case == "repository":
        suite["repository"]["full_name"] = "other/swe-factory"
    if case == "pending":
        suite["status"] = "in_progress"
    if case == "job":
        run["id"] += 1
    if case == "unknown":
        run["details_url"] = None
    if case == "superseded":
        suite["conclusion"] = "failure"
    if case == "branch":
        suite["head_branch"] = "topic"
    if case == "stale":
        git("checkout", "-q", "source")
        git("commit", "--allow-empty", "-qm", "next")
        git("push", "-q", "origin", "HEAD:refs/heads/main")
        git("checkout", "-q", "--detach", candidate)
    if case == "tag":
        git("push", "-q", "origin", "source:refs/tags/v1.0.1")
    if case == "different":
        git("commit", "--allow-empty", "-qm", "extra")
    before = git("ls-remote", "--refs", "origin")
    with pytest.raises((ValueError, subprocess.CalledProcessError)):
        api["publish"](source, candidate, 44)
    assert git("ls-remote", "--refs", "origin") == before
    assert git("rev-parse", "origin/release") == previous


@pytest.mark.parametrize("case", ["manifest", "lock", "missing"])
def test_source_only_preview_requires_the_frozen_release_metadata(publish, case):
    build, _, _, _, _ = publish
    if case == "manifest":
        Path(MANIFESTS[1]).write_text('{"version": "1.0.5"}\n')
    if case == "lock":
        Path(LOCK).write_text("{}\n")
    if case == "missing":
        Path("tools/release-base").unlink()
    previous = git("rev-parse", "origin/release")
    with pytest.raises((ValueError, subprocess.CalledProcessError, FileNotFoundError)):
        build("unexpected")
    assert git("rev-parse", "origin/release") == previous
