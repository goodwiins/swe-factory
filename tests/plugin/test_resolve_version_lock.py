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


def git(*args):
    return subprocess.check_output(["git", *args], text=True).strip()


@pytest.fixture
def merge(tmp_path, monkeypatch):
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
