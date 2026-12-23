"""GOO-884: one machine-readable `next` per command, and `F checks <pr>`.

A command in NEXT_PLAN ends its stdout with one JSON object that holds the
key `next`: its own JSON answer when it prints one, else a last line
`NEXT: {"next": "<action>"}`. What it printed before is unchanged, and so
are the exit codes. Exit 6 (a crash) prints no `next`.

Run: ./run-tests.sh test_next.py -q
"""
import ast
import json
import os
import re
import subprocess
import sys
import time

import pytest

from test_factory import (BIN, F, FakePRs, approved_job, call, commit_file, evidence_job,  # noqa: F401
                          git_repo, gitleaks_ok, helper_sources, jobs, make_job, stub_git)

H = "e" * 40


def run(monkeypatch, capsys, *argv):
    """F.main() on argv, as the skills run it: (exit code, stdout, stderr)."""
    monkeypatch.setattr(F.sys, "argv", ["factory", *argv])
    code = call(F.main)
    o = capsys.readouterr()
    return code, o.out, o.err


def next_of(out: str) -> str:
    """The one `next` in stdout: a JSON answer's last key, or the last line
    `NEXT: {"next": ...}` (that object holds `next` alone), never both."""
    lines = out.rstrip("\n").splitlines()
    if lines and lines[-1].startswith("NEXT: "):
        assert out.endswith("\n") and out.count("NEXT: ") == 1, out
        obj = json.loads(lines[-1][len("NEXT: "):])
        assert list(obj) == ["next"], obj
        return obj["next"]
    obj = json.loads(out)
    assert list(obj)[-1] == "next" and "NEXT: " not in out, out
    return obj["next"]


def gh_answer(body, code=0):
    return lambda *a, **k: subprocess.CompletedProcess(a, code, json.dumps(body) if code == 0 else "",
                                                       "" if code == 0 else "HTTP 502")


# ---------------------------------------------------------- the vocabulary --

def named_actions() -> set:
    """Every action string a next_is() or with_next() call in the helper
    names literally (through `a if x else b`); a computed one is a Name."""
    def strings(node) -> set:
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            return {node.value}
        if isinstance(node, ast.IfExp):
            return strings(node.body) | strings(node.orelse)
        return set()
    found = set()
    for node in (n for src in helper_sources() for n in ast.walk(ast.parse(src))):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
            if node.func.id == "next_is":
                found |= strings(node.args[0])
            elif node.func.id == "with_next":
                found |= strings(node.args[1])
    return found


def test_the_vocabulary_is_closed_named_once_and_listed_in_help():
    names = set(F.NEXT_ACTIONS)
    assert {"merge", "hold", "retry_now", "retry_next_tick", "refresh_ci", "rework", "report",
            "stop_tick", "none", "continue", "escalate", "fix_input"} == names
    used = named_actions()
    assert used and used <= names, used - names
    for plan in [*F.NEXT_PLAN.values(), F.NEXT_BY_EXIT]:
        assert set(plan.values()) <= names
    # Every covered command is a real command, and `F --help` lists each action.
    assert all(F.usage_line(c) for c in F.NEXT_PLAN), F.NEXT_PLAN
    for k, v in F.NEXT_ACTIONS.items():
        assert f"\n    {k:<16} {v}\n" in F.__doc__
    with pytest.raises(ValueError):
        F.next_is("wait")


def test_the_skill_names_every_covered_command():
    """The swe-factory skill's `next` bullet (reference.md, GOO-881) names
    each command NEXT_PLAN covers, F merge and F ready (GOO-872) too."""
    ref = (BIN.parent.parent / "skills" / "swe-factory" / "reference.md").read_text()
    bullet = " ".join(ref.split("- **`next`.**", 1)[1].split("end their", 1)[0].split())
    assert sorted(re.findall(r"`([a-z-]+)`", bullet)) == sorted(F.NEXT_PLAN), bullet


def test_a_crash_prints_no_next(jobs, monkeypatch, capsys):
    """Exit 6 is a helper bug: no `next`, so a skill never reads it as an
    answer. An unknown action name is such a bug too."""
    def boom(pr):
        raise RuntimeError("planted")
    monkeypatch.setattr(F, "cmd_evidence", boom)
    monkeypatch.setattr(F.sys, "argv", ["factory", "evidence", "7"])
    assert call(F.run) == 6
    o = capsys.readouterr()
    assert "INTERNAL ERROR" in o.err and "NEXT" not in o.out
    monkeypatch.setattr(F, "cmd_evidence", lambda pr: F.next_is("wait"))
    assert call(F.run) == 6 and "NEXT" not in capsys.readouterr().out


def test_help_and_uncovered_commands_print_no_next(jobs, monkeypatch, capsys):
    code, out, _ = run(monkeypatch, capsys, "evidence", "--help")
    assert code == 0 and "Commands:" in out and not out.rstrip().splitlines()[-1].startswith("NEXT: ")
    code, out, _ = run(monkeypatch, capsys, "host")
    assert code == 0 and out == "mini\n"


@pytest.mark.parametrize("argv", [["fix", "it", "--slug", "--help"], ["fix", "it", "--linear", "-h"],
                                  ["fix", "it", "--slug", "-x"], ["--halp", "--help"]])
def test_init_usage_error_with_a_help_word_still_ends_with_fix_input(jobs, monkeypatch, capsys, argv):
    """GOO-840: a help word where an option value belongs is a usage error,
    not a help request: exit 2, and the NEXT line init always ends with."""
    monkeypatch.setattr(F, "_init_job", lambda *a, **k: pytest.fail("init ran"))
    code, out, err = run(monkeypatch, capsys, "init", *argv)
    assert code == 2 and "init <request...>" in err and out == 'NEXT: {"next": "fix_input"}\n'


@pytest.mark.parametrize("argv", [["--help"], ["-h"], ["fix", "it", "--help"], ["fix", "it", "--slug", "x", "-h"]])
def test_init_help_prints_usage_and_no_next(jobs, monkeypatch, capsys, argv):
    monkeypatch.setattr(F, "_init_job", lambda *a, **k: pytest.fail("init ran"))
    code, out, _ = run(monkeypatch, capsys, "init", *argv)
    assert code == 0 and out.startswith("usage: init <request...>") and "NEXT" not in out


def test_a_usage_error_is_fix_input(jobs, monkeypatch, capsys):
    code, out, err = run(monkeypatch, capsys, "evidence")
    assert code == 2 and "bad usage" in err and out == 'NEXT: {"next": "fix_input"}\n'


def test_the_helper_loads_with_docstrings_stripped():
    """`python -OO` leaves __doc__ None: the helper still loads and answers
    (exit 2 and fix_input here), never a TypeError at import (exit 1, which
    the skills read as "none")."""
    helper = BIN / os.environ.get("FACTORY_BIN", "factory")
    res = subprocess.run([sys.executable, "-OO", str(helper), "checks", "0"],
                         capture_output=True, text=True, timeout=120)
    assert (res.returncode, res.stdout) == (2, 'NEXT: {"next": "fix_input"}\n'), res.stderr[-2000:]
    assert "usage: checks <pr-number>" in res.stderr


# ------------------------------------------------------------- evidence --

def test_evidence_names_merge_hold_refresh_ci_and_the_retries(jobs, monkeypatch, capsys):
    evidence_job(jobs, monkeypatch, H)
    F.STORE.docs["j"]["pr_review"] = H
    code, out, _ = run(monkeypatch, capsys, "evidence", "7")
    first = out.splitlines()[0]
    assert code == 0 and first.startswith("EVIDENCE: OK job=j") and len(out.splitlines()) == 2
    assert next_of(out) == "merge"
    # ci-stale mode on: stale CI is refreshed; running CI is held.
    F.CI_STALE_MODE_FILE.write_text("on\n")
    fr = {"verdict": "stale", "why": "develop moved", "run_id": 11, "run_created_at": "2026-12-07T10:00:00Z",
          "run_status": "completed", "run_conclusion": "success", "n": 2, "counted": 2, "exempt": 0,
          "capped": False, "tip": "d" * 40, "newest_at": None}
    monkeypatch.setattr(F, "ci_freshness", lambda pr, head: dict(fr))
    code, out, _ = run(monkeypatch, capsys, "evidence", "7")
    assert code == 1 and out.startswith("EVIDENCE: NONE stale CI") and next_of(out) == "refresh_ci"
    fr.update(verdict="running", run_status="in_progress")
    code, out, _ = run(monkeypatch, capsys, "evidence", "7")
    assert code == 1 and out.startswith("EVIDENCE: NONE CI running") and next_of(out) == "hold"
    F.CI_STALE_MODE_FILE.unlink()
    # Any other NONE holds the PR.
    F.STORE.docs["j"]["hold"] = "owner: wait"
    code, out, _ = run(monkeypatch, capsys, "evidence", "7")
    assert code == 1 and out.startswith("EVIDENCE: NONE on hold") and next_of(out) == "hold"
    del F.STORE.docs["j"]["hold"]
    # GitHub failing: exit 2, as before, now named.
    monkeypatch.setattr(F, "gh", gh_answer(None, code=1))
    code, out, err = run(monkeypatch, capsys, "evidence", "7")
    assert code == 2 and "gh pr view failed" in err and out == 'NEXT: {"next": "retry_next_tick"}\n'
    # Linear down: the merge loop holds this PR (a named set may hold PRs
    # that need no Linear), never stops its tick.
    F.STORE.offline = True
    code, out, _ = run(monkeypatch, capsys, "--read-only", "evidence", "7")
    assert code == 4 and out == 'NEXT: {"next": "retry_next_tick"}\n'


# ------------------------------------------- merge and ready (GOO-872) --

C = "c" * 40


def test_merge_names_continue_hold_and_the_retries(jobs, monkeypatch, capsys):
    """F merge: merged goes on; every refusal holds the PR; gh or Linear
    not answering runs it again next tick (it reads the PR's state first)."""
    approved_job(jobs, C)
    gh = FakePRs(C)
    monkeypatch.setattr(F, "gh", gh)
    code, out, _ = run(monkeypatch, capsys, "merge", "7")
    lines = out.splitlines()
    assert code == 0 and lines[0].startswith("EVIDENCE: OK job=j") and len(lines) == 3
    assert lines[1] == f"MERGED: #7 job=j head={C}" and next_of(out) == "continue"
    # Refused without evidence: F evidence's own `next` (hold, refresh_ci).
    code, out, _ = run(monkeypatch, capsys, "merge", "8")
    assert code == 1 and out.startswith("EVIDENCE: NONE no factory job") and next_of(out) == "hold"
    F.CI_STALE_MODE_FILE.write_text("on\n")
    monkeypatch.setattr(F, "ci_freshness", lambda pr, head: {
        "verdict": "stale", "why": "develop moved", "run_id": 11, "run_created_at": "2026-12-07T10:00:00Z",
        "run_status": "completed", "run_conclusion": "success", "n": 2, "counted": 2, "exempt": 0,
        "capped": False, "tip": "d" * 40, "newest_at": None})
    code, out, _ = run(monkeypatch, capsys, "merge", "7")
    assert code == 1 and "EVIDENCE: NONE stale CI" in out and next_of(out) == "refresh_ci"
    F.CI_STALE_MODE_FILE.unlink()
    # The head moved between the evidence and the merge; a draft; a closed PR.
    gh.heads = [C, "d" * 40]
    code, out, _ = run(monkeypatch, capsys, "merge", "7")
    assert code == 1 and "MERGE: REFUSED PR #7's head is ddddddddd" in out and next_of(out) == "hold"
    gh.pr.update(headRefOid=C, isDraft=True)
    code, out, _ = run(monkeypatch, capsys, "merge", "7")
    assert code == 1 and "is a draft: run F ready 7 first" in out and next_of(out) == "hold"
    gh.pr.update(isDraft=False, state="CLOSED")
    code, out, _ = run(monkeypatch, capsys, "merge", "7")
    assert code == 1 and "MERGE: REFUSED PR #7 is CLOSED" in out and next_of(out) == "hold"
    gh.pr["state"] = "OPEN"
    # GitHub refused the merge.
    gh.answer["merge"] = subprocess.CompletedProcess(
        [], 1, "", "GraphQL: Head branch was modified. Review and try the merge again.")
    code, out, _ = run(monkeypatch, capsys, "merge", "7")
    assert code == 1 and "MERGE: REFUSED GitHub said: GraphQL" in out and next_of(out) == "hold"
    # gh did not answer the merge: the next tick reads the PR's state first.
    gh.answer["merge"] = subprocess.TimeoutExpired(["gh"], 60)
    code, out, err = run(monkeypatch, capsys, "merge", "7")
    assert code == 5 and "read the PR's state" in err and next_of(out) == "retry_next_tick"
    assert "MERGED" not in out and "REFUSED" not in out
    # A usage error is the caller's to fix.
    for argv in (["merge", "x7"], ["merge", "7", "--squash"], ["merge", "7", "--repo"]):
        code, out, err = run(monkeypatch, capsys, *argv)
        assert code == 2 and "usage" in err and next_of(out) == "fix_input", argv
    # GitHub failing at the evidence's read, and Linear down.
    monkeypatch.setattr(F, "gh", gh_answer(None, code=1))
    code, out, err = run(monkeypatch, capsys, "merge", "7")
    assert code == 2 and "gh pr view failed" in err and next_of(out) == "retry_next_tick"
    F.STORE.offline = True
    code, out, _ = run(monkeypatch, capsys, "merge", "7")
    assert code == 4 and out == 'NEXT: {"next": "retry_next_tick"}\n'


def test_ready_names_hold_continue_and_the_retries(jobs, monkeypatch, capsys):
    """F ready: a draft marked ready holds the PR a tick (GitHub reads it as
    DRAFT until then); one that is not a draft goes on to the merge."""
    approved_job(jobs, C)
    gh = FakePRs(C, isDraft=True)
    monkeypatch.setattr(F, "gh", gh)
    code, out, _ = run(monkeypatch, capsys, "ready", "7")
    assert code == 0 and f"\nREADY: #7 job=j head={C}\n" in out and next_of(out) == "hold"
    gh.pr["isDraft"] = False
    code, out, _ = run(monkeypatch, capsys, "ready", "7")
    assert code == 0 and "not a draft; nothing to do" in out and next_of(out) == "continue"
    assert len(gh.writes()) == 1
    # Refused: no evidence, a moved head, a closed PR, GitHub's refusal.
    code, out, _ = run(monkeypatch, capsys, "ready", "8")
    assert code == 1 and out.startswith("EVIDENCE: NONE") and next_of(out) == "hold"
    gh.pr["isDraft"] = True
    gh.heads = [C, "d" * 40]
    code, out, _ = run(monkeypatch, capsys, "ready", "7")
    assert code == 1 and "READY: REFUSED PR #7's head is" in out and next_of(out) == "hold"
    gh.pr.update(headRefOid=C, state="CLOSED")
    code, out, _ = run(monkeypatch, capsys, "ready", "7")
    assert code == 1 and "READY: REFUSED PR #7 is CLOSED" in out and next_of(out) == "hold"
    gh.pr["state"] = "OPEN"
    gh.answer["ready"] = subprocess.CompletedProcess([], 1, "", "GraphQL: not allowed")
    code, out, _ = run(monkeypatch, capsys, "ready", "7")
    assert code == 1 and "READY: REFUSED GitHub said" in out and next_of(out) == "hold"
    gh.answer["ready"] = subprocess.TimeoutExpired(["gh"], 60)
    code, out, _ = run(monkeypatch, capsys, "ready", "7")
    assert code == 5 and next_of(out) == "retry_next_tick"
    F.STORE.offline = True
    code, out, _ = run(monkeypatch, capsys, "ready", "7")
    assert code == 4 and out == 'NEXT: {"next": "retry_next_tick"}\n'


# ----------------------------------------------------------- ci-refresh --

def refresh_job(jobs, monkeypatch, newest_at):
    make_job(jobs, "j", phase="pr-open", pr=7, round=1)
    F.CI_STALE_MODE_FILE.write_text("on\n")
    monkeypatch.setattr(F, "ci_freshness", lambda pr, head: {
        "verdict": "stale", "why": "w", "run_id": 11, "run_created_at": "2026-12-07T10:00:00Z",
        "n": 1, "tip": "d" * 40, "newest_at": newest_at})
    views = []

    def gh(*a, **k):
        if a[:2] == ("pr", "view"):
            views.append(a)
            if len(views) == 1:
                return subprocess.CompletedProcess(a, 0, json.dumps(
                    {"state": "OPEN", "headRefOid": H, "headRefName": "factory/j", "closedAt": None}), "")
            return subprocess.CompletedProcess(a, 1, "", "HTTP 502")    # the close cannot be read back
        return subprocess.CompletedProcess(a, 0, "{}", "")
    monkeypatch.setattr(F, "gh", gh)


def test_ci_refresh_names_hold_and_retry_now(jobs, monkeypatch, capsys):
    code, out, _ = run(monkeypatch, capsys, "ci-refresh", "99")
    assert code == 1 and out.startswith("CI-REFRESH: REFUSED no factory job") and next_of(out) == "hold"
    # A usage error is the caller's to fix, never a retry.
    for argv in (["ci-refresh", "x7"], ["ci-refresh"], ["ci-refresh", "7", "8"]):
        code, out, err = run(monkeypatch, capsys, *argv)
        assert code == 2 and "usage" in err and out == 'NEXT: {"next": "fix_input"}\n', argv
    refresh_job(jobs, monkeypatch, newest_at=time.time())
    code, out, _ = run(monkeypatch, capsys, "ci-refresh", "7")
    assert code == 1 and out.startswith("CI-REFRESH: WAIT") and next_of(out) == "hold"


def test_ci_refresh_close_unread_is_retry_now(jobs, monkeypatch, capsys):
    refresh_job(jobs, monkeypatch, newest_at=None)
    code, out, _ = run(monkeypatch, capsys, "ci-refresh", "7")
    assert code == 2 and out.startswith("CI-REFRESH: FAILED") and next_of(out) == "retry_now"
    F.STORE.offline = True
    code, out, _ = run(monkeypatch, capsys, "ci-refresh", "7")
    assert code == 4 and out == 'NEXT: {"next": "retry_next_tick"}\n'


# ---------------------------------------- JSON answers: active, who, ... --

def test_active_who_carry_next_in_their_json(jobs, monkeypatch, capsys):
    code, out, _ = run(monkeypatch, capsys, "active")
    assert code == 1 and json.loads(out) == {"next": "none"}
    make_job(jobs, "a", phase="build")
    code, out, _ = run(monkeypatch, capsys, "active")
    assert code == 0 and json.loads(out)["id"] == "a" and next_of(out) == "continue"
    code, out, _ = run(monkeypatch, capsys, "--read-only", "who", "a")
    assert code == 0 and json.loads(out)["drivable"] is True and next_of(out) == "continue"
    t = int(time.time())
    F.STORE.docs["a"]["lease"] = {"session": "S2", "host": "mini", "since": t, "beat": t, "expires": t + 3600}
    code, out, _ = run(monkeypatch, capsys, "active")
    assert code == 3 and json.loads(out)["lease"] == "other" and next_of(out) == "hold"
    code, out, _ = run(monkeypatch, capsys, "--read-only", "who", "a")
    assert code == 0 and json.loads(out)["state"] == "other" and next_of(out) == "hold"
    code, out, _ = run(monkeypatch, capsys, "--read-only", "who", "nope")
    assert code == 2 and next_of(out) == "fix_input"
    F.STORE.offline = True
    code, out, _ = run(monkeypatch, capsys, "--read-only", "who", "a")
    assert code == 4 and out == 'NEXT: {"next": "retry_next_tick"}\n'


def test_claimable_and_init_carry_next(jobs, monkeypatch, capsys):
    make_job(jobs, "a", phase="build", linear="GOO-1")
    monkeypatch.setattr(F, "git", lambda *a, **k: "")
    monkeypatch.setattr(F, "gh", lambda *a, **k: subprocess.CompletedProcess(a, 0, "[]", ""))
    code, out, _ = run(monkeypatch, capsys, "claimable", "GOO-5")
    assert code == 0 and json.loads(out)["free"] == ["GOO-5"] and next_of(out) == "continue"
    code, out, _ = run(monkeypatch, capsys, "claimable", "GOO-1")
    assert code == 0 and "GOO-1" in json.loads(out)["taken"] and next_of(out) == "none"
    F.STORE.offline = True
    code, out, _ = run(monkeypatch, capsys, "claimable", "GOO-5")
    assert code == 4 and next_of(out) == "stop_tick"


def test_init_names_continue_stop_tick_and_hold(jobs, monkeypatch, capsys):
    stub_git(monkeypatch, {"rev-parse": "b" * 40})
    code, out, _ = run(monkeypatch, capsys, "init", "fix", "a", "thing", "--linear", "GOO-7")
    data = json.loads(out)
    assert code == 0 and data["linear"] == "GOO-7" and out.startswith("{\n  ") and next_of(out) == "continue"
    # Another job is unfinished on this Mac: exit 1, no new job now.
    code, out, err = run(monkeypatch, capsys, "init", "another", "thing")
    assert code == 1 and "unfinished job(s)" in err and next_of(out) == "stop_tick"
    # The issue has a job already: exit 3, leave this issue.
    code, out, err = run(monkeypatch, capsys, "init", "again", "--linear", "GOO-7", "--parallel")
    assert code == 3 and "already has factory job" in err and next_of(out) == "hold"


# --------------------------------------------------------------- reopen --

def test_reopen_names_escalate_fix_input_and_report(jobs, monkeypatch, capsys, tmp_path):
    note = tmp_path / "rework-note.md"
    note.write_text("CI failed.\n")
    make_job(jobs, "j", phase="pr-open", pr=7, round=3, max_rounds=3, pushed_head=H)
    code, out, err = run(monkeypatch, capsys, "reopen", "j", "--to", "build", "--note", str(note))
    assert code == 1 and "round cap 3 reached" in err and next_of(out) == "escalate"
    code, out, err = run(monkeypatch, capsys, "reopen", "j", "--to", "build")
    assert code == 1 and "needs --note" in err and next_of(out) == "fix_input"
    code, out, err = run(monkeypatch, capsys, "reopen", "j", "--to", "build", "--note", str(tmp_path / "x.md"))
    assert code == 2 and "not found" in err and next_of(out) == "fix_input"
    F.STORE.docs["j"]["hold"] = "owner: wait"
    code, out, err = run(monkeypatch, capsys, "reopen", "j", "--to", "build", "--note", str(note))
    assert code == 1 and "on hold" in err and next_of(out) == "report"


# ----------------------------------------------------------------- push --

def push_job(jobs, monkeypatch, probs):
    make_job(jobs, "j", phase="approve", round=1)
    monkeypatch.setattr(F, "head", lambda d: H)
    monkeypatch.setattr(F, "approval_problems", lambda d, *args: list(probs))


@pytest.mark.parametrize("probs, want", [
    (["decision.md covers head aaaaaaaaa, not the current head eeeeeeeee: run the approver on this head"],
     "fix_input"),
    (["round 1 has no recorded review"], "escalate"),
    (["decision.md covers head aaaaaaaaa, not the current head eeeeeeeee: run the approver on this head",
      "code review is not PASS on head eeeeeeeee"], "escalate"),
])
def test_push_refusals_name_fix_input_or_escalate(jobs, monkeypatch, capsys, probs, want):
    push_job(jobs, monkeypatch, probs)
    code, out, _ = run(monkeypatch, capsys, "push", "j")
    assert code == 1 and out.startswith("PUSH: REFUSED\n") and next_of(out) == want


def test_push_hold_escalates_and_linear_down_is_retry_now(jobs, monkeypatch, capsys):
    """A job on hold escalates DEFECT, as the skill said before GOO-884: an
    approved job's hold shows in no `F waiting` line, and an escalation
    puts it in front of the owner."""
    push_job(jobs, monkeypatch, [])
    F.STORE.docs["j"]["hold"] = "owner: wait"
    code, out, _ = run(monkeypatch, capsys, "push", "j")
    assert code == 1 and next_of(out) == "escalate"
    F.STORE.offline = True
    code, out, _ = run(monkeypatch, capsys, "push", "j")
    assert code == 4 and next_of(out) == "retry_now"


@pytest.mark.parametrize("stderr, want", [
    # The lease: someone moved the branch since the factory read it.
    (" ! [rejected]        eeeeeee -> factory/j (stale info)\nerror: failed to push some refs to 'origin'",
     "escalate"),
    # A rule or hook on GitHub: running it again changes nothing.
    (" ! [remote rejected] eeeeeee -> factory/j (protected branch hook declined)\nerror: failed to push",
     "escalate"),
    # Nothing got through: run it again next tick.
    ("fatal: unable to access 'https://github.com/o/r.git/': Could not resolve host: github.com",
     "retry_next_tick"),
    ("git push timed out after 120s", "retry_next_tick"),
])
def test_push_failure_names_escalate_or_retry_next_tick(jobs, monkeypatch, capsys, stderr, want):
    push_job(jobs, monkeypatch, [])
    monkeypatch.setattr(F, "remote_head", lambda d: None)
    monkeypatch.setattr(F, "cmd_preflight", lambda job, **k: None)
    monkeypatch.setattr(F, "_git_run", lambda args, cwd, **k: subprocess.CompletedProcess(args, 1, "", stderr))
    code, out, err = run(monkeypatch, capsys, "push", "j")
    assert code == 2 and "push failed" in err and out == f'NEXT: {{"next": "{want}"}}\n'
    assert F.STORE.docs["j"]["phase"] == "approve" and not F.STORE.docs["j"].get("pushed_head")


def test_push_branch_moved_during_preflight_escalates(jobs, monkeypatch, capsys):
    push_job(jobs, monkeypatch, [])
    heads = iter([H, "f" * 40])
    monkeypatch.setattr(F, "remote_head", lambda d: next(heads))
    monkeypatch.setattr(F, "cmd_preflight", lambda job, **k: None)
    code, out, err = run(monkeypatch, capsys, "push", "j")
    assert code == 2 and "changed during preflight" in err and out == 'NEXT: {"next": "escalate"}\n'


def test_push_preflight_names_fix_input_only_for_pr_body(jobs, tmp_path, monkeypatch, capsys):
    """A problem only in pr-body.md is the orchestrator's to fix; one in the
    branch escalates."""
    wt = git_repo(tmp_path)
    monkeypatch.setattr(F, "REPO", wt)
    gitleaks_ok(monkeypatch, pushes=[])
    base = F.git("rev-parse", "origin/develop", cwd=wt)
    h = commit_file(wt, "a.py", "x = 1\n", "feat: a")
    make_job(jobs, "j", phase="approve", round=1, worktree=str(wt), base_sha=base)
    monkeypatch.setattr(F, "approval_problems", lambda d, *args: [])
    code, out, _ = run(monkeypatch, capsys, "push", "j")
    assert code == 1 and "pr-body.md missing" in out and next_of(out) == "fix_input"
    (jobs / "j" / "pr-body.md").write_text("## Summary\nok\n")
    commit_file(wt, "debug.txt", "/Users/jane/dev/app.log\n", "debug")
    code, out, _ = run(monkeypatch, capsys, "push", "j")
    assert code == 1 and out.startswith("PREFLIGHT: FAIL") and next_of(out) == "escalate"
    assert h


# ------------------------------------------------------------------- gc --

def test_gc_names_none_or_continue(jobs, monkeypatch, capsys):
    code, out, _ = run(monkeypatch, capsys, "--read-only", "gc")
    assert code == 0 and out.startswith("GC dry run (pass --apply): 0 action(s)") and next_of(out) == "none"
    make_job(jobs, "m", phase="merged")
    (F.VENVS / "m").mkdir(parents=True)
    code, out, _ = run(monkeypatch, capsys, "gc")
    assert code == 0 and "- remove venv m (merged)" in out and next_of(out) == "continue"


# --------------------------------------------------------------- checks --
# Recorded shapes of `gh pr view --json statusCheckRollup` (GitHub Actions
# check runs and a CircleCI status context), with synthetic names and ids.
# A running check's conclusion is empty.
RUN_OLD, RUN_NEW = 4100, 4200


def check_run(name, status="COMPLETED", conclusion="SUCCESS", run=RUN_NEW, workflow="Test Pipeline"):
    done = status == "COMPLETED"
    return {"__typename": "CheckRun",
            "completedAt": "2026-12-07T07:47:32Z" if done else "0001-01-01T00:00:00Z",
            "conclusion": conclusion if done else "",
            "detailsUrl": f"https://github.com/goodwiins/NOUS-Research-Assistant/actions/runs/{run}/job/{run}7",
            "name": name, "startedAt": "2026-12-07T07:34:10Z", "status": status, "workflowName": workflow}


def context(name, state):
    return {"__typename": "StatusContext", "context": name, "startedAt": "2026-12-07T07:34:10Z",
            "state": state, "targetUrl": "https://app.circleci.com/workflow/w/job/j"}


ROLLUPS = {
    "running": [check_run("Lint Backend"), check_run("Unit Tests", status="IN_PROGRESS"),
                check_run("Release Gate", status="QUEUED")],
    "green": [check_run("Lint Backend"), check_run("Unit Tests"), check_run("Release Gate")],
    "failed": [check_run("Lint Backend"), check_run("Unit Tests", conclusion="FAILURE"),
               check_run("E2E", conclusion="TIMED_OUT"), check_run("Gitleaks", workflow="Secret Scan")],
    "skipped-neutral": [check_run("Unit Tests"), check_run("Docs", conclusion="SKIPPED"),
                        check_run("CodeQL", conclusion="NEUTRAL", workflow="CodeQL")],
    "context-pending": [context("ci/circleci: factory-payload-linux", "PENDING"), check_run("linux", workflow="")],
    "context-failed": [context("ci/circleci: factory-payload-linux", "ERROR"), check_run("linux", workflow="")],
    "context-green": [context("ci/circleci: factory-payload-linux", "SUCCESS"), check_run("linux", workflow="")],
    "cancelled-stale": [check_run("Lint Backend"), check_run("Unit Tests", conclusion="CANCELLED"),
                        check_run("E2E", conclusion="STALE")],
    "startup-action": [check_run("Lint Backend"), check_run("Unit Tests", conclusion="STARTUP_FAILURE"),
                       check_run("Deploy", conclusion="ACTION_REQUIRED", workflow="Deploy")],
    "none": [],
}


def checks_pr(monkeypatch, rollup, head="fix/x", repo="goodwiins/NOUS-Research-Assistant", calls=None):
    def gh(*a, **k):
        if calls is not None:
            calls.append(a)
        return subprocess.CompletedProcess(a, 0, json.dumps({
            "state": "OPEN", "headRefName": head, "headRefOid": H,
            "headRepository": {"id": "R_1", "name": repo.split("/")[1], "nameWithOwner": repo},
            "statusCheckRollup": rollup}), "")
    monkeypatch.setattr(F, "gh", gh)


@pytest.mark.parametrize("case, code, state, want, failed, pending", [
    ("running", 1, "PENDING", "hold", [], ["Unit Tests", "Release Gate"]),
    ("green", 0, "GREEN", "continue", [], []),
    ("failed", 1, "FAILED", "report", ["Unit Tests", "E2E"], []),
    ("skipped-neutral", 0, "GREEN", "continue", [], []),
    ("context-pending", 1, "PENDING", "hold", [], ["ci/circleci: factory-payload-linux"]),
    ("context-failed", 1, "FAILED", "report", ["ci/circleci: factory-payload-linux"], []),
    ("context-green", 0, "GREEN", "continue", [], []),
    ("cancelled-stale", 1, "PENDING", "hold", [], ["Unit Tests (cancelled)", "E2E (stale)"]),
    ("startup-action", 1, "FAILED", "report", ["Unit Tests", "Deploy"], []),
    ("none", 1, "NONE", "hold", [], []),
])
def test_checks_judges_status_not_conclusion(jobs, monkeypatch, capsys, case, code, state, want, failed,
                                             pending):
    """A run is judged by .status, a status context by .state; SKIPPED and
    NEUTRAL are green; CANCELLED and STALE read pending (nothing for the
    branch to fix). No factory job here: Linear is never read."""
    checks_pr(monkeypatch, ROLLUPS[case])
    F.STORE.offline = True
    got, out, _ = run(monkeypatch, capsys, "checks", "7")
    lines = out.splitlines()
    assert got == code and lines[0].startswith(f"CHECKS: {state} ") and next_of(out) == want, out
    assert [ln[len("- failed: "):] for ln in lines if ln.startswith("- failed: ")] == failed
    assert [ln[len("- pending: "):] for ln in lines if ln.startswith("- pending: ")] == pending
    got, out, _ = run(monkeypatch, capsys, "--read-only", "checks", "7", "--json")
    res = json.loads(out)
    assert got == code and res["state"] == state and res["failed"] == failed and res["pending"] == pending
    assert res["job"] is None and next_of(out) == want


def refreshed_job(jobs, **kw):
    make_job(jobs, "j", phase="pr-open", pr=7, round=1,
             ci_refresh={"tip": "d" * 40, "head": H, "at": int(time.time()) - 600, "n": 1,
                         "reopened": True, "closed": True, "run": RUN_OLD}, **kw)


def test_checks_skips_the_run_ci_refresh_cancelled(jobs, monkeypatch, capsys):
    """The run F ci-refresh replaced: its cancelled jobs and its Release Gate
    FAILURE (`if: always()`) are skipped, by run id in detailsUrl, only for
    Test Pipeline. Until the new run shows up the checks are pending."""
    refreshed_job(jobs)
    old = [check_run("Unit Tests", conclusion="CANCELLED", run=RUN_OLD),
           check_run("Release Gate", conclusion="FAILURE", run=RUN_OLD)]
    checks_pr(monkeypatch, old + [check_run("Gitleaks", workflow="Secret Scan", run=RUN_OLD - 5)],
              head="factory/j")
    code, out, _ = run(monkeypatch, capsys, "checks", "7")
    assert code == 1 and out.startswith("CHECKS: PENDING ") and " job=j" in out.splitlines()[0]
    assert "- skipped: Release Gate (a run F ci-refresh replaced)" in out and "- failed:" not in out
    assert next_of(out) == "hold"
    checks_pr(monkeypatch, old + [check_run("Unit Tests", status="IN_PROGRESS"),
                                  check_run("Release Gate", status="QUEUED")], head="factory/j")
    code, out, _ = run(monkeypatch, capsys, "checks", "7", "--json")
    res = json.loads(out)
    assert code == 1 and res["state"] == "PENDING" and res["skipped"] == ["Unit Tests", "Release Gate"]
    assert res["pending"] == ["Unit Tests", "Release Gate"] and res["job"] == "j" and next_of(out) == "hold"
    checks_pr(monkeypatch, old + [check_run("Unit Tests"), check_run("Release Gate")], head="factory/j")
    code, out, _ = run(monkeypatch, capsys, "checks", "7")
    assert code == 0 and out.startswith("CHECKS: GREEN ") and next_of(out) == "continue"
    # The new run failing: the factory job's PR goes back as rework.
    checks_pr(monkeypatch, old + [check_run("Unit Tests", conclusion="FAILURE"), check_run("Release Gate")],
              head="factory/j")
    code, out, _ = run(monkeypatch, capsys, "checks", "7")
    assert code == 1 and "- failed: Unit Tests" in out and next_of(out) == "rework"
    # Another workflow's older run is never skipped.
    checks_pr(monkeypatch, old + [check_run("Unit Tests"), check_run("Release Gate"),
                                  check_run("Gitleaks", conclusion="FAILURE", workflow="Secret Scan",
                                            run=RUN_OLD - 5)], head="factory/j")
    code, out, _ = run(monkeypatch, capsys, "checks", "7")
    assert code == 1 and "- failed: Gitleaks" in out and next_of(out) == "rework"


def test_checks_without_a_refresh_counts_the_old_release_gate(jobs, monkeypatch, capsys):
    """No ci_refresh on the job (or no job): nothing is skipped."""
    make_job(jobs, "j", phase="pr-open", pr=7, round=1)
    checks_pr(monkeypatch, [check_run("Release Gate", conclusion="FAILURE", run=RUN_OLD)], head="factory/j")
    code, out, _ = run(monkeypatch, capsys, "checks", "7")
    assert code == 1 and "- failed: Release Gate" in out and next_of(out) == "rework"
    # A cancelled or stale run never sends the job back: it holds.
    checks_pr(monkeypatch, [check_run("Unit Tests", conclusion="CANCELLED", run=RUN_OLD),
                            check_run("E2E", conclusion="STALE", run=RUN_OLD)], head="factory/j")
    code, out, _ = run(monkeypatch, capsys, "checks", "7")
    assert code == 1 and out.startswith("CHECKS: PENDING ") and next_of(out) == "hold"
    assert "- pending: Unit Tests (cancelled)" in out and "- failed:" not in out
    checks_pr(monkeypatch, [check_run("Release Gate", conclusion="FAILURE", run=RUN_OLD)], head="factory/j")
    F.STORE.docs["j"]["phase"] = "escalated"     # not pr-open: the loops report it
    code, out, _ = run(monkeypatch, capsys, "checks", "7")
    assert code == 1 and next_of(out) == "report"
    # A factory/ head from a fork is not the job's PR.
    checks_pr(monkeypatch, [check_run("Release Gate", conclusion="FAILURE", run=RUN_OLD)], head="factory/j",
              repo="someone/NOUS-Research-Assistant")
    F.STORE.docs["j"]["phase"] = "pr-open"
    code, out, _ = run(monkeypatch, capsys, "checks", "7", "--json")
    assert code == 1 and json.loads(out)["job"] is None and next_of(out) == "report"


def test_pr_polling_reads_only_the_matching_local_job(jobs, monkeypatch, capsys):
    make_job(jobs, "archived", phase="merged", pr=6)
    make_job(jobs, "different", phase="pr-open", pr=7, repo="swe-factory")
    make_job(jobs, "j", phase="pr-open", pr=7, hold="owner")
    checks_pr(monkeypatch, ROLLUPS["green"], head="factory/j")
    reads = []
    monkeypatch.setattr(F, "read_local", lambda job: reads.append(job) or {})
    code, out, _ = run(monkeypatch, capsys, "--read-only", "checks", "7", "--json")
    assert code == 0 and json.loads(out)["job"] == "j"
    assert reads == []
    code, out, _ = run(monkeypatch, capsys, "evidence", "7")
    assert code == 1 and "on hold" in out
    assert reads == ["j"]
    assert json.loads((F.FACTORY / "factory-targets.json").read_text())["prs"] == ["6", "7"]


def test_checks_errors_and_repo(jobs, monkeypatch, capsys):
    calls = []
    checks_pr(monkeypatch, ROLLUPS["green"], repo="goodwiins/swe-factory", calls=calls)
    code, out, _ = run(monkeypatch, capsys, "checks", "7", "--repo", "swe-factory")
    assert code == 0 and next_of(out) == "continue"
    assert calls[-1][:5] == ("pr", "view", "7", "--repo", "goodwiins/swe-factory")
    F.use_repo("nous")
    code, out, _ = run(monkeypatch, capsys, "--repo", "swe-factory", "checks", "7")
    assert code == 0 and calls[-1][4] == "goodwiins/swe-factory"
    F.use_repo("nous")
    for argv in (["checks", "x7"], ["checks", "7", "--repo"], ["checks", "7", "extra"]):
        code, out, err = run(monkeypatch, capsys, *argv)
        assert code == 2 and "usage: checks <pr-number>" in err and next_of(out) == "fix_input", argv
    monkeypatch.setattr(F, "gh", gh_answer(None, code=1))
    code, out, err = run(monkeypatch, capsys, "checks", "7")
    assert code == 5 and "could not read PR #7" in err and next_of(out) == "retry_next_tick"
    # A factory PR with Linear down: its job cannot be read; hold this PR.
    checks_pr(monkeypatch, ROLLUPS["green"], head="factory/j")
    F.STORE.offline = True
    code, out, _ = run(monkeypatch, capsys, "checks", "7")
    assert code == 4 and next_of(out) == "retry_next_tick"
