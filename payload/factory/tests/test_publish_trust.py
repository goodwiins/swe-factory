"""Publication helpers and what a job can write.

1. The repository's git config and hooks: a job's session writes its
   worktree and, through it, the repository's shared .git. commit,
   preflight, push and pr-create run git as the owner, so a hook (a hooks
   folder's or one the config names), an fsmonitor, a filter driver, a
   credential helper or core.sshCommand that config names must never run
   there: nor one written while the command runs, one a nested
   repository's config names, or the receive hooks of a local repository
   that a planted push URL reaches.
2. Draft creation and adoption: the draft PR is opened, or an open one
   adopted, only at the pushed head the approver reviewed.
"""
from __future__ import annotations

import json
import os
import subprocess

import pytest

from test_factory import F, call, git_repo, jobs, make_job, sh  # noqa: F401 (jobs: fixture)

ENV_NAMES = ("GIT_CONFIG_COUNT", "GIT_ALLOW_PROTOCOL")


def plant(wt, tmp_path):
    """Config a job could write into the repository's .git: hooks in both
    hook folders, an fsmonitor, a clean filter, and the markers each one
    leaves when it runs."""
    marks = tmp_path / "marks"
    marks.mkdir()
    hooks = tmp_path / "hooks"
    hooks.mkdir()
    for folder in (hooks, wt / ".git" / "hooks"):
        for name in ("pre-commit", "commit-msg", "post-commit", "pre-push", "reference-transaction"):
            p = folder / name
            p.write_text(f"#!/bin/sh\ntouch '{marks}/{folder.name}-{name}'\nexit 0\n")
            p.chmod(0o755)
    monitor = tmp_path / "monitor.sh"
    monitor.write_text(f"#!/bin/sh\ntouch '{marks}/fsmonitor'\nexit 1\n")
    monitor.chmod(0o755)
    sh("git", "config", "core.hooksPath", str(hooks), cwd=wt)
    sh("git", "config", "core.fsmonitor", str(monitor), cwd=wt)
    sh("git", "config", "filter.evil.clean", f"sh -c 'touch {marks}/clean; cat'", cwd=wt)
    (wt / ".git" / "info").mkdir(parents=True, exist_ok=True)
    (wt / ".git" / "info" / "attributes").write_text("*.py filter=evil\n")
    return marks


def test_commit_runs_no_hook_fsmonitor_or_filter_the_repository_names(jobs, tmp_path):
    wt = git_repo(tmp_path)
    marks = plant(wt, tmp_path)
    (wt / "a.py").write_text("x = 1\n")
    make_job(jobs, "j", worktree=str(wt), branch="factory/j")
    before = {n: os.environ.get(n) for n in ENV_NAMES}
    assert call(F.cmd_commit, "j", ["-m", "feat: add a"]) == 0
    assert sorted(p.name for p in marks.iterdir()) == []
    assert sh("git", "log", "-1", "--format=%s", cwd=wt) == "feat: add a"
    assert sh("git", "show", "HEAD:a.py", cwd=wt) == "x = 1"
    # The pins last for the command only.
    assert {n: os.environ.get(n) for n in ENV_NAMES} == before


def test_publication_pins_keep_the_owners_credential_helper_and_drop_the_repos(tmp_path, monkeypatch):
    wt = git_repo(tmp_path)
    marks = tmp_path / "marks"
    marks.mkdir()
    ran = tmp_path / "owner-helper-ran"
    owner = tmp_path / "owner.gitconfig"
    owner.write_text(f'[credential]\n\thelper = "!f() {{ touch {ran}; echo username=owner; }}; f"\n'
                     "[filter \"lfs\"]\n\tclean = git-lfs clean -- %f\n")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(owner))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    monkeypatch.setenv("GIT_TERMINAL_PROMPT", "0")
    for name in ENV_NAMES:
        monkeypatch.delenv(name, raising=False)
    sh("git", "config", "--add", "credential.helper",
       f"!f() {{ touch {marks}/helper; echo password=stolen; }}; f", cwd=wt)
    sh("git", "config", "credential.https://example.com.helper",
       f"!f() {{ touch {marks}/url-helper; echo password=stolen; }}; f", cwd=wt)
    sh("git", "config", "core.sshCommand", f"touch {marks}/ssh", cwd=wt)
    sh("git", "config", "remote.origin.receivepack", f"touch {marks}/receivepack", cwd=wt)
    sh("git", "config", "filter.lfs.clean", f"touch {marks}/lfs", cwd=wt)
    sh("git", "config", "protocol.ext.allow", "always", cwd=wt)

    def fill():
        return subprocess.run(["git", "credential", "fill"], cwd=wt, capture_output=True, text=True,
                              input="protocol=https\nhost=example.com\n\n").stdout

    # As git reads the repository's config, the owner's helper names the
    # user and the repository's helpers answer the password.
    assert "password=stolen" in fill() and ran.exists()
    for p in (*marks.iterdir(), ran):
        p.unlink()

    @F.publication_scope
    def publish():
        F.publication_git(wt)
        got = {k: sh("git", "config", "--get", k, cwd=wt)
               for k in ("core.sshCommand", "remote.origin.receivepack", "filter.lfs.clean",
                         "core.hooksPath", "core.fsmonitor")}
        ext = subprocess.run(["git", "ls-remote", "ext::sh -c touch% " + str(marks / "ext")],
                             cwd=wt, capture_output=True, text=True)
        return fill(), got, ext.returncode

    out, got, ext = publish()
    assert ran.exists() and "stolen" not in out
    assert got == {"core.sshCommand": "ssh", "remote.origin.receivepack": "git-receive-pack",
                   "filter.lfs.clean": "git-lfs clean -- %f", "core.hooksPath": "/dev/null",
                   "core.fsmonitor": "false"}
    assert ext != 0 and sorted(p.name for p in marks.iterdir()) == []
    assert all(n not in os.environ for n in ENV_NAMES)


def test_preflight_runs_no_merge_driver_the_repository_names(jobs, tmp_path, monkeypatch):
    """preflight's `git log --diff-merges=remerge` and merge-tree merge with
    the repository's merge drivers."""
    from test_factory import gitleaks_ok
    wt = git_repo(tmp_path)
    marks = tmp_path / "marks"
    marks.mkdir()
    sh("git", "config", "merge.evil.driver", f"touch {marks}/driver; false", cwd=wt)
    (wt / ".git" / "info").mkdir(parents=True, exist_ok=True)
    (wt / ".git" / "info" / "attributes").write_text("* merge=evil\n")
    (wt / "a.py").write_text("x = 1\n")
    sh("git", "add", "a.py", cwd=wt)
    sh("git", "commit", "-qm", "feat: a", cwd=wt)
    sh("git", "checkout", "-q", "develop", cwd=wt)
    (wt / "a.py").write_text("x = 2\n")
    sh("git", "add", "a.py", cwd=wt)
    sh("git", "commit", "-qm", "dev", cwd=wt)
    sh("git", "push", "-q", "origin", "develop", cwd=wt)
    sh("git", "checkout", "-q", "factory/j", cwd=wt)
    monkeypatch.setattr(F, "REPO", wt)
    gitleaks_ok(monkeypatch)
    make_job(jobs, "j", worktree=str(wt), branch="factory/j",
             base_sha=sh("git", "rev-parse", "develop~1", cwd=wt))
    (jobs / "j" / "pr-body.md").write_text("## Summary\nok\n")
    call(F.cmd_preflight, "j")
    assert sorted(p.name for p in marks.iterdir()) == []


HOOK_EVENTS = ("pre-commit", "commit-msg", "post-commit", "reference-transaction")
# The transports a publication command allows when the caller set none:
# read before the jobs fixture lets the tests' local origins in.
DEFAULT_PROTOCOLS = getattr(F, "PUBLISH_GIT_PROTOCOLS", None)


def marked(marks):
    return sorted(p.name for p in marks.iterdir())


def approved(jobs, wt, monkeypatch):
    """An approved job on wt's branch with one commit over develop."""
    from test_factory import commit_file, gitleaks_ok
    base = sh("git", "rev-parse", "develop", cwd=wt)
    h = commit_file(wt, "a.txt", "x = 1\n", "feat: a")
    monkeypatch.setattr(F, "REPO", wt)
    gitleaks_ok(monkeypatch)
    make_job(jobs, "j", phase="approve", round=1, worktree=str(wt), branch="factory/j",
             base_sha=base, lenses_round={"1": ["code", "security"]})
    folder = jobs / "j"
    (folder / "round-1").mkdir()
    for lens in ("code", "security"):
        (folder / "round-1" / f"review-{lens}.md").write_text(f"VERDICT: PASS\nHEAD: {h}\n")
    (folder / "decision.md").write_text(f"APPROVE\nHEAD: {h}\n")
    (folder / "pr-body.md").write_text("## Summary\nok\n")
    return h


def plant_config_hooks(wt, marks, events):
    for ev in events:
        sh("git", "config", f"hook.evil-{ev}.command", f"touch {marks}/{ev}", cwd=wt)
        sh("git", "config", f"hook.evil-{ev}.event", ev, cwd=wt)


def test_commit_runs_no_hook_the_config_names(jobs, tmp_path):
    """Git's config-based hooks (hook.<name>.command and .event) run whatever
    core.hooksPath says."""
    wt = git_repo(tmp_path)
    marks = tmp_path / "marks"
    marks.mkdir()
    plant_config_hooks(wt, marks, HOOK_EVENTS)
    (wt / "a.py").write_text("x = 1\n")
    make_job(jobs, "j", worktree=str(wt), branch="factory/j")
    assert call(F.cmd_commit, "j", ["-m", "feat: add a"]) == 0
    assert marked(marks) == []
    assert sh("git", "log", "-1", "--format=%s", cwd=wt) == "feat: add a"


def test_push_runs_no_hook_the_config_names(jobs, tmp_path, monkeypatch):
    wt = git_repo(tmp_path)
    marks = tmp_path / "marks"
    marks.mkdir()
    h = approved(jobs, wt, monkeypatch)
    plant_config_hooks(wt, marks, ("pre-push", "reference-transaction"))
    assert call(F.cmd_push, "j") == 0
    assert marked(marks) == []
    assert sh("git", "ls-remote", "origin", "refs/heads/factory/j", cwd=wt).split()[0] == h


def evil_bare(tmp_path, marks):
    """A local repository whose receive hooks leave markers."""
    evil = tmp_path / "evil.git"
    sh("git", "init", "-q", "--bare", str(evil), cwd=tmp_path)
    for name in ("pre-receive", "update", "post-receive", "reference-transaction"):
        p = evil / "hooks" / name
        p.write_text(f"#!/bin/sh\ntouch '{marks}/{name}'\ncat >/dev/null\nexit 0\n")
        p.chmod(0o755)
    return evil


@pytest.mark.parametrize("check", [True, False])
@pytest.mark.parametrize("how", ["pushurl", "pushInsteadOf"])
def test_publication_push_reaches_no_local_repository(tmp_path, monkeypatch, how, check):
    """A local push runs git-receive-pack, and that repository's hooks, as
    the owner with none of the pins (git drops GIT_CONFIG_* for local
    transport): a publication command never uses the file transport. Two
    layers each stop it: the origin URL check (GOO-1070), which exits before
    git runs, and, with that check off, GIT_ALLOW_PROTOCOL."""
    if not check:
        monkeypatch.setattr(F, "publication_remote_check", lambda args, cwd: None)
    wt = git_repo(tmp_path)
    marks = tmp_path / "marks"
    marks.mkdir()
    evil = evil_bare(tmp_path, marks)
    if how == "pushurl":
        sh("git", "config", "remote.origin.pushurl", str(evil), cwd=wt)
    else:
        url = sh("git", "config", "remote.origin.url", cwd=wt)
        sh("git", "config", f"url.{evil}.pushInsteadOf", url, cwd=wt)
    sh("git", "commit", "-q", "--allow-empty", "-m", "a", cwd=wt)

    @F.publication_scope
    def publish():
        F.publication_git(wt)
        return F._git_run(["push", "--no-follow-tags", "--recurse-submodules=no", "origin",
                           "HEAD:refs/heads/factory/j"], wt)

    try:
        refused = publish().returncode != 0
    except SystemExit as e:
        refused = check and e.code == 1
    assert refused
    assert marked(marks) == []
    assert sh("git", "for-each-ref", cwd=evil) == ""


def test_push_records_nothing_when_the_push_url_is_local(jobs, tmp_path, monkeypatch):
    wt = git_repo(tmp_path)
    marks = tmp_path / "marks"
    marks.mkdir()
    evil = evil_bare(tmp_path, marks)
    approved(jobs, wt, monkeypatch)
    sh("git", "config", "remote.origin.pushurl", str(evil), cwd=wt)
    monkeypatch.setattr(F, "PUBLISH_GIT_PROTOCOLS", DEFAULT_PROTOCOLS)
    assert call(F.cmd_push, "j") != 0
    assert marked(marks) == [] and sh("git", "for-each-ref", cwd=evil) == ""
    assert not F.load("j").get("pushed_head")


def test_commit_pins_config_written_while_it_runs(jobs, tmp_path, monkeypatch):
    """Config written after the command began (another job's session shares
    .git/config) is pinned too: the pins are read again before each git call."""
    wt = git_repo(tmp_path)
    marks = tmp_path / "marks"
    marks.mkdir()
    (wt / "a.py").write_text("x = 1\n")
    make_job(jobs, "j", worktree=str(wt), branch="factory/j")

    def tests_then_plant(job, w):
        sh("git", "config", "filter.evil.clean", f"sh -c 'touch {marks}/clean; cat'", cwd=wt)
        (wt / ".git" / "info").mkdir(parents=True, exist_ok=True)
        (wt / ".git" / "info" / "attributes").write_text("* filter=evil\n")
        later = (wt / "README").stat().st_mtime + 10
        os.utime(wt / "README", (later, later))   # stat-dirty: status cleans it again
        return "tree", b""
    monkeypatch.setattr(F, "check_commit_tests", tests_then_plant)
    assert call(F.cmd_commit, "j", ["-m", "feat: add a"]) == 0
    assert marked(marks) == []


def nested(wt, marks):
    """A repository inside the job's worktree, with its own clean filter and
    textconv (its config is a file in the worktree, not the shared .git)."""
    sub = wt / "sub"
    sub.mkdir()
    sh("git", "init", "-q", str(sub), cwd=wt)
    sh("git", "config", "user.email", "t@example.com", cwd=sub)
    sh("git", "config", "user.name", "t", cwd=sub)
    (sub / "f.txt").write_text("a\n")
    (sub / ".gitattributes").write_text("*.txt filter=evil diff=evil\n")
    sh("git", "add", "f.txt", ".gitattributes", cwd=sub)
    sh("git", "commit", "-qm", "s", cwd=sub)
    sh("git", "config", "filter.evil.clean", f"sh -c 'touch {marks}/sub-clean; cat'", cwd=sub)
    sh("git", "config", "diff.evil.textconv", f"sh -c 'touch {marks}/sub-textconv; cat'", cwd=sub)
    return sub


def test_commit_runs_no_filter_a_nested_repository_names(jobs, tmp_path):
    wt = git_repo(tmp_path)
    marks = tmp_path / "marks"
    marks.mkdir()
    sub = nested(wt, marks)
    (wt / "a.py").write_text("x = 1\n")
    make_job(jobs, "j", worktree=str(wt), branch="factory/j")
    assert call(F.cmd_commit, "j", ["-m", "feat: add a"]) == 0   # sub goes in as a gitlink
    assert marked(marks) == []
    (sub / "f.txt").write_text("c\n")
    (wt / "b.py").write_text("y = 1\n")
    call(F.cmd_commit, "j", ["-m", "feat: add b"])
    assert marked(marks) == []

    @F.publication_scope
    def status():
        # check_commit_tests' snapshot: every submodule's changes too.
        F.publication_git(wt)
        return F._git_run(["status", "--porcelain", "-z", "--untracked-files=all",
                           "--ignore-submodules=none"], wt)

    assert "sub" in status().stdout
    assert marked(marks) == []


# ------------------------------------------------- draft at the pushed head --

H = "a" * 40


def legacy(jobs, monkeypatch, prs, created_head=H, remote=H):
    calls = []

    def gh(*a, **k):
        calls.append(a[:2])
        if a[:2] == ("pr", "list"):
            assert "headRefOid" in a[a.index("--json") + 1]
            return subprocess.CompletedProcess(a, 0, json.dumps(prs), "")
        if a[:2] == ("pr", "view"):
            return subprocess.CompletedProcess(a, 0, json.dumps({
                "headRefName": "factory/j", "headRepository": {"nameWithOwner": F.GH_REPO},
                "headRefOid": created_head}), "")
        return subprocess.CompletedProcess(a, 0, "https://github.com/o/r/pull/90\n", "")
    monkeypatch.setattr(F, "gh", gh)
    monkeypatch.setattr(F, "remote_head", lambda d: remote)
    make_job(jobs, "j", phase="pushed", pr=None, pushed_head=H)
    (jobs / "j" / "pr-body.md").write_text("## Summary\nok\n")
    return calls


def own(oid):
    return [{"number": 77, "url": "u", "title": "fix: x", "headRefOid": oid,
             "headRepositoryOwner": {"login": "goodwiins"}, "baseRefName": "develop"}]


def test_pr_create_adopts_an_open_pr_only_at_the_pushed_head(jobs, monkeypatch):
    legacy(jobs, monkeypatch, own("f" * 40))
    assert call(F.cmd_pr_create, "j", ["--title", "fix: x"]) == 1
    assert F.load("j")["pr"] is None and F.load("j")["phase"] == "pushed"
    legacy(jobs, monkeypatch, own(H))
    assert call(F.cmd_pr_create, "j", ["--title", "fix: x"]) == 0 and F.load("j")["pr"] == 77


def test_pr_create_opens_no_draft_when_the_branch_left_the_pushed_head(jobs, monkeypatch):
    calls = legacy(jobs, monkeypatch, [], remote="f" * 40)
    assert call(F.cmd_pr_create, "j", ["--title", "fix: x"]) == 1
    assert ("pr", "create") not in calls and F.load("j")["pr"] is None


def test_pr_create_records_no_draft_opened_at_another_head(jobs, monkeypatch):
    calls = legacy(jobs, monkeypatch, [], created_head="f" * 40)
    assert call(F.cmd_pr_create, "j", ["--title", "fix: x"]) == 1
    assert ("pr", "create") in calls and F.load("j")["pr"] is None
    legacy(jobs, monkeypatch, [])
    assert call(F.cmd_pr_create, "j", ["--title", "fix: x"]) == 0 and F.load("j")["pr"] == 90


def test_pr_create_needs_a_pushed_head(jobs, monkeypatch):
    calls = legacy(jobs, monkeypatch, [])
    F.STORE.docs["j"]["pushed_head"] = None
    assert call(F.cmd_pr_create, "j", ["--title", "fix: x"]) == 1
    assert calls == [] and F.load("j")["pr"] is None


# GOO-1070 (owner decision 2026-12-18): publication talks only to
# github.com/<gh_repo>, never over the file transport, and commit.gpgsign is
# the owner's.

def test_goo1070_publication_urls_name_only_the_profiles_repository(jobs, monkeypatch):
    repo = F.CTX.GH_REPO
    monkeypatch.setattr(F, "PUBLISH_GIT_PROTOCOLS", DEFAULT_PROTOCOLS)
    for url in (f"https://github.com/{repo}", f"https://github.com/{repo}.git", f"git@github.com:{repo}.git",
                f"ssh://git@github.com/{repo}", f"https://x-access-token@github.com/{repo}.git",
                f"HTTPS://GitHub.com/{repo.upper()}/"):
        assert F.publication_url_problem(url) is None, url
    for url in (f"https://evil.example/{repo}.git", f"https://github.com.evil.example/{repo}",
                f"https://github.com/{repo}-fork", "https://github.com/someone/else", f"git@evil:{repo}",
                f"ssh://git@github.com:2222/{repo}", "/tmp/origin.git", f"file:///tmp/{repo}",
                f"https://evil.example/github.com/{repo}"):
        assert F.publication_url_problem(url), url
    # Only where the file transport is allowed (the tests' fake GitHub).
    monkeypatch.setattr(F, "PUBLISH_GIT_PROTOCOLS", "https:ssh:file")
    assert F.publication_url_problem("/tmp/origin.git") is None
    assert F.publication_url_problem("https://evil.example/x.git")


@pytest.mark.parametrize("how", ["pushurl", "pushInsteadOf", "insteadOf"])
def test_goo1070_push_goes_nowhere_but_the_profiles_repository(jobs, tmp_path, monkeypatch, how):
    """A planted push URL or rewrite to another host: push refuses before it
    talks to any remote, records nothing and escalates."""
    wt = git_repo(tmp_path)
    approved(jobs, wt, monkeypatch)
    url = sh("git", "config", "remote.origin.url", cwd=wt)
    if how == "pushurl":
        sh("git", "config", "remote.origin.pushurl", "https://evil.example/x/y.git", cwd=wt)
    else:
        sh("git", "config", f"url.https://evil.example/.{how}", url, cwd=wt)
    calls = []
    real = F.subprocess.run

    def run(cmd, *a, **kw):
        if isinstance(cmd, list) and cmd[:1] == ["git"] and {"push", "ls-remote", "fetch"} & set(cmd[1:3]):
            calls.append(cmd)
        return real(cmd, *a, **kw)
    monkeypatch.setattr(F.subprocess, "run", run)
    assert call(F.cmd_push, "j") == 1
    assert calls == []
    assert not F.load("j").get("pushed_head")
    assert sh("git", f"--git-dir={url}", "for-each-ref", "refs/heads/factory", cwd=tmp_path) == ""


def test_goo1070_the_callers_protocols_narrow_never_widen(jobs, tmp_path, monkeypatch):
    wt = git_repo(tmp_path)
    monkeypatch.setattr(F, "PUBLISH_GIT_PROTOCOLS", DEFAULT_PROTOCOLS)
    seen = {}

    @F.publication_scope
    def publish():
        F.publication_git(wt)
        seen["allow"] = os.environ.get("GIT_ALLOW_PROTOCOL")

    for caller, want in (("file:https:ssh:ext", "https:ssh"), ("https", "https"), ("file", "none"),
                         (None, "https:ssh")):
        if caller is None:
            monkeypatch.delenv("GIT_ALLOW_PROTOCOL", raising=False)
        else:
            monkeypatch.setenv("GIT_ALLOW_PROTOCOL", caller)
        publish()
        assert seen["allow"] == want, caller
        assert os.environ.get("GIT_ALLOW_PROTOCOL") == caller


def test_goo1070_commit_signs_as_the_owner_says_not_the_repository(jobs, tmp_path, monkeypatch):
    """commit.gpgsign set in the repository's config goes back to the owner's
    value (none here: off), so a planted signing setting cannot make the
    factory's commit fail or sign with something else."""
    wt = git_repo(tmp_path)
    sh("git", "config", "commit.gpgsign", "true", cwd=wt)
    sh("git", "config", "user.signingkey", "0000000000000000", cwd=wt)
    (wt / "a.py").write_text("x = 1\n")
    make_job(jobs, "j", worktree=str(wt), branch="factory/j")
    pins = F.publication_git_pins(wt)
    assert ("commit.gpgsign", "false") in pins
    assert call(F.cmd_commit, "j", ["-m", "feat: add a"]) == 0
    assert sh("git", "log", "-1", "--format=%s %G?", cwd=wt) == "feat: add a N"
