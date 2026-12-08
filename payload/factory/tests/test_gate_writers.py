"""GOO-880: F push and F evidence take an approval or a lens review only from
its own writer, as the PostToolUse hook noted it (lib/gate_integrity.py),
once this Mac's writers mode is on. In shadow (the default) a record without
its writer is reported and passes."""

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
