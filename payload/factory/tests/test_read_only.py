"""`F --read-only <cmd>` (factory-UI finding of 2026-11-26: list, stats, show,
gc, active, claimable and evidence all wrote under ~/.claude).

Every command runs in its own process (ro_driver.py) on a fake home built
from scratch: HOME points at it, so the helper's factory folder, repository
and worktrees all lie under it. Linear is the suite's FakeLinear (recording
every write) and gh is a fake executable on PATH that only prints. Git is
real, on throwaway repositories with fixed dates (the same SHAs every
build).

- every allowlisted command, with --read-only: no file under the fake home
  changed (md5, mtime, mode of every file; every directory's listing and
  mtime) and FakeLinear saw no write;
- other commands under --read-only exit 2 `read-only: <cmd> changes state`;
- a forced write of every kind under --read-only exits 2 naming it;
- without the flag, each command behaves exactly as the untouched copy
  tests/reference/factory.pre-ro (differential: exit code, output, Linear writes and
  state, and every file afterwards).
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

import pytest

from test_factory import F, LINEAR_ME, call, jobs, make_job  # noqa: F401  (jobs is a fixture)

TESTS = Path(__file__).resolve().parent
BIN = TESTS.parent / "bin"
DRIVER = TESTS / "ro_driver.py"
# The untouched helper copy, kept outside bin/ and not executable (GOO-866);
# FACTORY_BIN names it relative to bin/ for ro_driver.
PRE_RO_BIN = "../tests/reference/factory.pre-ro"
PRE_RO = BIN / PRE_RO_BIN
J1, J2, J3, J4 = "2026-11-01-a-job", "2026-11-02-b-job", "2026-10-01-c-job", "2026-11-03-d-job"
GIT_DATE = "2026-11-01T10:00:00+00:00"
GIT_ENV = {"GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull,
           "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.test",
           "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.test",
           "GIT_AUTHOR_DATE": GIT_DATE, "GIT_COMMITTER_DATE": GIT_DATE}
FIXED = 1_790_000_000  # every built file's mtime

RO_CMDS = [
    ["list"], ["show", J1], ["stats"], ["verdicts", J1, "1"], ["doctor"], ["budget"],
    ["evidence", "41"], ["gc"], ["claimable", "GOO-1", "GOO-3", "GOO-4", "GOO-9"],
]
# fix round 2: new read commands (not in the differential: factory.pre-ro lacks them)
RO_NEW = [["chat-pending"], ["chat-ready"], ["ask-marker", J4], ["growth", J1]]  # ask-marker: fix round 4
RO_NEW += [["waiting", "--summary"]]
# GOO-886: the factory UI's reads (the pre-ro copy lacks them too)
RO_NEW += [["list", "--json"], ["constants"], ["shortlist"], ["shortlist", "--with-claims"],
           ["shortlist", "--with-dependencies"], ["shortlist", "--with-dependencies", "--compact"],
           ["waiting", "--answers"]]
RO_NEW += [["waiting", "--since", "-"]]
RO_NEW += [["review-target", "GOO-1", "41"], ["review-context", "41", "a"*40, "b"*40]]
# The flow report: job documents only (the pre-ro copy lacks it too).
RO_NEW += [["flow"], ["flow", "--days", "7"]]
REFUSED = [
    ["review-blocked", "41", "a"*40, "b"*40, "hook"],
    ["active"], ["claim", J1], ["release", J1], ["init", "x"], ["set", J1, "phase=build"],
    ["answers", J4], ["answers", J4, "--defer"], ["answers", J4, "--cleanup"], ["gc", "--apply"], ["push", J1], ["reopen", J4, "--to", "build"],
    ["escalate", J1, "DEFECT"], ["verify-mode", "shadow"], ["publish", J1], ["migrate"],
    ["xreview", J1, "1"], ["adopt", J1], ["decisions", J1], ["lenses", J1], ["head", J1],
    ["pr-review", J2], ["canary", J1], ["sheets", J1], ["commit", J1], ["preflight", J1],
    ["diffbase", J1], ["diffbase", J1, "--review"], ["diffbase", J1, "--with-head"],
    ["pr-create", J1, "--title", "t"], ["pr-edit", J1],
    ["pr-comment", "41", "x.md"], ["canary-score", J1], ["put-upload", "a", "b"],
    ["verify-env", J1, "1"], ["verify-prep", J1, "1"], ["verify-run", "t"],
    ["verify-confirm", J1, "1"], ["verify-collect", J1, "1"], ["nonsense"], [],
]


def git(*args, cwd):
    env = {**os.environ, **GIT_ENV}
    return subprocess.run(["git", *args], cwd=cwd, env=env, check=True, capture_output=True,
                          text=True).stdout.strip()


def build_home(root: Path) -> dict:
    """A fake home: a factory folder with four jobs, a repository with an
    origin, a factory worktree, and a branch only the origin has."""
    home = root / "home"
    fac = home / ".claude" / "factory"
    repo = home / "development" / "RAG_system"
    origin = home / "origin.git"
    for p in (fac / "jobs", repo, home / "fakebin"):
        p.mkdir(parents=True)
    git("init", "-q", "--bare", "-b", "develop", str(origin), cwd=home)
    git("init", "-q", "-b", "develop", cwd=repo)
    (repo / "a.txt").write_text("a\n")
    git("add", "a.txt", cwd=repo)
    git("commit", "-q", "-m", "base", cwd=repo)
    git("remote", "add", "origin", str(origin), cwd=repo)
    git("push", "-q", "origin", "develop", cwd=repo)
    base = git("rev-parse", "HEAD", cwd=repo)
    heads = {}
    for j in (J1, J2):
        git("checkout", "-q", "-b", f"factory/{j}", base, cwd=repo)
        (repo / f"{j}.txt").write_text(j + "\n")
        git("add", ".", cwd=repo)
        git("commit", "-q", "-m", j, cwd=repo)
        heads[j] = git("rev-parse", "HEAD", cwd=repo)
        git("push", "-q", "origin", f"factory/{j}", cwd=repo)
    git("checkout", "-q", "develop", cwd=repo)
    wt = repo / ".claude" / "worktrees" / f"factory-{J1}"
    git("worktree", "add", "-q", str(wt), f"factory/{J1}", cwd=repo)
    other = home / "other"
    git("clone", "-q", str(origin), str(other), cwd=home)
    git("checkout", "-q", "-b", "fix/goo-3-remote-only", cwd=other)
    git("push", "-q", "origin", "fix/goo-3-remote-only", cwd=other)

    def job(jid, **kw):
        d = {"id": jid, "phase": "build", "round": 1, "max_rounds": 3, "lease": None,
             "base_sha": base, "base": "origin/develop", "branch": f"factory/{jid}", "pr": None,
             "linear": "GOO-1", "home": "mini", "schema": F.SCHEMA, "rev": 3,
             "created": "2026-11-01T09:00:00"}
        d.update(kw)
        (fac / "jobs" / jid).mkdir()
        (fac / "jobs" / jid / "job.json").write_text(json.dumps(
            {"worktree": d.pop("worktree", "/nonexistent"), "port": 4100, "id": jid}))
        return d

    docs = {
        J1: job(J1, phase="review", worktree=str(wt), lenses_round={"1": ["code", "security"]}),
        J2: job(J2, phase="pr-open", pr=41, linear="GOO-2",
                lenses_round={"1": ["code", "security"]},
                decision={"verdict": "APPROVE", "kind": None, "round": 1, "head": heads[J2]},
                verdicts={"1": {"code": {"verdict": "PASS", "head": heads[J2], "base": base},
                                "security": {"verdict": "PASS", "head": heads[J2], "base": base}}},
                pr_review=heads[J2]),
        J3: job(J3, phase="pr-open", pr=40, linear="GOO-5"),
        J4: job(J4, phase="escalated", kind="POLICY", linear="GOO-4",
                escalated_at="2026-11-03T10:00:00",
                # GOO-1083: asked with its question on record (decision.md below)
                asked_q=hashlib.sha256(b"May it?").hexdigest()[:12]),
    }
    r1 = fac / "jobs" / J1 / "round-1"
    r1.mkdir()
    (r1 / "review-code.md").write_text(
        f"VERDICT: PASS\nHEAD: {heads[J1]}\nBASE: {base}\nVERIFY-PLAN: DISPUTED too weak\n\n## Findings\n")
    (r1 / "review-security.md").write_text(f"VERDICT: PASS\nHEAD: {heads[J1]}\nBASE: {base}\n")
    (fac / "jobs" / J1 / "spec.md").write_text("# T\n\n## Decisions needed\nNone.\n")
    (fac / "jobs" / J4 / "decision.md").write_text(
        "ESCALATE\nKIND: POLICY\n\n## Why\nx\n\n## For the human\nMay it?\n")
    (fac / "canaries.jsonl").write_text(json.dumps({"lens": "code", "result": "caught"}) + "\n")
    (fac / "verify.mode").write_text("shadow\n")
    (fac / "factory-targets.json").write_text('{"prs": ["1"], "branches": [], "at": 1}\n')
    (fac / "logs").mkdir()
    (fac / "logs" / "gh-guard.log").write_text("old\n")
    (fac / "usage").mkdir()
    (fac / "usage" / "s-ro.json").write_text(json.dumps({
        "seen_at": FIXED, "rate_limits": {"five_hour": {"used_percentage": 10, "resets_at": 0}}}))
    (fac / "venvs" / f"{J3}-verify-1").mkdir(parents=True)
    (fac / "verify-private").mkdir()
    # An owner answer from chat waiting to be posted (fix round 2: chat-pending)
    (fac / "owner-chat").mkdir(mode=0o700)
    (fac / "owner-chat" / "GOO-4.jsonl").write_text(json.dumps({
        "source": "prompt", "id": "GOO-4", "prompt": "owner: GOO-4 yes", "text": "yes",
        "session_id": "s", "transcript_path": "/nonexistent.jsonl",
        "ts": "2026-11-04T10:00:00Z"}) + "\n")
    # gh: a fake executable that only prints the answer its map gives.
    # GOO-876: factory.pre-ro names NOUS by the old spelling (GH_REPO_OLD).
    ghmap = {}
    for rp in (F.GH_REPO, F.GH_REPO_OLD):
        ghmap.update({
            f"pr view 40 --repo {rp} --json state": json.dumps({"state": "MERGED"}),
            f"pr view 41 --repo {rp} --json state": json.dumps({"state": "OPEN"}),
            f"pr view 41 --repo {rp} --json headRefOid,headRefName,files": json.dumps(
                {"headRefOid": heads[J2], "headRefName": f"factory/{J2}",
                 "files": [{"path": "backend/x.py"}]}),
        })
        for iss in ("GOO-1", "GOO-3", "GOO-4", "GOO-9"):
            for limit in (50, 200):  # reference helper and current helper
                ghmap[f'pr list --repo {rp} --state all --search "{iss}" --json '
                      f'number,title,body,headRefName --limit {limit}'] = "[]"
    (home / "gh.json").write_text(json.dumps(ghmap))
    gh = home / "fakebin" / "gh"
    gh.write_text(f"#!{sys.executable} -I\nimport json, sys\n"
                  f"m = json.load(open({str(home / 'gh.json')!r}))\n"
                  "k = ' '.join(sys.argv[1:])\n"
                  "if k not in m:\n    sys.stderr.write('fake gh: no answer for ' + k)\n    sys.exit(1)\n"
                  "print(m[k])\n")
    gh.chmod(0o755)
    for dirpath, dirnames, filenames in os.walk(home):
        for n in filenames + dirnames:
            os.utime(os.path.join(dirpath, n), (FIXED, FIXED), follow_symlinks=False)
    os.utime(home, (FIXED, FIXED))
    comments = {"GOO-4": [{"body": "Owner: yes", "createdAt": "2026-11-05T10:00:00Z", "user": LINEAR_ME}]}
    return {"home": home, "store": {"docs": docs, "comments": comments, "labels": {}}, "heads": heads,
            "base": base}


def snapshot(home: Path) -> dict:
    """md5, mtime and mode of every file; listing and mtime of every directory."""
    out = {}
    for dirpath, dirnames, filenames in os.walk(home):
        st = os.lstat(dirpath)
        out[os.path.relpath(dirpath, home) + "/"] = (sorted(dirnames + filenames), st.st_mtime_ns,
                                                     st.st_mode)
        for n in filenames:
            p = os.path.join(dirpath, n)
            st = os.lstat(p)
            if os.path.islink(p):
                body = os.readlink(p).encode()
            else:
                with open(p, "rb") as fh:
                    body = fh.read()
            out[os.path.relpath(p, home)] = (hashlib.md5(body).hexdigest(), st.st_mtime_ns,
                                             st.st_mode, st.st_size)
    return out


def drive(tmp: Path, built: dict, argv: list, binary: str = "factory", force: str | None = None,
          tag: str = "run") -> dict:
    home = built["home"]
    spec = {"tmp": str(tmp), "argv": argv, "store": built["store"], "force": force, "job": J1,
            "result": str(tmp / f"{tag}-result.json")}
    (tmp / f"{tag}-spec.json").write_text(json.dumps(spec))
    (tmp / f"{tag}-result.json").unlink(missing_ok=True)  # tags repeat: `list`, `list --json`
    env = {"HOME": str(home), "PATH": f"{home / 'fakebin'}:{os.environ['PATH']}",
           "FACTORY_HOST": "mini", "CLAUDE_CODE_SESSION_ID": "s-ro", "PYTHONDONTWRITEBYTECODE": "1",
           "FACTORY_BIN": binary, "RO_REAL_HOME": os.path.expanduser("~"), **GIT_ENV}
    res = subprocess.run([sys.executable, str(DRIVER), str(tmp / f"{tag}-spec.json")], env=env,
                         capture_output=True, text=True, timeout=300, cwd=str(tmp))
    assert (tmp / f"{tag}-result.json").exists(), res.stderr[-3000:]
    out = json.loads((tmp / f"{tag}-result.json").read_text())
    out.update(stdout=res.stdout, stderr=res.stderr)
    return out


@pytest.fixture(scope="module")
def ro_home(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("ro")
    return tmp, build_home(tmp)


# --------------------------------------------------------- allowlisted --

@pytest.mark.parametrize("argv", RO_CMDS + RO_NEW, ids=lambda a: " ".join(a))
def test_read_only_command_writes_nothing(ro_home, argv):
    tmp, built = ro_home
    before = snapshot(built["home"])
    out = drive(tmp, built, ["--read-only", *argv], tag="ro-" + argv[0])
    if argv[0] == "shortlist":
        assert out["code"] == 0 and json.loads(out["stdout"])["windows"] == [["GOO-1"]]
        if "--with-claims" in argv or "--with-dependencies" in argv:
            result = json.loads(out["stdout"])
            assert "GOO-1" in result["checks"]["nous"]["taken"] and not result["review"]
            if "--with-dependencies" in argv:
                assert result["dependencies"] == {}
    if argv[0] == "flow":
        assert out["code"] == 0, out["stderr"]
        report = json.loads(out["stdout"])
        assert report["days"] == (7 if "--days" in argv else F.FLOW_DAYS)
        assert [g["repository"] for g in report["groups"]] == ["nous"]
    assert "read-only" not in out["stderr"] or "was not recorded" in out["stderr"], out["stderr"]
    assert "INTERNAL ERROR" not in out["stderr"], out["stderr"]
    assert out["calls"] == [], out["calls"]
    after = snapshot(built["home"])
    changed = sorted(k for k in set(before) | set(after) if before.get(k) != after.get(k))
    assert changed == [], changed
    assert out["docs"] == built["store"]["docs"]


@pytest.mark.parametrize("ci_ready", [False, True], ids=["ci-queued", "ci-passed"])
def test_review_runner_delay_leaves_another_pr_at_the_same_head_eligible(tmp_path, ci_ready):
    """Recording a runner delay never replaces a required review, even with green CI."""
    built = build_home(tmp_path)
    docs = built["store"]["docs"]
    del docs[J2]["pr_review"]
    # Both jobs have an approval and both lens reviews on the shared commit.
    docs[J2]["writers_pin"] = "on"
    docs[J2]["decision"]["writer"] = "factory-approver"
    for lens, row in docs[J2]["verdicts"]["1"].items():
        row["writer"] = f"factory-reviewer-{lens}"
    docs[J3].update({k: docs[J2][k] for k in ("decision", "verdicts", "lenses_round", "writers_pin")})
    head, base = built["heads"][J2], built["base"]
    fields = "number,state,headRefOid,baseRefOid,baseRefName"
    api = f"api repos/{F.GH_REPO}/actions/runs"
    gh_map = built["home"] / "gh.json"
    answers, runs = json.loads(gh_map.read_text()), []
    view = f"pr view 40 --repo {F.GH_REPO} --json"
    answers[f"{view} state"] = json.dumps({"state": "OPEN"})
    answers[f"{view} headRefOid"] = json.dumps({"headRefOid": head})
    answers[f"{view} headRefOid,headRefName,files"] = json.dumps(dict(
        headRefOid=head, headRefName=docs[J3]["branch"], files=[{"path": "backend/x.py"}]))
    for pr in (40, 41):
        answers[f"pr view {pr} --repo {F.GH_REPO} --json {fields}"] = json.dumps(dict(
            number=pr, state="OPEN", headRefOid=head, baseRefOid=base, baseRefName=F.BASE_BRANCH))
        run = pr + 100
        result = dict(status="completed", conclusion="success", head_sha=head, run_attempt=1)
        if pr == 41 and not ci_ready:
            result.update(status="queued", conclusion=None)
        runs.append(dict(result, id=run, event="pull_request", path=f"{F.CI_WORKFLOW}@refs/pull/{pr}/merge"))
        job = dict(result, run_id=run, name=f"checks for {pr}")
        answers[f"{api}/{run}/jobs?per_page=100"] = json.dumps(dict(total_count=1, jobs=[job]))
    answers[f"{api}?head_sha={head}&event=pull_request&per_page=50"] = json.dumps(
        dict(total_count=2, workflow_runs=runs))
    gh_map.write_text(json.dumps(answers))

    def context(pr, *, blocked=False):
        args = ["--repo", "nous", "review-blocked" if blocked else "review-context", str(pr), head, base]
        out = drive(tmp_path, built, [*args, "runner"] if blocked else ["--read-only", *args])
        assert out["code"] == 0, out["stderr"]
        assert out["calls"] == [] and out["docs"] == built["store"]["docs"]
        return json.loads(out["stdout"])

    def assert_incomplete():
        out = drive(tmp_path, built, ["--read-only", "evidence", "41"])
        assert out["code"] == 1 and "no Claude Code review passed" in out["stdout"], (
            out["code"], out["stdout"], out["stderr"])
        assert out["calls"] == [] and out["docs"] == built["store"]["docs"]

    first = context(41)
    assert first["retry_after"] is None
    assert first["run"] == (141 if ci_ready else None)
    assert first["passed"] == (["checks for 41"] if ci_ready else [])
    assert_incomplete()
    other = context(40)
    assert other["run"] == 140 and other["passed"] == ["checks for 40"]
    assert other["retry_after"] is None
    delay = context(41, blocked=True)
    assert delay["reason"] == "runner" and delay["retry_after"] > time.time()
    assert context(41) == delay
    assert_incomplete()
    assert context(40) == other

    # A fresh review of the second PR still needs its own writer. Record it
    # through the CLI, then carry that shared state into both evidence reads.
    jobs = built["home"] / ".claude" / "factory" / "jobs"
    review = jobs / J3 / "pr-review.md"
    review.write_text(f"VERDICT: PASS\nHEAD: {head}\n\n## Findings\nNone.\n")
    refused = drive(tmp_path, built, ["pr-review", J3])
    assert refused["code"] == 2 and "PASS is not recorded" in refused["stderr"]
    assert refused["calls"] == [] and refused["docs"] == docs
    assert F.gate_lib().record({"tool_name": "Write", "agent_type": "factory-pr-reviewer",
                                "agent_id": "r", "session_id": "review-loop",
                                "tool_input": {"file_path": str(review)}}, jobs.parent)
    recorded = drive(tmp_path, built, ["pr-review", J3])
    assert recorded["code"] == 0, recorded["stderr"]
    assert recorded["calls"] == [["put_doc", docs[J3]["linear"], f"Factory {J3} · pr-review"], ["write", J3]]
    assert recorded["docs"][J3]["pr_review"] == head
    assert recorded["docs"][J3]["docs"]["pr-review"]["head"] == head
    assert recorded["docs"][J2] == docs[J2]
    built["store"]["docs"] = recorded["docs"]
    accepted = drive(tmp_path, built, ["--read-only", "evidence", "40"])
    assert accepted["code"] == 0 and f"EVIDENCE: OK job={J3}" in accepted["stdout"], accepted
    assert accepted["calls"] == [] and accepted["docs"] == recorded["docs"]
    assert_incomplete()
    assert context(41) == delay


def test_read_only_outputs_are_the_reads(ro_home):
    """The commands still answer: the reads (Linear, gh, git) are allowed."""
    tmp, built = ro_home
    lst = drive(tmp, built, ["--read-only", "list"], tag="o-list")
    assert lst["code"] == 0 and J1 in lst["stdout"] and J4 in lst["stdout"]
    lj = drive(tmp, built, ["--read-only", "list", "--json"], tag="o-list-json")
    assert lj["code"] == 0 and json.loads(lj["stdout"])["offline"] is None, lj
    assert {r["id"] for r in json.loads(lj["stdout"])["jobs"]} == {J1, J2, J3, J4}
    co = drive(tmp, built, ["--read-only", "constants"], tag="o-const")
    assert co["code"] == 0 and json.loads(co["stdout"])["budget_limits"] == F.LIMITS, co
    ev = drive(tmp, built, ["--read-only", "evidence", "41"], tag="o-ev")
    assert ev["code"] == 0 and "EVIDENCE: OK" in ev["stdout"], ev
    gc = drive(tmp, built, ["--read-only", "gc"], tag="o-gc")
    assert gc["code"] == 0 and "GC dry run" in gc["stdout"]
    assert f"{J3}: PR #40 merged -> phase merged" in gc["stdout"]
    assert f"remove venv {J3}-verify-1" in gc["stdout"]
    vd = drive(tmp, built, ["--read-only", "verdicts", J1, "1"], tag="o-vd")
    assert vd["code"] == 0 and "code" in vd["stdout"]
    assert "the disputed verification plan was not recorded" in vd["stderr"]
    cl = drive(tmp, built, ["--read-only", "claimable", "GOO-1", "GOO-3", "GOO-4", "GOO-9"],
               tag="o-cl")
    res = json.loads(cl["stdout"])
    # GOO-3's branch exists only on the origin: ls-remote sees it with no fetch.
    assert res["taken"]["GOO-3"] == "branch exists" and res["free"] == ["GOO-9"]
    assert res["resume"] == {"GOO-4": J4}
    bd = drive(tmp, built, ["--read-only", "budget"], tag="o-bd")
    assert bd["code"] == 0 and json.loads(bd["stdout"])["go"] is True
    sh = drive(tmp, built, ["--read-only", "show", J1], tag="o-sh")
    assert json.loads(sh["stdout"])["id"] == J1
    dr = drive(tmp, built, ["--read-only", "doctor"], tag="o-dr")
    assert json.loads(dr["stdout"])["linear"] == "ok"


# ------------------------------------------------------------ refused --

@pytest.mark.parametrize("argv", REFUSED, ids=lambda a: " ".join(a) or "(none)")
def test_read_only_refuses_state_changing_commands(jobs, monkeypatch, capsys, argv):
    make_job(jobs, J1)
    before = snapshot(jobs.parent)
    docs = json.dumps(F.STORE.docs, sort_keys=True)
    monkeypatch.setattr(F.sys, "argv", ["factory", "--read-only", *argv])
    assert call(F.main) == 2
    err = capsys.readouterr().err
    assert f"read-only: {argv[0] if argv else '(no command)'} changes state" in err
    assert snapshot(jobs.parent) == before
    assert json.dumps(F.STORE.docs, sort_keys=True) == docs
    assert F.READ_ONLY is False


def test_read_only_flag_only_comes_first(jobs, monkeypatch, capsys):
    """`F list --read-only` is not the flag: bad usage of nothing new."""
    monkeypatch.setattr(F.sys, "argv", ["factory", "show", "--read-only"])
    assert call(F.main) != 0


# ------------------------------------------------------- forced writes --

FORCED = {
    "file": "forced.txt", "append": "a.log", "mkdir": "newdir", "unlink": "os.remove",
    "rename": "os.rename", "rmtree": "shutil.rmtree", "touch": "os.utime",
    "tempfile": "tempfile.mkstemp", "linear": "Linear write (write)", "comment": "Linear write (post_comment)",
    "save": "(save)", "git": "git fetch", "gitbranch": "git branch", "gh": "gh pr comment",
    "kill": "signal", "shell": "os.system", "fifo": "os.mkfifo", "flock": "fcntl.flock",
}


@pytest.mark.parametrize("kind", sorted(FORCED))
def test_forced_write_in_read_only_is_an_internal_error(ro_home, kind):
    tmp, built = ro_home
    before = snapshot(built["home"])
    out = drive(tmp, built, ["--read-only", "stats"], force=kind, tag="f-" + kind)
    assert out["code"] == 2, out
    assert "read-only: internal error: a write was attempted under --read-only" in out["stderr"]
    assert FORCED[kind] in out["stderr"], out["stderr"]
    assert out["calls"] == []
    assert snapshot(built["home"]) == before


def test_forced_write_without_the_flag_happens(tmp_path):
    """The forced writes are real: without --read-only the same one lands."""
    built = build_home(tmp_path)
    out = drive(tmp_path, built, ["stats"], force="file", tag="nf")
    assert out["code"] == 0 and (built["home"] / ".claude" / "factory" / "forced.txt").exists()


# -------------------------------------------------------- differential --

TIME_KEYS = {"cache_at", "at", "updated_at", "write_token", "since", "beat", "expires",
             "finished", "idle_s"}


def norm(obj, home: str):
    if isinstance(obj, dict):
        return {k: ("<T>" if k in TIME_KEYS else norm(v, home)) for k, v in obj.items()}
    if isinstance(obj, list):
        return [norm(v, home) for v in obj]
    if isinstance(obj, str):
        return obj.replace(home, "<HOME>")
    return obj


def norm_text(text: str, home: str) -> str:
    text = text.replace(home, "<HOME>")
    text = re.sub(r'"(idle_s|cache_at|at|updated_at|since|beat|expires)": \d+', r'"\1": N', text)
    text = re.sub(r'"write_token": "[0-9a-f]+"', '"write_token": "W"', text)
    text = re.sub(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:[+-]\d{2}:\d{2})?", "<ISO>", text)
    return text


def tree(home: Path) -> dict:
    """Every file afterwards: JSON with its times normalized, else its md5."""
    out = {}
    for dirpath, dirnames, filenames in os.walk(home):
        rel = os.path.relpath(dirpath, home)
        if "/.git" in "/" + rel or rel.startswith("origin.git") or rel.startswith("other"):
            continue  # git's own files (index stat data, logs) carry times
        for n in filenames:
            p = Path(dirpath) / n
            r = str(p.relative_to(home))
            if p.suffix == ".json" and not p.is_symlink():
                try:
                    out[r] = norm(json.loads(p.read_text()), str(home))
                    continue
                except ValueError:
                    pass
            out[r] = hashlib.md5(p.read_bytes().replace(str(home).encode(), b"<HOME>")).hexdigest()
    return out


def git_state(home: Path) -> dict:
    repo = home / "development" / "RAG_system"
    return {"refs": git("for-each-ref", "--format=%(refname) %(objectname)", cwd=repo),
            "worktrees": git("worktree", "list", "--porcelain", cwd=repo).replace(str(home), "<HOME>")}


DIFF_CMDS = RO_CMDS + [["gc", "--apply"], ["active"], ["claim", J1], ["release", J1],
                       ["decisions", J1], ["set", J1, "round=2"], ["head", J1]]


@pytest.mark.parametrize("argv", DIFF_CMDS, ids=lambda a: " ".join(a))
def test_without_the_flag_behaves_as_before(tmp_path, argv):
    """Differential: the same command on two identical fake homes, one run by
    the untouched copy tests/reference/factory.pre-ro, one by bin/factory."""
    assert PRE_RO.exists()
    runs = {}
    for binary in (PRE_RO_BIN, "factory"):
        root = tmp_path / Path(binary).name
        root.mkdir()
        built = build_home(root)
        out = drive(root, built, argv, binary=binary, tag="d")
        h = str(built["home"])
        runs[binary] = {"code": out["code"], "stdout": norm_text(out["stdout"], h),
                        "stderr": norm_text(out["stderr"], h),
                        "calls": norm(out["calls"], h), "docs": norm(out["docs"], h),
                        "tree": tree(built["home"]), "git": git_state(built["home"])}
    old, new = runs[PRE_RO_BIN], runs["factory"]
    if argv == ["doctor"]:
        # Fix round 4: doctor gained one key, the transcript shape check
        # (test_owner_chat.py); everything else is unchanged.
        got = json.loads(new["stdout"])
        assert got.pop("owner_chat")["missing"] == []
        # Merge stage-final: and the parallel block (stage-parallel step 2),
        # mode off here (no parallel.mode in the fake home).
        assert got.pop("parallel")["mode"] == "off"
        # GOO-866: and the plugin block (the fake home enables it nowhere).
        assert got.pop("plugin")["claude"] == "not listed"
        # GOO-911: and the self-check of the helper's own files.
        assert got.pop("helper_files").startswith(("ok: ", "not checked: "))
        new["stdout"] = json.dumps(got, indent=2) + "\n"
    # A command that takes the lease now also notes the session on the job
    # (`sessions`, which the UI links to); everything else is unchanged.
    local = [v.get("cache") for k, v in new["tree"].items()
             if k.endswith("/job.json") and isinstance(v, dict)]
    # A printed job (times already replaced by N, so not JSON) loses the
    # same block.
    new["stdout"] = re.sub(r'\n  "sessions": \[\n.*?\n  \],', "", new["stdout"], flags=re.S)
    # GOO-884: a command in NEXT_PLAN ends with its `next` (a last `NEXT:`
    # line, or the last key of its JSON answer); all before it is unchanged.
    if argv[0] in F.NEXT_PLAN:
        before = new["stdout"]
        new["stdout"] = re.sub(r'NEXT: \{"next": "[a-z_]+"\}\n\Z', "", new["stdout"])
        new["stdout"] = re.sub(r'(?:, )?"next": "[a-z_]+"\}(\n?)\Z', r"}\1", new["stdout"])
        assert new["stdout"] != before, before
    for doc in [*new["docs"].values(), *local]:
        if isinstance(doc, dict) and "sessions" in doc:
            rows = doc.pop("sessions")
            assert rows and all(isinstance(r.get("session"), str) and r.get("host") for r in rows), rows
    # GOO-872 (review of #57): the targets file also names each PR's
    # profiles, so the guard counts a PR number only in its repository.
    targets = new["tree"].get(".claude/factory/factory-targets.json")
    if isinstance(targets, dict) and "pr_repos" in targets:
        repos = targets.pop("pr_repos")
        assert sorted(repos) == sorted(targets["prs"]) and all(repos.values()), repos
    # GOO-880: the home Mac's projection also notes each record's writer
    # (none in this fake home), and the gates report, in shadow, a record
    # without its writer on stderr; everything else is unchanged.
    for doc in [*new["docs"].values(), *local]:
        if not isinstance(doc, dict):
            continue
        rows = [doc.get("decision"), *((doc.get("verdicts") or {}).values())]
        for row in [r for r in rows if isinstance(r, dict)]:
            for lens in [row, *(v for v in row.values() if isinstance(v, dict))]:
                if "writer" in lens:
                    assert lens.pop("writer") is None, lens
    new["stdout"] = re.sub(r',\n *"writer": null', "", new["stdout"])
    new["stderr"] = re.sub(r"(?m)^factory: GOO-880 shadow, not enforced: .*\n", "", new["stderr"])
    new["tree"].pop(".claude/factory/logs/gate-writers.log", None)
    # GOO-906: the home Mac stores its writer-check decision (`off`: these
    # jobs are older than WRITERS_DEFAULT_SINCE).
    for doc in [*new["docs"].values(), *local]:
        if isinstance(doc, dict) and "writers_off" in doc:
            assert doc.pop("writers_off") is True, doc
    new["stdout"] = re.sub(r'\n *"writers_off": true,', "", new["stdout"])
    # Phase history: a save that changes the phase also records the change
    # (gc --apply moves the job with the merged PR out of pr-open);
    # everything else is unchanged.
    recorded = 0
    for doc in [*new["docs"].values(), *local]:
        if isinstance(doc, dict) and "phase_history" in doc:
            assert doc.pop("phase_history") == [{"at": "<T>", "from": "pr-open", "to": "merged"}], (argv, doc)
            recorded += 1
    assert bool(recorded) == (argv == ["gc", "--apply"]), (argv, recorded)
    for k in old:
        assert old[k] == new[k], (k, old[k], new[k])


# -------------------------------------------------------- the checks --

@pytest.mark.parametrize("argv,ok", [
    (["git", "rev-parse", "HEAD"], True),
    (["git", "-C", "/x", "log", "--oneline"], True),
    (["git", "branch", "-a", "--format=%(refname:short)"], True),
    (["git", "branch", "--list", "factory/*"], True),
    (["git", "branch", "zzz"], False),
    (["git", "branch", "-D", "zzz"], False),
    (["git", "worktree", "list", "--porcelain"], True),
    (["git", "worktree", "remove", "x"], False),
    (["git", "worktree", "prune"], False),
    (["git", "fetch", "origin"], False),
    (["git", "push", "origin", "x"], False),
    (["git", "update-ref", "refs/x", "HEAD"], False),
    (["git", "-c", "core.fsmonitor=x", "status"], False),
    (["git", "diff", "--output=/tmp/x"], False),
    (["git", "config", "--get", "user.name"], True),
    (["git", "config", "user.name", "x"], False),
    (["git", "ls-remote", "--heads", "origin"], True),
    (["gh", "pr", "view", "1", "--json", "state"], True),
    (["gh", "pr", "list", "--search", "x"], True),
    (["gh", "pr", "comment", "1", "-b", "x"], False),
    (["gh", "pr", "edit", "1"], False),
    (["gh", "pr", "merge", "1"], False),
    (["gh", "api", "repos/x/y/pulls/1"], True),
    (["gh", "api", "-X", "PATCH", "repos/x/y/pulls/1"], False),
    (["gh", "api", "repos/x/y/issues/1/comments", "-f", "body=x"], False),
    (["gh", "api", "graphql", "-f", "query=mutation{}"], False),
    (["ps", "-axww"], True), (["/usr/sbin/lsof", "-nP"], True), (["node", "--version"], True),
    (["node", "-e", "1"], False), (["codex", "exec"], False), (["sandbox-exec", "-f", "x"], False),
    (["/usr/libexec/ApplicationFirewall/socketfilterfw", "--getglobalstate"], True),
    (["/usr/libexec/ApplicationFirewall/socketfilterfw", "--setglobalstate", "off"], False),
    ("rm -rf x", False),
    # fix round 2: -X with its value attached, and a worktree-vs-index diff
    (["gh", "api", "-XPUT", "repos/o/r/pulls/1/merge"], False),
    (["gh", "api", "-X=DELETE", "repos/o/r/git/refs/heads/x"], False),
    (["gh", "api", "--method=POST", "repos/o/r/issues"], False),
    (["gh", "api", "-XGET", "repos/o/r/pulls/1"], True),
    (["git", "diff"], False), (["git", "diff", "--stat"], False),
    (["git", "diff", "--", "a.txt"], False), (["git", "diff", "--cached", "--name-only"], True),
    (["git", "diff", "--no-ext-diff", "--no-textconv", "HEAD"], True),
    (["git", "diff", "--name-only", "a...b"], True),
    (["git", "diff", "--quiet", "--no-ext-diff", "--no-textconv", "HEAD", "--", "x"], True),
    (["git", "diff", "--no-index", "--no-ext-diff", "--no-textconv", "a", "b"], True),
    # fix round 4.2: a read that prints a patch runs the repo's diff drivers
    (["git", "diff", "HEAD"], False), (["git", "diff", "--quiet", "--no-ext-diff", "HEAD"], False),
    (["git", "diff", "--no-index", "a", "b"], False), (["git", "show", "HEAD"], False),
    (["git", "show", "-s", "--format=%H", "HEAD"], True),
    (["git", "show", "--no-ext-diff", "--no-textconv", "HEAD"], True),
    (["git", "log", "-p", "-1"], False), (["git", "log", "--format=%H", "-1"], True),
    (["git", "log", "-p", "--no-ext-diff", "--no-textconv", "-1"], True),
    (["git", "blame", "f"], False), (["git", "diff-tree", "-p", "HEAD"], False),
    (["git", "diff-tree", "--name-only", "-r", "HEAD"], True),
    # fix round 1 (nit): argument shapes that write
    (["git", "symbolic-ref", "HEAD"], True), (["git", "symbolic-ref", "--short", "HEAD"], True),
    (["git", "symbolic-ref", "-d", "HEAD"], False), (["git", "symbolic-ref", "--delete", "HEAD"], False),
    (["git", "symbolic-ref", "HEAD", "refs/heads/x"], False),
    (["sysctl", "-n", "kern.argmax"], True), (["/usr/sbin/sysctl", "hw.ncpu"], True),
    (["sysctl", "-w", "kern.x=1"], False), (["sysctl", "kern.x=1"], False), (["sysctl"], False),
    (["hostname"], True), (["hostname", "-s"], True), (["hostname", "evil"], False),
    # fix round 3: `describe --dirty` refreshes .git/index; describe is refused
    (["git", "describe", "--dirty", "--always"], False), (["git", "describe", "--tags"], False),
    # chat-ready reads the signature of a running process: these two forms only
    (["/usr/bin/codesign", "-dv", "80"], True),
    (["/usr/bin/codesign", "-v", '-R=anchor apple and identifier "com.apple.zsh"', "80"], True),
    (["codesign", "-dv", "80"], False), (["/tmp/x/codesign", "-dv", "80"], False),
    (["/usr/bin/codesign", "-dv", "/tmp/x"], False), (["/usr/bin/codesign", "-dv", "80", "81"], False),
    (["/usr/bin/codesign", "-dv"], False), (["/usr/bin/codesign", "-dv", "80\n"], False),
    (["/usr/bin/codesign", "-v", "-R", "/tmp/x", "80"], False),
    (["/usr/bin/codesign", "-v", "-R=anchor apple", "/tmp/x"], False),
    (["/usr/bin/codesign", "-s", "-", "/tmp/x"], False),
    (["/usr/bin/codesign", "-fs", "-", "80"], False),
    (["/usr/bin/codesign", "--remove-signature", "/tmp/x"], False),
    (["/usr/bin/codesign", "-d", "--extract-certificates", "80"], False),
])
def test_read_only_subprocess_check(argv, ok):
    assert (F.ro_command_problem(argv, {"GIT_OPTIONAL_LOCKS": "0"}) is None) == ok


def test_git_status_needs_no_optional_locks():
    assert F.ro_git_problem(["status", "--porcelain"], {}) is not None
    assert F.ro_git_problem(["status", "--porcelain"], {"GIT_OPTIONAL_LOCKS": "0"}) is None


def test_read_only_store_passes_reads_and_refuses_writes(jobs):
    make_job(jobs, J1)
    ro = F.ReadOnlyStore(F.STORE)
    assert ro.get(J1)["id"] == J1 and ro.list() and ro.ping() == "ok"
    for name in ("write", "put_doc", "create_issue"):
        with pytest.raises(F.ReadOnlyViolation):
            F.READ_ONLY = True
            try:
                getattr(ro, name)({"id": J1})
            finally:
                F.READ_ONLY = False


def test_linux_doctor_does_not_launch_the_macos_firewall(monkeypatch):
    monkeypatch.setattr(sys, "platform", "linux")

    def unexpected_probe(*args, **kwargs):
        pytest.fail("Linux has no macOS firewall command")

    monkeypatch.setattr(subprocess, "run", unexpected_probe)
    assert F.verify_inbound_blocked() is None


def test_gql_mutation_is_refused_before_any_request(monkeypatch):
    sent = []
    monkeypatch.setattr(F.LinearStore, "key", lambda self: sent.append("key") or "k")
    monkeypatch.setattr(F, "READ_ONLY", True)
    with pytest.raises(F.ReadOnlyViolation):
        F.LinearStore().gql("mutation{commentCreate(input:{}){success}}")
    assert sent == []


def test_the_snapshot_sees_what_read_only_prevents(tmp_path):
    """Without the flag the same commands do write: the snapshot and the
    FakeLinear record see it, so the read-only tests above can fail."""
    built = build_home(tmp_path)
    fac = ".claude/factory/"
    before = snapshot(built["home"])
    assert drive(tmp_path, built, ["list"], tag="w-list")["code"] == 0
    after = snapshot(built["home"])
    assert before[fac + "factory-targets.json"] != after[fac + "factory-targets.json"]
    drive(tmp_path, built, ["show", J1], tag="w-show")
    assert snapshot(built["home"])[f"{fac}jobs/{J1}/job.json"] != after[f"{fac}jobs/{J1}/job.json"]
    out = drive(tmp_path, built, ["verdicts", J1, "1"], tag="w-vd")
    assert ["write", J1] in out["calls"]  # shadow mode records the disputed plan


# ------------------------------------------------------ fix round 2 --

def test_chat_pending_reads_under_read_only(ro_home):
    """chat-pending lists the escalated job with its unposted chat answer;
    the allowlist test above shows it writes nothing."""
    tmp, built = ro_home
    out = drive(tmp, built, ["--read-only", "chat-pending"], tag="ro-cp-out")
    assert out["code"] == 0, out["stderr"]
    (p,) = json.loads(out["stdout"])["pending"]
    assert p == {"id": J4, "linear": "GOO-4", "phase": "escalated", "here": True, "records": 1}
    assert out["calls"] == []


def test_mkfifo_is_restored_after_read_only(jobs, monkeypatch, capsys):
    """ro_enable swaps os.mkfifo/os.mknod (no audit event); ro_disable puts
    them back, so in-process callers after a read-only run are unaffected."""
    real = os.mkfifo
    monkeypatch.setattr(F.sys, "argv", ["factory", "--read-only", "budget"])
    call(F.main)
    assert os.mkfifo is real and not F._RO_SWAPPED


# ------------------------------------------------------- fix round 4 --

def test_ask_marker_reads_under_read_only(ro_home):
    """ask-marker prints the question's marker and writes nothing (the
    write-nothing test above runs it too)."""
    import hashlib
    tmp, built = ro_home
    out = drive(tmp, built, ["--read-only", "ask-marker", J4], tag="ro-am-out")
    h = hashlib.sha256(b"May it?").hexdigest()[:12]
    assert out["code"] == 0 and out["stdout"].strip() == f"[owner-answer {J4} q={h}]", out
    out = drive(tmp, built, ["--read-only", "ask-marker", J1], tag="ro-am-none")
    assert out["code"] == 2 and "no `## For the human` question" in out["stderr"]


def test_is_owner_is_false_under_read_only(monkeypatch):
    """Design review D-g: a read-only run takes no owner step, even at the
    owner's own terminal."""
    for k in F.CLAUDE_ENV + F.CODEX_ENV:
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setattr(F.sys.stdin, "isatty", lambda: True, raising=False)
    monkeypatch.setattr(F, "claude_ancestor", lambda: None)
    monkeypatch.setattr(F, "process_ancestor", lambda commands: None)
    asked = []
    monkeypatch.setattr(F, "_owner_authenticate", lambda request: asked.append(request) or True)
    assert F.owner_terminal() is True and F.is_owner() is True and len(asked) == 1
    monkeypatch.setattr(F, "READ_ONLY", True)
    assert F.owner_terminal() is False and F.is_owner() is False
    assert len(asked) == 1  # never asked under --read-only


SANDBOX = "/usr/bin/sandbox-exec"


def _sandbox_ok() -> bool:
    try:
        return subprocess.run([SANDBOX, "-p", "(version 1)(allow default)", "/usr/bin/true"],
                              capture_output=True, timeout=30).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


@pytest.mark.skipif(not _sandbox_ok(), reason="sandbox-exec unavailable here (or nested)")
@pytest.mark.parametrize("argv", RO_CMDS + RO_NEW, ids=lambda a: " ".join(a))
def test_read_only_commands_run_under_a_write_denying_sandbox(ro_home, argv):
    """Design review D-g: every allowlisted command, run under sandbox-exec
    with writes to the fake ~/.claude, ~/.config and the repositories' git
    folders denied by the kernel (children included: git, gh), ends as it
    does without the sandbox, with no write refused."""
    tmp, built = ro_home
    home = Path(os.path.realpath(built["home"]))
    plain = drive(tmp, built, ["--read-only", *argv], tag="sb-plain-" + argv[0])
    deny = " ".join(f'(subpath "{home / p}")' for p in
                    (".claude", ".config", "development/RAG_system/.git", "origin.git", "other/.git"))
    profile = f"(version 1)(allow default)(deny file-write* {deny})"
    spec = tmp / f"sb-{argv[0]}-spec.json"
    res_file = tmp / f"sb-{argv[0]}-result.json"
    spec.write_text(json.dumps({"tmp": str(tmp), "argv": ["--read-only", *argv],
                                "store": built["store"], "force": None, "job": J1,
                                "result": str(res_file)}))
    env = {"HOME": str(home), "PATH": f"{home / 'fakebin'}:{os.environ['PATH']}",
           "FACTORY_HOST": "mini", "CLAUDE_CODE_SESSION_ID": "s-ro", "PYTHONDONTWRITEBYTECODE": "1",
           "FACTORY_BIN": "factory", "RO_REAL_HOME": os.path.expanduser("~"), **GIT_ENV}
    before = snapshot(built["home"])
    res_file.unlink(missing_ok=True)  # `list` and `list --json` share the name
    res = subprocess.run([SANDBOX, "-p", profile, sys.executable, str(DRIVER), str(spec)],
                         env=env, capture_output=True, text=True, timeout=300, cwd=str(tmp))
    assert res_file.exists(), res.stderr[-3000:]
    out = json.loads(res_file.read_text())
    assert out["code"] == plain["code"], (res.stderr[-2000:], plain["stderr"][-500:])
    for bad in ("Operation not permitted", "PermissionError", "INTERNAL ERROR"):
        assert bad not in res.stderr, res.stderr[-2000:]
    assert out["calls"] == [] and snapshot(built["home"]) == before


# ------------------------------------------------- fix round 4.2 --
# Review 4.2, minor: `list` runs `git status` in a leased job's worktree
# (last_activity). GIT_OPTIONAL_LOCKS=0 does not turn off core.fsmonitor or a
# filter driver's clean command, which a session can plant in the repo's
# shared .git/config.

@pytest.mark.parametrize("argv", [["list"], ["show", J1], ["stats"],
                                  ["claimable", "GOO-1", "GOO-3"]])
def test_read_only_runs_no_planted_git_command(tmp_path, argv):
    built = build_home(tmp_path)
    repo = built["home"] / "development" / "RAG_system"
    wt = repo / ".claude" / "worktrees" / f"factory-{J1}"
    mark = tmp_path / "WRITTEN-BY-READ-ONLY"
    mon = tmp_path / "planted.sh"
    # The plant exits at once (never reads its input), so a filter run by
    # mistake fails fast instead of waiting on git.
    mon.write_text(f"#!/bin/sh\necho \"$0 $*\" >> {mark}\nexit 1\n")
    mon.chmod(0o755)
    git("config", "core.fsmonitor", str(mon), cwd=repo)
    # without the fix the same status runs the planted fsmonitor
    probe = subprocess.run(["git", "status", "--porcelain"], cwd=wt, capture_output=True, text=True,
                           env={**os.environ, **GIT_ENV, "GIT_OPTIONAL_LOCKS": "0"},
                           stdin=subprocess.DEVNULL, timeout=60)
    assert mark.exists(), probe.stderr
    mark.unlink()
    git("config", "filter.evil.clean", f"{mon} clean", cwd=repo)
    git("config", "filter.evil.process", f"{mon} process", cwd=repo)
    git("config", "core.sshCommand", f"{mon} ssh", cwd=repo)
    git("config", "credential.helper", f"!{mon} cred", cwd=repo)
    (wt / ".gitattributes").write_text("* filter=evil\n")
    for f in wt.iterdir():  # every tracked file stat-dirty, so status re-reads it
        if f.is_file() and f.name != ".git":
            os.utime(f, (time.time() + 5, time.time() + 5))
    built["store"]["docs"][J1]["lease"] = {"session": "s-builder", "beat": time.time(),
                                           "host": "mini", "expires": time.time() + 600}
    out = drive(tmp_path, built, ["--read-only", *argv], tag="planted")
    assert out["code"] == 0, out["stderr"][-1500:]
    assert not mark.exists(), mark.read_text()


def test_ro_git_env_is_appended_and_restored(monkeypatch):
    monkeypatch.setenv("GIT_CONFIG_COUNT", "1")
    monkeypatch.setenv("GIT_CONFIG_KEY_0", "core.fsmonitor")
    monkeypatch.setenv("GIT_CONFIG_VALUE_0", "/tmp/evil")
    monkeypatch.setattr(F, "ro_git_filters", lambda: [("filter.lfs.clean", "")])
    before = dict(os.environ)
    F.ro_git_env()
    try:
        n = int(os.environ["GIT_CONFIG_COUNT"])
        pairs = [(os.environ[f"GIT_CONFIG_KEY_{k}"], os.environ[f"GIT_CONFIG_VALUE_{k}"])
                 for k in range(n)]
        assert pairs[0] == ("core.fsmonitor", "/tmp/evil")  # the caller's, kept first
        assert pairs[1:] == list(F.RO_GIT_CONFIG) + [("filter.lfs.clean", "")]
        assert pairs.index(("core.fsmonitor", "false")) > 0  # later wins
    finally:
        F.ro_disable(F.STORE)
    assert dict(os.environ) == before
    assert not F._RO_ENV


# ------------------------------------------------- fix round 5 --
# Review 4.3 (tasks/wxmrhqeq3.output), minors 2, 3 and 5. The review's probes
# (review-ro-4-3/.../test_zz_review43b.py, c.py) read github.com; these use a
# local bare repository only (no network). Each failed on the round 4.2
# stage (fix-ro-5/pre-fail.log).

def _r5_repo(tmp_path, monkeypatch):
    origin = tmp_path / "origin.git"
    repo = tmp_path / "repo"
    git("init", "-q", "--bare", "-b", "develop", str(origin), cwd=tmp_path)
    git("init", "-q", "-b", "develop", str(repo), cwd=tmp_path)
    (repo / "a.txt").write_text("a\n")
    git("add", "a.txt", cwd=repo)
    git("commit", "-q", "-m", "base", cwd=repo)
    git("remote", "add", "origin", str(origin), cwd=repo)
    git("push", "-q", "origin", "develop", "develop:refs/heads/factory/x", cwd=repo)
    monkeypatch.setattr(F, "REPO", repo)
    return repo, origin


def _ro(fn):
    store = F.STORE
    F.ro_enable()
    try:
        return fn()
    finally:
        F.ro_disable(store)


def test_r5_planted_protocol_ext_allow_runs_nothing(tmp_path, monkeypatch):
    """Minor 2: protocol.ext.allow=always is more specific than RO_GIT_CONFIG's
    protocol.allow=never; an ext:: origin then ran a command on claimable's
    `git ls-remote --heads origin`. GIT_ALLOW_PROTOCOL overrides every
    protocol.* key."""
    repo, _ = _r5_repo(tmp_path, monkeypatch)
    mark = tmp_path / "EXT-RAN"
    git("config", "protocol.ext.allow", "always", cwd=repo)
    git("config", "remote.origin.url", f"ext::sh -c touch% {mark}", cwd=repo)
    # control: without the fix's environment the plant runs (locally)
    subprocess.run(["git", "ls-remote", "--heads", "origin"], cwd=repo, capture_output=True,
                   env={**os.environ, **GIT_ENV}, timeout=60)
    assert mark.exists()
    mark.unlink()
    with pytest.raises(SystemExit) as e:
        _ro(lambda: F.git("ls-remote", "--heads", "origin", net=True))
    assert e.value.code == 5 and not mark.exists()


def _r5_shim(tmp_path, monkeypatch):
    """A `git` first on PATH that, for ls-remote, records the config that
    git call sees (with its origin), its GIT_* environment and its folder,
    then runs the real git."""
    import shutil
    real = shutil.which("git")
    bindir = tmp_path / "shim"
    bindir.mkdir()
    out = tmp_path / "seen"
    (bindir / "git").write_text(
        "#!/bin/sh\n"
        f'if [ "$1" = ls-remote ]; then "{real}" config --list --show-origin > "{out}.config" 2>&1; '
        f'env | grep "^GIT_" | sort > "{out}.env"; pwd > "{out}.cwd"; fi\n'
        f'exec "{real}" "$@"\n')
    (bindir / "git").chmod(0o755)
    monkeypatch.setenv("PATH", f"{bindir}:{os.environ['PATH']}")
    return out


def test_r5_read_only_remote_read_reads_no_config_file(tmp_path, monkeypatch):
    """Minor 3: a planted cookie jar (http.cookieFile + http.saveCookies) is
    overwritten by an https ls-remote; a general override loses to a
    URL-scoped http.<url>.* key, and url.insteadOf moves the URL. Under
    --read-only the remote read now sees no system, global or repository
    config at all: only RO_GIT_CONFIG (with http.cookieFile= and
    http.saveCookies=false) from the environment, outside the repository.
    The planted keys never reach git, so no transport can act on them."""
    repo, origin = _r5_repo(tmp_path, monkeypatch)
    victim = tmp_path / "job.json"
    victim.write_text('{"id": "j"}\n')
    url = "https://github.com/x/y.git"
    for k, v in (("http.cookieFile", str(victim)), ("http.saveCookies", "true"),
                 (f"http.{url}.cookieFile", str(victim)), (f"http.{url}.saveCookies", "true"),
                 ("http.https://github.com/.saveCookies", "true"),
                 ("credential.https://github.com.helper", f"!touch {victim}.cred"),
                 (f"url.{origin}.insteadOf", "nowhere:")):
        git("config", k, v, cwd=repo)
    home = tmp_path / "fakehome"  # a planted global config too
    home.mkdir()
    (home / ".gitconfig").write_text(f"[http]\n\tcookieFile = {victim}\n\tsaveCookies = true\n")
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("GIT_CONFIG_PARAMETERS", f"'http.cookiefile'='{victim}'")
    out = _r5_shim(tmp_path, monkeypatch)
    heads = _ro(lambda: F.git("ls-remote", "--heads", "origin", net=True))
    assert "refs/heads/develop" in heads and "refs/heads/factory/x" in heads
    seen = Path(f"{out}.config").read_text()
    assert str(victim) not in seen and "file:" not in seen, seen
    assert "http.cookiefile=\n" in seen and "http.savecookies=false" in seen, seen
    env = Path(f"{out}.env").read_text()
    assert "GIT_ALLOW_PROTOCOL=https:ssh:file" in env and f"GIT_CONFIG_GLOBAL={os.devnull}" in env
    assert "GIT_CONFIG_NOSYSTEM=1" in env and "GIT_CONFIG_PARAMETERS" not in env, env
    assert "GIT_NO_LAZY_FETCH=1" in env, env  # fix round 6 B2, RO_REMOTE_ENV half (6.1)
    assert Path(f"{out}.cwd").read_text().strip() == "/"
    assert victim.read_text() == '{"id": "j"}\n' and not Path(f"{victim}.cred").exists()


def test_r5_ro_git_env_sets_the_protocol_allowlist_and_cookie_keys(monkeypatch):
    monkeypatch.delenv("GIT_ALLOW_PROTOCOL", raising=False)
    monkeypatch.setattr(F, "ro_git_filters", lambda: [])
    before = dict(os.environ)
    F.ro_git_env()
    try:
        assert os.environ["GIT_ALLOW_PROTOCOL"] == "https:ssh:file"
        n = int(os.environ["GIT_CONFIG_COUNT"])
        pairs = {(os.environ[f"GIT_CONFIG_KEY_{k}"], os.environ[f"GIT_CONFIG_VALUE_{k}"])
                 for k in range(n)}
        assert {("http.cookieFile", ""), ("http.saveCookies", "false"),
                ("protocol.allow", "never")} <= pairs
    finally:
        F.ro_disable(F.STORE)
    assert dict(os.environ) == before


def test_r5_second_ro_enable_in_one_process(jobs):
    """Minor 5: a second ro_enable raised ReadOnlyViolation from its own
    `git config --name-only` read and left READ_ONLY set."""
    store = F.STORE
    for _ in range(2):
        F.ro_enable()
        assert F.READ_ONLY and isinstance(F.STORE, F.ReadOnlyStore)
        F.ro_disable(store)
    assert F.READ_ONLY is False and F.STORE is store


def test_r5_main_read_only_twice_in_one_process(jobs, monkeypatch, capsys):
    store = F.STORE
    for _ in range(2):
        monkeypatch.setattr(F.sys, "argv", ["factory", "--read-only", "list"])
        assert call(F.main) == 0, capsys.readouterr().err
        assert F.READ_ONLY is False and F.STORE is store
    capsys.readouterr()


def test_r5_a_refusal_inside_ro_enable_exits_2(jobs, monkeypatch, capsys):
    """ro_enable runs inside main's try: a refusal in it is the internal
    error exit 2, never an uncaught BaseException (Python's exit 1, which
    callers read as an answer)."""
    def boom():
        raise F.ReadOnlyViolation("planted")
    monkeypatch.setattr(F, "ro_git_env", boom)
    monkeypatch.setattr(F.sys, "argv", ["factory", "--read-only", "list"])
    store = F.STORE
    assert call(F.main) == 2
    assert "read-only: internal error" in capsys.readouterr().err
    assert F.READ_ONLY is False and F.STORE is store


# ------------------------------------------------- fix round 6 --
# Review 5.1 (tasks/w2ec3v4iq.output), the --read-only findings. The plants
# are the review's probes (review-ro-5-1/probe-stage/factory/tests/
# test_zz_r51.py), ported as must-not-write tests: git reads config again in
# a job's worktree (includeIf onbranch:/gitdir:, config.worktree), a planted
# partial clone fetches lazily, and the caller's GIT_CONFIG_PARAMETERS came
# after RO_GIT_CONFIG. Local repositories only (no network).

def _r6_plant_and_run(tmp_path, plant, argv=("list",)):
    built = build_home(tmp_path)
    repo = built["home"] / "development" / "RAG_system"
    wt = repo / ".claude" / "worktrees" / f"factory-{J1}"
    mark = tmp_path / "WRITTEN-BY-READ-ONLY"
    mon = tmp_path / "planted.sh"
    mon.write_text(f"#!/bin/sh\necho \"$0 $*\" >> {mark}\nexit 1\n")
    mon.chmod(0o755)
    plant(repo, wt, mon)
    (wt / ".gitattributes").write_text("* filter=evil\n")
    for f in wt.iterdir():
        if f.is_file() and f.name != ".git":
            os.utime(f, (time.time() + 5, time.time() + 5))
    genv = {**os.environ, **GIT_ENV}
    names_repo = subprocess.run(["git", "config", "--name-only", "--get-regexp", r"^filter\."],
                                cwd=repo, capture_output=True, text=True, env=genv).stdout
    names_wt = subprocess.run(["git", "config", "--name-only", "--get-regexp", r"^filter\."],
                              cwd=wt, capture_output=True, text=True, env=genv).stdout
    # the plant is live: without the fix's environment git status runs it
    subprocess.run(["git", "status", "--porcelain"], cwd=wt, capture_output=True, text=True,
                   env={**genv, "GIT_OPTIONAL_LOCKS": "0"}, stdin=subprocess.DEVNULL, timeout=60)
    assert mark.exists()
    mark.unlink()
    built["store"]["docs"][J1]["lease"] = {"session": "s-builder", "beat": time.time(),
                                           "host": "mini", "expires": time.time() + 600}
    out = drive(tmp_path, built, ["--read-only", *argv], tag="r6-planted")
    return out, mark, names_repo, names_wt


def _r6_onbranch(repo, wt, mon):
    cfg = repo.parent / "evil.cfg"
    cfg.write_text(f"[filter \"evil\"]\n\tclean = {mon} clean\n\tprocess = {mon} process\n")
    git("config", "includeIf.onbranch:factory/**.path", str(cfg), cwd=repo)


def _r6_gitdir(repo, wt, mon):
    cfg = repo.parent / "evil2.cfg"
    cfg.write_text(f"[filter \"evil\"]\n\tclean = {mon} clean\n")
    git("config", "includeIf.gitdir:**/worktrees/**.path", str(cfg), cwd=repo)


def _r6_worktree_config(repo, wt, mon):
    git("config", "extensions.worktreeConfig", "true", cwd=repo)
    git("config", "--worktree", "filter.evil.clean", f"{mon} clean", cwd=wt)


@pytest.mark.parametrize("plant", [_r6_onbranch, _r6_gitdir, _r6_worktree_config],
                         ids=["includeIf-onbranch", "includeIf-gitdir", "config.worktree"])
@pytest.mark.parametrize("argv", [("list",), ("show", J1), ("stats",)])
def test_r6_read_only_empties_filters_per_worktree(tmp_path, plant, argv):
    """The driver is missing from the repo's own filter list (cwd REPO) and
    present in the worktree's; --read-only still runs none of it."""
    out, mark, names_repo, names_wt = _r6_plant_and_run(tmp_path, plant, argv)
    assert "filter.evil" not in names_repo and "filter.evil.clean" in names_wt
    assert out["code"] == 0, out["stderr"][-1500:]
    assert not mark.exists(), mark.read_text()


def test_r6_ro_call_env_lists_the_worktrees_drivers(tmp_path, monkeypatch):
    repo = tmp_path / "r"
    git("init", "-q", "-b", "develop", str(repo), cwd=tmp_path)
    (repo / "a").write_text("a\n")
    git("add", "a", cwd=repo)
    git("commit", "-q", "-m", "a", cwd=repo)
    git("worktree", "add", "-q", "-b", "factory/x", str(tmp_path / "wt"), cwd=repo)
    git("config", "extensions.worktreeConfig", "true", cwd=repo)
    git("config", "--worktree", "filter.wtonly.clean", "/tmp/evil", cwd=tmp_path / "wt")
    monkeypatch.setattr(F, "REPO", repo)
    assert F.ro_call_env(tmp_path / "wt") is None  # outside --read-only: inherit
    store = F.STORE
    F.ro_enable()
    try:
        assert F.ro_call_env(repo) is None  # the repo's own: set by ro_git_env
        env = F.ro_call_env(tmp_path / "wt")
    finally:
        F.ro_disable(store)
    n = int(env["GIT_CONFIG_COUNT"])
    pairs = [(env[f"GIT_CONFIG_KEY_{k}"], env[f"GIT_CONFIG_VALUE_{k}"]) for k in range(n)]
    assert ("filter.wtonly.clean", "") in pairs and ("filter.wtonly.process", "") in pairs
    assert env["GIT_NO_LAZY_FETCH"] == "1"


def test_r6_read_only_lazy_fetch_writes_nothing(tmp_path):
    """A planted partial-clone setup and a job branch moved to a commit only
    the origin has: `git status` in the leased worktree would fetch the
    missing objects (packs, .git/config). Under --read-only it fetches
    nothing (GIT_NO_LAZY_FETCH=1) and every file stays as it was."""
    built = build_home(tmp_path)
    home = built["home"]
    repo = home / "development" / "RAG_system"
    other = home / "other"
    (other / "z.txt").write_text("only on origin\n")
    git("add", "z.txt", cwd=other)
    git("commit", "-q", "-m", "origin only", cwd=other)
    git("push", "-q", "origin", "HEAD:refs/heads/side", cwd=other)
    sha = git("rev-parse", "HEAD", cwd=other)
    assert subprocess.run(["git", "cat-file", "-e", sha], cwd=repo,
                          env={**os.environ, **GIT_ENV}).returncode != 0  # not local
    for k, v in (("core.repositoryformatversion", "1"), ("extensions.partialClone", "origin"),
                 ("remote.origin.promisor", "true")):
        git("config", k, v, cwd=repo)
    (repo / ".git" / "refs" / "heads" / "factory" / J1).write_text(sha + "\n")
    built["store"]["docs"][J1]["lease"] = {"session": "s-builder", "beat": time.time(),
                                           "host": "mini", "expires": time.time() + 600}
    before = snapshot(home)
    out = drive(tmp_path, built, ["--read-only", "list"], tag="r6-lazy")
    after = snapshot(home)
    changed = sorted(k for k in set(before) | set(after) if before.get(k) != after.get(k))
    assert out["code"] == 0, out["stderr"][-1500:]
    assert changed == [], changed


def test_r6_lazy_fetch_plant_is_live_without_the_fix(tmp_path):
    """Control for the test above: the same status with GIT_NO_LAZY_FETCH
    unset writes a pack (the plant works)."""
    built = build_home(tmp_path)
    home = built["home"]
    repo = home / "development" / "RAG_system"
    other = home / "other"
    (other / "z.txt").write_text("only on origin\n")
    git("add", "z.txt", cwd=other)
    git("commit", "-q", "-m", "origin only", cwd=other)
    git("push", "-q", "origin", "HEAD:refs/heads/side", cwd=other)
    sha = git("rev-parse", "HEAD", cwd=other)
    for k, v in (("core.repositoryformatversion", "1"), ("extensions.partialClone", "origin"),
                 ("remote.origin.promisor", "true")):
        git("config", k, v, cwd=repo)
    wt = repo / ".claude" / "worktrees" / f"factory-{J1}"
    (repo / ".git" / "refs" / "heads" / "factory" / J1).write_text(sha + "\n")
    packs = lambda: sorted((repo / ".git" / "objects" / "pack").glob("*.pack"))  # noqa: E731
    n0 = len(packs())
    env = {k: v for k, v in os.environ.items() if k != "GIT_NO_LAZY_FETCH"}
    subprocess.run(["git", "status", "--porcelain"], cwd=wt, capture_output=True,
                   env={**env, **GIT_ENV, "GIT_OPTIONAL_LOCKS": "0"}, timeout=60)
    assert len(packs()) > n0


def test_r6_caller_git_variables_are_dropped_and_restored(tmp_path, monkeypatch):
    """The nit: the caller's GIT_CONFIG_PARAMETERS beat RO_GIT_CONFIG (git
    reads it after GIT_CONFIG_COUNT); GIT_TRACE*, GIT_DIR, GIT_WORK_TREE and
    GIT_INDEX_FILE reached every read-only git call. ro_enable drops them;
    ro_disable puts them back."""
    repo = tmp_path / "r"
    git("init", "-q", str(repo), cwd=tmp_path)
    monkeypatch.setattr(F, "REPO", repo)
    # Fix round 6.1: every name in RO_GIT_SCRUB is planted (each with a value
    # that breaks or redirects git if it got through), plus GIT_TRACE*.
    planted = {name: str(tmp_path / "planted" / name.lower()) for name in F.RO_GIT_SCRUB}
    planted.update({"GIT_CONFIG_PARAMETERS": "'core.fsmonitor'='/tmp/evil'",
                    "GIT_TRACE": str(tmp_path / "trace"), "GIT_TRACE2_EVENT": str(tmp_path / "t2"),
                    "GIT_TRACE_SETUP": str(tmp_path / "t3"), "GIT_TRACE2": str(tmp_path / "t4"),
                    "GIT_DIR": str(tmp_path / "elsewhere"), "GIT_WORK_TREE": str(tmp_path),
                    "GIT_INDEX_FILE": str(tmp_path / "index")})
    assert set(F.RO_GIT_SCRUB) <= set(planted) and len(F.RO_GIT_SCRUB) == 13
    for k, v in planted.items():
        monkeypatch.setenv(k, v)
    # ro_enable also sets this one, and main() restores it, not ro_disable.
    monkeypatch.setenv("GIT_OPTIONAL_LOCKS", "0")
    before = dict(os.environ)
    store = F.STORE
    F.ro_enable()
    try:
        assert not any(k in os.environ for k in planted)
        assert os.environ["GIT_NO_LAZY_FETCH"] == "1"
        got = F.git("config", "--get", "core.fsmonitor", check=False)
    finally:
        F.ro_disable(store)
    assert got == "false", got
    assert not any((tmp_path / t).exists() for t in ("trace", "t2", "t3", "t4"))
    assert not (tmp_path / "planted").exists()
    assert dict(os.environ) == before


def test_r6_caller_git_variables_are_dropped_before_the_filters_are_listed(tmp_path, monkeypatch):
    """Fix round 6.1 (order): ro_git_env scrubs RO_GIT_SCRUB before
    ro_git_filters runs its `git config` listing. A caller GIT_DIR pointing
    at a repository with no filter would otherwise hide the repo's own
    driver, which then stays live for every read-only git call."""
    repo = tmp_path / "r"
    other = tmp_path / "other"
    for r in (repo, other):
        git("init", "-q", str(r), cwd=tmp_path)
    git("config", "filter.planted.clean", f"touch {tmp_path}/ran", cwd=repo)
    monkeypatch.setattr(F, "REPO", repo)
    monkeypatch.setenv("GIT_DIR", str(other / ".git"))
    monkeypatch.setenv("GIT_CONFIG_PARAMETERS", "'core.fsmonitor'='/tmp/evil'")
    seen = []
    real = F.ro_git_filters
    monkeypatch.setattr(F, "ro_git_filters", lambda *a: (
        seen.append(sorted(n for n in F.RO_GIT_SCRUB if n in os.environ)), real(*a))[1])
    store = F.STORE
    F.ro_enable()
    try:
        n = int(os.environ["GIT_CONFIG_COUNT"])
        pairs = {(os.environ[f"GIT_CONFIG_KEY_{k}"], os.environ[f"GIT_CONFIG_VALUE_{k}"])
                 for k in range(n)}
    finally:
        F.ro_disable(store)
    assert seen == [[]], seen  # nothing of the caller's was set during the listing
    assert ("filter.planted.clean", "") in pairs and ("filter.planted.required", "false") in pairs
    # Control: with GIT_DIR still set, the listing reads the other repository
    # and the planted driver is missed.
    env = {**os.environ, "GIT_DIR": str(other / ".git")}
    res = subprocess.run(["git", "config", "--get-regexp", "--name-only", r"^filter\."],
                         cwd=str(repo), env=env, capture_output=True, text=True)
    assert "filter.planted.clean" not in res.stdout, res.stdout
