"""GOO-827: the owner's steps on an escalated job. `F resolve` runs them in
the one safe order behind one authentication (waive, the `Owner:` answer,
`F answers`, `F reopen --to approve`, the label off); a reopen refuses the
wrong manual orders it can see, naming `F resolve`; the owner's lens
waiver (`F set <job> waive:<lens>=<head>`) is head- and round-bound and
counts in approval_problems, F push and F evidence; `F set lenses:<N>`
keeps a lens that wrote its verdict; `## Waived` goes into pr-body.md and
decision.md and passes the privacy scan. Synthetic values only.
"""
from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from test_factory import (F, recorded_note, LINEAR_ME, FakeLinear, as_owner, call, evidence_job,  # noqa: F401
                          jobs, make_job, recording_run)

H = "c" * 40          # the job's head, on the PR too
OTHER = "d" * 40      # another head
ASKED = "2026-12-01T10:00:00+00:00"
ESCALATED = "factory-escalated"
RESOLVE = ["--waive", "pr_review", "--to", "approve"]


class ResolveLinear(FakeLinear):
    """FakeLinear with the issue's comments and an ordered log of what each
    write, post and label call did."""

    def __init__(self):
        super().__init__()
        self.notes: dict = {}
        self.posted: list = []
        self.events: list = []

    def comments(self, linear):
        self._check("comments")
        return [dict(c) for c in self.notes.get(linear, [])]

    def post_comment(self, linear, body, cid=None, marker=None):
        self._check("post_comment")
        self.posted.append(body)
        self.notes.setdefault(linear, []).append(
            {"body": body, "user": LINEAR_ME,
             "createdAt": F.dt.datetime.now(F.dt.timezone.utc).isoformat()})
        self.events.append("comment")
        return f"c{len(self.posted)}"

    def remove_label(self, linear, name):
        had = super().remove_label(linear, name)
        self.events.append("label")
        return had

    def write(self, doc):
        before = self.docs.get(doc["id"]) or {}
        super().write(doc)
        if doc.get("phase") == "approve" and before.get("phase") != "approve":
            self.events.append("reopen")
        elif doc.get("answered") != before.get("answered"):
            self.events.append("answers")
        elif (doc.get("waived") != before.get("waived")
              or doc.get("pr_review") != before.get("pr_review")):
            self.events.append("waive")
        else:
            self.events.append("write")


@pytest.fixture
def esc(jobs, monkeypatch):
    """Job j, escalated POLICY at the round cap on head H: code and security
    passed on H, a Claude Code review asked for changes on H, the issue
    carries factory-escalated."""
    store = ResolveLinear()
    monkeypatch.setattr(F, "STORE", store)
    monkeypatch.setattr(F, "head", lambda d: H)
    monkeypatch.setattr(F, "local_rework_tip", lambda d: F.head(d), raising=False)
    monkeypatch.setattr(F, "pr_head", lambda d: H)
    monkeypatch.setattr(F, "gh", lambda *a, **k: subprocess.CompletedProcess(a, 0, '{"comments": []}', ""))
    make_job(jobs, "j", phase="escalated", kind="POLICY", round=3, max_rounds=3, pr=5,
             pushed_head=H, escalated_at=ASKED, escalated_stage="review",
             lenses_round={"3": ["code", "security"]}, pr_review_changes=H)
    folder = jobs / "j" / "round-3"
    folder.mkdir()
    for lens in ("code", "security"):
        (folder / f"review-{lens}.md").write_text(f"VERDICT: PASS\nHEAD: {H}\nBASE: {'b' * 40}\n")
    (jobs / "j" / "decision.md").write_text(
        f"ESCALATE\nKIND: POLICY\nHEAD: {H}\n\n## Why\nThe review asks for a rename.\n\n"
        "## For the human\nShip the head as it is?\n")
    F.save(F.load("j"))   # the home Mac projects the round's verdicts
    store.tags["GOO-1"] = [ESCALATED, "Feature"]
    store.events.clear()
    return store


def prompts(monkeypatch) -> list:
    """The owner at their terminal; each OS prompt is recorded (and passes)."""
    as_owner(monkeypatch)
    asked: list = []
    monkeypatch.setattr(F, "_owner_authenticate", lambda request: asked.append(request) or True)
    return asked


def snapshot(store, jobs: Path) -> tuple:
    """The shared state, the job folder (but job.json: its cache follows
    each read of the shared state), the posts and the labels."""
    files = {str(p.relative_to(jobs)): p.read_bytes() for p in jobs.rglob("*")
             if p.is_file() and p.name != "job.json"}
    return json.dumps(store.docs, sort_keys=True), files, list(store.posted), dict(store.tags)


def changes_on(jobs: Path, lens: str, rnd: int = 3, h: str = H) -> None:
    (jobs / "j" / f"round-{rnd}" / f"review-{lens}.md").write_text(
        f"VERDICT: CHANGES\nHEAD: {h}\nBASE: {'b' * 40}\n\n## Findings\n- rename `x` to `y`\n")
    F.save(F.load("j"))


def answers_note(jobs: Path) -> Path:
    note = jobs / "j" / "answers.md"
    note.write_text("## The factory asked\nShip it?\n\n## The owner answered\n"
                    "### Linear GOO-1, 2026-12-01T11:00:00.000Z\nOwner: ship it\n")
    return note


# ------------------------------------------------------------ F resolve --

def test_a_sessions_resolve_is_refused_and_changes_nothing(esc, jobs, monkeypatch, capsys):
    """Only the owner, at their own terminal, resolves: a session's run
    exits 1 before anything is read, written, posted or asked."""
    asked = prompts(monkeypatch)
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "loop-session")
    before = snapshot(esc, jobs)
    assert call(F.dispatch, ["resolve", "j", *RESOLVE]) == 1
    err = capsys.readouterr().err
    assert "owner's, from their own terminal" in err and "Nothing changed" in err
    assert snapshot(esc, jobs) == before and asked == [] and esc.events == []
    assert F.STORE.docs["j"]["phase"] == "escalated"


def test_the_owners_resolve_runs_the_steps_in_the_safe_order(esc, jobs, monkeypatch, capsys):
    """One prompt, then: the waiver, the `Owner:` answer, F answers, the
    reopen to approve, and the label off last, so no loop resumes the job
    in between."""
    asked = prompts(monkeypatch)
    assert call(F.dispatch, ["resolve", "j", *RESOLVE]) == 0
    out = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
    assert len(asked) == 1 and "waive pr_review on head " + H in asked[0]
    assert esc.events == ["waive", "comment", "answers", "reopen", "label"]
    assert out["phase"] == "approve" and out["waived"] == ["pr_review"]
    assert list(out["steps"]) == ["waive", "comment", "answers", "reopen", "label"]
    d = F.STORE.docs["j"]
    assert d["phase"] == "approve" and d["pr_review"] == f"waived:{H}"
    assert d["reopens"][-1]["from"] == "escalated" and d["reopens"][-1]["to"] == "approve"
    assert d["reopens"][-1]["answered"] is True   # the reopen took the owner's answer
    assert ESCALATED not in esc.tags["GOO-1"]
    assert len(esc.posted) == 1 and esc.posted[0].startswith(f"Owner: approve head {H[:9]}")
    assert "Owner: approve head" in (jobs / "j" / "answers-1.md").read_text()
    assert (jobs / "j" / "decision-1.md").exists() and not (jobs / "j" / "decision.md").exists()


def test_resolve_stops_at_a_failed_step_and_the_same_command_finishes_it(esc, jobs, monkeypatch,
                                                                          capsys):
    """Linear refuses the comment: the run stops (exit 4) with the waiver
    saved and the label still on, says what was done, and the same command
    then finishes without posting or waiving twice."""
    asked = prompts(monkeypatch)
    esc.failing.add("post_comment")
    assert call(F.dispatch, ["resolve", "j", *RESOLVE]) == 4
    err = capsys.readouterr().err
    assert "stopped at step `comment`" in err and "waive (done)" in err
    assert "still escalated" in err and "run the same F resolve again" in err
    d = F.STORE.docs["j"]
    assert d["phase"] == "escalated" and d["pr_review"] == f"waived:{H}"
    assert ESCALATED in esc.tags["GOO-1"] and esc.posted == []
    esc.failing.clear()
    esc.events.clear()
    assert call(F.dispatch, ["resolve", "j", *RESOLVE]) == 0
    out = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
    assert out["steps"]["waive"] == "already" and out["steps"]["comment"] == "done"
    assert esc.events == ["comment", "answers", "reopen", "label"]
    assert len(esc.posted) == 1 and F.STORE.docs["j"]["phase"] == "approve"
    assert len(asked) == 2   # one prompt per run


def test_resolve_after_its_reopen_only_takes_the_label_off(esc, jobs, monkeypatch, capsys):
    """Linear refuses the label: the job is in approve, the label still on.
    The same command only takes the label off: no second reopen, comment
    or waiver."""
    prompts(monkeypatch)
    esc.failing.add("remove_label")
    assert call(F.dispatch, ["resolve", "j", *RESOLVE]) == 4
    assert "only the label is left" in capsys.readouterr().err
    assert F.STORE.docs["j"]["phase"] == "approve" and ESCALATED in esc.tags["GOO-1"]
    esc.failing.clear()
    esc.events.clear()
    assert call(F.dispatch, ["resolve", "j", *RESOLVE]) == 0
    out = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
    assert out["steps"]["label"] == "done" and out["steps"]["reopen"] == "already"
    assert esc.events == ["label"] and len(esc.posted) == 1
    assert len(F.STORE.docs["j"]["reopens"]) == 1 and ESCALATED not in esc.tags["GOO-1"]


def chat_record(monkeypatch) -> None:
    """An accepted owner answer from chat on this Mac, not posted yet (the
    records file itself is test_owner_chat's): F answers posts it."""
    rec = {"used": None, "file": "f", "line": 1, "t": F.time.time(), "key": "a" * 64,
           "ident": "id1", "entry": "e1", "rec": {"source": "prompt", "text": "ship it"}}
    monkeypatch.setattr(F, "chat_answers",
                        lambda d, asked, others=None, *, records=None: {"accepted": [dict(rec)], "rejected": []})
    monkeypatch.setattr(F, "chat_mark", lambda ident, entry: None)


def test_resolve_keeps_the_label_while_it_posts_an_answer_from_chat(esc, jobs, monkeypatch,
                                                                     capsys):
    """M1 (review of #99): an owner answer from chat waits to be posted. F
    answers (step 3) posts it, and the label still comes off last, after
    the reopen: never between the steps."""
    prompts(monkeypatch)
    chat_record(monkeypatch)
    assert call(F.dispatch, ["resolve", "j", *RESOLVE]) == 0
    assert esc.events == ["waive", "comment", "comment", "answers", "reopen", "label"]
    assert len(esc.posted) == 2 and esc.posted[1].startswith("Owner: ship it")
    assert F.STORE.docs["j"]["phase"] == "approve" and ESCALATED not in esc.tags["GOO-1"]


def test_a_resolve_stopped_at_its_reopen_keeps_the_label_and_its_waivers(esc, jobs, monkeypatch,
                                                                         capsys):
    """M1 (review of #99): the reopen hits a concurrent write (exit 5) after
    F answers posted an answer from chat. The label stays on, the message
    says so, and a session's bare reopen (the next build round, which drops
    the screenshots waiver) is refused; the same F resolve finishes it."""
    prompts(monkeypatch)
    chat_record(monkeypatch)
    F.STORE.docs["j"]["pr_review_changes"] = None
    real_sync = F.sync_worktree

    def raced(d):
        F.STORE.docs["j"]["rev"] = F.STORE.docs["j"].get("rev", 0) + 1   # another writer
        monkeypatch.setattr(F, "sync_worktree", real_sync)
        return real_sync(d)

    monkeypatch.setattr(F, "sync_worktree", raced)
    argv = ["--waive", "screenshots", "--to", "approve"]
    assert call(F.dispatch, ["resolve", "j", *argv]) == 5
    err = capsys.readouterr().err
    assert "stopped at step `reopen`" in err and f"keeps {ESCALATED}" in err
    d = F.STORE.docs["j"]
    assert d["phase"] == "escalated" and d["screenshots"] == f"waived:{H}"
    assert ESCALATED in esc.tags["GOO-1"] and "label" not in esc.events
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "loop-session")
    assert call(F.dispatch, ["reopen", "j", "--note", str(jobs / "j" / "answers.md")]) == 1
    err = capsys.readouterr().err
    assert "stopped part way" in err and "F set j screenshots=null" in err
    assert F.STORE.docs["j"]["phase"] == "escalated" and F.STORE.docs["j"]["round"] == 3
    monkeypatch.delenv("CLAUDE_CODE_SESSION_ID")
    assert call(F.dispatch, ["resolve", "j", *argv]) == 0
    d = F.STORE.docs["j"]
    assert d["phase"] == "approve" and d["screenshots"] == f"waived:{H}"
    assert ESCALATED not in esc.tags["GOO-1"] and len(esc.posted) == 2


def test_the_label_off_message_follows_linear(esc, jobs, monkeypatch):
    """M1 (review of #99): a stopped F resolve says what Linear has: the
    label on, off (with the command that puts it back), or unknown."""
    d = F.load("j")
    assert f"keeps {ESCALATED}" in F.resolve_left(d, "reopen")
    esc.tags["GOO-1"] = ["Feature"]
    assert f"{ESCALATED} is off" in F.resolve_left(d, "reopen")
    assert "F escalate j POLICY" in F.resolve_left(d, "reopen")
    # Round 2 of #99: stopped before the waiver was saved, so nothing holds
    # the reopen, and the message does not say it refuses.
    assert "refuses" not in F.resolve_left(d, "waive")
    assert "no saved waiver" in F.resolve_left(d, "waive")
    esc.docs["j"]["pr_review"] = f"waived:{H}"
    assert "refuses until this F resolve finishes" in F.resolve_left(d, "reopen")
    del esc.docs["j"]["pr_review"]
    esc.failing.add("issue_labels")
    assert "did not say" in F.resolve_left(d, "reopen")
    assert "only the label is left" in F.resolve_left(d, "label")


def test_a_second_escalation_of_the_same_head_gets_its_own_answer(esc, jobs, monkeypatch, capsys):
    """L1 (review of #99): the job escalates again on the same head after
    an F resolve. The owner's second F resolve posts a new answer (the old
    one predates the question) and, stopped at the label, finishes on a
    rerun."""
    prompts(monkeypatch)
    assert call(F.dispatch, ["resolve", "j", *RESOLVE]) == 0
    esc.notes["GOO-1"][0]["createdAt"] = "2026-12-01T11:00:00+00:00"
    F.STORE.docs["j"].update(phase="escalated", escalated_at="2026-12-05T10:00:00+00:00",
                             escalated_stage="approve")
    (jobs / "j" / "decision.md").write_text(
        f"ESCALATE\nKIND: POLICY\nHEAD: {H}\n\n## Why\nThe approver asks again.\n\n"
        "## For the human\nShip the head as it is, again?\n")
    esc.tags["GOO-1"] = [ESCALATED, "Feature"]
    esc.failing.add("remove_label")
    capsys.readouterr()
    assert call(F.dispatch, ["resolve", "j", *RESOLVE]) == 4
    assert "only the label is left" in capsys.readouterr().err
    assert len(esc.posted) == 2 and F.STORE.docs["j"]["phase"] == "approve"
    esc.failing.clear()
    assert call(F.dispatch, ["resolve", "j", *RESOLVE]) == 0
    assert ESCALATED not in esc.tags["GOO-1"] and len(F.STORE.docs["j"]["reopens"]) == 2
    second = (jobs / "j" / "answers-2.md").read_text()
    assert second.count("Owner: approve head") == 1 and "again?" in second


def test_another_note_after_a_stopped_resolve_is_posted(esc, jobs, monkeypatch, capsys):
    """L1 (review of #99): F resolve stopped after its comment; the owner
    runs it again with another --note. That note is the answer, so it is
    posted too."""
    prompts(monkeypatch)
    real_answers = F.cmd_answers

    def down(job, posted=None):
        monkeypatch.setattr(F, "cmd_answers", real_answers)
        F.die("Linear unreachable: test offline", 4)

    monkeypatch.setattr(F, "cmd_answers", down)
    first, second = jobs / "first.md", jobs / "second.md"
    first.write_text("Ship it; the rename can wait.\n")
    second.write_text("Ship it; file the rename as its own issue.\n")
    assert call(F.dispatch, ["resolve", "j", *RESOLVE, "--note", str(first)]) == 4
    assert len(esc.posted) == 1
    assert call(F.dispatch, ["resolve", "j", *RESOLVE, "--note", str(second)]) == 0
    assert len(esc.posted) == 2 and "its own issue" in esc.posted[1]
    assert "its own issue" in (jobs / "j" / "answers-1.md").read_text()
    assert F.STORE.docs["j"]["resolve"]["note_sha"] == F.hashlib.sha256(
        second.read_text().strip().encode()).hexdigest()


REFUSALS = {"pr moved": "someone pushed", "lens changes": "waive it too (--waive security)",
            "no pr_review waiver": "add --waive pr_review",
            "sensitive": "needs your decision in writing", "spec stage": "before anything was built",
            "rework": "F resolve only ships the head as it is",
            "verify lens": "F resolve does not waive it",
            "not escalated": "F resolve acts on an escalated job",
            "no review": "has no recorded review"}


@pytest.mark.parametrize("case", list(REFUSALS))
def test_resolve_refuses_before_any_change(esc, jobs, monkeypatch, capsys, case):
    """Every check runs before the prompt: a refusal says why, changes
    nothing and asks nothing."""
    asked = prompts(monkeypatch)
    argv = list(RESOLVE)
    if case == "pr moved":
        monkeypatch.setattr(F, "pr_head", lambda d: OTHER)
    elif case == "lens changes":
        changes_on(jobs, "security")
    elif case == "no pr_review waiver":
        argv = ["--waive", "screenshots", "--to", "approve"]
    elif case == "sensitive":
        F.STORE.docs["j"]["kind"] = "SENSITIVE"
    elif case == "spec stage":
        F.STORE.docs["j"].update(escalated_stage="spec")
    elif case == "rework":
        argv = ["--waive", "pr_review", "--to", "build"]
    elif case == "verify lens":
        F.STORE.docs["j"]["lenses_round"] = {"3": ["code", "security", "verify"]}
    elif case == "not escalated":
        F.STORE.docs["j"]["phase"] = "pr-open"
    elif case == "no review":   # L2 (review of #99): round 3 recorded no lens
        F.STORE.docs["j"].update(lenses_round={"2": ["code", "security"]}, escalated_stage="build")
    esc.events.clear()
    before = snapshot(esc, jobs)
    code = call(F.dispatch, ["resolve", "j", *argv])
    err = capsys.readouterr().err
    assert code in (1, 2) and REFUSALS[case] in err, err
    assert snapshot(esc, jobs) == before and asked == [] and esc.events == []


def test_resolve_waives_a_lens_and_the_approve_takes_it(esc, jobs, monkeypatch, capsys):
    """--waive security: the CHANGES of round 3 on H is waived on H; once
    the approver's decision carries `## Waived`, nothing stops the push."""
    prompts(monkeypatch)
    changes_on(jobs, "security")
    esc.events.clear()
    assert call(F.dispatch, ["resolve", "j", "--waive", "security,pr_review", "--to", "approve"]) == 0
    d = F.load("j")
    w = d["waived"]["security"]
    assert (w["head"], w["round"], w["by"]) == (H, "3", "owner")
    assert esc.events == ["waive", "comment", "answers", "reopen", "label"]
    monkeypatch.setattr(F, "changed_files", lambda d, **k: ["backend/a.py"])
    dec = jobs / "j" / "decision.md"
    dec.write_text(f"APPROVE\nHEAD: {H}\n\n## Why\nThe owner shipped it.\n")
    assert any("`## Waived`" in p and "security" in p for p in F.approval_problems(d))
    dec.write_text(f"APPROVE\nHEAD: {H}\n\n## Waived\n- security, head {H[:7]}: rename `x`\n")
    assert F.approval_problems(d) == []


# ------------------------------------------------- the wrong manual orders --

def test_a_reopen_that_drops_the_owners_waiver_is_refused_naming_resolve(esc, jobs, monkeypatch,
                                                                         capsys):
    """The owner waived the review and took the label off first: the loop's
    own reopen (no --to: the next build round) would drop the waiver and
    escalate again at the cap. It is refused and names F resolve."""
    prompts(monkeypatch)
    assert call(F.cmd_set, "j", ["pr_review=waived"]) == 0
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "loop-session")
    note = answers_note(jobs)
    assert call(F.dispatch, ["reopen", "j", "--note", str(note)]) == 1
    err = capsys.readouterr().err
    assert "F resolve j --waive pr_review --to approve" in err
    d = F.STORE.docs["j"]
    assert d["phase"] == "escalated" and d["pr_review"] == f"waived:{H}" and d["round"] == 3


def test_a_rework_answer_still_drops_a_waiver_that_answers_no_changes(esc, jobs, monkeypatch):
    """A screenshots waiver answers no CHANGES: the owner's rework answer
    reopens the job to build as before, and the waiver lapses with the head."""
    F.STORE.docs["j"].update(screenshots=f"waived:{H}", pr_review_changes=None)
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "loop-session")
    recorded_note("j", answers_note(jobs))
    assert call(F.dispatch, ["reopen", "j", "--note", str(answers_note(jobs))]) == 0
    d = F.STORE.docs["j"]
    assert d["phase"] == "build" and d["round"] == 4 and not d.get("screenshots")


def test_an_approve_before_the_waiver_is_refused_naming_resolve(esc, jobs, monkeypatch, capsys):
    """A reopen --to approve while a CHANGES on the head stands that nothing
    waives would come back (the review loop reopens it, or F push refuses):
    it is refused and names F resolve, for a review's and a lens's CHANGES."""
    note = answers_note(jobs)
    assert call(F.dispatch, ["reopen", "j", "--to", "approve", "--note", str(note)]) == 1
    assert "F resolve j --waive pr_review --to approve" in capsys.readouterr().err
    F.STORE.docs["j"]["pr_review"] = f"waived:{H}"
    changes_on(jobs, "security")
    assert call(F.dispatch, ["reopen", "j", "--to", "approve", "--note", str(note)]) == 1
    assert "F resolve j --waive security --to approve" in capsys.readouterr().err
    assert F.STORE.docs["j"]["phase"] == "escalated"


# ------------------------------------------------------- the lens waiver --

def test_a_lens_waiver_counts_only_on_its_head_and_round(esc, jobs, monkeypatch):
    """A waiver of another head, another round or not the owner's does not
    count; F set names only the job's head."""
    changes_on(jobs, "security")
    monkeypatch.setattr(F, "changed_files", lambda d, **k: ["backend/a.py"])
    (jobs / "j" / "decision.md").write_text(
        f"APPROVE\nHEAD: {H}\n\n## Waived\n- security, head {H[:7]}: rename `x`\n")
    not_pass = "security review is not PASS on head " + H[:9]
    for w in ({"head": OTHER, "round": "3", "by": "owner"}, {"head": H, "round": "2", "by": "owner"},
              {"head": H, "round": "3", "by": "session"}):
        F.STORE.docs["j"]["waived"] = {"security": w}
        assert not_pass in F.approval_problems(F.load("j")), w
    prompts(monkeypatch)
    F.STORE.docs["j"].pop("waived")
    assert call(F.cmd_set, "j", [f"waive:security={OTHER[:7]}"]) == 1
    assert not F.STORE.docs["j"].get("waived")
    assert call(F.cmd_set, "j", [f"waive:security={H[:7]}"]) == 0
    assert F.STORE.docs["j"]["waived"]["security"]["head"] == H
    assert not_pass not in F.approval_problems(F.load("j"))


def test_a_session_cannot_waive_a_lens(esc, jobs, monkeypatch, capsys):
    """The owner's waive:<lens> is stored head-bound; a session's is refused
    (exit 1), and the stored fields are the helper's (exit 2)."""
    changes_on(jobs, "security")
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "loop-session")
    before = json.dumps(F.STORE.docs, sort_keys=True)
    assert call(F.cmd_set, "j", [f"waive:security={H[:7]}"]) == 1
    assert "only the owner waives a lens verdict" in capsys.readouterr().err
    assert call(F.cmd_set, "j", ['waived={"security": 1}']) == 2
    assert call(F.cmd_set, "j", ["resolve=x"]) == 2
    assert json.dumps(F.STORE.docs, sort_keys=True) == before
    prompts(monkeypatch)
    assert call(F.cmd_set, "j", [f"waive:security={H[:7]}"]) == 0
    w = F.STORE.docs["j"]["waived"]["security"]
    assert (w["head"], w["round"], w["by"]) == (H, "3", "owner")


def test_lenses_keeps_a_lens_that_wrote_its_verdict(jobs, monkeypatch, capsys):
    """`F set lenses:<N>` dropped a lens after it wrote CHANGES, and the
    round read as passed. It refuses (exit 2, use the waiver) for a review
    file on this Mac and for a verdict the home Mac recorded."""
    make_job(jobs, "r", phase="review", round=2, lenses_round={"2": ["code", "security", "xmodel"]})
    rnd = jobs / "r" / "round-2"
    rnd.mkdir()
    assert call(F.cmd_set, "r", ["lenses:2=code,security"]) == 0   # no verdict yet
    F.STORE.docs["r"]["lenses_round"] = {"2": ["code", "security", "xmodel"]}
    (rnd / "review-xmodel.md").write_text(f"VERDICT: CHANGES\nHEAD: {H}\n")
    assert call(F.cmd_set, "r", ["lenses:2=code,security"]) == 2
    err = capsys.readouterr().err
    assert "drops xmodel" in err and "use the waiver" in err.lower()
    assert F.STORE.docs["r"]["lenses_round"]["2"] == ["code", "security", "xmodel"]
    (rnd / "review-xmodel.md").unlink()
    F.STORE.docs["r"]["verdicts"] = {"2": {"xmodel": {"verdict": "CHANGES", "head": H}}}
    assert call(F.cmd_set, "r", ["lenses:2=code,security"]) == 2
    assert call(F.cmd_set, "r", ["lenses:2=code,security,xmodel,ui"]) == 0   # adding stays open


def test_evidence_and_push_accept_a_lens_waived_on_the_current_head(jobs, monkeypatch, capsys):
    """The security lens asked for changes on the PR head; the owner waived
    it there: F evidence says OK and names the waiver, and F push pushes a
    head whose decision carries `## Waived`."""
    evidence_job(jobs, monkeypatch, H)
    (jobs / "j" / "round-1" / "review-security.md").write_text(f"VERDICT: CHANGES\nHEAD: {H}\n")
    F.save(F.load("j"))
    F.STORE.docs["j"]["pr_review"] = H
    assert call(F.cmd_evidence, "7") == 1
    assert "security review does not PASS" in capsys.readouterr().out
    prompts(monkeypatch)
    monkeypatch.setattr(F, "head", lambda d: H)
    monkeypatch.setattr(F, "pr_head", lambda d: H)
    assert call(F.cmd_set, "j", [f"waive:security={H}"]) == 0
    capsys.readouterr()
    assert call(F.cmd_evidence, "7") == 0
    assert f"waived=security@{H[:7]}" in capsys.readouterr().out
    F.STORE.docs["j"]["waived"]["security"]["head"] = OTHER   # another head's waiver
    assert call(F.cmd_evidence, "7") == 1
    # F push on an approved head with the same waiver.
    make_job(jobs, "p", phase="approve", round=1, lenses_round={"1": ["code", "security"]},
             waived={"security": {"head": H, "round": "1", "at": "t", "by": "owner"}})
    pushed = []
    monkeypatch.setattr(F, "changed_files", lambda d, **k: ["backend/x.py"])
    monkeypatch.setattr(F, "remote_head", lambda d: None)
    monkeypatch.setattr(F, "cmd_preflight", lambda job, **k: None)
    monkeypatch.setattr(F.subprocess, "run", recording_run(pushed))
    (jobs / "p" / "round-1").mkdir()
    (jobs / "p" / "round-1" / "review-code.md").write_text(f"VERDICT: PASS\nHEAD: {H}\nBASE: b\n")
    (jobs / "p" / "round-1" / "review-security.md").write_text(f"VERDICT: CHANGES\nHEAD: {H}\nBASE: b\n")
    (jobs / "p" / "decision.md").write_text(f"APPROVE\nHEAD: {H}\n")
    assert call(F.cmd_push, "p") == 1 and not pushed   # the decision lacks `## Waived`
    (jobs / "p" / "decision.md").write_text(
        f"APPROVE\nHEAD: {H}\n\n## Waived\n- security, head {H[:7]}: rename `x` (owner)\n")
    assert call(F.cmd_push, "p") == 0 and len(pushed) == 1
    assert F.load("p")["phase"] == "pushed"


def test_stats_and_evidence_show_the_waiver(esc, jobs, monkeypatch, capsys):
    """F stats lists the owner's waivers on record: each lens waiver with
    its head and round, and each head-bound pr_review/screenshots/verify_ok
    waiver."""
    changes_on(jobs, "security")
    prompts(monkeypatch)
    assert call(F.cmd_set, "j", [f"waive:security={H[:7]}", "pr_review=waived"]) == 0
    capsys.readouterr()
    assert call(F.cmd_stats) == 0
    w = json.loads(capsys.readouterr().out)["waived"]
    assert w["count"] == 2 and w["by"] == {"pr_review": 1, "security": 1}
    assert {"job": "j", "what": "security", "head": H[:9], "round": "3"} == {
        k: v for k, v in w["rows"][1].items() if k != "at"}
    assert w["rows"][0] == {"job": "j", "what": "pr_review", "head": H[:9]}


# ------------------------------------------------ `## Waived` in the PR --

def test_the_waived_section_passes_the_privacy_scan_and_reaches_the_pr(esc, jobs, monkeypatch,
                                                                       capsys):
    """pr-body.md must carry `## Waived` for each lens waived on the head;
    the privacy scan passes it, and the PR gets it as written."""
    changes_on(jobs, "security")
    F.STORE.docs["j"].update(phase="pr-open", waived={"security": {
        "head": H, "round": "3", "at": "t", "by": "owner"}})
    d = F.load("j")
    body = jobs / "j" / "pr-body.md"
    body.write_text("## Summary\nRenames the helper.\n\n## Provenance\nBuilt by the factory.\n")
    _, bad = F.checked_pr_body("j", d)
    assert any("`## Waived`" in b and "security" in b for b in bad)
    waived = (f"## Waived\n\n- Lens: security, round 3, head {H[:7]}\n"
              "- Finding: \"rename `x` to `y` for clarity\"\n- Waived by the owner (F resolve).\n")
    body.write_text("## Summary\nRenames the helper.\n\n" + waived
                    + "\n## Provenance\nBuilt by the factory.\n")
    text, bad = F.checked_pr_body("j", d)
    assert bad == [] and waived in text
    sent = {}
    monkeypatch.setattr(F, "pr_view_checked", lambda d, pr, fields=(): {})
    monkeypatch.setattr(F, "gh_pr", lambda *a, **k: sent.update(args=a, input=k.get("input"))
                        or subprocess.CompletedProcess(a, 0, "", ""))
    assert call(F.cmd_pr_edit, "j", []) == 0
    assert waived in sent["input"]
