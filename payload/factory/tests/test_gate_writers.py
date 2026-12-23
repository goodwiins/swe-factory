"""GOO-880: F push and F evidence take an approval or a lens review only from
its own writer, as the PostToolUse hook noted it (lib/gate_integrity.py),
once this Mac's writers mode is on. In shadow a record without its writer is
reported and passes. GOO-906: no writers.mode is on from
WRITERS_DEFAULT_SINCE, and a PR review PASS counts only from the
factory-pr-reviewer. The jobs fixture writes `shadow`; a test of the default
removes it."""

import datetime as dt
import hashlib
import json
import os
import shutil
import subprocess
from io import StringIO

import pytest
from test_factory import F, as_owner, call, evidence_job, jobs, make_job  # noqa: F401
from test_owner_chat import BIN, G, file_payload, g6, ghome, settings  # noqa: F401

H = "c" * 40
B = "b" * 40
SID = "session-1"


def note(jobs, rel, agent_type, session=SID, jid="j"):
    """The PostToolUse hook's note for a Write of `rel` by `agent_type`."""
    data = {"tool_name": "Write", "session_id": session, "agent_id": "a1",
            "tool_input": {"file_path": str(jobs / jid / rel), "content": "x"}}
    if agent_type:
        data["agent_type"] = agent_type
    assert F.gate_lib().record(data, jobs.parent)


def mode(jobs, text):
    (jobs.parent / "writers.mode").write_text(text + "\n")


def push_job(jobs, monkeypatch, created="2026-12-07T10:00:00", decision=f"APPROVE\nHEAD: {H}\n"):
    make_job(jobs, "j", phase="approve", round=1, lenses_round={"1": ["code", "security"]},
             created=created, sessions=[{"session": SID, "host": "mini"}])
    (jobs / "j" / "round-1").mkdir()
    for lens in ("code", "security"):
        (jobs / "j" / "round-1" / f"review-{lens}.md").write_text(
            f"VERDICT: PASS\nHEAD: {H}\nBASE: {B}\n")
    (jobs / "j" / "decision.md").write_text(decision)
    monkeypatch.setattr(F, "head", lambda d: H)
    monkeypatch.setattr(F, "changed_files", lambda d, **k: ["backend/a.py"])


def writer_problems(d=None):
    return [p for p in F.approval_problems(d or F.load("j")) if "GOO-880" in p or "not the " in p]


def note_all(jobs):
    note(jobs, "decision.md", "factory-approver")
    note(jobs, "round-1/review-code.md", "swe-factory:factory-reviewer-code")
    note(jobs, "round-1/review-security.md", "factory-reviewer-security")


@pytest.mark.parametrize("result", ["FAIL", "NOT RUN", None])
def test_goo1150_missing_or_failed_review_stops_before_publication(jobs, monkeypatch, result):
    push_job(jobs, monkeypatch)
    review = jobs / "j/round-1/review-code.md"
    if result is None:
        review.unlink()
    else:
        review.write_text(f"VERDICT: CHANGES\nHEAD: {H}\nBASE: {B}\nRequired CI: {result}\n")
    monkeypatch.setattr(F, "remote_head", lambda d: pytest.fail("unexpected remote access"))
    assert any("code review is not PASS" in p for p in F.approval_problems(F.load("j")))
    assert call(F.cmd_push, "j") == 1


def test_shadow_reports_a_record_without_its_writer_and_lets_it_pass(jobs, monkeypatch, capsys):
    push_job(jobs, monkeypatch)
    capsys.readouterr()
    assert writer_problems() == []
    err = capsys.readouterr().err
    assert "GOO-880 shadow, not enforced: decision.md is not the factory-approver's" in err
    assert "round-1/review-code.md is not the factory-reviewer-code's" in err
    log = (jobs.parent / "logs" / "gate-writers.log").read_text()
    assert "mini j decision.md is not the factory-approver's" in log


def test_on_takes_each_record_only_from_its_writer(jobs, monkeypatch):
    mode(jobs, "on 2026-12-01")
    push_job(jobs, monkeypatch)
    probs = writer_problems()
    assert len(probs) == 3 and all("no usable signing key" in p for p in probs), probs
    F.gate_lib().gate_key(jobs.parent, create=True)
    probs = writer_problems()
    assert len(probs) == 3 and all("no writer was noted" in p for p in probs), probs
    note_all(jobs)
    assert writer_problems() == []
    # The builder (or the main session) rewrites the approval with Write.
    note(jobs, "decision.md", "factory-builder")
    (probs,) = writer_problems()
    assert "decision.md is not the factory-approver's: written by factory-builder" in probs
    note(jobs, "decision.md", None)
    assert "written by session" in writer_problems()[0]
    # The approver's own file, edited afterwards outside the tools.
    note(jobs, "decision.md", "factory-approver")
    assert writer_problems() == []
    (jobs / "j" / "decision.md").write_text(f"APPROVE\nHEAD: {H}\n\n")
    assert "changed after its noted write" in writer_problems()[0]


def test_on_spares_jobs_created_before_its_date(jobs, monkeypatch):
    mode(jobs, "on 2026-12-08")
    push_job(jobs, monkeypatch, created="2026-12-07T23:00:00")
    assert writer_problems() == []


def test_a_note_from_a_session_that_never_drove_the_job_does_not_count(jobs, monkeypatch):
    # A nested `claude --agent factory-approver` started from a Bash call.
    mode(jobs, "on 2026-12-01")
    push_job(jobs, monkeypatch)
    note_all(jobs)
    note(jobs, "decision.md", "factory-approver", session="nested")
    (probs,) = writer_problems()
    assert "session nested, which never drove this job" in probs


def test_an_escalation_needs_no_approver_note_unless_it_is_pushed(jobs, monkeypatch):
    mode(jobs, "on 2026-12-01")
    push_job(jobs, monkeypatch, decision=f"ESCALATE\nKIND: DEFECT\nHEAD: {H}\n")
    note(jobs, "round-1/review-code.md", "factory-reviewer-code")
    note(jobs, "round-1/review-security.md", "factory-reviewer-security")
    assert writer_problems() == []
    (jobs / "j" / "decision.md").write_text(f"ESCALATE\nKIND: POLICY\nHEAD: {H}\n")
    assert "decision.md is not the factory-approver's" in writer_problems()[0]


def test_the_pin_holds_when_the_mode_file_changes(jobs, monkeypatch):
    mode(jobs, "on 2026-12-01")
    push_job(jobs, monkeypatch)
    F.save(F.load("j"))  # the home Mac projects, and stores its decision
    assert stored() == "on"
    mode(jobs, "shadow")
    assert len(writer_problems()) == 3


def test_a_mode_file_that_cannot_be_read_is_on_for_every_job(jobs, monkeypatch):
    mode(jobs, "of")
    push_job(jobs, monkeypatch, created="2020-01-01T00:00:00")
    assert len(writer_problems()) == 3


def test_the_cross_model_review_is_the_helper_s(jobs, monkeypatch):
    mode(jobs, "on 2026-12-01")
    push_job(jobs, monkeypatch)
    F.STORE.docs["j"]["lenses_round"] = {"1": ["code", "security", "xmodel"]}
    (jobs / "j" / "round-1" / "review-xmodel.md").write_text(f"VERDICT: PASS\nHEAD: {H}\nBASE: {B}\n")
    note_all(jobs)
    note(jobs, "round-1/review-xmodel.md", "factory-reviewer-code")
    assert any("review-xmodel.md is not the helper's" in p for p in writer_problems())
    F.bind_record("j", "round-1/review-xmodel.md")
    assert F.record_writer(F.load("j"), "round-1/review-xmodel.md") == ("helper", "")


def test_evidence_needs_the_writers_the_home_mac_projected(jobs, monkeypatch, capsys):
    mode(jobs, "on 2026-12-01")
    evidence_job(jobs, monkeypatch, H)
    F.STORE.docs["j"].update(pr_review=H, created="2026-12-07T10:00:00", writers_pin=None,
                             writers_off=None, sessions=[{"session": SID, "host": "mini"}])
    monkeypatch.setattr(F, "ci_check", lambda *a: None)
    F.save(F.load("j"))
    capsys.readouterr()
    assert call(F.cmd_evidence, "7") == 1
    assert "EVIDENCE: NONE the approval is not the factory-approver's (its writer: none noted)" \
        in capsys.readouterr().out
    note(jobs, "decision.md", "factory-approver")
    F.save(F.load("j"))
    assert call(F.cmd_evidence, "7") == 1
    assert "the code review is not the factory-reviewer-code's" in capsys.readouterr().out
    note(jobs, "round-1/review-code.md", "factory-reviewer-code")
    note(jobs, "round-1/review-security.md", "factory-reviewer-security")
    F.save(F.load("j"))
    assert call(F.cmd_evidence, "7") == 0, capsys.readouterr().out
    # A record projected by an older helper (no writer) fails clearly.
    F.STORE.docs["j"]["decision"].pop("writer")
    assert call(F.cmd_evidence, "7") == 1
    assert "its writer: none noted" in capsys.readouterr().out


def test_evidence_in_shadow_passes_and_reports(jobs, monkeypatch, capsys):
    evidence_job(jobs, monkeypatch, H)
    F.STORE.docs["j"]["pr_review"] = H
    monkeypatch.setattr(F, "ci_check", lambda *a: None)
    capsys.readouterr()
    assert call(F.cmd_evidence, "7") == 0
    out = capsys.readouterr()
    assert "EVIDENCE: OK" in out.out and "GOO-880 shadow" in out.err


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def test_push_checks_the_writer_of_the_decision_it_judged(jobs, monkeypatch):
    # Review of #55, item 6: F push judged one read of decision.md and the
    # writer check hashed the file again, so an APPROVE swapped in for that
    # read and swapped back passed as the approver's.
    mode(jobs, "on 2026-12-01")
    push_job(jobs, monkeypatch, decision=f"ESCALATE\nKIND: DEFECT\nHEAD: {H}\n")
    note_all(jobs)
    judged = f"APPROVE\nHEAD: {H}\n"
    probs = [p for p in F.approval_problems(F.load("j"), H, judged, sha(judged.encode()))
             if "GOO-880" in p]
    assert len(probs) == 1 and "decision.md is not the factory-approver's: the file changed " \
        "after its noted write" in probs[0], probs


def test_push_checks_the_writer_of_the_review_it_judged(jobs, monkeypatch):
    # The same for a lens review: its header is read once, and its writer is
    # checked on those bytes, not on a later read.
    mode(jobs, "on 2026-12-01")
    push_job(jobs, monkeypatch)
    rev = jobs / "j" / "round-1" / "review-code.md"
    noted = f"VERDICT: CHANGES\nHEAD: {H}\nBASE: {B}\n"
    rev.write_text(noted)
    note_all(jobs)
    rev.write_text(f"VERDICT: PASS\nHEAD: {H}\nBASE: {B}\n")
    real = F._review_header_lines

    def read_then_swap_back(lines):
        out = real(lines)
        if out[0] == "VERDICT: PASS" and rev.read_text() != noted:
            rev.write_text(noted)
        return out

    monkeypatch.setattr(F, "_review_header_lines", read_then_swap_back)
    probs = writer_problems()
    assert any("round-1/review-code.md is not the factory-reviewer-code's: the file changed"
               in p for p in probs), probs


TYPOS = ["on", "ON 2026-12-15", "on 2026-12-15 # from the 15th", "on 2026-13-45", "of"]


@pytest.mark.parametrize("text", TYPOS)
def test_a_mode_typo_checks_every_job_and_pins_none(jobs, monkeypatch, text):
    # Review of #55, item 7: a typo read as "on 0000-00-00" and pinned every
    # job, old ones included; fixing the file did not release them.
    mode(jobs, text)
    push_job(jobs, monkeypatch, created="2020-01-01T00:00:00")
    probs = writer_problems()
    assert len(probs) == 3 and all("writers.mode cannot be read" in p for p in probs), probs
    F.save(F.load("j"))  # the home Mac projects
    assert stored() is None
    mode(jobs, "shadow")
    assert writer_problems() == []


def test_a_codex_job_is_told_why_it_cannot_push(jobs, monkeypatch):
    # Review of #55, item 10: a Codex session writes no notes, so under `on`
    # its jobs never push; the refusal says so.
    mode(jobs, "on 2026-12-01")
    push_job(jobs, monkeypatch)
    F.STORE.docs["j"]["sessions"] = [{"session": "codex-019a", "host": "mini"}]
    probs = writer_problems()
    assert len(probs) == 3 and all("a Codex session writes no notes" in p for p in probs), probs


@pytest.mark.parametrize("body", ['{"mac": "%s"}' % ("é" * 64), '{"a": ' * 5000 + "1" + "}" * 5000])
def test_a_malformed_note_never_crashes_push_or_save(jobs, monkeypatch, capsys, body):
    # Review of #55, item 5: a non-ASCII mac or a deeply nested note raised
    # in F push and every save() of the job, in shadow mode too.
    push_job(jobs, monkeypatch)
    note_all(jobs)
    F.gate_lib().binding_path("j", "decision.md", jobs.parent).write_text(body)
    capsys.readouterr()
    assert writer_problems() == []
    assert "decision.md is not the factory-approver's" in capsys.readouterr().err
    F.save(F.load("j"))
    assert F.STORE.docs["j"]["decision"]["writer"] is None
    assert F.record_writer(F.load("j"), "decision.md")[0] is None


# ---------------------------------------------------------------- GOO-906 --
# Codex Security finding acf_096db9759fc600cea75cce35bd282323: with no
# writers.mode, a record without its writer was only reported, so a main
# session could write the approval and the lens reviews for its own head, and
# `F pr-review` recorded a PASS with no check of who wrote it.



def new() -> str:
    """A job created on the default's date (WRITERS_DEFAULT_SINCE, the one
    place it is set): checked."""
    return F.WRITERS_DEFAULT_SINCE + "T00:00:00"


def old() -> str:
    """A job created the day before it: in flight, never checked by the
    default."""
    day = dt.date.fromisoformat(F.WRITERS_DEFAULT_SINCE) - dt.timedelta(days=1)
    return day.isoformat() + "T23:59:59"


def no_mode(jobs):
    (jobs.parent / "writers.mode").unlink(missing_ok=True)


def stored(jid="j"):
    """The job's stored decision: `on` (writers_pin), `off` (writers_off) or
    None."""
    doc = F.STORE.docs[jid]
    return "on" if doc.get("writers_pin") else "off" if doc.get("writers_off") else None


def note_by_session(jobs):
    """The main session (no agent type) writes the gate records itself."""
    for rel in ("decision.md", "round-1/review-code.md", "round-1/review-security.md"):
        note(jobs, rel, None)


def test_missing_mode_refuses_a_session_written_approval_at_push(jobs, monkeypatch):
    no_mode(jobs)
    push_job(jobs, monkeypatch, created=new())
    note_by_session(jobs)
    probs = writer_problems()
    assert sum("written by session" in p for p in probs) == 3, probs
    note_all(jobs)
    assert writer_problems() == []


def test_missing_mode_refuses_session_written_records_at_evidence(jobs, monkeypatch, capsys):
    no_mode(jobs)
    evidence_job(jobs, monkeypatch, H)
    F.STORE.docs["j"].update(pr_review=H, created=new(), writers_pin=None, writers_off=None,
                             sessions=[{"session": SID, "host": "mini"}])
    monkeypatch.setattr(F, "ci_check", lambda *a: None)
    for rel in ("decision.md", "round-1/review-code.md", "round-1/review-security.md"):
        note(jobs, rel, None)
    F.save(F.load("j"))
    capsys.readouterr()
    assert call(F.cmd_evidence, "7") == 1
    assert "the approval is not the factory-approver's (its writer: session)" in capsys.readouterr().out


def pr_review_job(jobs, monkeypatch, created=None, verdict="PASS"):
    make_job(jobs, "j", phase="pr-open", pr=9, created=created or new(),
             sessions=[{"session": SID, "host": "mini"}])
    monkeypatch.setattr(F, "gh", lambda *a, **k: subprocess.CompletedProcess(
        a, 0, json.dumps({"headRefOid": H}), ""))
    review = jobs / "j" / "pr-review.md"
    review.write_text(f"VERDICT: {verdict}\nHEAD: {H}\n\n## Findings\nNone.\n")
    return review


def test_missing_mode_refuses_a_pr_review_pass_without_its_reviewer(jobs, monkeypatch, capsys):
    no_mode(jobs)
    review = pr_review_job(jobs, monkeypatch)
    assert call(F.cmd_pr_review, "j") == 2  # no note
    note(jobs, "pr-review.md", None)  # the review loop's own session wrote it
    capsys.readouterr()
    assert call(F.cmd_pr_review, "j") == 2
    err = capsys.readouterr().err
    assert "pr-review.md is not the factory-pr-reviewer's: written by session" in err
    note(jobs, "pr-review.md", "factory-builder")
    assert call(F.cmd_pr_review, "j") == 2
    assert "pr_review" not in F.STORE.docs["j"]
    # The reviewer's own file, edited afterwards.
    note(jobs, "pr-review.md", "factory-pr-reviewer", session="review-loop")
    review.write_text(review.read_text() + "\n")
    assert call(F.cmd_pr_review, "j") == 2
    assert "changed after its noted write" in capsys.readouterr().err
    # The reviewer, run by the review loop on another Mac: its session never
    # drove the job, and that is how the review loop runs.
    note(jobs, "pr-review.md", "swe-factory:factory-pr-reviewer", session="other-mac-loop")
    assert call(F.cmd_pr_review, "j") == 0
    assert F.load("j")["pr_review"] == H


def test_missing_mode_spares_jobs_in_flight_before_its_date(jobs, monkeypatch, capsys):
    # Records written before the writer notes, or by a Codex session, keep
    # the shadow behavior on a job created before the default went on.
    no_mode(jobs)
    assert F.valid_date(F.WRITERS_DEFAULT_SINCE)
    assert F.writers_mode() == ("default", F.WRITERS_DEFAULT_SINCE)
    push_job(jobs, monkeypatch, created=old())
    capsys.readouterr()
    assert writer_problems() == []
    assert "GOO-880 shadow, not enforced: decision.md" in capsys.readouterr().err
    F.save(F.load("j"))  # the home Mac stores `off`; every Mac follows it
    assert stored() == "off"


def test_a_refusal_says_how_to_go_on(jobs, monkeypatch, capsys):
    no_mode(jobs)
    push_job(jobs, monkeypatch, created=new())
    probs = F.approval_problems(F.load("j"))
    way = probs[-1]
    assert way == ("to go on, run the reviews and the approval again through their agents in "
                   "Claude Code, each writing its own file with the Write tool; or only the owner, "
                   "from their own terminal, turns the check off for this job on every Mac: "
                   "`F set j writers_pin=off` (its home Mac is mini)"), way
    assert "shadow" not in way and "writers.mode" not in way  # never tells a session to write it
    assert sum(p == way for p in probs) == 1
    # F evidence prints one line: the first problem and the way on.
    evidence_job(jobs, monkeypatch, H)
    F.STORE.docs["j"].update(pr_review=H, created=new(), writers_pin=None, writers_off=None,
                             sessions=[{"session": SID, "host": "mini"}])
    monkeypatch.setattr(F, "ci_check", lambda *a: None)
    F.save(F.load("j"))  # the home Mac projects, and stores `on`
    capsys.readouterr()
    assert call(F.cmd_evidence, "7") == 1
    out = capsys.readouterr().out
    assert "EVIDENCE: NONE the approval is not the factory-approver's" in out
    assert "; to go on, run the reviews and the approval again" in out
    assert out.rstrip().endswith("`F set j writers_pin=off` (its home Mac is mini)"), out


def test_the_home_mac_s_decision_holds_and_only_the_owner_changes_it(jobs, monkeypatch, capsys):
    no_mode(jobs)
    push_job(jobs, monkeypatch, created=new())
    F.save(F.load("j"))  # the home Mac decides once, and stores it
    assert stored() == "on"
    mode(jobs, "shadow")  # a later mode change, on any Mac, does not release it
    assert len(writer_problems()) == 3
    F.save(F.load("j"))
    assert stored() == "on"
    from test_factory import as_owner
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", SID)
    for value in ("off", "null", "on"):
        assert call(F.cmd_set, "j", [f"writers_pin={value}"]) == 1
    assert stored() == "on"
    as_owner(monkeypatch)
    assert call(F.cmd_set, "j", ["writers_pin=null"]) == 2  # `on` or `off` only
    assert call(F.cmd_set, "j", ["writers_pin=off"]) == 0
    assert stored() == "off"
    capsys.readouterr()
    assert writer_problems() == []  # reported, and passes
    no_mode(jobs)  # the default again: the stored `off` holds
    F.save(F.load("j"))
    assert stored() == "off" and writer_problems() == []
    assert call(F.cmd_set, "j", ["writers_pin=on"]) == 0
    assert len(writer_problems()) == 3


def test_the_owner_s_release_holds_on_the_home_mac(jobs, monkeypatch, capsys):
    # Review of #88, item 1: a job homed on mbp, refused on mini. The owner
    # turns the check off; mbp, with no writers.mode, does not turn it back on.
    no_mode(jobs)
    push_job(jobs, monkeypatch, created=new())
    F.STORE.docs["j"]["home"] = "mbp"
    monkeypatch.setenv("FACTORY_HOST", "mbp")
    F.save(F.load("j"))
    assert stored() == "on"
    monkeypatch.setenv("FACTORY_HOST", "mini")
    probs = F.approval_problems(F.load("j"))
    assert probs[-1].endswith("`F set j writers_pin=off` (its home Mac is mbp)"), probs[-1]
    from test_factory import as_owner
    as_owner(monkeypatch)
    assert call(F.cmd_set, "j", ["writers_pin=off"]) == 0
    monkeypatch.setenv("FACTORY_HOST", "mbp")
    F.save(F.load("j"))
    assert stored() == "off"
    capsys.readouterr()
    assert writer_problems() == []


def test_a_job_its_home_mac_left_off_is_not_checked_on_the_other_mac(jobs, monkeypatch, capsys):
    # Review of #88, item 2: the owner wrote `shadow` on the Mac that runs
    # Codex jobs. The other Mac has no writers.mode, and gives the same answer.
    mode(jobs, "shadow")
    evidence_job(jobs, monkeypatch, H)
    F.STORE.docs["j"].update(pr_review=H, created=new(), writers_pin=None, writers_off=None,
                             sessions=[{"session": "codex-019a", "host": "mini"}])
    monkeypatch.setattr(F, "ci_check", lambda *a: None)
    F.save(F.load("j"))  # the home Mac, mini, decides from its `shadow`
    assert stored() == "off"
    no_mode(jobs)
    monkeypatch.setenv("FACTORY_HOST", "mbp")
    capsys.readouterr()
    assert call(F.cmd_evidence, "7") == 0, capsys.readouterr().out
    # With no decision stored yet, a Mac uses its own mode and the date.
    F.STORE.docs["j"].update(writers_pin=None, writers_off=None)
    assert call(F.cmd_evidence, "7") == 1
    assert "a Codex session writes no notes" in capsys.readouterr().out


def test_a_codex_job_is_refused_by_default_and_told_how_to_go_on(jobs, monkeypatch):
    no_mode(jobs)
    push_job(jobs, monkeypatch, created=new())
    F.STORE.docs["j"]["sessions"] = [{"session": "codex-019a", "host": "mini"}]
    probs = F.approval_problems(F.load("j"))
    assert len(writer_problems()) == 3
    assert all("a Codex session writes no notes" in p for p in writer_problems())
    assert "; or only the owner, from their own terminal, turns the check off" in probs[-1]


def test_a_pr_review_changes_needs_no_writer(jobs, monkeypatch):
    # The loop skips a head it asked changes on; a CHANGES from any writer
    # is recorded, as before.
    no_mode(jobs)
    pr_review_job(jobs, monkeypatch, verdict="CHANGES")
    assert call(F.cmd_pr_review, "j") == 1
    assert F.load("j")["pr_review_changes"] == H


def test_a_pr_review_pass_in_explicit_shadow_is_reported_and_recorded(jobs, monkeypatch, capsys):
    mode(jobs, "shadow")
    pr_review_job(jobs, monkeypatch)
    note(jobs, "pr-review.md", None)
    capsys.readouterr()
    assert call(F.cmd_pr_review, "j") == 0
    assert "GOO-880 shadow, not enforced: pr-review.md is not the factory-pr-reviewer's: " \
        "written by session" in capsys.readouterr().err
    assert F.load("j")["pr_review"] == H


def test_a_pr_review_pass_from_codex_is_refused_and_says_why(jobs, monkeypatch, capsys):
    no_mode(jobs)
    pr_review_job(jobs, monkeypatch)
    monkeypatch.setenv("CODEX_THREAD_ID", "019a0b1c-2d3e-4f50-8a6b-7c8d9e0f1a2b")
    capsys.readouterr()
    assert call(F.cmd_pr_review, "j") == 2
    err = capsys.readouterr().err
    assert "a Codex session writes no notes" in err
    assert "to go on, review the head again through the factory-pr-reviewer agent (the review " \
        "loop in Claude Code)" in err


# ------------------------------------------------ review of #88, items 3-7 --
WM = "~/.claude/factory/writers.mode"


@pytest.mark.parametrize("cmd", [
    f"echo shadow > {WM}",
    "printf 'shadow\\n' >| $HOME/.claude/factory/writers.mode",
    f"echo shadow | tee {WM}",
    f"rm -f {WM}",
    f"cp /tmp/m {WM}",
    f"mv /tmp/m {WM}",
    f"ln -sf /tmp/m {WM}",
    "cd ~/.claude/factory && echo shadow > writers.mode",
    "python3 -c \"open('/H/.claude/factory/writers.mode','w').write('shadow')\"",
    f"echo shadow > $(echo {WM})",
    "cat > ~/.claude/factory/writers.mode <<'EOF'\nshadow\nEOF",
])
def test_a_session_never_writes_the_writers_mode_from_bash(ghome, cmd):
    """Item 3: the mode file is in gh-guard's protected set, as the owner's
    chat records are; the refusal sends the change to the owner."""
    why = G.verdict(cmd.replace("/H/", str(ghome) + "/"), "/repo")
    assert why is not None, cmd
    assert why.hint == G.WRITERS_HINT, (cmd, why)
    assert "only the owner, from their own terminal, writes it" in why.hint


@pytest.mark.parametrize("cmd", [f"cat {WM}", f"ls -l {WM}", f"head -1 {WM}"])
def test_a_session_may_read_the_writers_mode_plainly(ghome, cmd):
    (ghome / ".claude" / "factory" / "writers.mode").write_text("shadow\n")
    assert G.verdict(cmd, "/repo") is None, cmd


@pytest.mark.parametrize("tool", ["Write", "Edit", "MultiEdit", "NotebookEdit"])
def test_a_session_never_writes_the_writers_mode_with_a_file_tool(ghome, monkeypatch, capsys,
                                                                    tool, tmp_path):
    target = ghome / ".claude" / "factory" / "writers.mode"
    link = tmp_path / "m"
    os.symlink(target, link)
    for path in (target, link, target):  # missing, a link to it, then there
        monkeypatch.setattr(G.sys, "stdin", StringIO(json.dumps(file_payload(tool, path))))
        assert G.main() == 0
        out = json.loads(capsys.readouterr().out)["hookSpecificOutput"]
        assert out["permissionDecision"] == "deny", path
        assert "only the owner, from their own terminal" in out["permissionDecisionReason"]
        target.write_text("shadow\n")
    monkeypatch.setattr(G.sys, "stdin", StringIO(json.dumps(
        file_payload(tool, ghome / ".claude" / "factory" / "jobs" / "j" / "build.md"))))
    assert G.main() == 0 and capsys.readouterr().out == ""


def test_a_writers_mode_edit_by_a_relative_or_second_name_gets_its_own_hint(ghome):
    """Review of #88 (3): a relative path with no cwd, and a hard link, of
    the mode file were refused with the owner-chat hint."""
    prot = G.Protected()
    why = G.file_path_verdict("writers.mode", "", prot)
    assert why is not None and why.hint == G.WRITERS_HINT
    assert G.file_path_verdict("x.jsonl", "", prot).hint == G.OWNER_CHAT_HINT
    target = ghome / ".claude" / "factory" / "writers.mode"
    target.write_text("shadow\n")
    second = ghome / "notes.txt"
    os.link(target, second)
    why = G.file_path_verdict(str(second), "/repo", G.Protected())
    assert why == "a file edit of a second name (hard link) of " + G.WRITERS_MODE, why
    assert why.hint == G.WRITERS_HINT


def test_the_file_tool_prefilter_runs_the_guard_for_the_writers_mode(g6):
    """As the harness runs it: the settings.json prefilter, then the guard."""
    (g6 / ".claude" / "factory" / "bin").mkdir(parents=True, exist_ok=True)
    shutil.copy(BIN / "gh-guard", g6 / ".claude" / "factory" / "bin" / "gh-guard")
    (entry,) = [h for e in settings()["hooks"]["PreToolUse"] if e.get("matcher", "").startswith(
        "Write") for h in e["hooks"]]
    data = {"session_id": "s", "transcript_path": "/x/.claude/projects/p/s.jsonl", "cwd": "/tmp",
            "hook_event_name": "PreToolUse", "tool_name": "Write",
            "tool_input": {"file_path": str(g6 / ".claude" / "factory" / "writers.mode"),
                           "content": "shadow\n"}}
    r = subprocess.run(["/bin/sh", "-c", entry["command"]], input=json.dumps(data), text=True,
                       capture_output=True, env={"HOME": str(g6), "PATH": "/usr/bin:/bin"})
    assert json.loads(r.stdout)["hookSpecificOutput"]["permissionDecision"] == "deny", r


def test_an_incomplete_pr_review_leaves_no_file():
    """Item 4: an incomplete review is neither PASS nor CHANGES."""
    agent = (BIN.parent.parent / "agents" / "factory-pr-reviewer.md").read_text()
    assert "An incomplete review is neither PASS nor CHANGES" in agent
    assert "write no file" in agent
    skill = (BIN.parent.parent / "skills" / "swe-review" / "SKILL.md").read_text()
    assert "leaves no file" in skill
    assert "remove it after step 6, or when step 5 skips it" in " ".join(skill.split())


CODEX = "019a0b1c-2d3e-4f50-8a6b-7c8d9e0f1a2b"


def test_a_codex_session_may_not_start_a_job_the_check_would_refuse(jobs, tmp_path, monkeypatch,
                                                                   capsys):
    """Item 5: F init from a Codex session refuses at once where the writer
    check would apply, with the owner's step; nothing is made."""
    monkeypatch.setattr(F, "WORKTREES", tmp_path / "wts")
    monkeypatch.setattr(F, "git", lambda *a, **k: "b" * 40 if a[0] == "rev-parse" else "")
    monkeypatch.setenv("CODEX_THREAD_ID", CODEX)
    mode(jobs, "on 2026-12-01")
    capsys.readouterr()
    assert call(F.cmd_init, ["fix", "it"]) == 1
    err = capsys.readouterr().err
    assert "a Codex session writes no writer notes" in err
    assert "Only the owner, from their own terminal, writes `shadow`" in err
    assert F.STORE.issues == [] and F.STORE.docs == {}
    no_mode(jobs)  # the default, once its date has come
    monkeypatch.setattr(F, "WRITERS_DEFAULT_SINCE", "2026-01-01")
    assert call(F.cmd_init, ["fix", "it"]) == 1
    mode(jobs, "on 2999-01-01")  # not on yet
    assert call(F.cmd_init, ["fix", "it"]) == 0
    assert [stored(k) for k in F.STORE.docs] == ["off"]
    F.STORE.docs.clear()
    mode(jobs, "shadow")
    assert call(F.cmd_init, ["fix", "it"]) == 0


def test_picker_separates_writer_handoff_from_taken_and_unchecked(jobs, monkeypatch, capsys):
    from test_factory import picker_reply
    make_job(jobs, "p", linear="GOO-1", phase="escalated", kind="POLICY", writers_pin=True)
    make_job(jobs, "d", linear="GOO-2", phase="escalated", kind="DEFECT", writers_off=True)
    picker_reply("p", "d")
    mode(jobs, "on 2020-01-01")
    monkeypatch.setenv("CODEX_THREAD_ID", CODEX)
    monkeypatch.setattr(F, "git", lambda *a, **k: "")
    monkeypatch.setattr(F, "pr_window_read", lambda *args: None)  # exercise the individual fallback
    monkeypatch.setattr(F, "prs_naming", lambda i, **kw: {"GOO-4": [111], "GOO-5": None}.get(i, []))
    capsys.readouterr()

    def pick(*ids):
        F.cmd_claimable(list(ids))
        return json.loads(capsys.readouterr().out)

    mixed = pick("GOO-1", "GOO-2", "GOO-3", "GOO-4", "GOO-5")
    assert mixed["needs_claude"] == {"GOO-1": "p", "GOO-3": None}
    assert mixed["resume"] == {"GOO-2": "d"} and mixed["next"] == "continue"
    assert not mixed["free"] and mixed["unchecked"] == ["GOO-5"]
    assert set(mixed["taken"]) == {"GOO-4", "GOO-5"}
    assert pick("GOO-1", "GOO-3")["next"] == "hold"
    assert pick("GOO-4", "GOO-5")["next"] == "retry_next_tick"
    assert pick("GOO-4")["next"] == "none"
    F.STORE.tags["GOO-1"] = ["factory-escalated"]
    assert pick("GOO-1")["needs_claude"] == {"GOO-1": "p"}
    F.STORE.notes.clear()
    assert "needs_claude" not in pick("GOO-1")
    mode(jobs, "shadow")
    assert pick("GOO-3")["free"] == ["GOO-3"]


def test_a_codex_session_may_not_claim_a_job_the_check_applies_to(jobs, monkeypatch, capsys):
    make_job(jobs, "j", phase="build", created=new(), sessions=[{"session": SID, "host": "mini"}])
    no_mode(jobs)
    F.save(F.load("j"))
    assert stored() == "on"
    monkeypatch.setenv("CODEX_THREAD_ID", CODEX)
    capsys.readouterr()
    assert call(F.cmd_claim, "j") == 1
    err = capsys.readouterr().err
    assert "a Codex session writes no writer notes" in err
    # Review of #88 (2), F4: a stored decision changes only by the owner's F set.
    assert ("Only the owner, from their own terminal, turns the check off for this job: "
            "`F set j writers_pin=off` (its home Mac is mini)") in err
    assert "shadow" not in err
    F.STORE.docs["j"].update(home="mbp")  # homed elsewhere: the home refusal first
    assert call(F.cmd_claim, "j") == 3
    assert "lives on mbp" in capsys.readouterr().err
    F.STORE.docs["j"].update(home="mini", writers_pin=None)  # no decision stored yet
    assert call(F.cmd_claim, "j") == 1
    err = capsys.readouterr().err
    assert "writes `shadow` to ~/.claude/factory/writers.mode on mini" in err
    assert "or turns the check off for this job: `F set j writers_pin=off`" in err
    F.STORE.docs["j"].update(writers_off=True)  # the owner turned it off
    assert call(F.cmd_claim, "j") == 0


def test_f_active_and_f_wake_hand_no_checked_job_to_codex(jobs, monkeypatch, capsys):
    """Review of #88 (2), F5: F claim would refuse it, and the lease would
    stay held until it lapsed."""
    make_job(jobs, "j", phase="build", created=new(), writers_pin="on")
    monkeypatch.setenv("CODEX_THREAD_ID", CODEX)
    capsys.readouterr()
    assert call(F.cmd_active) == 1
    out = json.loads(capsys.readouterr().out)
    assert [s["id"] for s in out["skipped"]] == ["j"], out
    assert "a Codex session writes no writer notes" in out["skipped"][0]["why"]
    assert F.STORE.docs["j"]["lease"] is None
    F.STORE.docs["j"].update(writers_pin=None, writers_off=True)
    assert call(F.cmd_active) == 0
    assert json.loads(capsys.readouterr().out)["id"] == "j"
    make_job(jobs, "w", phase="blocked", waits_on=["j"], created=new(), writers_pin="on")
    assert call(F.cmd_wake, "w") == 1  # before the fetch: nothing changes
    assert "a Codex session writes no writer notes" in capsys.readouterr().err
    assert F.STORE.docs["w"]["phase"] == "blocked" and F.STORE.docs["w"]["lease"] is None


def old_helper_enforced(d, mode="shadow", since=""):
    """origin/main (0.2.71) publish.py writers_enforced, as written there;
    0.2.71 reads no writers.mode as `shadow`."""
    return bool(d.get("writers_pin")) or (mode != "shadow" and str(d.get("created") or "")[:10] >= since)


def test_a_0_2_71_helper_reads_both_stored_decisions_as_this_one_does(jobs, monkeypatch):
    """Review of #88 (2), F1: a stored `off` read as `on` by a Mac that had
    not upgraded yet (EVIDENCE: NONE for a job in flight)."""
    push_job(jobs, monkeypatch, created=old())
    no_mode(jobs)
    F.save(F.load("j"))  # the upgraded home Mac stores `off`
    doc = F.STORE.docs["j"]
    assert stored() == "off" and not doc.get("writers_pin")
    assert old_helper_enforced(doc) is False and F.writers_enforced(doc) is False
    as_owner(monkeypatch)
    assert call(F.cmd_set, "j", ["writers_pin=on"]) == 0
    doc = F.STORE.docs["j"]
    assert doc["writers_pin"] == "on" and not doc.get("writers_off")
    assert old_helper_enforced(doc) is True and F.writers_enforced(doc) is True
    assert call(F.cmd_set, "j", ["writers_pin=off"]) == 0
    doc = F.STORE.docs["j"]
    assert old_helper_enforced(doc) is False and F.writers_enforced(doc) is False
    assert call(F.cmd_set, "j", ["writers_off=null"]) == 2  # the helper's key


def test_the_pr_reviewer_reads_an_earlier_pr_review_before_writing(jobs):
    """Review of #88 (2), F2: pr-review.md stays after a CHANGES (and the
    loop's reopen note), and the Write tool refuses a file not Read first."""
    agent = " ".join((BIN.parent.parent / "agents" / "factory-pr-reviewer.md").read_text().split())
    assert ("If `<job folder>/pr-review.md` is there already (an earlier pass's review, or the "
            "review loop's reopen note), Read it first") in agent
    assert ("If your Write of pr-review.md is refused because you had not Read it, Read it and "
            "Write again.") in agent
    assert "If any other tool call is refused" in agent


@pytest.mark.parametrize("cmd", [
    "git commit -m 'GOO-906: guard writers.mode'",
    "gh pr comment 88 --body 'see writers.mode'",
    "git log -S writers.mode --oneline",
])
def test_a_command_that_only_names_the_writers_mode_is_told_the_way_round(ghome, cmd):
    """Review of #88 (2), F3: the name alone is refused; the hint says how
    to write such text."""
    why = G.verdict(cmd, "/repo")
    assert why is not None and why.hint == G.WRITERS_HINT, cmd
    assert "write it with the Write tool, then `git commit -F <file>` or `--body-file <file>`" \
        in why.hint


def test_a_waived_head_is_refused_before_the_writer_check(jobs, monkeypatch, capsys):
    """Item 6: a PASS on a head the owner waived says so, whoever wrote it."""
    no_mode(jobs)
    pr_review_job(jobs, monkeypatch)
    F.STORE.docs["j"]["pr_review"] = f"waived:{H}"
    capsys.readouterr()
    assert call(F.cmd_pr_review, "j") == 1  # no writer note
    err = capsys.readouterr().err
    assert "the owner waived the review" in err and "factory-pr-reviewer" not in err
    assert F.STORE.docs["j"]["pr_review"] == f"waived:{H}"


def test_migrate_is_the_owner_s(jobs, monkeypatch, capsys):
    """Item 7: F migrate uploads job.json files as they are (a writers_off
    or writers_pin among them), so only the owner uploads. `--dry-run`
    changes nothing, and asks no one (GOO-907)."""
    (jobs / "old").mkdir()
    (jobs / "old" / "job.json").write_text(json.dumps(
        {"id": "old", "linear": "GOO-1", "phase": "build", "writers_off": True}))
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", SID)
    capsys.readouterr()
    assert call(F.cmd_migrate, ["--dry-run"]) == 0
    assert capsys.readouterr().out == "would migrate old -> GOO-1\n"
    assert call(F.cmd_migrate, []) == 1
    assert "migrate is the owner's, from their own terminal" in capsys.readouterr().err
    assert "old" not in F.STORE.docs and not (jobs / "old" / "job.pre-linear.json").exists()
    as_owner(monkeypatch)
    assert call(F.cmd_migrate, []) == 0
    assert F.STORE.docs["old"]["writers_off"] is True


@pytest.fixture
def codex_job(jobs, monkeypatch, tmp_path):
    no_mode(jobs)
    monkeypatch.setenv("CODEX_THREAD_ID", CODEX)
    sid = "codex-" + CODEX
    make_job(jobs, "j", phase="review", writers_pin="on", lenses_round={"1": ["code", "security"]},
             worktree=str(tmp_path), sessions=[{"host": "mini", "session": sid}],
             lease={"host": "mini", "session": sid, "expires": F.now()+3600, "beat": F.now()})
    monkeypatch.setattr(F, "head", lambda d: H)
    monkeypatch.setattr(F, "git", lambda *args, **kwargs: H)
    monkeypatch.setattr(F, "codex_writer_cli", lambda: "/signed/codex", raising=False)
    monkeypatch.setattr(F, "codex_writer_prompt", lambda role: "Independent " + role, raising=False)
    monkeypatch.setattr(F, "changed_files", lambda d, **kw: ["backend/a.py"])
    return jobs / "j"


def worker_output(body):
    events = [{"type": "thread.started", "thread_id": "019a0b1c-2d3e-4f50-8a6b-7c8d9e0f1a2c"},
              {"type": "turn.started"},
              {"type": "item.completed", "item": {"type": "agent_message", "text": body}},
              {"type": "turn.completed"}]
    return subprocess.CompletedProcess([], 0, "\n".join(map(json.dumps, events)), "")


def test_codex_independent_gate_writers(codex_job, monkeypatch):
    assert F.codex_writers_problem() is None
    assert F.codex_writers_problem(F.load("j")) is None
    for lens in ("code", "security", "approve"):
        approval = lens == "approve"
        if approval:
            F.STORE.docs["j"]["phase"] = "approve"
        role = "factory-approver" if approval else "factory-reviewer-" + lens
        body = f"APPROVE\nHEAD: {H}" if approval else f"VERDICT: PASS\nHEAD: {H}\nBASE: {B}"

        def run(args, timeout, cwd, env=None, *, input_text):
            assert args[:2] == ["/signed/codex", "exec"]
            assert {"--ephemeral", "--ignore-user-config", "read-only", "--json"} <= set(args)
            instruction, = [a for a in args if a.startswith("developer_instructions=")]
            assert "Independent " + role in instruction and H not in instruction
            assert H in input_text and B in input_text
            assert set(env) == {"HOME", "PATH"}
            assert cwd != codex_job.parent.parent and (cwd / ".git").is_dir()
            assert "project_doc_max_bytes=0" in args and 'model_provider="openai"' in args
            return worker_output(body)

        monkeypatch.setattr(F, "run_group", run)
        assert call(F.cmd_codex_writer, "j", lens) == 0
    assert not writer_problems()
    (codex_job / "decision.md").write_text(f"APPROVE\nHEAD: {H}\n\nedited\n")
    assert "changed after its noted write" in writer_problems()[0]


@pytest.mark.parametrize("case", ["failed", "wrong-head", "other-thread", "stale", "no-output",
                                  "wrong-phase", "other-lease", "unselected", "missing-role", "race"])
def test_codex_writer_refuses(codex_job, monkeypatch, case):
    doc = F.STORE.docs["j"]
    if case == "other-lease":
        doc["lease"]["session"] = SID
    if case == "missing-role":
        monkeypatch.setattr(F, "codex_writer_prompt", lambda role: None)
    if case == "race":
        lib = F.gate_lib()
        bind = lib.bind

        def changed(*args, **kwargs):
            (codex_job / "round-1/review-code.md").write_text("changed")
            return bind(*args, **kwargs)

        monkeypatch.setattr(lib, "bind", changed)

    def run(*args, **kwargs):
        assert case not in ("other-lease", "wrong-phase", "unselected", "missing-role")
        if case == "stale":
            doc["round"] = 2
        h = B if case == "wrong-head" else H
        p = worker_output(f"VERDICT: PASS\nHEAD: {h}\nBASE: {B}")
        if case == "failed":
            p.returncode = 1
        if case == "no-output":
            p.stdout = ""
        if case == "other-thread":
            p.stdout = p.stdout.replace("a2c", "a2b")
        return p

    monkeypatch.setattr(F, "run_group", run)
    lens = {"wrong-phase": "approve", "unselected": "ui"}.get(case, "code")
    assert call(F.cmd_codex_writer, "j", lens) != 0
    assert F.record_writer(F.load("j"), "round-1/review-code.md")[0] is None
    assert not (codex_job / "decision.md").exists()


def test_codex_interim_verdict_is_not_a_completed_answer():
    lines = worker_output(f"VERDICT: PASS\nHEAD: {H}\nBASE: {B}").stdout.splitlines()
    lines.insert(-1, json.dumps({"type": "item.completed", "item": {"type": "command_execution"}}))
    with pytest.raises(ValueError):
        F.codex_final_message("\n".join(lines), "codex-" + CODEX)


@pytest.mark.parametrize("parallel", [False, True])
def test_codex_slot_skips_checked_waiter_and_finds_next(jobs, monkeypatch, capsys, parallel):
    monkeypatch.setenv("CODEX_THREAD_ID", CODEX)
    monkeypatch.setattr(F, "free_gb", lambda: 60)
    if parallel:
        F.PAR_MODE_FILE.write_text("on 2 2026-11-26\n")
    for jid, flags in [("a", {"writers_pin": "on"}), ("b", {"writers_off": True})]:
        make_job(jobs, jid, phase="blocked", created=new(), waits_on=[{"job": "done"}], **flags)
        F.load(jid)
    assert call(F.cmd_slot, []) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["wake"] == ["b"]
    assert out["skipped"][0]["id"] == "a" and "writer notes" in out["skipped"][0]["why"]
    assert all(d["lease"] is None for d in F.STORE.docs.values())
    monkeypatch.delenv("CODEX_THREAD_ID")
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", SID)
    assert call(F.cmd_slot, []) == 0
    assert json.loads(capsys.readouterr().out)["wake"] == (["a", "b"] if parallel else ["a"])
