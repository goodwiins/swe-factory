"""Repo profiles (phase 2): factory/repos/<name>.json, `F init --repo`,
NOUS as the default, the multi-repo Linear store, the profile-driven lenses,
the related-tests lanes, and the guards on both repos.

Run from the checkout: ./run-tests.sh test_repos.py
"""
import importlib.machinery
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

BIN = Path(__file__).resolve().parent.parent / "bin"
REPOS = BIN.parent / "repos"
PY39 = "/usr/bin/python3" if os.path.exists("/usr/bin/python3") else sys.executable
JOB = "2026-11-30-profile-job"
# Related tests and the edit hook's lint run builder commands under
# sandbox-exec; elsewhere they report "macOS builder command sandbox
# unavailable" and run nothing.
needs_builder_sandbox = pytest.mark.skipif(
    sys.platform != "darwin" or not Path("/usr/bin/sandbox-exec").exists(),
    reason="requires the macOS builder sandbox")


def load_module(name: str, path: Path):
    loader = importlib.machinery.SourceFileLoader(name, str(path))
    spec = importlib.util.spec_from_loader(name, loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


F = load_module("factory_repos", BIN / os.environ.get("FACTORY_BIN", "factory"))
G = load_module("gh_guard_repos", BIN / "gh-guard")
RT = load_module("related_repos", BIN / "factory-related-tests")


def call(fn, *args):
    try:
        fn(*args)
    except SystemExit as e:
        return e.code if isinstance(e.code, int) else (0 if e.code is None else 2)
    return 0


def sh(*cmd, cwd=None):
    return subprocess.run(cmd, cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()


class FakeLinear:
    def __init__(self):
        self.docs, self.issues = {}, []
        # Issue labels and Linear projects ({"id", "name"}), for claimable
        # and init --autonomous (GOO-879); `failing` names calls that fail.
        self.tags, self.projects, self.failing = {}, {}, set()

    def comment_window(self, issues):
        return {i: [{"body": "Owner: retry", "createdAt": "2026-12-01T10:00:01Z", "user": "me"}]
                for i in issues}

    def viewer_id(self):
        return "me"

    def issue_labels(self, linear):
        return list(self.tags.get(linear, []))

    def issue_projects(self, linears):
        if "issue_projects" in self.failing:
            raise F.StoreError("Linear unreachable: test offline")
        return {i.upper(): dict(self.projects[i]) for i in linears if i in self.projects}

    def get(self, job):
        d = self.docs.get(job)
        return json.loads(json.dumps(d)) if d else None

    def list(self):
        return [json.loads(json.dumps(d)) for d in self.docs.values()]

    def write(self, doc):
        self.docs[doc["id"]] = json.loads(json.dumps(doc))

    def create_issue(self, title, body):
        self.issues.append((title, F.LINEAR_TEAM, F.LINEAR_PROJECT))
        return f"GOO-{9000 + len(self.issues)}"

    def put_doc(self, linear, doc_id, title, content):
        return {"id": doc_id or "doc-1", "url": "https://linear.example/doc-1"}


@pytest.fixture
def fx(tmp_path, monkeypatch):
    """The helper on a temp factory folder, NOUS constants restored after."""
    for k in F.CLAUDE_ENV + F.CODEX_ENV:
        monkeypatch.delenv(k, raising=False)
    for k in F.REPO_KEYS:
        monkeypatch.setattr(F, k, getattr(F, k))   # undone after the test
    monkeypatch.setattr(F, "HOME", tmp_path / "home")
    # GOO-1083: these escalated jobs are built by hand, with no asked_q (test_factory's jobs fixture).
    monkeypatch.setattr(F, "ANSWER_NEEDS_ASKED_Q", False, raising=False)
    # GOO-899: the loop skips a job whose repo folder is not on this Mac;
    # here both shipped profiles' folders are (a test removes one).
    for repo in ("RAG_system", "swe-factory"):
        (tmp_path / "home" / "development" / repo).mkdir(parents=True)
    monkeypatch.setattr(F, "_PENDING_JOB", [None])
    monkeypatch.setattr(F, "FACTORY", tmp_path)
    monkeypatch.setattr(F, "JOBS", tmp_path / "jobs")
    monkeypatch.setattr(F, "VENVS", tmp_path / "venvs")
    for name, rel in (("VERIFY_MODE_FILE", "verify.mode"), ("PAR_MODE_FILE", "parallel.mode"),
                      ("PAR_LOG", "parallel-log.jsonl"), ("PAR_LOCK", "parallel.lock"),
                      ("PAR_GIT_LOCK", "git.lock"), ("CI_STALE_MODE_FILE", "ci-stale.mode"),
                      ("CI_STALE_LOG", "ci-stale-log.jsonl")):
        monkeypatch.setattr(F, name, tmp_path / rel, raising=False)
    monkeypatch.setattr(F, "STORE", FakeLinear())
    monkeypatch.setattr(F, "SETTLE", 0)
    monkeypatch.setattr(F, "claude_ancestor", lambda: None, raising=False)
    monkeypatch.setattr(F, "process_ancestor", lambda commands: None)
    monkeypatch.setenv("FACTORY_HOST", "mini")
    (tmp_path / "jobs").mkdir()
    return tmp_path


def stub_git(monkeypatch):
    calls = []

    def fake(*a, **k):
        calls.append((a, Path(k["cwd"]) if k.get("cwd") else F.REPO))
        return "b" * 40 if a[0] == "rev-parse" else ""
    monkeypatch.setattr(F, "git", fake)
    return calls


# ------------------------------------------------------------ profiles --

def test_shipped_profiles_load_and_nous_mirrors_the_builtin_constants():
    assert F.profile_names()[:1] == ["nous"] and "swe-factory" in F.profile_names()
    nous = F.read_profile("nous")
    assert {k: nous[k] for k in F.builtin_profile()} == F.builtin_profile()
    assert (nous["base"], nous["gh_repo"], nous["linear"]) == (
        "develop", "goodwiins/NOUS-Research-Assistant", {"team": "GOO", "project": "NOUS"})
    swe = F.read_profile("swe-factory")
    assert (swe["base"], swe["gh_repo"], swe["path"]) == ("main", "goodwiins/swe-factory",
                                                          "~/development/swe-factory")
    assert swe["linear"] == {"team": "GOO", "project": "SWE Factory",
                             "project_id": "dbb4d8da-28a9-4d01-9371-d1308ae15f44"}
    # GOO-879: the SWE factory's own repo is manual-only, NOUS is not.
    assert swe["autonomous"] is False and nous["autonomous"] is True
    assert swe["ui_path"] is None and swe["features"] == {"verify": False, "ci_stale": False}
    assert "ui" not in swe["lenses"] and "ux" not in swe["lenses"]
    assert swe["related_tests"]["mapping"] == "lanes"
    # GOO-877: a change outside every lane runs the plugin tests
    assert swe["related_tests"]["unit_lane"] == "plugin"
    assert "plugin" in [lane["name"] for lane in swe["related_tests"]["lanes"]]
    # GOO-1042: a helper change runs the dashboard's field-list test, which
    # CI ran only in its dashboard job, after the push.
    lanes = swe["related_tests"]["lanes"]
    for f in ("payload/factory/bin/factory", "payload/factory/bin/helper/jobs.py",
              "ui/factory_ui/readers/jobs.py"):
        hit = [lane for lane in lanes if f.startswith(tuple(lane["paths"]))
               and "ui/tests/test_job_detail.py::test_every_helper_field_is_shown_or_never_shown"
               in lane["argv"]]
        assert len(hit) == 1 and hit[0]["pytest_python"] == "3.12", (f, hit)
    # NOUS's build prompt is the text related-tests reads as `Backend venv:`.
    assert nous["build_prompt"].startswith("Backend venv: the shared backend/.venv is stale")


def test_nous_is_spelled_as_github_returns_it_and_its_jobs_keep_their_key(fx):
    """GOO-876: NOUS's profile named Goodwiinz/NOUS-Research-Assistant, the
    owner's old login, while GitHub returns goodwiins/NOUS-Research-Assistant.
    The old spelling stays the url every NOUS job sits under in Linear (the
    jobs made so far, and the ones helpers on other Macs look up)."""
    raw = json.loads((REPOS / "nous.json").read_text())
    assert raw["gh_repo"] == F.GH_REPO == "goodwiins/NOUS-Research-Assistant"
    assert raw["gh_owner"] == F.GH_OWNER == "goodwiins"
    assert F.JOB_URL == "https://github.com/Goodwiinz/NOUS-Research-Assistant/tree/factory/"
    assert F.job_urls()[0] == ("nous", F.JOB_URL)
    # The old spelling is NOUS (an older helper's draft_intent), never another repo.
    assert F.same_gh_repo("Goodwiinz/NOUS-Research-Assistant")
    with F.repo_ctx("swe-factory"):
        assert F.same_gh_repo("goodwiins/swe-factory")
        assert not F.same_gh_repo("Goodwiinz/NOUS-Research-Assistant")
        assert not F.same_gh_repo("goodwiins/NOUS-Research-Assistant")


@pytest.mark.parametrize("bad", [
    {"name": "other"},                                       # name differs from the file
    {"base": "../main"}, {"base": "-x"}, {"base": "a..b"},   # unsafe base names
    {"gh_repo": "no-slash"}, {"path": "/abs/path"},
    {"linear": {"team": "goo", "project": "X"}}, {"linear": {"team": "GOO", "project": 'a"b'}},
    {"ui_path": "("}, {"features": {"verify": "yes"}},
    # GOO-868 (15): fields the helper and the agents read were never checked.
    {"path": "~/../../etc"}, {"path": "~/dev/../x"}, {"path": "dev/x"},
    {"gh_owner": "bad owner"}, {"gh_owner": 5}, {"gh_owner": "-x"},
    # GOO-825 (G6): only GitHub's own no-reply form of an account's address.
    {"commit_email": "jane@corp.com"}, {"commit_email": "goodwiins@users.noreply.github.com"},
    {"commit_email": "1+a@users.noreply.github.com.evil.com"}, {"commit_email": ""}, {"commit_email": 5},
    {"commit_email": "1+a@users.noreply.github.com\n"},
    {"lenses": ["code", "nope"]}, {"lenses": "code"}, {"lenses": []},
    {"public": "yes"}, {"related_tests": "x"}, {"lint": []}, {"build_prompt": 5},
    # GOO-879 and GOO-885: the autonomous flag, the sync Mac, the project id.
    {"autonomous": "false"}, {"autonomous": 0}, {"autonomous": None},
    {"sync_host": "Mac Mini"}, {"sync_host": 5}, {"sync_host": ""},
    {"linear": {"team": "GOO", "project": "SWE Factory", "project_id": "P-GOO-4"}},
    {"linear": {"team": "GOO", "project": "SWE Factory", "project_id": 4}},
    # GOO-891: a lanes profile with no unit lane, or one that names no lane.
    {"related_tests": {"mapping": "lanes", "lanes": [{"name": "plugin"}]}},
    {"related_tests": {"mapping": "lanes", "unit_lane": "unit", "lanes": [{"name": "plugin"}]}},
])
def test_a_malformed_profile_is_refused(fx, monkeypatch, bad):
    d = fx / "repos"
    d.mkdir()
    prof = json.loads((REPOS / "swe-factory.json").read_text())
    prof.update(bad)
    (d / "swe-factory.json").write_text(json.dumps(prof))
    monkeypatch.setattr(F, "REPOS_DIR", d)
    with pytest.raises(F.ProfileError):
        F.read_profile("swe-factory")
    assert call(F.use_repo, "swe-factory") == 2 and F.REPO_NAME == "nous"


GOOD_DOCS = {"script": "s/check.py", "argv": ["python3", "-I", "s/check.py", "--strict"],
             "paths": ["README.md", "docs/guides/"], "timeout": 120}


@pytest.mark.parametrize("bad", [
    "x", [], {"script": None}, {"script": 5},
    {"script": "/abs/check.py", "argv": ["python3", "/abs/check.py"]}, {"script": "../check.py"},
    {"script": "~/check.py", "argv": ["python3", "~/check.py"]}, {"script": "s/", "argv": ["s/"]},
    {"argv": ["python3", "-I"]}, {"argv": []}, {"argv": "python3 s/check.py"}, {"argv": ["s/check.py", 3]},
    {"paths": []}, {"paths": "docs/"}, {"paths": ["/etc/"]}, {"paths": ["docs/../x"]}, {"paths": [""]},
    {"timeout": 0}, {"timeout": -5}, {"timeout": float("nan")}, {"timeout": float("inf")},
    {"timeout": True}, {"timeout": "60"},
    # review round 2, item 3: one of the two used to take these
    {"script": "s/a b.py", "argv": ["python3", "s/a b.py"]}, {"script": "s/chéck.py", "argv": ["s/chéck.py"]},
    {"paths": ["docs\\guides/"]}, {"paths": ["docs/\0x"]},
])
def test_goo841_a_malformed_doc_check_is_refused(fx, monkeypatch, bad):
    """Review L2: related_tests.doc_snippets is checked where the profile is
    read, as GOO-891 checks the lanes; factory-related-tests checks it again,
    and the two refuse the same values."""
    d = fx / "repos"
    d.mkdir()
    prof = json.loads((REPOS / "nous.json").read_text())
    prof["related_tests"]["doc_snippets"] = dict(GOOD_DOCS, **bad) if isinstance(bad, dict) else bad
    (d / "nous.json").write_text(json.dumps(prof))
    monkeypatch.setattr(F, "REPOS_DIR", d)
    with pytest.raises(F.ProfileError, match="doc_snippets"):
        F.read_profile("nous")
    if isinstance(bad, dict):  # the gate refuses it too: a failed gate, not an internal error
        mod = load_module("related_goo841", BIN / "factory-related-tests")
        got = mod.doc_snippets_of(str(fx), {}, prof)
        assert got == (None, "repo profile nous has a malformed related_tests doc_snippets"), bad


def test_goo841_a_good_doc_check_loads(fx, monkeypatch):
    d = fx / "repos"
    d.mkdir()
    prof = json.loads((REPOS / "nous.json").read_text())
    for ds in (GOOD_DOCS, {k: v for k, v in GOOD_DOCS.items() if k != "timeout"}, dict(GOOD_DOCS, timeout=0.5)):
        prof["related_tests"]["doc_snippets"] = ds
        (d / "nous.json").write_text(json.dumps(prof))
        monkeypatch.setattr(F, "REPOS_DIR", d)
        assert F.read_profile("nous")["related_tests"]["doc_snippets"] == ds
        # the gate takes what the helper loads
        mod = load_module("related_goo841_good", BIN / "factory-related-tests")
        assert mod.doc_snippets_of(str(fx), {}, prof) == (ds, "")


def test_a_profile_owner_is_compared_in_lower_case(fx, monkeypatch):
    """GOO-868 (9): GitHub logins are case-insensitive; a profile writing
    the owner `GoodWiins` made every owner check fail."""
    d = fx / "repos"
    d.mkdir()
    prof = json.loads((REPOS / "swe-factory.json").read_text())
    prof["gh_owner"] = "GoodWiins"
    (d / "swe-factory.json").write_text(json.dumps(prof))
    monkeypatch.setattr(F, "REPOS_DIR", d)
    assert F.read_profile("swe-factory")["gh_owner"] == "goodwiins"
    assert call(F.use_repo, "swe-factory") == 0 and F.GH_OWNER == "goodwiins"


def test_unknown_and_badly_named_profiles_are_refused(fx):
    for name in ("nope", "../nous", "Nous", ""):
        with pytest.raises(F.ProfileError):
            F.read_profile(name)
        assert call(F.use_repo, name) == 2
    assert F.REPO_NAME == "nous" and F.BASE == "origin/develop"


def test_nous_is_builtin_even_without_its_file(fx, monkeypatch):
    monkeypatch.setattr(F, "REPOS_DIR", fx / "empty")
    assert F.read_profile("nous") == F.builtin_profile()
    assert F.profile_names() == ["nous"]


def test_use_repo_switches_every_constant_and_repo_ctx_restores_them(fx):
    nous = {k: getattr(F, k) for k in F.REPO_KEYS}
    assert (nous["BASE"], nous["BASE_BRANCH"], nous["GH_REPO"]) == (
        "origin/develop", "develop", "goodwiins/NOUS-Research-Assistant")
    with F.repo_ctx("swe-factory"):
        assert F.REPO_NAME == "swe-factory" and F.BASE == "origin/main" and F.BASE_BRANCH == "main"
        assert F.REPO == fx / "home" / "development" / "swe-factory"
        assert F.WORKTREES == F.REPO / ".claude" / "worktrees"
        assert F.JOB_URL == "https://github.com/goodwiins/swe-factory/tree/factory/"
        assert (F.LINEAR_TEAM, F.LINEAR_PROJECT) == ("GOO", "SWE Factory")
        assert F.UI_PATH is None and F.CI_WORKFLOW == ".github/workflows/plugin.yml"
        assert not F.feature("verify") and not F.feature("ci_stale")
        with F.repo_ctx("nous"):
            assert {k: getattr(F, k) for k in F.REPO_KEYS} == nous
            assert F.feature("verify") and F.feature("ci_stale")
        assert F.REPO_NAME == "swe-factory"
    assert {k: getattr(F, k) for k in F.REPO_KEYS} == nous


def test_the_repo_constants_live_on_one_context_object(fx, monkeypatch):
    """GOO-882: no repo constant is a module global. F.<key> reads and sets
    F.CTX, so a patch of F.REPO_NAME is what the code reads and undoing it
    puts CTX back; repo_ctx and in_job_repo restore CTX exactly, also when
    the block raises."""
    assert not set(F.REPO_KEYS) & set(vars(F))
    assert all(getattr(F, k) is getattr(F.CTX, k) for k in F.REPO_KEYS)
    nous = {k: getattr(F.CTX, k) for k in F.REPO_KEYS}
    with monkeypatch.context() as m:
        m.setattr(F, "REPO_NAME", "swe-factory")
        assert F.CTX.REPO_NAME == "swe-factory" and not F.feature("verify")
    assert F.CTX.REPO_NAME == "nous" and F.feature("verify")
    with pytest.raises(RuntimeError):
        with F.repo_ctx("swe-factory"):
            with F.repo_ctx("nous"):
                assert {k: getattr(F.CTX, k) for k in F.REPO_KEYS} == nous
                raise RuntimeError("inside")
    assert {k: getattr(F.CTX, k) for k in F.REPO_KEYS} == nous
    seen = []
    F.in_job_repo(lambda d: seen.append((F.CTX.REPO_NAME, F.BASE)))({"repo": "swe-factory"})
    assert seen == [("swe-factory", "origin/main")] and F.CTX.BASE == "origin/develop"


def test_use_repo_keeps_the_current_repos_constants(fx, monkeypatch):
    """A test or caller that set NOUS's constants keeps them: switching to
    the repo already in use changes nothing."""
    monkeypatch.setattr(F, "REPO", fx / "elsewhere")
    F.use_repo("nous")
    assert F.REPO == fx / "elsewhere"


# ---------------------------------------------------------------- init --

def test_init_without_repo_is_todays_nous_job(fx, monkeypatch, capsys):
    calls = stub_git(monkeypatch)
    monkeypatch.setattr(F, "WORKTREES", fx / "wts")
    assert call(F.cmd_init, ["fix", "it", "--linear", "GOO-5"]) == 0
    d = json.loads(capsys.readouterr().out)
    assert "repo" not in d and "repo" not in F.STORE.docs[d["id"]]   # NOUS: today's document
    assert F.STORE.docs[d["id"]]["commit_email"] == F.COMMIT_EMAIL != ""   # GOO-825 (G6)
    assert d["base"] == "origin/develop" and d["worktree"].startswith(str(fx / "wts"))
    assert (("fetch", "origin", "develop", "--quiet"), F.REPO) in calls
    assert any(a[:2] == ("worktree", "add") and a[-1] == d["base_sha"] for a, _ in calls)


@pytest.mark.parametrize("argv", [
    ["fix", "it", "--linear", "GOO-6", "--repo", "swe-factory"],
    ["--repo", "swe-factory", "fix", "it", "--linear", "GOO-6"],
])
def test_init_with_repo_builds_on_that_repo(fx, monkeypatch, capsys, argv):
    calls = stub_git(monkeypatch)
    assert call(F.cmd_init, argv) == 0
    d = json.loads(capsys.readouterr().out)
    swe = fx / "home" / "development" / "swe-factory"
    assert d["repo"] == "swe-factory" and F.STORE.docs[d["id"]]["repo"] == "swe-factory"
    assert d["commit_email"] == F.read_profile("swe-factory")["commit_email"]
    assert d["base"] == "origin/main" and d["branch"] == f"factory/{d['id']}"
    assert d["worktree"] == str(swe / ".claude" / "worktrees" / f"factory-{d['id']}")
    assert (("fetch", "origin", "main", "--quiet"), swe) in calls
    assert not any(x in ("develop", "origin/develop") for a, _ in calls for x in a)
    assert any(a[:2] == ("worktree", "add") and a[-1] == d["base_sha"] for a, _ in calls)


@pytest.fixture
def outside_pr(fx, monkeypatch):
    """A real repo whose base moved on after PR 7 (two commits, by someone
    else) was opened. `view` is what GitHub answers for the PR."""
    origin, seed = fx / "origin", fx / "seed"
    sh("git", "init", "-q", "--bare", "-b", "develop", origin)
    sh("git", "clone", "-q", origin, seed)
    sh("git", "config", "user.email", "stranger@corp.example", cwd=seed)
    sh("git", "config", "user.name", "s", cwd=seed)

    def commit(name, text):
        (seed / name).write_text(text)
        sh("git", "add", name, cwd=seed)
        sh("git", "commit", "-qm", f"edit {name}", cwd=seed)
    sh("git", "checkout", "-q", "-b", "develop", cwd=seed)
    commit("a.txt", "one\n")
    sh("git", "push", "-q", "origin", "develop", cwd=seed)
    sh("git", "checkout", "-q", "-b", "outside", cwd=seed)
    commit("b.txt", "draft\n")
    commit("b.txt", "done\n")
    head = sh("git", "rev-parse", "HEAD", cwd=seed)
    sh("git", "push", "-q", "origin", "HEAD:refs/pull/7/head", cwd=seed)
    sh("git", "checkout", "-q", "develop", cwd=seed)
    commit("c.txt", "newer base\n")
    sh("git", "push", "-q", "origin", "develop", cwd=seed)
    repo = fx / "repo"
    sh("git", "clone", "-q", origin, repo)
    F.use_repo("nous")
    monkeypatch.setattr(F, "REPO", repo)
    monkeypatch.setattr(F, "WORKTREES", fx / "wts")
    box = SimpleNamespace(head=head, repo=repo, commit=commit, seed=seed, asked=[], view={
        "number": 7, "state": "OPEN", "baseRefName": "develop", "headRefName": "outside",
        "headRefOid": head, "isCrossRepository": False})

    def gh(*a, **k):
        box.asked.append(a)
        return subprocess.CompletedProcess(a, 0, json.dumps(box.view), "")
    monkeypatch.setattr(F, "gh", gh)
    return box


ADOPT = ["finish", "it", "--linear", "GOO-5", "--adopt", "7"]


def test_init_adopt_starts_from_the_prs_change_on_the_current_base(outside_pr, monkeypatch, capsys):
    """GOO-826 (G3): the PR's whole change is staged, not committed, so
    F commit puts it under the job's identity and every review sees it."""
    assert call(F.cmd_init, ADOPT) == 0
    d = json.loads(capsys.readouterr().out)
    wt = Path(d["worktree"])
    assert d["adopts"] == {"pr": 7, "head": outside_pr.head} == F.STORE.docs[d["id"]]["adopts"]
    assert sh("git", "rev-parse", "HEAD", cwd=wt) == d["base_sha"]
    assert sh("git", "status", "--porcelain", cwd=wt) == "A  b.txt"
    assert (wt / "b.txt").read_text() == "done\n" and (wt / "c.txt").exists()
    assert d["phase"] == "spec" and "pull request #7" in d["request"]
    # GitHub is only read: the original PR is never closed or commented on.
    assert [a[:2] for a in outside_pr.asked] == [("pr", "view")]
    monkeypatch.setattr(F, "check_commit_tests", lambda job, wt: (None, b""))   # as test_factory's jobs
    assert call(F.cmd_commit, d["id"], ["-m", "fix: finish the outside change"]) == 0
    log = sh("git", "log", "--format=%ae %ce %s", f"{d['base_sha']}..HEAD", cwd=wt)
    assert log == f"{F.COMMIT_EMAIL} {F.COMMIT_EMAIL} fix: finish the outside change"
    assert sh("git", "diff", "--name-only", d["base_sha"], "HEAD", cwd=wt) == "b.txt"


def test_init_adopt_needs_no_git_identity_of_this_mac(outside_pr, tmp_path, monkeypatch, capsys):
    """`git merge --squash` asks for a committer when the base moved on, though it commits nothing."""
    for who in ("AUTHOR", "COMMITTER"):
        for key in ("NAME", "EMAIL"):
            monkeypatch.delenv(f"GIT_{who}_{key}", raising=False)
    monkeypatch.delenv("EMAIL", raising=False)
    config = tmp_path / "no-identity"
    config.write_text("[user]\n\tuseConfigOnly = true\n")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(config))
    assert call(F.cmd_init, ADOPT) == 0, capsys.readouterr().err
    wt = Path(json.loads(capsys.readouterr().out)["worktree"])
    assert sh("git", "status", "--porcelain", cwd=wt) == "A  b.txt"


def test_init_adopt_says_why_git_could_not_stage_the_pr(outside_pr, monkeypatch, capsys):
    """Only a real conflict is called one."""
    real = F._git_run
    monkeypatch.setattr(F, "_git_run", lambda args, *a, **k: subprocess.CompletedProcess(
        args, 128, "", "fatal: disk full\n") if "--squash" in args else real(args, *a, **k))
    assert call(F.cmd_init, ADOPT) == 1
    err = capsys.readouterr().err
    assert "disk full" in err and "conflicts" not in err
    assert F.STORE.docs == {} and not list(F.WORKTREES.glob("*"))


@pytest.mark.parametrize("change, why", [
    ({"state": "MERGED"}, "is MERGED"),
    ({"baseRefName": "release"}, "targets release"),
    ({"isCrossRepository": True}, "fork"),
    ({"isCrossRepository": None}, "fork"),
    ({"headRefName": "factory/2026-01-01-x"}, "factory branch"),
    ({"headRefOid": "f" * 40}, "moved"),
    ({"headRefOid": "--upload-pack=x"}, "no usable head"),
])
def test_init_adopt_refuses_and_leaves_nothing(outside_pr, capsys, change, why):
    outside_pr.view.update(change)
    assert call(F.cmd_init, ADOPT) == 1
    assert why in capsys.readouterr().err
    assert F.STORE.docs == {} and not list(F.JOBS.iterdir())
    assert "factory/" not in sh("git", "branch", "-a", cwd=outside_pr.repo)


def test_init_adopt_of_a_conflicting_or_empty_pr_rolls_back(outside_pr, capsys):
    for text, why in (("other\n", "conflicts"), ("done\n", "adds nothing")):
        outside_pr.commit("b.txt", text)
        sh("git", "push", "-q", "origin", "develop", cwd=outside_pr.seed)
        assert call(F.cmd_init, ADOPT) == 1
        assert why in capsys.readouterr().err
        assert F.STORE.docs == {} and not list(F.WORKTREES.glob("*"))
        assert "factory/" not in sh("git", "branch", "-a", cwd=outside_pr.repo)


@pytest.mark.parametrize("argv", [
    ["x", "--linear", "GOO-5", "--adopt", "seven"], ["x", "--linear", "GOO-5", "--adopt", "0"],
    ["x", "--adopt", "7"], ["x", "--linear", "GOO-5", "--adopt", "7", "--autonomous"],
])
def test_init_adopt_needs_a_number_an_issue_and_a_person(outside_pr, argv):
    assert call(F.cmd_init, argv) == 2
    assert outside_pr.asked == [] and F.STORE.docs == {}


def test_an_adopting_jobs_pr_body_names_the_pr_it_supersedes(fx):
    folder = F.JOBS / "j"
    folder.mkdir()
    d = {"id": "j", "adopts": {"pr": 7, "head": "a" * 40}}
    for text, ok in (("Work.\n", False), ("Supersedes #70.\n", False), ("Work.\n\nSupersedes #7.\n", True)):
        (folder / "pr-body.md").write_text(text)
        assert ("pr-body.md lacks the line: Supersedes #7." not in F.scan_pr_body("j", d)) is ok, text
    (folder / "pr-body.md").write_text("Work.\n")
    assert not any("Supersedes" in x for x in F.scan_pr_body("j", {"id": "j"}))


def test_init_creates_the_issue_in_the_profiles_linear_project(fx, monkeypatch, capsys):
    stub_git(monkeypatch)
    assert call(F.cmd_init, ["plugin", "thing", "--repo", "swe-factory"]) == 0
    assert F.STORE.issues == [("plugin thing", "GOO", "SWE Factory")]


def test_init_worktree_uses_recorded_base_when_another_fetch_advances_it(fx, monkeypatch, capsys):
    origin = fx / "origin"
    sh("git", "init", "-q", "-b", "main", origin)
    sh("git", "config", "user.name", "Factory Test", cwd=origin)
    sh("git", "config", "user.email", "factory@example.invalid", cwd=origin)
    sh("git", "commit", "-q", "--allow-empty", "-m", "initial", cwd=origin)
    pinned = sh("git", "rev-parse", "HEAD", cwd=origin)
    repo = fx / "home" / "development" / "swe-factory"
    repo.parent.mkdir(parents=True, exist_ok=True)
    sh("git", "clone", "-q", origin, repo)   # into fx's empty folder
    real_git = F.git

    def git(*args, **kwargs):
        if args[:2] == ("worktree", "add"):
            sh("git", "commit", "-q", "--allow-empty", "-m", "advance main", cwd=origin)
            sh("git", "fetch", "-q", "origin", cwd=repo)
        return real_git(*args, **kwargs)

    monkeypatch.setattr(F, "git", git)
    F.cmd_init(["fix", "it", "--repo", "swe-factory", "--linear", "GOO-6"])
    job = json.loads(capsys.readouterr().out)
    assert sh("git", "rev-parse", "origin/main", cwd=repo) != pinned
    assert F.STORE.get(job["id"])["base_sha"] == pinned
    assert sh("git", "rev-parse", "HEAD", cwd=job["worktree"]) == pinned


def test_global_repo_flag_passes_init_its_repo(fx, monkeypatch, capsys):
    stub_git(monkeypatch)
    monkeypatch.setattr(F.sys, "argv", ["factory", "--repo", "swe-factory", "init", "x", "--linear", "GOO-7"])
    assert call(F.main) == 0
    assert json.loads(capsys.readouterr().out)["repo"] == "swe-factory"


@pytest.mark.parametrize("argv, request_text", [
    (["init", "fix", "the", "flag"], "fix the flag"),
    (["init", "--", "fix the -h flag"], "fix the -h flag"),
    (["init", "--linear", "GOO-7", "--", "-x", "fix", "it"], "-x fix it"),
    # GOO-912: after `--` the words `--repo x` are the request, not a repo.
    (["init", "--", "fix", "--repo", "x"], "fix --repo x"),
])
def test_global_repo_flag_keeps_the_requests_words_and_sets_the_repo(
        fx, monkeypatch, capsys, argv, request_text):
    """GOO-912: `F --repo NAME init -- <request>` put `--repo NAME` after the
    `--`: the job went to the default repo and its request ended in `--repo NAME`."""
    stub_git(monkeypatch)
    monkeypatch.setattr(F.sys, "argv", ["factory", "--repo", "swe-factory", *argv])
    assert call(F.main) == 0
    d = json.loads(capsys.readouterr().out)
    assert d["repo"] == "swe-factory" and d["request"] == request_text
    assert F.STORE.docs[d["id"]]["repo"] == "swe-factory"
    assert F.STORE.docs[d["id"]]["request"] == request_text


def test_init_refuses_an_unknown_repo_and_a_bad_linear_id(fx, monkeypatch):
    calls = stub_git(monkeypatch)
    assert call(F.cmd_init, ["x", "--repo", "nope"]) == 2
    assert call(F.cmd_init, ["x", "--repo"]) == 2
    assert call(F.cmd_init, ["x", "--linear", "ABC-1", "--repo", "swe-factory"]) == 2
    assert calls == [] and F.STORE.docs == {} and F.STORE.issues == []


# ------------------------------------------------------------ dispatch --

def put_job(fx, jid, repo=None, cached=True, **kw):
    d = {"id": jid, "phase": "build", "round": 1, "max_rounds": 3, "base_sha": "b" * 40,
         "base": "origin/main" if repo == "swe-factory" else "origin/develop",
         "branch": f"factory/{jid}", "pr": None, "linear": "GOO-1", "home": "mini",
         "lease": None, "schema": F.SCHEMA, "rev": 0, **kw}
    if repo:
        d["repo"] = repo
    F.STORE.docs[jid] = d
    (fx / "jobs" / jid).mkdir(exist_ok=True)
    loc = {"id": jid, "worktree": "/nonexistent", "port": 4100}
    if cached:
        loc["cache"] = d
    (fx / "jobs" / jid / "job.json").write_text(json.dumps(loc))
    return d


@pytest.mark.parametrize("cached", [True, False])
def test_job_commands_run_with_their_jobs_repo(fx, monkeypatch, cached):
    put_job(fx, "swe-job", "swe-factory", cached=cached)
    put_job(fx, "nous-job")
    seen = []

    def fake_release(job):
        F.load(job)   # an uncached job switches on its first load
        seen.append((job, F.REPO_NAME, F.BASE))
    monkeypatch.setattr(F, "cmd_release", fake_release)
    F.dispatch(["release", "swe-job"])
    F.use_repo("nous")
    F.dispatch(["release", "nous-job"])
    assert seen == [("swe-job", "swe-factory", "origin/main"), ("nous-job", "nous", "origin/develop")]


def test_repo_flag_must_match_the_jobs_own_repo(fx, monkeypatch):
    put_job(fx, "swe-job", "swe-factory")
    put_job(fx, "nous-job")
    monkeypatch.setattr(F, "cmd_release", lambda job: None)
    for argv, code in ((["--repo", "nous", "release", "swe-job"], 2),
                       (["--repo", "swe-factory", "release", "nous-job"], 2),
                       (["--repo", "swe-factory", "release", "swe-job"], 0),
                       (["--repo", "nous", "release", "nous-job"], 0)):
        F.use_repo("nous")
        monkeypatch.setattr(F.sys, "argv", ["factory", *argv])
        assert call(F.main) == code, argv


def test_profile_command_prints_the_jobs_profile(fx, monkeypatch, capsys):
    put_job(fx, "swe-job", "swe-factory", cached=False)
    put_job(fx, "old-job")   # made before profiles: no `repo`
    assert call(F.cmd_profile, ["swe-job"]) == 0
    assert json.loads(capsys.readouterr().out)["name"] == "swe-factory"
    assert call(F.cmd_profile, ["old-job"]) == 0
    assert json.loads(capsys.readouterr().out)["base"] == "develop"
    assert call(F.cmd_profile, ["--list"]) == 0
    assert [p["name"] for p in json.loads(capsys.readouterr().out)][:1] == ["nous"]
    assert call(F.cmd_profile, ["--repo", "nope"]) == 2
    assert "profile" in F.RO_COMMANDS


def test_merge_and_ready_take_the_prs_profile(fx, monkeypatch, capsys):
    """GOO-872 (finding 1): F merge / F ready work for a factory PR of any
    profile: --repo NAME after the PR number or before the command."""
    h = "c" * 40
    put_job(fx, "swe-job", "swe-factory", phase="pr-open", pr=7, round=1,
            lenses_round={"1": ["code", "security"]}, decision={"verdict": "APPROVE", "head": h},
            verdicts={"1": {lens: {"verdict": "PASS", "head": h} for lens in ("code", "security")}},
            pr_review=h)
    calls, draft = [], {"v": False}

    def gh(*a, **k):
        calls.append(list(a))
        if a[:2] == ("pr", "view"):
            return subprocess.CompletedProcess(a, 0, json.dumps({
                "headRefOid": h, "headRefName": "factory/swe-job", "files": [], "state": "OPEN",
                "headRepository": {"nameWithOwner": "goodwiins/swe-factory"},
                "isDraft": draft["v"]}), "")
        return subprocess.CompletedProcess(a, 0, "", "")
    monkeypatch.setattr(F, "gh", gh)
    for argv in (["merge", "7", "--repo", "swe-factory"], ["--repo", "swe-factory", "merge", "7"],
                 ["ready", "7", "--repo", "swe-factory"]):
        F.use_repo("nous")
        calls.clear()
        draft["v"] = argv[0] == "ready"
        monkeypatch.setattr(F.sys, "argv", ["factory", *argv])
        assert call(F.main) == 0, capsys.readouterr()
        want = (["pr", "ready", "7", "--repo", "goodwiins/swe-factory"] if argv[0] == "ready" else
                ["pr", "merge", "7", "--repo", "goodwiins/swe-factory", "--squash",
                 "--match-head-commit", h])
        assert calls[-1] == want, argv
    F.use_repo("nous")
    capsys.readouterr()
    assert call(F.dispatch, ["merge", "7"]) == 1   # NOUS has no job for #7
    assert "EVIDENCE: NONE no factory job" in capsys.readouterr().out


# ---------------------------------------------------------- autonomous --
# GOO-879: a profile with `"autonomous": false` is manual-only: the
# autonomous loop never picks, starts, resumes or wakes its jobs.

SWE_PROJECT_ID = "dbb4d8da-28a9-4d01-9371-d1308ae15f44"


def with_profiles(fx, monkeypatch, **swe):
    """The shipped profiles in a temp folder, swe-factory's fields changed."""
    d = fx / "repos"
    d.mkdir(exist_ok=True)
    for f in REPOS.glob("*.json"):
        prof = json.loads(f.read_text())
        if f.stem == "swe-factory":
            prof.update(swe)
            prof = {k: v for k, v in prof.items() if v is not None}
        (d / f.name).write_text(json.dumps(prof))
    monkeypatch.setattr(F, "REPOS_DIR", d)


def test_autonomous_defaults_to_true_and_a_broken_profile_is_not(fx, monkeypatch):
    assert F.autonomous_ok("nous") and not F.autonomous_ok("swe-factory")   # shipped
    with_profiles(fx, monkeypatch, autonomous=None)                         # field absent
    assert F.read_profile("swe-factory")["autonomous"] is True and F.autonomous_ok("swe-factory")
    with_profiles(fx, monkeypatch, autonomous="no")
    assert not F.autonomous_ok("swe-factory")      # unloadable: the loop could not drive it
    assert not F.autonomous_ok("nope")


def run_claimable(monkeypatch, capsys, *argv):
    calls = []
    monkeypatch.setattr(F, "git", lambda *a, **k: calls.append(a) or "")
    monkeypatch.setattr(F, "gh", lambda *a, **k: calls.append(a) or subprocess.CompletedProcess(
        a, 0, "[]", ""))
    monkeypatch.setattr(F.sys, "argv", ["factory", *argv])
    code = call(F.main)
    out = capsys.readouterr().out
    # GOO-884: an exit with no JSON answer prints only its `NEXT:` line.
    return code, (json.loads(out) if out.startswith("{") else out or None), calls


def test_claimable_takes_every_issue_of_a_manual_only_profile(fx, monkeypatch, capsys):
    """The loop's own check: under the profile nothing is free or resumed,
    and no git, gh or Linear call is made."""
    put_job(fx, "swe-esc", "swe-factory", linear="GOO-1", phase="escalated", kind="POLICY", escalated_at="2026-12-01T10:00:00Z")
    F.STORE.failing.add("issue_projects")
    code, out, calls = run_claimable(monkeypatch, capsys, "--repo", "swe-factory", "claimable",
                                     "GOO-1", "GOO-2")
    assert code == 0 and calls == []
    assert out["free"] == [] and out["resume"] == {}
    assert set(out["taken"]) == {"GOO-1", "GOO-2"}
    assert all("manual-only (autonomous: false)" in why for why in out["taken"].values())


def test_claimable_skips_issues_of_a_manual_only_profile(fx, monkeypatch, capsys):
    """Under NOUS: an issue with a manual-only job, or in a manual-only
    profile's Linear project (by name, or by id once renamed), is taken."""
    put_job(fx, "swe-esc", "swe-factory", linear="GOO-1", phase="escalated", kind="POLICY", escalated_at="2026-12-01T10:00:00Z")
    put_job(fx, "nous-esc", linear="GOO-2", phase="escalated", kind="POLICY", escalated_at="2026-12-01T10:00:00Z")
    F.STORE.projects = {"GOO-3": {"id": "p-swe", "name": "SWE Factory"},
                        "GOO-4": {"id": SWE_PROJECT_ID, "name": "Renamed"},
                        "GOO-5": {"id": "p-nous", "name": "NOUS"},
                        "GOO-7": {"name": "SWE Factory"}}
    issues = ["GOO-1", "GOO-2", "GOO-3", "GOO-4", "GOO-5", "GOO-6", "GOO-7"]
    code, out, _ = run_claimable(monkeypatch, capsys, "claimable", *issues)
    assert code == 0
    assert out["resume"] == {"GOO-2": "nous-esc"} and out["free"] == ["GOO-5", "GOO-6"]
    assert set(out["taken"]) == {"GOO-1", "GOO-3", "GOO-4", "GOO-7"}
    assert out["taken"]["GOO-1"].startswith("factory job swe-esc: repo profile 'swe-factory'")
    assert "Linear project of repo profile 'swe-factory'" in out["taken"]["GOO-4"]
    # Linear failing: never free on a guess.
    F.STORE.failing.add("issue_projects")
    assert run_claimable(monkeypatch, capsys, "claimable", "GOO-6")[:2] == (4, 'NEXT: {"next": "stop_tick"}\n')
    # The same repo made autonomous: its job resumes, its issues are free,
    # and no project is read.
    with_profiles(fx, monkeypatch, autonomous=True)
    code, out, _ = run_claimable(monkeypatch, capsys, "claimable", *issues)
    assert code == 0 and out["resume"] == {"GOO-1": "swe-esc", "GOO-2": "nous-esc"}
    assert out["free"] == ["GOO-3", "GOO-4", "GOO-5", "GOO-6", "GOO-7"]


def test_ci_measurement_survives_claim_and_gets_an_audit_brief(fx, monkeypatch, capsys):
    title = "[CI] Re-measure Test Pipeline critical path after #2104"
    F.STORE.projects = {
        "GOO-530": {"id": "p", "name": "NOUS", "issue_title": title},
        "GOO-531": {"id": SWE_PROJECT_ID, "name": "Renamed", "issue_title": title},
        "GOO-532": {"id": "p", "name": "NOUS", "issue_title": "[Owner] " + title},
    }
    code, out, _ = run_claimable(monkeypatch, capsys, "claimable", *F.STORE.projects)
    assert code == 0 and out["ci_audits"] == ["GOO-530"]
    assert "GOO-531" in out["taken"]
    stub_git(monkeypatch)
    request = title + "\nEvidence: gh run list --workflow test-pipeline.yml"
    assert call(F.cmd_init, ["--autonomous", "--linear", "GOO-530", "--", request]) == 0
    d = F.STORE.docs[json.loads(capsys.readouterr().out)["id"]]
    assert d["linear"] == "GOO-530" and d["request"] == request + "\n\n" + F.CI_AUDIT_BRIEF
    assert not F.STORE.issues


def test_init_autonomous_refuses_a_manual_only_profile(fx, monkeypatch, capsys):
    calls = stub_git(monkeypatch)
    F.STORE.projects = {"GOO-3": {"id": SWE_PROJECT_ID, "name": "SWE Factory"}}
    for argv in (["x", "--autonomous", "--repo", "swe-factory"],
                 ["--repo", "swe-factory", "x", "--autonomous", "--linear", "GOO-5"],
                 ["x", "--autonomous", "--linear", "GOO-3"]):   # NOUS, but the issue is not
        F.use_repo("nous")
        assert call(F.cmd_init, argv) == 1, argv
        assert "manual-only (autonomous: false)" in capsys.readouterr().err
    assert calls == [] and F.STORE.docs == {} and F.STORE.issues == []
    # The loop's NOUS job starts; the owner still starts a swe-factory job.
    F.use_repo("nous")
    assert call(F.cmd_init, ["x", "--autonomous", "--linear", "GOO-5"]) == 0
    assert json.loads(capsys.readouterr().out)["base"] == "origin/develop"
    assert call(F.cmd_init, ["y", "--repo", "swe-factory", "--linear", "GOO-3", "--parallel"]) == 0
    assert json.loads(capsys.readouterr().out)["repo"] == "swe-factory"


def test_active_never_hands_out_a_manual_only_job(fx, monkeypatch, capsys):
    put_job(fx, "a-swe", "swe-factory", linear="GOO-1", phase="build")
    put_job(fx, "b-nous", linear="GOO-2", phase="build")
    assert call(F.cmd_active, []) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["id"] == "b-nous" and out["manual"] == ["a-swe"] and "a-swe" not in out["others"]
    del F.STORE.docs["b-nous"]
    assert call(F.cmd_active, []) == 1
    assert json.loads(capsys.readouterr().out) == {"manual": ["a-swe"], "next": "none"}
    # One the owner drives in another session still holds this Mac.
    F.STORE.docs["a-swe"]["lease"] = {"session": "owner-session", "host": "mini",
                                      "beat": time.time(), "expires": time.time() + 3600}
    put_job(fx, "b-nous", linear="GOO-2", phase="build")
    assert call(F.cmd_active, []) == 3
    assert json.loads(capsys.readouterr().out)["id"] == "a-swe"


def test_the_loop_never_wakes_a_manual_only_job(fx, monkeypatch):
    swe = put_job(fx, "a-swe", "swe-factory", linear="GOO-1", phase="blocked",
                  waits_on=[{"job": "x"}], waiting_since=1)
    nous = put_job(fx, "b-nous", linear="GOO-2", phase="blocked",
                   waits_on=[{"job": "x"}], waiting_since=2)
    assert F._off_wake([swe, nous]) == ["b-nous"]
    assert F._off_wake([swe]) == []
    monkeypatch.setattr(F, "admit", lambda *a, **k: (True, ""))
    monkeypatch.setattr(F, "_spec_list", lambda d: None)
    monkeypatch.setattr(F, "par_usage", lambda sid: {})
    assert F.slot_answer([swe, nous], 2)["wake"] == ["b-nous"]


# GOO-899: factory-job-session opens a job's session in its profile's repo
# folder and refuses a job whose folder is not on this Mac. The loop skips
# such a job in active, slot and claimable, as a manual-only one, with the
# reason listed; otherwise `F active` would hand it out (and the loop keep
# its lease) on every pass, and no other job would ever start.

def without_folder(fx, repo="swe-factory") -> str:
    shutil.rmtree(fx / "home" / "development" / repo)
    return f"repo folder not on this Mac: ~/development/{repo}"


def own_lease(sid: str) -> dict:
    t = time.time()
    return {"session": sid, "host": "mini", "since": t, "beat": t, "expires": t + 3600}


def test_repo_folder_missing_names_the_profiles_folder(fx, monkeypatch):
    with_profiles(fx, monkeypatch, autonomous=True)
    assert F.repo_folder_missing("nous") is None and F.repo_folder_missing("swe-factory") is None
    why = without_folder(fx)
    assert F.repo_folder_missing("swe-factory") == why
    (fx / "home" / "development" / "swe-factory").write_text("")   # a file is not a folder
    assert F.repo_folder_missing("swe-factory") == why
    assert F.repo_folder_missing("nope") is None   # does not load: autonomous_ok says no
    assert F.autonomous_ok("swe-factory")          # still autonomous; skipped for the folder


def test_active_skips_a_job_whose_repo_folder_is_missing(fx, monkeypatch, capsys):
    """The job the loop took last pass (factory-job-session refused it, the
    lease stayed with the loop) does not rank first again: its lease is let
    go, and the next ready job is handed out."""
    with_profiles(fx, monkeypatch, autonomous=True)
    why = without_folder(fx)
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "loop-session")
    put_job(fx, "a-swe", "swe-factory", linear="GOO-1", phase="build", lease=own_lease("loop-session"))
    put_job(fx, "b-nous", linear="GOO-2", phase="build")
    assert F.lease_state(F.load("a-swe")) == "mine"
    assert call(F.cmd_active, []) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["id"] == "b-nous" and out["lease"] == "mine"
    assert out["skipped"] == [{"id": "a-swe", "why": why}] and "a-swe" not in out["others"]
    assert F.STORE.docs["a-swe"]["lease"] is None              # let go
    assert F.STORE.docs["b-nous"]["lease"]["session"] == "loop-session"
    # Nothing else to drive: exit 1, the job listed with its reason.
    del F.STORE.docs["b-nous"]
    assert call(F.cmd_active, []) == 1
    assert json.loads(capsys.readouterr().out) == {"skipped": [{"id": "a-swe", "why": why}],
                                                   "next": "none"}
    # Its folder back: handed out again.
    (fx / "home" / "development" / "swe-factory").mkdir()
    assert call(F.cmd_active, []) == 0
    assert json.loads(capsys.readouterr().out)["id"] == "a-swe"


def test_active_slot_2_lets_go_of_a_job_whose_repo_folder_is_missing(fx, monkeypatch, capsys):
    with_profiles(fx, monkeypatch, autonomous=True)
    why = without_folder(fx)
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "slot-2")
    put_job(fx, "a-swe", "swe-factory", linear="GOO-1", phase="build", lease=own_lease("slot-2"))
    assert call(F.cmd_active, ["--slot", "2"]) == 1
    out = json.loads(capsys.readouterr().out)
    assert out["skipped"] == [{"id": "a-swe", "why": why}] and "id" not in out
    assert F.STORE.docs["a-swe"]["lease"] is None


def test_slot_never_wakes_nor_waits_for_a_job_whose_repo_folder_is_missing(fx, monkeypatch, capsys):
    with_profiles(fx, monkeypatch, autonomous=True)
    why = without_folder(fx)
    swe = put_job(fx, "a-swe", "swe-factory", linear="GOO-1", phase="blocked",
                  waits_on=[{"job": "x"}], waiting_since=1)
    nous = put_job(fx, "b-nous", linear="GOO-2", phase="blocked",
                   waits_on=[{"job": "x"}], waiting_since=2)
    assert F._off_wake([swe, nous]) == ["b-nous"] and F._off_wake([swe]) == []
    assert F._folder_skips([swe, nous]) == [{"id": "a-swe", "why": why}]
    # An active job of the repo is never driven here: it holds back no wake
    # (F wake agrees: test_mode_off_wake_takes_the_wake_slot_proposes_past_a_skipped_job).
    stuck = put_job(fx, "d-swe", "swe-factory", linear="GOO-4", phase="build")
    assert F._off_wake([stuck, nous]) == ["b-nous"]
    # Unless another session drives it: then it occupies this Mac as any
    # job does, and is not listed as skipped.
    held = {**stuck, "lease": own_lease("another-session")}
    assert F.lease_state(held) == "other"
    assert F._off_wake([held, nous]) == [] and F._folder_skips([held, swe]) == [
        {"id": "a-swe", "why": why}]
    # Mode off: the answer proposes the wake past it and lists both.
    assert call(F.cmd_slot, []) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["wake"] == ["b-nous"]
    assert out["skipped"] == [{"id": "a-swe", "why": why}, {"id": "d-swe", "why": why}]
    # Mode on: not woken, and a queued job of the repo does not hold back a
    # new one (`drive <job> first`).
    monkeypatch.setattr(F, "_spec_list", lambda d: None)
    monkeypatch.setattr(F, "par_usage", lambda sid: {"ok": True})
    monkeypatch.setattr(F, "free_gb", lambda: 100.0)
    ans = F.slot_answer([swe, nous], 2)
    assert ans["wake"] == ["b-nous"] and ans["skipped"] == [{"id": "a-swe", "why": why}]
    queued = put_job(fx, "c-swe", "swe-factory", linear="GOO-3", phase="build")
    assert F.admit(None, [queued], True, 2) == (True, "room")
    (fx / "home" / "development" / "swe-factory").mkdir()
    assert F.admit(None, [queued], True, 2)[1].startswith("drive c-swe first")


def test_init_starts_new_work_past_a_job_whose_repo_folder_is_missing(fx, monkeypatch, capsys):
    """Mode off: `F active` skips the job, so the loop goes on to `F init`,
    which does not count it as unfinished work on this Mac either. One
    that another session drives still holds this Mac."""
    with_profiles(fx, monkeypatch, autonomous=True)
    without_folder(fx)
    stub_git(monkeypatch)
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "loop-session")
    put_job(fx, "a-swe", "swe-factory", linear="GOO-1", phase="build",
            lease=own_lease("another-session"))
    argv = ["x", "--autonomous", "--linear", "GOO-5"]
    assert call(F.cmd_init, argv) == 1
    assert "unfinished job(s): a-swe (build, lease other)" in capsys.readouterr().err
    F.STORE.docs["a-swe"]["lease"] = None
    assert call(F.cmd_active, []) == 1
    assert json.loads(capsys.readouterr().out)["skipped"][0]["id"] == "a-swe"
    assert call(F.cmd_init, argv) == 0
    d = json.loads(capsys.readouterr().out)
    assert F.STORE.docs[d["id"]]["linear"] == "GOO-5" and "repo" not in d


def test_claimable_takes_the_issues_of_a_repo_whose_folder_is_missing(fx, monkeypatch, capsys):
    """Under the profile every issue is taken (no git, gh or Linear call);
    under NOUS an issue whose job is of that profile is taken, not resumed."""
    with_profiles(fx, monkeypatch, autonomous=True)
    why = without_folder(fx)
    put_job(fx, "swe-esc", "swe-factory", linear="GOO-1", phase="escalated", kind="POLICY", escalated_at="2026-12-01T10:00:00Z")
    put_job(fx, "nous-esc", linear="GOO-2", phase="escalated", kind="POLICY", escalated_at="2026-12-01T10:00:00Z")
    code, out, calls = run_claimable(monkeypatch, capsys, "--repo", "swe-factory", "claimable",
                                     "GOO-1", "GOO-7")
    assert code == 0 and calls == [] and out["free"] == [] and out["resume"] == {}
    assert out["taken"] == {iss: f"repo profile 'swe-factory': {why}" for iss in ("GOO-1", "GOO-7")}
    F.use_repo("nous")
    code, out, _ = run_claimable(monkeypatch, capsys, "claimable", "GOO-1", "GOO-2", "GOO-7")
    assert code == 0 and out["resume"] == {"GOO-2": "nous-esc"} and out["free"] == ["GOO-7"]
    assert out["taken"] == {"GOO-1": f"factory job swe-esc: {why}"}


def test_claimable_counts_the_folder_only_for_an_unfinished_job_homed_here(fx, monkeypatch, capsys):
    """A finished job needs no folder, and a job homed on another Mac has
    its folder there: neither takes its issue for the folder here. The rest
    of the check speaks for them, as for any job."""
    with_profiles(fx, monkeypatch, autonomous=True)
    why = without_folder(fx)
    put_job(fx, "a-swe", "swe-factory", linear="GOO-1", phase="merged")
    put_job(fx, "b-swe", "swe-factory", linear="GOO-2", phase="abandoned", abandoned_by="init")
    put_job(fx, "c-swe", "swe-factory", linear="GOO-3", phase="escalated", kind="POLICY", home="mbp")
    put_job(fx, "d-swe", "swe-factory", linear="GOO-4", phase="build", home="mbp")
    put_job(fx, "e-swe", "swe-factory", linear="GOO-5", phase="build")
    issues = ["GOO-1", "GOO-2", "GOO-3", "GOO-4", "GOO-5"]
    code, out, _ = run_claimable(monkeypatch, capsys, "claimable", *issues)
    assert code == 0 and out["free"] == ["GOO-2"] and out["resume"] == {}
    assert out["elsewhere"] == {"GOO-3": "c-swe escalated on mbp: resume it there"}
    assert out["taken"] == {"GOO-1": "factory job a-swe is merged",
                            "GOO-4": "factory job d-swe is build",
                            "GOO-5": f"factory job e-swe: {why}"}


def test_profile_prints_what_the_skills_read(fx, monkeypatch, capsys):
    """GOO-885: the skills read the repo, base, checkout, Linear project,
    the autonomous flag and the sync Mac from `F --read-only profile`."""
    monkeypatch.setattr(F.sys, "argv", ["factory", "--read-only", "profile", "--list"])
    assert call(F.main) == 0, capsys.readouterr().err
    profs = {p["name"]: p for p in json.loads(capsys.readouterr().out)}
    assert {k: profs["nous"][k] for k in ("gh_repo", "base", "path", "linear", "autonomous",
                                          "sync_host")} == {
        "gh_repo": "goodwiins/NOUS-Research-Assistant", "base": "develop",
        "path": "~/development/RAG_system", "linear": {"team": "GOO", "project": "NOUS"},
        "autonomous": True, "sync_host": "mini"}
    monkeypatch.setattr(F.sys, "argv", ["factory", "--read-only", "profile", "--repo", "swe-factory"])
    assert call(F.main) == 0
    swe = json.loads(capsys.readouterr().out)
    assert {k: swe[k] for k in ("gh_repo", "base", "path", "linear", "autonomous", "sync_host")} == {
        "gh_repo": "goodwiins/swe-factory", "base": "main", "path": "~/development/swe-factory",
        "linear": {"team": "GOO", "project": "SWE Factory", "project_id": SWE_PROJECT_ID},
        "autonomous": False, "sync_host": "mini"}
    # Without its file NOUS is the built-in profile, sync Mac and all.
    monkeypatch.setattr(F, "REPOS_DIR", fx / "empty")
    assert F.read_profile("nous")["sync_host"] == "mini"


# --------------------------------------------------------------- store --

class GqlStore(F.LinearStore):
    """LinearStore with gql answered from attachments keyed by url. Like
    Linear, a node carries only the fields the query selects."""

    def __init__(self, att):
        super().__init__()
        self.att = att

    def gql(self, query, variables=None):
        v = variables or {}
        fields = re.search(r"nodes\{([^}]*)\}", query).group(1).split()

        def node(u, m):
            return {k: {"id": u, "url": u, "metadata": m}[k] for k in fields}
        if "attachmentsForURL" in query:
            return {"attachmentsForURL": {"nodes": [
                node(u, m) for u, m in self.att.items() if u == v["u"]]}}
        if "attachments(" in query:
            return {alias: {"nodes": [
                node(u, m) for u, m in self.att.items() if u.startswith(v[prefix])],
                "pageInfo": {"hasNextPage": False, "endCursor": None}}
                    for alias, prefix in re.findall(r"(\w+):attachments\([^)]*startsWith:\$(\w+)", query)}
        raise AssertionError(query)


def test_inventory_pages_profiles_together_without_changing_job_order(fx, monkeypatch):
    st = F.LinearStore()
    calls = []
    profiles = F.job_urls()
    assert len(profiles) == 2

    def pages(query, variables):
        calls.append(variables)
        data = {}
        for i, (name, url) in enumerate(profiles):
            if f"p{i}" not in variables:
                continue
            assert variables[f"p{i}"] == url
            assert f"r{i}:attachments(first:100,after:$a{i},filter:{{url:{{startsWith:$p{i}" in query
            suffix = variables[f"a{i}"] or "first"
            job = f"job-{i}-{suffix}"
            data[f"r{i}"] = {"nodes": [{"id": job, "url": url + job,
                                        "metadata": {"schema": 1, "id": job, "repo": name}}],
                             "pageInfo": {"hasNextPage": i == 0 and suffix == "first", "endCursor": "last"}}
        return data

    monkeypatch.setattr(st, "gql", pages)
    assert [d["id"] for d in st.list()] == ["job-0-first", "job-0-last", "job-1-first"]
    assert len(calls) == 2 and calls[1] == {"p0": profiles[0][1], "a0": "last"}


@pytest.mark.parametrize("failure", ["partial", "bad-node", "no-pagination", "stuck-cursor"])
def test_inventory_refuses_incomplete_batches(fx, monkeypatch, failure):
    st = F.LinearStore()
    calls = []

    def pages(query, variables):
        calls.append(1)
        assert len(calls) <= 2
        page = {"nodes": [{"id": "one", "url": F.JOB_URL + "a", "metadata": {"schema": 1, "id": "a"}}],
                "pageInfo": {"hasNextPage": failure == "stuck-cursor", "endCursor": "same"}}
        return {"r0": page, **{"partial": {}, "bad-node": {"r1": {**page, "nodes": [None]}},
                               "no-pagination": {"r1": {"nodes": []}}, "stuck-cursor": {"r1": page}}[failure]}

    monkeypatch.setattr(st, "gql", pages)
    with pytest.raises(F.StoreError):
        st.list()
    assert not st._ids


def test_store_lists_and_gets_jobs_of_every_repo(fx):
    nous, swe = F.JOB_URL, "https://github.com/goodwiins/swe-factory/tree/factory/"
    st = GqlStore({
        nous + "a": {"schema": 1, "id": "a"},                               # an old NOUS job
        swe + "b": {"schema": 1, "id": "b", "repo": "swe-factory"},
        nous + "c": {"schema": 1, "id": "c", "repo": "swe-factory"},        # wrong url: not a job
        swe + "d": {"schema": 1, "id": "d"},                                # no repo under swe: not a job
    })
    assert sorted(d["id"] for d in st.list()) == ["a", "b"]
    assert st.get("a")["id"] == "a" and st.get("b")["repo"] == "swe-factory"
    assert st.get("c") is None and st.get("d") is None
    with F.repo_ctx("swe-factory"):   # the current repo is looked up first, the others too
        assert st.get("a")["id"] == "a" and st.get("b")["id"] == "b"
    assert F.job_url_of({"id": "b", "repo": "swe-factory"}) == swe
    assert F.job_url_of({"id": "a"}) == nous


def test_store_get_skips_another_jobs_attachment(fx):
    class LooseLookup(GqlStore):
        def gql(self, query, variables=None):
            data = super().gql(query, variables)
            other = super().gql(query, {"u": variables["u"] + "-other"})
            data["attachmentsForURL"]["nodes"][:0] = other["attachmentsForURL"]["nodes"]
            return data

    st = LooseLookup({F.JOB_URL + "a-other": {"schema": 1, "id": "a-other"}})
    assert st.get("a") is None
    assert "a" not in st._ids
    st.att[F.JOB_URL + "a"] = {"schema": 1, "id": "a"}
    assert st.get("a")["id"] == "a"


def test_store_skips_attachments_whose_metadata_is_not_job_state(fx):
    """Attachment metadata is written by anyone who can edit the issue: a
    document is job state only when its id is the job id its url names and
    the fields the helper builds paths and git arguments from are well formed."""
    nous = F.JOB_URL
    good = {"schema": 1, "id": "ok", "linear": "GOO-1", "branch": "factory/ok", "base": "origin/develop"}
    st = GqlStore({
        nous + "ok": good,
        nous + "x": {"schema": 1, "id": "../../escape"},                    # id leaves JOBS
        nous + "y": {"schema": 1, "id": "other"},                           # id is not the url's
        nous + "z": ["schema", 1],                                          # not an object
        nous + "w": {"schema": 1, "id": "w", "repo": ["nous"]},
        nous + "v": {"schema": 1, "id": "v", "linear": {"id": "GOO-1"}},
        nous + "u": {"schema": 1, "id": "u", "branch": "--output=/tmp/x"},  # a git option
        nous + "t": {"schema": 1, "id": "t", "base": "origin/../x"},
        nous + "s": {"schema": 1, "id": "s", "lease": "mini"},
    })
    assert [d["id"] for d in st.list()] == ["ok"]
    assert st.get("ok") == good
    for job in ("x", "y", "z", "w", "v", "u", "t", "s"):
        assert st.get(job) is None, job
    # load() never writes a job.json outside JOBS for a forged id.
    F.STORE = st
    with pytest.raises(SystemExit):
        F.load("x")
    assert not (F.JOBS / "../../escape").resolve().exists()
    assert F.load("ok")["id"] == "ok"   # get() reads the url it checks


def test_store_skips_attachments_whose_shared_fields_are_malformed(fx):
    """GOO-1074: the fields the helper hands to gh, git and gc, or walks as
    a map or a list, must have the shapes the factory writes them in."""
    nous = F.JOB_URL
    good = {"schema": 1, "id": "ok", "phase": "pr-open", "pr": 12, "round": 3, "max_rounds": "4",
            "rev": 7, "pushed_head": "0123456789abcdef0123456789abcdef01234567",
            "base_sha": "b" * 40, "registered_at": 123.5, "created": "2026-12-01T10:00:00",
            "docs": {"decision": {"url": "https://linear.app/d/1"}}, "pr_review": "waived",
            "future_field": ["kept"],
            "verify_runs": {"3": {"verdict": "PASS"}}, "verify_shadow": {},
            "reopens": [{"to": "build"}], "overlaps": [], "files": {"paths": ["a.py"]}}
    bad = {
        "a": {"phase": "shipped"},                       # no such phase
        "b": {"phase": ["pr-open"]},
        "c": {"pr": "--repo=evil/x"},                     # a gh option
        "d": {"pr": True},
        "e": {"pr": 0},
        "f": {"pr": -3},
        "g": {"pushed_head": "--force"},
        "h": {"pushed_head": 123},
        "i": {"round": "3; rm"},
        "j": {"round": 1.5},
        "k": {"rev": False},
        "l": {"max_rounds": "٣"},                         # not an ASCII digit
        "m": {"verify_runs": ["PASS"]},
        "n": {"verify_runs": {"1": "PASS"}},
        "o": {"reopens": "build"},
        "p": {"overlaps": [["x"]]},
        "q": {"files": ["a.py"]},
        "r": {"base_sha": "--output=/tmp/x"},
        "s": {"base_sha": ["abcdef0"]},
        "t": {"registered_at": "yesterday"},
        "u": {"registered_at": True},
        "v": {"created": 123},
        "w": {"docs": ["spec"]},
        "w2": {"docs": {"decision": "https://linear.app/d/1"}},
        "x": {"pr_review": {"head": "abcdef0"}},
        "y": {"registered_at": 10 ** 400},               # too large for float()
        "z": {"registered_at": float("inf")},
    }
    st = GqlStore({nous + "ok": good,
                   **{nous + k: {"schema": 1, "id": k, **v} for k, v in bad.items()}})
    assert [d["id"] for d in st.list()] == ["ok"]
    assert st.get("ok") == good
    for job in bad:
        assert st.get(job) is None, job
    # Empty and absent values are what a new job has.
    assert F.job_state_ok({"id": "new", "pr": None, "pushed_head": "", "phase": "spec"})
    assert F.job_state_ok({"id": "new", "pr": "", "base_sha": "", "registered_at": 0})
    # `F set <job> pr_review=null` stores null: a cleared field, not a bad one.
    assert F.job_state_ok({"id": "new", "pr_review": None, "created": None, "docs": None,
                           "base_sha": None, "registered_at": None})
    for k in ("pr_review", "created"):
        for v in (0, False, [], {}):
            assert not F.job_state_ok({"id": "new", k: v}), (k, v)


def test_write_local_refuses_a_linked_job_folder(fx):
    outside = fx / "outside"
    outside.mkdir()
    victim = outside / "job.json"
    victim.write_text("{}")
    planted = F.JOBS / "j"
    planted.symlink_to(outside)
    assert F.read_local("j") == {}
    with pytest.raises(OSError):
        F.write_local({"id": "j", "phase": "build"})
    assert victim.read_text() == "{}"
    assert list(outside.iterdir()) == [victim]
    assert planted.is_symlink()


@pytest.mark.parametrize("link", ["cache", "tmp"])
def test_write_local_replaces_a_link_and_never_writes_through_it(fx, link):
    """A link planted at job.json or at the temp name is replaced by a plain
    file in the job folder; the file it points to is left alone."""
    outside = fx / "outside"
    outside.mkdir()
    victim = outside / "job.json"
    victim.write_text('{"port": 9}')
    folder = F.JOBS / "j"
    folder.mkdir()
    planted = folder / ("job.json" if link == "cache" else f"job.json.{os.getpid()}.tmp")
    planted.symlink_to(victim)
    assert F.read_local("j") == {}          # the link is not read either
    F.write_local({"id": "j", "phase": "build"})
    assert victim.read_text() == '{"port": 9}'
    assert list(outside.iterdir()) == [victim]
    dest = F.local_path("j")
    assert list(folder.iterdir()) == [dest] and not dest.is_symlink()
    saved = json.loads(dest.read_text())
    assert saved["cache"]["phase"] == "build" and "port" not in saved


@pytest.mark.parametrize("text", ["[1, 2]", '"x"', "{", ""])
def test_local_state_that_is_not_an_object_reads_as_empty(fx, text):
    (F.JOBS / "j").mkdir()
    F.local_path("j").write_text(text)
    assert F.read_local("j") == {}
    F.write_local({"id": "j", "port": 4100, "phase": "build"})
    assert F.read_local("j")["port"] == 4100


def test_local_state_reads_as_empty_for_a_folder_or_a_bad_id(fx):
    (F.JOBS / "j" / "job.json").mkdir(parents=True)
    assert F.read_local("j") == {}
    for job in ("missing", "../x", "a/b", "", ".", "..", "a" * 300):
        assert F.read_local(job) == {}, job


def test_local_state_works_when_the_jobs_folder_is_a_link(fx, monkeypatch):
    """The owner may keep the jobs folder elsewhere and link to it."""
    real = fx / "real-jobs"
    real.mkdir()
    link = fx / "jobs-link"
    link.symlink_to(real)
    monkeypatch.setattr(F, "JOBS", link)
    F.write_local({"id": "j", "port": 4100, "phase": "build"})
    assert F.read_local("j")["port"] == 4100
    assert (real / "j" / "job.json").is_file()


def test_write_local_refuses_a_path_as_a_job_id(fx):
    with pytest.raises(ValueError):
        F.write_local({"id": "../outside"})
    assert not (fx / "outside").exists()


def test_write_local_keeps_the_cache_if_replace_fails(fx, monkeypatch):
    F.write_local({"id": "j", "port": 4100, "phase": "spec"})
    dest = F.local_path("j")
    before = dest.read_bytes()

    def fail(*args, **kwargs):
        raise OSError("replace failed")

    with monkeypatch.context() as patch:
        patch.setattr(os, "replace", fail)
        with pytest.raises(OSError, match="replace failed"):
            F.write_local({"id": "j", "phase": "build"})
    assert dest.read_bytes() == before
    assert list(dest.parent.iterdir()) == [dest]
    F.write_local({"id": "j", "phase": "build"})
    saved = json.loads(dest.read_text())
    assert saved["port"] == 4100 and saved["cache"]["phase"] == "build"


def test_store_never_reads_local_fields_from_linear(fx, monkeypatch, tmp_path):
    """worktree, folder and port are this Mac's own: save strips them, so a
    shared copy carrying one is forged and must not point gc at another
    worktree."""
    repo = tmp_path / "repo"
    repo.mkdir()
    sh("git", "init", "-q", "-b", "main", cwd=repo)
    sh("git", "-c", "user.email=a@b", "-c", "user.name=a", "commit", "-q",
       "--allow-empty", "-m", "x", cwd=repo)
    victim = tmp_path / "victim-active-job-worktree"
    sh("git", "worktree", "add", "-q", "-b", "other", str(victim), cwd=repo)
    monkeypatch.setattr(F.CTX, "REPO", repo)
    forged = {"schema": 1, "id": "forged", "phase": "merged", "worktree": str(victim),
              "folder": "/tmp/elsewhere", "port": 1}
    F.STORE = GqlStore({F.JOB_URL + "forged": forged})
    got = F.STORE.get("forged")
    assert got is not None and not set(F.LOCAL_FIELDS) & set(got)
    jobs = F.all_jobs()
    assert [d.get("worktree") for d in jobs] == [None]
    assert jobs[0]["folder"] == str(F.JOBS / "forged") and "port" not in jobs[0]
    acts = []
    with F.gc_git_soft():
        F.gc_worktrees(jobs, {d["id"]: d for d in jobs}, True, acts)
    assert victim.exists() and not any("victim" in a for a in acts)


@pytest.mark.parametrize("apply", [False, True])
def test_gc_keeps_worktrees_outside_the_job_profile(fx, monkeypatch, apply):
    monkeypatch.setattr(F.CTX, "WORKTREES", fx / "other-profile")
    root = F.profile_values("swe-factory")["WORKTREES"]
    outside = F.CTX.WORKTREES / "outside"
    inside = root / "inside"
    outside.mkdir(parents=True)
    inside.mkdir(parents=True)
    link = root / "link"
    link.symlink_to(outside)
    # The same folder under another spelling of its path is still inside.
    alias = fx / "alias"
    alias.symlink_to(root)
    spelled = alias / "spelled"
    spelled.mkdir()
    for wt in (outside, link, root, inside, spelled):
        put_job(fx, wt.name, "swe-factory", phase="merged")
        F.local_path(wt.name).write_text(json.dumps({"worktree": str(wt)}))

    removed = []

    def run(argv, **kwargs):
        assert argv[:3] == ["git", "worktree", "remove"]
        removed.append(Path(argv[-1]))
        return subprocess.CompletedProcess(argv, 0)

    monkeypatch.setattr(F.subprocess, "run", run)
    monkeypatch.setattr(F, "gc_verify", lambda by_id, apply: [])
    jobs = F.all_jobs()
    acts = []
    with F.gc_git_soft():
        F.gc_worktrees(jobs, {d["id"]: d for d in jobs}, apply, acts)
    assert removed == ([inside.resolve(), spelled.resolve()] if apply else [])
    for wt in (outside, link, root):
        assert any(a.startswith(f"keep worktree {wt.name}:") for a in acts), acts
    for wt in (inside, spelled):
        assert any(a.startswith(f"remove worktree {wt.name}") for a in acts), acts


def gc_two_merged_jobs(fx, monkeypatch, apply, on_remove=lambda name: None):
    """gc over merged jobs `open` and `plain`: (names removed, its lines).
    `on_remove` runs while a worktree is being removed."""
    root = F.profile_values("swe-factory")["WORKTREES"]
    for name in ("open", "plain"):
        (root / name).mkdir(parents=True, exist_ok=True)
        put_job(fx, name, "swe-factory", phase="merged")
        F.local_path(name).write_text(json.dumps({"worktree": str(root / name)}))
    removed = []

    def run(argv, **kwargs):
        assert argv[:3] == ["git", "worktree", "remove"]
        removed.append(Path(argv[-1]).name)
        on_remove(removed[-1])
        return subprocess.CompletedProcess(argv, 0)

    monkeypatch.setattr(F.subprocess, "run", run)
    monkeypatch.setattr(F, "gc_verify", lambda by_id, apply: [])
    jobs, acts = F.all_jobs(), []
    with F.gc_git_soft():
        F.gc_worktrees(jobs, {d["id"]: d for d in jobs}, apply, acts)
    return sorted(removed), acts


@pytest.mark.parametrize("apply", [False, True])
def test_gc_keeps_the_worktree_of_a_job_with_a_recorded_session(fx, monkeypatch, apply):
    """GOO-1067: the watchdog runs gc before close-finished, so a finished
    job's session may still be open in its worktree."""
    record = fx / "job-sessions.json"
    record.write_text(json.dumps({"version": 1, "jobs": {"open": {"agent": "fjob-open"}}}))
    removed, acts = gc_two_merged_jobs(fx, monkeypatch, apply)
    assert removed == (["plain"] if apply else [])
    assert "keep worktree open: its session is still open" in acts
    assert any(a.startswith("remove worktree plain") for a in acts), acts
    # close-finished closed the session and dropped its record.
    record.write_text(json.dumps({"version": 1, "jobs": {}}))
    removed, acts = gc_two_merged_jobs(fx, monkeypatch, apply)
    assert removed == (["open", "plain"] if apply else [])
    assert any(a.startswith("remove worktree open") for a in acts), acts


def test_gc_keeps_the_worktree_of_a_session_recorded_during_the_run(fx, monkeypatch):
    """GOO-1067: `open` can record a session while gc removes an earlier
    job's worktree. gc takes no session lock, so it reads the record again
    before each removal."""
    def record_the_other(name):
        other = {"open": "plain", "plain": "open"}[name]
        (fx / "job-sessions.json").write_text(json.dumps(
            {"version": 1, "jobs": {other: {"agent": f"fjob-{other}"}}}))

    removed, acts = gc_two_merged_jobs(fx, monkeypatch, True, record_the_other)
    assert len(removed) == 1
    kept = {"open": "plain", "plain": "open"}[removed[0]]
    assert f"keep worktree {kept}: its session is still open" in acts


def test_gc_reads_the_session_record_after_it_has_the_git_lock(fx, monkeypatch):
    """The wait for the git lock is the long part: a session recorded during
    it keeps its worktree, and the lock is given back."""
    real, released = F.gc_git_soft.acquire, []

    def acquire():
        took = real()
        (fx / "job-sessions.json").write_text(json.dumps(
            {"version": 1, "jobs": {n: {"agent": f"fjob-{n}"} for n in ("open", "plain")}}))
        return took

    release = F._GIT_LOCK.release
    monkeypatch.setattr(F.gc_git_soft, "acquire", acquire)
    monkeypatch.setattr(F._GIT_LOCK, "release", lambda took: (released.append(took), release(took)))
    removed, acts = gc_two_merged_jobs(fx, monkeypatch, True)
    assert removed == [] and len(released) == 1
    assert {f"keep worktree {n}: its session is still open" for n in ("open", "plain")} <= set(acts)


@pytest.mark.parametrize("text", [
    None, "{", "[]", '{"jobs": [1]}', '{"jobs": {"open": 1}}', '{"jobs": {"open": {}}}',
    '{"jobs": {"open": {"agent": 1}}}'])
def test_gc_with_no_readable_session_record_removes_as_before(fx, monkeypatch, text):
    if text is not None:
        (fx / "job-sessions.json").write_text(text)
    assert gc_two_merged_jobs(fx, monkeypatch, True)[0] == ["open", "plain"]


# -------------------------------------------------------------- lenses --

def test_swe_factory_jobs_get_no_ui_ux_or_verify_lens(fx):
    (fx / "verify.mode").write_text("gate 2000-01-01\n")
    d = {"created": "2026-11-30T10:00:00", "verify_pin": {"kind": "bug"}}
    files = ["frontend/app/page.tsx", "payload/factory/bin/factory"]
    assert F.ui_changed(files) == ["frontend/app/page.tsx"]
    with F.repo_ctx("swe-factory"):
        assert F.ui_changed(files) == []
        assert F.verify_needed(d) is False and F.verify_gated(d) is False
        assert F.ci_stale_mode() == "off"


def test_parallel_relations_ignore_jobs_of_another_repo(fx, monkeypatch):
    mine = {"id": "m", "repo": "swe-factory"}
    other = {"id": "o", "phase": "build"}         # NOUS, same file name
    same = {"id": "s", "phase": "build", "repo": "swe-factory"}
    seen = []
    monkeypatch.setattr(F, "job_state", lambda h, t=None, **k: "running")
    monkeypatch.setattr(F, "claim_of", lambda h, cache=None: seen.append(h["id"]) or None)
    monkeypatch.setattr(F, "relation", lambda *a, **k: None)
    F.relations({"id": "m", "paths": ["README.md"]}, [mine, other, same], "claim", {})
    assert seen == ["s"]


# ------------------------------------------------------------- guards --

def git_repo(path: Path, url: str, branch: str) -> Path:
    path.mkdir(parents=True)
    sh("git", "init", "-q", "-b", branch, cwd=path)
    sh("git", "remote", "add", "origin", url, cwd=path)
    return path


@pytest.fixture
def guard(tmp_path, monkeypatch):
    fac = tmp_path / "factory"
    (fac / "repos").mkdir(parents=True)
    for p in REPOS.glob("*.json"):
        shutil.copy(p, fac / "repos" / p.name)
    monkeypatch.setattr(G, "FACTORY", fac)
    monkeypatch.setattr(G, "LOG", fac / "logs" / "gh-guard.log", raising=False)
    return {
        "fac": fac,
        "nous": str(git_repo(tmp_path / "nous", "git@github.com:goodwiins/NOUS-Research-Assistant.git",
                             "develop")),
        "swe": str(git_repo(tmp_path / "swe", "https://github.com/goodwiins/swe-factory.git", "main")),
        "other": str(git_repo(tmp_path / "other", "https://github.com/someone/else.git", "main")),
        "local": str(git_repo(tmp_path / "local", str(tmp_path / "bare.git"), "main")),
        "nogit": str(tmp_path),
    }


@pytest.mark.parametrize("where,cmd", [
    ("nous", "git push origin develop"),
    ("nous", "git push origin HEAD:develop"),
    ("nous", "git push origin HEAD:refs/heads/develop"),
    ("nous", "git push origin :develop"),
    ("nous", "git push --force origin +fix:develop"),
    ("nous", "git push"),                                     # on develop, no refspec
    ("nous", "git push origin"),
    ("nous", "git push https://github.com/Goodwiinz/NOUS-Research-Assistant develop"),
    ("swe", "git push origin main"),
    ("swe", "git push origin HEAD:main"),
    ("swe", "git push origin :refs/heads/main"),
    ("swe", "git push"),
    ("swe", "git push --repo=origin"),
    ("swe", "git push origin factory/2026-11-30-x"),
    ("nous", "git push origin factory/2026-11-30-x"),
    ("nogit", "git push origin main"),                        # repo unknown: fail closed
    ("nogit", "git push origin develop"),
])
def test_push_to_a_profiled_base_or_factory_branch_is_denied(guard, where, cmd):
    assert G.verdict(cmd, guard[where]) is not None, cmd


@pytest.mark.parametrize("where,cmd", [
    ("nous", "git push origin fix/x"),
    ("nous", "git push origin main"),                         # not NOUS's base
    ("nous", "git push --tags"),
    ("swe", "git push origin fix/x"),
    ("swe", "git push origin develop"),                       # not swe-factory's base
    ("swe", "git push origin v0.2.0"),
    ("other", "git push origin main"),                        # no profile for this repo
    ("other", "git push origin develop"),
    ("local", "git push origin main"),                        # not on GitHub
])
def test_push_elsewhere_is_allowed(guard, where, cmd):
    assert G.verdict(cmd, guard[where]) is None, cmd


def test_a_broken_profile_protects_every_usual_base_name(guard):
    assert G.verdict("git push origin main", guard["other"]) is None
    (guard["fac"] / "repos" / "broken.json").write_text("{not json")
    for b in ("main", "master", "develop", "trunk"):
        assert G.verdict(f"git push origin {b}", guard["other"]) is not None, b
    assert G.verdict("git push origin fix/x", guard["other"]) is None


def test_nous_develop_stays_protected_without_any_profile(guard):
    shutil.rmtree(guard["fac"] / "repos")
    assert G.verdict("git push origin develop", guard["nous"]) is not None
    assert G.verdict("git push origin main", guard["swe"]) is None   # swe-factory needs its profile


@pytest.mark.parametrize("cmd,denied", [
    ("gh api -X PATCH repos/goodwiins/swe-factory/git/refs/heads/main -f sha=abc", True),
    ("gh api -X PATCH repos/Goodwiinz/NOUS-Research-Assistant/git/refs/heads/develop -f sha=abc", True),
    ("gh api -X PUT repos/goodwiins/swe-factory/contents/README.md -f branch=main -f sha=abc", True),
    ("gh api -X POST repos/goodwiins/swe-factory/merges -f base=main -f head=fix/x", True),
    ("gh api -X PATCH repos/someone/else/git/refs/heads/main -f sha=abc", False),
    ("gh api -X PATCH repos/goodwiins/swe-factory/git/refs/heads/fix/x -f sha=abc", False),
    ("gh api -X PATCH repos/goodwiins/swe-factory/git/refs/heads/factory/j -f sha=abc", True),
])
def test_gh_api_writes_to_a_profiled_base_are_denied(guard, cmd, denied):
    assert (G.verdict(cmd, guard["other"]) is not None) is denied, cmd


def test_gh_api_placeholder_repo_is_the_cwds_origin(guard):
    cmd = "gh api -X PATCH repos/{owner}/{repo}/git/refs/heads/main -f sha=abc"
    assert G.verdict(cmd, guard["swe"]) is not None
    assert G.verdict(cmd, guard["other"]) is None


# ------------------------------------------------ related tests, lint --

LANE_OK = [PY39, "-c", "print('lane ran')"]
LANE_RED = [PY39, "-c", "import sys; print('FAILED tests/plugin/test_x.py::test_y'); sys.exit(1)"]


def swe_job(tmp_path, lanes, change="scripts/build-plugin", unit_lane=None):
    """A swe-factory job: factory home with its profile, a worktree with one
    commit on origin/main and one change. `unit_lane` names the profile's
    unit lane (none by default)."""
    home = tmp_path / "home"
    (home / "repos").mkdir(parents=True)
    prof = json.loads((REPOS / "swe-factory.json").read_text())
    prof["related_tests"]["lanes"] = lanes
    prof["related_tests"].pop("unit_lane", None)
    if unit_lane is not None:
        prof["related_tests"]["unit_lane"] = unit_lane
    (home / "repos" / "swe-factory.json").write_text(json.dumps(prof))
    wt = tmp_path / "swe" / ".claude" / "worktrees" / f"factory-{JOB}"
    wt.mkdir(parents=True)
    sh("git", "init", "-q", "-b", f"factory/{JOB}", cwd=wt)
    for k, v in (("user.email", "t@example.com"), ("user.name", "t")):
        sh("git", "config", k, v, cwd=wt)
    (wt / "README.md").write_text("x\n")
    sh("git", "add", ".", cwd=wt)
    sh("git", "commit", "-qm", "base", cwd=wt)
    base = sh("git", "rev-parse", "HEAD", cwd=wt)
    sh("git", "update-ref", "refs/remotes/origin/main", base, cwd=wt)
    f = wt / change
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text("print('changed')\n")
    folder = home / "jobs" / JOB
    folder.mkdir(parents=True)
    (folder / "build.md").write_text("STATUS: READY\n")
    (folder / "job.json").write_text(json.dumps({"id": JOB, "worktree": str(wt), "cache": {
        "repo": "swe-factory", "base": "origin/main", "base_sha": base, "round": 1, "max_rounds": 3}}))
    return {"home": home, "wt": wt, "folder": folder,
            "env": dict(os.environ, FACTORY_HOME=str(home), FACTORY_RELATED_BUDGET="120")}


def check(job, staged=False):
    return subprocess.run([PY39, "-I", str(BIN / "factory-related-tests"),
                           "--check-staged" if staged else "--check", JOB],
                          capture_output=True, text=True, env=job["env"], timeout=120,
                          stdin=subprocess.DEVNULL, cwd=job["wt"] if staged else None)


@needs_builder_sandbox
def test_related_tests_run_the_profiles_lanes_green(tmp_path):
    job = swe_job(tmp_path, [{"name": "plugin", "paths": ["scripts/"], "argv": LANE_OK, "timeout": 60},
                             {"name": "ui", "paths": ["ui/"], "argv": LANE_RED, "timeout": 60}])
    r = check(job)
    rep = (job["folder"] / "related-tests.md").read_text()
    assert r.returncode == 0, r.stdout + r.stderr
    assert rep.splitlines()[0] == "RELATED: GREEN"
    assert "## plugin" in rep and "## ui" not in rep           # only the lane whose paths changed
    assert "merge-base(origin/main, HEAD)" in rep
    assert "backend" not in rep.split("## lint")[0].split("## plugin")[1]
    # no linter runs for a lanes profile, so the report names no linted file
    assert rep.splitlines()[1] == "LINT: CLEAN 0 python, 0 frontend file(s)"
    assert "- ruff" not in rep and "- eslint" not in rep


LANE_TIKTOKEN = [PY39, "-c", "import os, sys\n"
                 "leak = os.environ.get('TIKTOKEN_CACHE_DIR')\n"
                 "try:\n open(sys.argv[1]).read(); leak = leak or 'read ' + sys.argv[1]\n"
                 "except OSError:\n pass\n"
                 "print('FAILED tests/plugin/test_x.py::tiktoken', leak) if leak else None\n"
                 "sys.exit(1 if leak else 0)"]


@needs_builder_sandbox
def test_related_lanes_of_another_profile_get_no_tiktoken_cache(tmp_path):
    """GOO-1033: the tiktoken cache grant is for NOUS backend tests only. A
    swe-factory lane neither sees TIKTOKEN_CACHE_DIR nor can read the cache."""
    home = tmp_path / "home"
    cache = home / "cache" / "tiktoken"
    cache.mkdir(parents=True)
    seeded = cache / "9b5ad71b2ce5302211f9c61530b329a4922fc6a4"
    seeded.write_text("seeded\n")
    job = swe_job(tmp_path, [{"name": "plugin", "paths": ["scripts/"],
                              "argv": [*LANE_TIKTOKEN, os.path.realpath(seeded)], "timeout": 60}])
    r = check(job)
    rep = (job["folder"] / "related-tests.md").read_text()
    assert r.returncode == 0 and rep.splitlines()[0] == "RELATED: GREEN", r.stdout + r.stderr + rep


@needs_builder_sandbox
def test_related_tests_red_lane_fails_the_check(tmp_path):
    job = swe_job(tmp_path, [{"name": "plugin", "paths": ["scripts/"], "argv": LANE_RED, "timeout": 60}])
    r = check(job)
    assert r.returncode == 1 and r.stdout.splitlines()[0] == "RELATED: RED", r.stdout + r.stderr


@needs_builder_sandbox
def test_related_tests_refuse_an_unreadable_profile(tmp_path):
    job = swe_job(tmp_path, [{"name": "plugin", "paths": ["scripts/"], "argv": LANE_OK}])
    (job["home"] / "repos" / "swe-factory.json").write_text("{bad")
    r = check(job)
    assert r.returncode == 1 and r.stdout.startswith("RELATED: SKIPPED repo profile swe-factory")


GOO877_LANES = [{"name": "plugin", "paths": ["scripts/"], "argv": LANE_RED, "timeout": 60},
                {"name": "ui", "paths": ["ui/"], "argv": LANE_OK, "timeout": 60}]


@needs_builder_sandbox
def test_goo1111_a_path_outside_every_lane_runs_the_unit_lane_beside_a_lane_it_hits(tmp_path):
    """GOO-1111 (owner decision, 2026-12-18): a path no lane takes ran no
    test when another path of the change hit a lane. Now the unit lane runs
    too; without a unit lane the report names the uncovered paths."""
    lanes = [GOO877_LANES[0], dict(GOO877_LANES[1], argv=LANE_OK)]
    job = swe_job(tmp_path, lanes, change="ui/app.py", unit_lane="plugin")
    (job["wt"] / ".circleci").mkdir()
    (job["wt"] / ".circleci" / "config.yml").write_text("version: 2.1\n")
    for staged in (False, True):
        r = check(job, staged)
        rep = (job["folder"] / "related-tests.md").read_text()
        assert r.returncode == 1 and r.stdout.splitlines()[0] == "RELATED: RED", r.stdout + r.stderr
        assert "## plugin" in rep and "## ui" in rep
        assert "no lane covers .circleci/config.yml: ran the unit lane (plugin)" in rep
    # the ui lane alone: green, no unit lane
    job = swe_job(tmp_path / "ui-only", lanes, change="ui/app.py", unit_lane="plugin")
    r = check(job, staged=True)
    rep = (job["folder"] / "related-tests.md").read_text()
    assert r.returncode == 0 and r.stdout.splitlines()[0] == "RELATED: GREEN", r.stdout + r.stderr
    assert "## plugin" not in rep and "## ui" in rep
    # no unit lane: the lane it hits decides, and the report names the rest
    job = swe_job(tmp_path / "no-unit", lanes, change="ui/app.py")
    (job["wt"] / ".circleci").mkdir()
    (job["wt"] / ".circleci" / "config.yml").write_text("version: 2.1\n")
    r = check(job, staged=True)
    rep = (job["folder"] / "related-tests.md").read_text()
    assert r.returncode == 0 and r.stdout.splitlines()[0] == "RELATED: GREEN", r.stdout + r.stderr
    assert "no lane covers .circleci/config.yml and the profile names no related_tests.unit_lane" in rep


@needs_builder_sandbox
def test_goo877_a_change_outside_every_lane_runs_the_unit_lane(tmp_path):
    """GOO-877: a change no lane's paths take reported `RELATED: SKIPPED no
    changed file maps to a test` and the commit gate passed it untested.
    Now it runs the profile's unit lane, as a profile without lanes does."""
    job = swe_job(tmp_path, GOO877_LANES, change=".circleci/config.yml", unit_lane="plugin")
    for staged in (False, True):
        r = check(job, staged)
        rep = (job["folder"] / "related-tests.md").read_text()
        assert r.returncode == 1 and r.stdout.splitlines()[0] == "RELATED: RED", r.stdout + r.stderr
        assert "## plugin" in rep and "## ui" not in rep
        assert "no lane covers .circleci/config.yml: ran the unit lane (plugin)" in rep
    # the unit lane decides: green when it passes
    job = swe_job(tmp_path / "green", [dict(GOO877_LANES[0], argv=LANE_OK), GOO877_LANES[1]],
                  change=".circleci/config.yml", unit_lane="plugin")
    r = check(job, staged=True)
    assert r.returncode == 0 and r.stdout.splitlines()[0] == "RELATED: GREEN", r.stdout + r.stderr


@needs_builder_sandbox
@pytest.mark.parametrize("change", ["docs/guide.txt", "NOTES.md", "ui/README.md"])
def test_goo877_docs_only_still_skips(tmp_path, change):
    job = swe_job(tmp_path, GOO877_LANES, change=change, unit_lane="plugin")
    (job["wt"] / "README.md").write_text("changed\n")
    for staged in (False, True):
        r = check(job, staged)
        rep = (job["folder"] / "related-tests.md").read_text()
        assert r.returncode == 0, r.stdout + r.stderr
        if change.startswith("ui/"):  # a lane's path, even for Markdown: that lane runs
            assert r.stdout.splitlines()[0] == "RELATED: GREEN" and "## ui" in rep
        else:
            assert r.stdout.splitlines()[0] == "RELATED: SKIPPED no changed file maps to a test"
            assert "## plugin" not in rep


@needs_builder_sandbox
def test_goo877_no_unit_lane_fails_the_gate(tmp_path):
    """A lanes profile with no unit lane: the change outside every lane
    fails every gate with the reason, never a pass."""
    job = swe_job(tmp_path, GOO877_LANES, change=".circleci/config.yml")
    for staged in (False, True):
        r = check(job, staged)
        first = r.stdout.splitlines()[0]
        assert r.returncode == 1, r.stdout + r.stderr
        assert first.startswith("RELATED: SKIPPED no unit lane: no lane of repo profile swe-factory covers"), first
        assert first.endswith("names no related_tests.unit_lane to run instead: .circleci/config.yml"), first
        assert "## plugin" not in (job["folder"] / "related-tests.md").read_text()
    # a hook run does not pass it either: the report keeps the reason for --check
    assert RT.check_exit(first, "LINT: CLEAN 0 python, 0 frontend file(s)") == 1


def test_goo877_a_unit_lane_must_name_one_of_the_lanes(tmp_path):
    (tmp_path / "repos").mkdir()
    prof = json.loads((REPOS / "swe-factory.json").read_text())
    job = {"cache": {"repo": "swe-factory"}}
    for unit, ok in (("plugin", True), ("nope", False), (5, False), ("", False)):
        prof["related_tests"]["unit_lane"] = unit
        (tmp_path / "repos" / "swe-factory.json").write_text(json.dumps(prof))
        got, err = RT.job_profile(str(tmp_path), job)
        if ok:
            assert err == "" and RT.unit_lane_of(got)["name"] == unit
        else:
            assert got is None and err == ("repo profile swe-factory has a related_tests unit_lane "
                                           "that names none of its lanes"), unit
    del prof["related_tests"]["unit_lane"]
    (tmp_path / "repos" / "swe-factory.json").write_text(json.dumps(prof))
    got, err = RT.job_profile(str(tmp_path), job)
    assert err == "" and RT.unit_lane_of(got) is None


def test_related_tests_keep_nous_jobs_on_the_nous_mapping(tmp_path):
    assert RT.job_profile(str(tmp_path), {"cache": {"base": "origin/develop"}}) == (None, "")
    assert RT.job_base_ref({"cache": {}}) == "origin/develop"
    assert RT.job_base_ref({"cache": {"base": "origin/main"}}) == "origin/main"
    assert RT.job_base_ref({"cache": {"base": "origin/../x"}}) == "origin/develop"
    assert RT.lanes_of(None) is None


@needs_builder_sandbox
def test_edit_check_skips_the_nous_lint_for_a_swe_factory_job(tmp_path):
    job = swe_job(tmp_path, [{"name": "plugin", "paths": ["scripts/"], "argv": LANE_OK}],
                  change="scripts/x.py")
    log = tmp_path / "uvx.log"
    uvx = tmp_path / "uvx"
    uvx.write_text(f"#!/bin/sh\necho \"$@\" >> {log}\nexit 1\n")
    uvx.chmod(0o755)
    payload = {"session_id": "s", "hook_event_name": "PostToolUse", "tool_name": "Edit", "cwd": "/tmp",
               "tool_input": {"file_path": str(job["wt"] / "scripts" / "x.py")}}
    env = dict(job["env"], FACTORY_UVX=str(uvx))
    r = subprocess.run([PY39, "-I", str(BIN / "factory-edit-check")], input=json.dumps(payload),
                       capture_output=True, text=True, env=env, timeout=60)
    assert (r.returncode, r.stdout, r.stderr) == (0, "", "") and not log.exists()
    # The same edit in a NOUS job runs the pinned tools.
    (job["folder"] / "job.json").write_text(json.dumps({"id": JOB, "worktree": str(job["wt"])}))
    r = subprocess.run([PY39, "-I", str(BIN / "factory-edit-check")], input=json.dumps(payload),
                       capture_output=True, text=True, env=env, timeout=60)
    assert log.exists()


@needs_builder_sandbox
@pytest.mark.parametrize("path", ["codex/skills/swe-factory/SKILL.md", "codex/hooks.json",
                                  ".codex-plugin/plugin.json", ".agents/plugins/marketplace.json",
                                  "docs/guide.md"])
def test_swe_factory_codex_lane_selection(tmp_path, path):
    profile = json.loads((REPOS / "swe-factory.json").read_text())["related_tests"]
    lanes = [dict(lane, argv=LANE_OK, pytest_python=None) for lane in profile["lanes"]]
    job = swe_job(tmp_path, lanes, change=path, unit_lane=profile["unit_lane"])
    if path == "codex/hooks.json":
        # The same lanes must run when the file is removed.
        wt = job["wt"]
        sh("git", "add", path, cwd=wt)
        sh("git", "commit", "-qm", "add hooks", cwd=wt)
        sh("git", "update-ref", "refs/remotes/origin/main", "HEAD", cwd=wt)
        (wt / path).unlink()
    r = check(job)
    assert r.returncode == 0, r.stdout + r.stderr
    report = (job["folder"] / "related-tests.md").read_text()
    for name in ("plugin", "version-bump"):
        assert ("## " + name in report) == (path != "docs/guide.md"), report


def test_swe_factory_version_bump_lane_matches_its_ci(tmp_path):
    """The lane runs CI's version-bump job on the worktree: a shipped file
    changed without a new plugin.json version is red; a bump, or a change to
    nothing shipped, is green."""
    lane = next(lane for lane in json.loads((REPOS / "swe-factory.json").read_text())["related_tests"]["lanes"]
                if lane["name"] == "version-bump")
    repo = tmp_path / "r"
    (repo / ".claude-plugin").mkdir(parents=True)
    source = Path(os.environ.get("FACTORY_SOURCE_REPO", Path(__file__).resolve().parents[3]))
    (repo / ".circleci").mkdir()
    (repo / ".circleci/check-release-version.py").symlink_to(source / ".circleci/check-release-version.py")
    (repo / "scripts").mkdir()
    (repo / ".claude-plugin" / "plugin.json").write_text('{"version": "0.2.0"}\n')
    (repo / "scripts" / "x").write_text("1\n")
    (repo / "README.md").write_text("x\n")
    sh("git", "init", "-q", cwd=repo)
    sh("git", "add", "-A", cwd=repo)
    sh("git", "-c", "user.email=t@example.invalid", "-c", "user.name=t", "-c", "commit.gpgsign=false",
       "commit", "-qm", "base", cwd=repo)
    sh("git", "update-ref", "refs/remotes/origin/main", "HEAD", cwd=repo)

    def run():
        return subprocess.run(lane["argv"], cwd=repo, capture_output=True, text=True, timeout=60)

    (repo / "README.md").write_text("y\n")
    assert run().returncode == 0  # nothing shipped changed
    (repo / "scripts" / "x").write_text("2\n")
    r = run()
    assert r.returncode == 1 and "newer than 0.2.0" in r.stderr
    (repo / "scripts" / "x").write_text("1\n")
    (repo / "codex").mkdir()
    (repo / "codex" / "hooks.json").write_text("{}\n")
    assert run().returncode == 1  # untracked
    sh("git", "add", "codex/hooks.json", cwd=repo)
    assert run().returncode == 1  # staged
    (repo / ".claude-plugin" / "plugin.json").write_text('{"version": "0.2.1"}\n')
    r = run()
    assert r.returncode == 0 and "from 0.2.0 to 0.2.1" in r.stdout
    assert any(p.startswith(".claude-plugin/") for p in lane["paths"])


@needs_builder_sandbox
def test_related_lane_isolated_with_linked_git_metadata(tmp_path):
    checkout = tmp_path / "checkout"
    checkout.mkdir()
    sh("git", "init", "-q", "-b", "main", cwd=checkout)
    (checkout / "tracked").write_text("initial\n")
    sh("git", "add", "tracked", cwd=checkout)
    sh("git", "-c", "user.name=Test", "-c", "user.email=test@example.invalid",
       "commit", "-qm", "base", cwd=checkout)
    sh("git", "update-ref", "refs/remotes/origin/main", "HEAD", cwd=checkout)
    sibling = checkout / "operator"
    sibling.write_text("synthetic secret")
    lane = r"""
import errno, os, pathlib, socket, subprocess, sys
outside, shared_git = map(pathlib.Path, sys.argv[1:])
assert 'FACTORY_TEST_CREDENTIAL' not in os.environ
assert pathlib.Path(os.environ['HOME']).is_dir()
assert pathlib.Path(os.environ['HOME']) != outside.parent
assert subprocess.check_output(['git', 'show', 'HEAD:tracked']).strip() == b'initial'
pathlib.Path('link').symlink_to(outside)
for path, action in [(pathlib.Path('link'), pathlib.Path.read_text),
                     (outside, lambda p: p.write_text('modified')),
                     (pathlib.Path('.git'), lambda p: p.write_text('modified')),
                     (shared_git / 'config', lambda p: p.write_text('modified'))]:
    try:
        action(path)
    except PermissionError:
        pass
    else:
        raise AssertionError(f'sandbox allowed {path}')
sock = socket.socket()
try:
    sock.bind(('127.0.0.1', 0))
except OSError as e:
    assert e.errno in {errno.EPERM, errno.EACCES}, e
else:
    raise AssertionError('sandbox allowed a listener')
pathlib.Path(os.environ['TMPDIR'], 'scratch').write_text('ok')
pathlib.Path('lane-result').write_text('ok')
"""
    job = swe_job(tmp_path, [{"name": "isolation", "paths": ["scripts/"],
                             "argv": [PY39, "-I", "-c", lane, str(sibling), str(checkout / ".git")]}])
    linked = checkout / ".claude" / "worktrees" / f"factory-{JOB}"
    linked.parent.mkdir(parents=True)
    sh("git", "worktree", "add", "-qb", f"factory/{JOB}", linked, cwd=checkout)
    (linked / "scripts").mkdir()
    (linked / "scripts" / "changed.py").write_text("pass\n")
    job_data = json.loads((job["folder"] / "job.json").read_text())
    job_data["worktree"] = str(linked)
    (job["folder"] / "job.json").write_text(json.dumps(job_data))
    job["env"]["FACTORY_TEST_CREDENTIAL"] = "synthetic credential"
    r = check(job)
    report = (job["folder"] / "related-tests.md").read_text()
    assert r.returncode == 0, report
    assert (linked / "lane-result").read_text() == "ok"
    assert sibling.read_text() == "synthetic secret"


@pytest.mark.skipif(os.environ.get("FACTORY_CI_OFFLINE") != "1",
                    reason="requires the offline pytest environments provisioned in CI")
@needs_builder_sandbox
@pytest.mark.parametrize("version", ["3.9", "3.11", "3.12"])
def test_related_lane_can_run_offline_pytest(tmp_path, version):
    lane = {"name": "offline-pytest", "paths": ["scripts/"], "pytest_python": version,
            "argv": ["{pytest-python}", "-m", "pytest", "scripts/test_cached.py", "-q"]}
    job = swe_job(tmp_path, [lane])
    major, minor = map(int, version.split("."))
    (job["wt"] / "scripts" / "test_cached.py").write_text(
        f"import sys\n\ndef test_version():\n    assert sys.version_info[:2] == {(major, minor)!r}\n")
    result = check(job)
    report = (job["folder"] / "related-tests.md").read_text()
    assert result.returncode == 0, report
    assert report.startswith("RELATED: GREEN")
    assert "## offline-pytest" in report


@pytest.mark.parametrize("operation", ["attachmentCreate", "attachmentUpdate"])
@pytest.mark.parametrize("receipt", [None, {}, {"success": False, "attachment": {"id": "unused"}}])
def test_unconfirmed_linear_claim_writes_raise_store_error(fx, monkeypatch, operation, receipt):
    st = GqlStore({})
    st._issue_ids["GOO-1234"] = "test-issue"
    if operation == "attachmentUpdate":
        st._ids[JOB] = "test-attachment"
    before = st._ids.copy()

    def refuse(query, variables):
        assert operation in query
        return {operation: receipt}

    monkeypatch.setattr(st, "gql", refuse)
    with pytest.raises(F.StoreError, match=operation):
        st.write({"schema": 1, "id": JOB, "linear": "GOO-1234"})
    assert st._ids == before


@pytest.mark.parametrize("attachment", [None, {}, {"id": " "}, {"id": 123}])
def test_linear_create_requires_an_attachment_id(fx, monkeypatch, attachment):
    st = GqlStore({})
    st._issue_ids["GOO-1234"] = "test-issue"
    result = {"attachmentCreate": {"success": True, "attachment": attachment}}
    monkeypatch.setattr(st, "gql", lambda query, variables: result)
    with pytest.raises(F.StoreError, match="attachment id"):
        st.write({"schema": 1, "id": JOB, "linear": "GOO-1234"})
    assert JOB not in st._ids


def test_two_forty_path_lists_round_trip_at_the_parallel_limit(fx):
    """GOO-818 S6 offline control. Exercise create, update and a fresh reader."""
    class ClaimStore(GqlStore):
        def gql(self, query, variables=None):
            if "attachmentCreate" in query:
                record = variables["in"]
                url = record["url"]
                self.att[url] = json.loads(json.dumps(record["metadata"]))
                return {"attachmentCreate": {"success": True, "attachment": {"id": url}}}
            if "attachmentUpdate" in query:
                assert variables["i"] in self.att
                self.att[variables["i"]] = json.loads(json.dumps(variables["in"]["metadata"]))
                return {"attachmentUpdate": {"success": True}}
            return super().gql(query, variables)

    st = ClaimStore({})
    st._issue_ids["GOO-1234"] = "test-issue"
    files = {name: [f"src/{name}/file{i}.py" for i in range(40)] for name in ("predicted", "actual")}
    doc = {"schema": 1, "id": JOB, "linear": "GOO-1234", "files": files, "notes": ""}
    doc["notes"] = "x" * (F.PAR_DOC_MAX - len(json.dumps(doc).encode()))
    assert not F.par_fit(doc)
    st.write(doc)
    assert GqlStore(st.att).get(JOB) == doc
    doc["notes"] += "x"
    assert F.par_fit(doc)
    assert doc["files"] == {"exclusive": True}
    st.write(doc)
    assert GqlStore(st.att).get(JOB) == doc
