"""GOO-880: F push and F evidence take an approval or a lens review only from
its own writer, as the PostToolUse hook noted it (lib/gate_integrity.py),
once this Mac's writers mode is on. In shadow (the default) a record without
its writer is reported and passes."""

import hashlib
import json
import subprocess

import pytest
from test_factory import F, call, evidence_job, jobs, make_job  # noqa: F401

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
    F.save(F.load("j"))  # the home Mac projects, and pins the job
    assert F.STORE.docs["j"]["writers_pin"] == "2026-12-01"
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
    F.STORE.docs["j"].update(pr_review=H, created="2026-12-07T10:00:00",
                             sessions=[{"session": SID, "host": "mini"}])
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
    assert "writers_pin" not in F.STORE.docs["j"]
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

NEW = "2026-12-20T10:00:00"  # created after the default's date
OLD = "2026-12-01T10:00:00"  # in flight before it


def no_mode(jobs):
    (jobs.parent / "writers.mode").unlink(missing_ok=True)


def note_by_session(jobs):
    """The main session (no agent type) writes the gate records itself."""
    for rel in ("decision.md", "round-1/review-code.md", "round-1/review-security.md"):
        note(jobs, rel, None)


def test_missing_mode_refuses_a_session_written_approval_at_push(jobs, monkeypatch):
    no_mode(jobs)
    push_job(jobs, monkeypatch, created=NEW)
    note_by_session(jobs)
    probs = writer_problems()
    assert sum("written by session" in p for p in probs) == 3, probs
    note_all(jobs)
    assert writer_problems() == []


def test_missing_mode_refuses_session_written_records_at_evidence(jobs, monkeypatch, capsys):
    no_mode(jobs)
    evidence_job(jobs, monkeypatch, H)
    F.STORE.docs["j"].update(pr_review=H, created=NEW, sessions=[{"session": SID, "host": "mini"}])
    monkeypatch.setattr(F, "ci_check", lambda *a: None)
    for rel in ("decision.md", "round-1/review-code.md", "round-1/review-security.md"):
        note(jobs, rel, None)
    F.save(F.load("j"))
    capsys.readouterr()
    assert call(F.cmd_evidence, "7") == 1
    assert "the approval is not the factory-approver's (its writer: session)" in capsys.readouterr().out


def pr_review_job(jobs, monkeypatch, created=NEW, verdict="PASS"):
    make_job(jobs, "j", phase="pr-open", pr=9, created=created,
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
