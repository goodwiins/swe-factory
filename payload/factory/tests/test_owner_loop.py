"""Replay ordinary owner decisions through the real collectors and a temporary store.

The combinations are stable regression cases for evals/owner_loop.py. Use only
synthetic input. Report counters, never a question, answer or identifier.
"""
import json

import pytest

from test_factory import F, LINEAR_ME, call, gh_comment, jobs, make_job  # noqa: F401
from test_owner_chat import (ASKED, ASK_Q, JOB, LATER, Q1, SID, answers, ask_entries,
                             chat, hook, prepare_choice, setup_codex_choice, write_transcript)  # noqa: F401


CHANNELS = ("linear", "claude", "codex")
PRIVATE = "Keep the existing checks for this job."
CORRECTION = "Limit the change to new files."


def reply(root, ident, body, at):
    return dict(id=ident, parentId=root["id"], body=body, user=LINEAR_ME, createdAt=at)


def submit(chat, monkeypatch, capsys, channel, *, interrupted=False, cancel=False):
    """One owner interaction. Leave the receiving worker in a fresh session."""
    store = chat["store"]
    store.docs[JOB].update(round=0, escalated_stage="spec")
    monkeypatch.setattr(F, "git", lambda *a, **kw: "")
    monkeypatch.setattr(F, "gh", lambda *a, **kw: pytest.fail("unexpected GitHub call"))
    monkeypatch.setattr(F, "session_id", lambda: "de00a013-02e8-43e6-9b72-f22deacb263b")

    def offline(doc):
        raise F.StoreError("delivery interrupted")

    with monkeypatch.context() as m:
        if interrupted:
            m.setattr(store, "write", offline)
        if channel == "codex":
            setup_codex_choice(chat, m, options=False)
            result = F.codex_choice(JOB, SID, lambda form: ({"action": "cancel"} if cancel else
                                    {"action": "accept", "content": {"custom": PRIVATE}}))
            assert result["status"] == ("cancelled" if cancel else "pending" if interrupted else "saved")
            assert PRIVATE not in json.dumps(result)
        else:
            if channel == "claude":
                prepare_choice(chat, m, capsys)
                result = {"questions": [ASK_Q], "answers": {} if cancel else {Q1: PRIVATE}}
                write_transcript(chat["tp"], ask_entries(ASK_Q, result))
            else:
                F.post_question(F.load(JOB))
                root, = store.notes["GOO-1"]
                root["createdAt"] = ASKED
                if not cancel:
                    store.notes["GOO-1"].append(reply(root, "first", PRIVATE, LATER))
            assert call(F.cmd_answers, JOB) == (1 if cancel else 4 if interrupted else 0)
    capsys.readouterr()
    rows = store.notes["GOO-1"]
    rows[0]["createdAt"] = ASKED
    return rows


def digest(chat, monkeypatch, capsys):
    """A digest is feedback only. No writes, remote comment reads or echo."""
    store = chat["store"]
    before = json.dumps([store.docs, store.tags, store.notes])
    capsys.readouterr()
    with monkeypatch.context() as m:
        m.setattr(F, "READ_ONLY", True)
        m.setattr(store, "comments", lambda *a: pytest.fail("digest polled comments"))
        assert call(F.cmd_waiting) == 0
    text = capsys.readouterr().out
    assert PRIVATE not in text and CORRECTION not in text
    assert before == json.dumps([store.docs, store.tags, store.notes])
    return text


@pytest.mark.parametrize("channel", CHANNELS)
@pytest.mark.parametrize("scenario", ["saved", "interrupted", "correction", "lost-confirmation"])
def test_delivery(chat, monkeypatch, capsys, request, channel, scenario):
    """Repeat a pass before and after the transition. No second owner action."""
    store = chat["store"]
    rows = submit(chat, monkeypatch, capsys, channel, interrupted=scenario == "interrupted")
    extra_prompts = 0
    if scenario == "interrupted":
        assert "answered" not in store.docs[JOB]
        if channel != "linear":  # Linear only becomes visible after the next remote read.
            assert call(F.cmd_chat_pending) == 0
            extra_prompts += "WAITING ON HUMAN: 1" in digest(chat, monkeypatch, capsys)
        assert answers(capsys)[0] == 0
    assert store.docs[JOB]["rev"] == 1
    if scenario == "correction":
        rows.append(reply(rows[0], "correction", CORRECTION, "2099-12-04T12:03:00Z"))
        assert answers(capsys)[0] == 0
        correction = rows.pop()
        for attempt in range(3):
            code, result = answers(capsys)
            assert code == 1 and result.get("deferred") and not result["file"]
            assert call(F.cmd_reopen, JOB, []) == 1
            extra_prompts += "WAITING ON HUMAN: 1" in digest(chat, monkeypatch, capsys)
            assert store.docs[JOB]["rev"] == 3  # one save, one correction, one pause
        rows.append(correction)
        assert answers(capsys)[1]["answers"][-1]["body"] == CORRECTION
    assert call(F.cmd_chat_pending) == 1
    capsys.readouterr()
    rev = store.docs[JOB]["rev"]
    for _ in range(2):
        assert answers(capsys)[1]["status"] == "saved"
        text = digest(chat, monkeypatch, capsys)
        extra_prompts += "WAITING ON HUMAN: 1" in text
    assert F.ESCALATED_LABEL in store.tags["GOO-1"]
    with monkeypatch.context() as m:
        def uncertain(*args, **kwargs):
            post(*args, **kwargs)
            raise F.StoreError("confirmation response lost")
        if scenario == "lost-confirmation":
            post = store.post_comment
            m.setattr(store, "post_comment", uncertain)
        assert call(F.cmd_reopen, JOB, []) == (4 if scenario == "lost-confirmation" else 0)
    if scenario == "lost-confirmation":
        pending = digest(chat, monkeypatch, capsys)
        assert "--cleanup" in pending and "WAITING ON HUMAN: 0" in pending
    for _ in range(2):
        assert call(F.dispatch, ["answers", JOB, "--cleanup"]) == 0
    doc = store.docs[JOB]
    extra_writes = doc["rev"] - rev - 1
    public = [r for r in rows if r.get("body", "").startswith("Factory resumed")]
    request.node.user_properties.extend([
        ("extra_prompts", extra_prompts), ("extra_writes", extra_writes), ("confirmations", len(public)),
    ])
    assert doc["phase"] == "spec" and len(doc["reopens"]) == 1
    assert store.tags["GOO-1"] == ["Feature"] and len(store.removed) == 1
    assert len(public) == 1 and public[0]["parentId"] == rows[0]["id"]
    assert PRIVATE not in json.dumps(public) and CORRECTION not in json.dumps(public)
    assert "FACTORY PROCESSING" not in digest(chat, monkeypatch, capsys)
    assert extra_writes == extra_prompts == 0
    assert "FACTORY PROCESSING: 1" in text


@pytest.mark.parametrize("channel", CHANNELS)
@pytest.mark.parametrize("scenario", ["cancel", "defer", "defer-after-missing", "stale", "sensitive"])
def test_must_wait(chat, monkeypatch, capsys, channel, scenario):
    rows = submit(chat, monkeypatch, capsys, channel, cancel=scenario == "cancel")
    doc = chat["store"].docs[JOB]
    if scenario == "defer-after-missing":
        with monkeypatch.context() as m:
            m.setattr(F, "chat_rows", lambda d: {})
            m.setattr(F, "answer_comments", lambda d: rows[:1])
            assert answers(capsys)[0] == 1
            assert F.load(JOB)["answered"]["deferred"] == "missing"
            assert call(F.cmd_defer_answer, JOB) == 0
            capsys.readouterr()
            # Another partial read must preserve the intentional deferral
            # and tell the next worker why a new dialog is inappropriate.
            rev = F.load(JOB)["rev"]
            code, result = answers(capsys)
            assert code == 1 and "new decision" in result.get("deferred", "")
            assert F.load(JOB)["rev"] == rev
        saved = F.load(JOB)["answered"]
        assert saved["deferred"] is True and "missing_dialog" not in saved
        assert not F.has_new_reply(F.load(JOB), rows, F.time.monotonic() + 5)
        assert call(F.cmd_chat_pending) == 1
        capsys.readouterr()
        assert not answers(capsys)[1]["file"]
    elif scenario == "defer":
        assert call(F.cmd_defer_answer, JOB) == 0
    elif scenario == "stale":
        doc["round"] += 1
    elif scenario == "sensitive":
        doc["kind"] = "SENSITIVE"
    else:
        assert "answered" not in doc
    assert "WAITING ON HUMAN: 1" in digest(chat, monkeypatch, capsys)
    assert call(F.cmd_reopen, JOB, []) == 1
    assert chat["store"].docs[JOB]["phase"] == "escalated"
    assert not chat["store"].removed and not any("Factory resumed" in r["body"] for r in rows)
    if scenario == "defer-after-missing":
        rows.append(reply(rows[0], "new", CORRECTION, "2099-12-04T12:03:00Z"))
        capsys.readouterr()
        assert answers(capsys)[1]["status"] == "saved"
        assert call(F.cmd_reopen, JOB, []) == 0


@pytest.mark.parametrize("channel", CHANNELS)
def test_waiter(chat, monkeypatch, capsys, channel):
    submit(chat, monkeypatch, capsys, channel)
    make_job(chat["jobs"], "dependent", linear="GOO-2", phase="blocked",
             waits_on=[{"job": JOB, "kind": "migration"}])
    text = digest(chat, monkeypatch, capsys)
    assert "WAITING ON JOB: 1" in text and "answer GOO-1's question" not in text
    assert "WAITING ON HUMAN: 0" in text and "FACTORY PROCESSING: 1" in text


@pytest.mark.parametrize("channel", ["claude", "codex"])
def test_receipt_returns(chat, monkeypatch, capsys, channel):
    """After a temporarily missing local record becomes readable, retry without a fresh answer."""
    submit(chat, monkeypatch, capsys, channel)
    with monkeypatch.context() as m:
        m.setattr(F, "chat_rows", lambda d: {})
        assert answers(capsys)[0] == 1
        assert call(F.cmd_reopen, JOB, []) == 1
        assert call(F.cmd_chat_pending) == 1
    capsys.readouterr()
    assert call(F.cmd_chat_pending) == 0
    assert json.loads(capsys.readouterr().out)["pending"][0]["id"] == JOB
    assert answers(capsys)[1]["status"] == "saved"
    assert call(F.cmd_chat_pending) == 1
    assert call(F.cmd_reopen, JOB, []) == 0


@pytest.mark.parametrize("channel", CHANNELS)
def test_tied_correction(chat, monkeypatch, capsys, channel):
    """A partial read of equal-time answers cannot silently drop either decision."""
    rows = submit(chat, monkeypatch, capsys, channel)
    at = F.load(JOB)["answered"]["at"]
    rows.append(reply(rows[0], "correction", CORRECTION, at))
    assert len(answers(capsys)[1]["answers"]) == 2
    missing = rows.pop()
    assert answers(capsys)[0] == 1
    assert call(F.cmd_reopen, JOB, []) == 1
    assert call(F.cmd_chat_pending) == 1
    capsys.readouterr()
    assert not F.has_new_reply(F.load(JOB), rows, F.time.monotonic() + 5)
    rows.append(missing)
    assert F.has_new_reply(F.load(JOB), rows, F.time.monotonic() + 5)
    assert len(answers(capsys)[1]["answers"]) == 2


def test_edited_reply(chat, monkeypatch, capsys):
    rows = submit(chat, monkeypatch, capsys, "linear")
    rows[-1]["editedAt"] = "2026-11-24T11:02:00Z"
    assert answers(capsys)[1]["reply_problem"] == F.EDIT_NOTICE
    text = digest(chat, monkeypatch, capsys)
    assert "WAITING ON HUMAN: 1" in text and "new decision" in text
    assert call(F.cmd_reopen, JOB, []) == 1
    rows.append(reply(rows[0], "fresh", CORRECTION, "2026-11-24T11:03:00Z"))
    assert answers(capsys)[1]["status"] == "saved"


def test_stalled_delivery(chat, monkeypatch, capsys):
    submit(chat, monkeypatch, capsys, "claude")
    job = chat["store"].docs[JOB]
    monkeypatch.setattr(F, "now", lambda: job["updated_at"] + 3700)
    text = digest(chat, monkeypatch, capsys)
    assert "WAITING ON HUMAN: 0" in text and "F answers " + JOB in text and "61 min" in text
    job.update(resolve={"escalated_at": job["escalated_at"]})
    assert "finish F resolve" in digest(chat, monkeypatch, capsys)


@pytest.mark.parametrize("channel", ["claude", "codex"])
def test_tied_receipt_returns(chat, monkeypatch, capsys, channel):
    """A visible Linear reply at the same time cannot recover a *local* receipt."""
    rows = submit(chat, monkeypatch, capsys, channel)
    at = F.load(JOB)["answered"]["at"]
    rows.append(reply(rows[0], "also", CORRECTION, at))
    assert len(answers(capsys)[1]["answers"]) == 2
    with monkeypatch.context() as m:
        m.setattr(F, "chat_rows", lambda d: {})
        assert answers(capsys)[0] == 1
        assert call(F.cmd_reopen, JOB, []) == 1
        assert not F.has_new_reply(F.load(JOB), rows, F.time.monotonic() + 5)
    assert call(F.cmd_chat_pending) == 0
    capsys.readouterr()
    assert len(answers(capsys)[1]["answers"]) == 2
    assert call(F.cmd_chat_pending) == 1


def test_reordered_replies(chat, monkeypatch, capsys):
    rows = submit(chat, monkeypatch, capsys, "linear")
    rows.append(reply(rows[0], "also", CORRECTION, LATER))
    assert len(answers(capsys)[1]["answers"]) == 2
    doc = F.load(JOB)
    assert "latest_reply_id" not in doc["answered"]
    rows[1:] = reversed(rows[1:])
    assert answers(capsys)[1]["status"] == "saved"
    assert F.load(JOB)["rev"] == doc["rev"]


def test_followup_captured(chat, monkeypatch, capsys):
    """After a deliberate deferral, only a completed *new* choice ends the reminder."""
    with monkeypatch.context() as m:
        first = prepare_choice(chat, m, capsys)
        rows = chat["store"].notes["GOO-1"]
        root, = rows
        root["createdAt"] = ASKED
        rows.append(reply(root, "first", PRIVATE, LATER))
        assert answers(capsys)[0] == 0
        assert call(F.cmd_defer_answer, JOB) == 0
        capsys.readouterr()
        chat["clock"]["ts"] = "2026-11-24T11:03:00Z"
        assert hook(m, capsys, dict(first, tool_use_id="fresh")) == ""
        assert "WAITING ON HUMAN: 1" in digest(chat, m, capsys)
        fresh = ask_entries(ASK_Q, {"questions": [ASK_Q], "answers": {Q1: CORRECTION}}, tid="fresh")
        fresh[-1]["timestamp"] = "2026-11-24T11:04:00Z"
        write_transcript(chat["tp"], fresh)
    assert call(F.cmd_chat_pending) == 0
    assert "WAITING ON HUMAN: 0" in digest(chat, monkeypatch, capsys)
    assert answers(capsys)[1]["answers"][-1]["body"] == CORRECTION


def test_correction_after_older_edit(chat, monkeypatch, capsys):
    """An earlier edit cannot turn a delayed read of a fresh correction into a reminder."""
    rows = submit(chat, monkeypatch, capsys, "linear")
    rows[-1]["editedAt"] = "2026-11-24T11:02:00Z"
    assert answers(capsys)[1]["reply_problem"] == F.EDIT_NOTICE
    rows.append(reply(rows[0], "fresh", CORRECTION, "2026-11-24T11:03:00Z"))
    assert answers(capsys)[1]["status"] == "saved"
    missing = rows.pop()
    for _ in range(2):
        code, result = answers(capsys)
        assert code == 1 and result.get("deferred") and result.get("reply_problem") != F.EDIT_NOTICE
        assert call(F.cmd_claimable, ["GOO-1"]) == 0
        info = json.loads(capsys.readouterr().out)
        assert not info["resume"] and not info.get("reply_problem")
        assert "waits on the owner" not in info["taken"]["GOO-1"]
        assert "WAITING ON HUMAN: 0" in digest(chat, monkeypatch, capsys)
    rows.append(missing)
    assert answers(capsys)[1]["status"] == "saved"


@pytest.mark.parametrize("channel", ["claude", "codex"])
def test_late_tie(chat, monkeypatch, capsys, channel):
    rows = submit(chat, monkeypatch, capsys, channel)
    at = F.load(JOB)["answered"]["at"]
    rows.append(reply(rows[0], "also", CORRECTION, at))
    with monkeypatch.context() as m:
        m.setattr(F, "chat_rows", lambda d: {})
        assert answers(capsys)[0] == 1
        assert call(F.cmd_reopen, JOB, []) == 1
    assert call(F.cmd_chat_pending) == 0
    capsys.readouterr()
    assert len(answers(capsys)[1]["answers"]) == 2
    assert "latest_reply_id" not in F.load(JOB)["answered"]


@pytest.mark.parametrize("channel", ["claude", "codex"])
def test_capture_blocks_second_prompt(chat, monkeypatch, capsys, channel):
    """Another attended session can have an old marker when the shared save fails."""
    submit(chat, monkeypatch, capsys, channel, interrupted=True)
    assert "answered" not in chat["store"].docs[JOB]
    question = F.chat_question(F.load(JOB))
    marked = f"{question} [owner-answer {JOB} q={F.chat_qhash(question)}]"
    assert "F answers " + JOB in F.chat_dialog_problem(marked, receipt={})
    assert call(F.dispatch, ["ask-marker", JOB, "--question"]) != 0
    assert not capsys.readouterr().out
    assert answers(capsys)[1]["status"] == "saved"


@pytest.mark.parametrize("absent", ["linear", "github", "legacy"])
def test_mixed_reply_tie(chat, monkeypatch, capsys, absent):
    """A partial read of a PR and a Linear reply tied for newest cannot pick a winner."""
    store = chat["store"]
    store.docs[JOB].update(pr=7, round=0, escalated_stage="spec")
    F.post_question(F.load(JOB))
    rows = store.notes["GOO-1"]
    root, = rows
    root["createdAt"] = ASKED
    rows.append(reply(root, "first", PRIVATE, LATER))
    pr = [gh_comment("Owner: " + CORRECTION, LATER)]
    if absent == "legacy":
        # Without a comment ID the text can be identical to an earlier
        # reply. That earlier occurrence cannot prove the latest is visible.
        pr.insert(0, dict(pr[0], createdAt="2026-11-24T10:30:00Z"))
    else:
        pr[0]["id"] = "IC_2"
    expected = len(pr) + 1
    monkeypatch.setattr(F, "answer_pr", lambda *a: {"comments": pr})
    capsys.readouterr()
    assert len(answers(capsys)[1]["answers"]) == expected
    assert "latest_reply_id" not in F.load(JOB)["answered"]
    part = rows if absent == "linear" else pr
    missing = part.pop()
    for _ in range(2):
        assert answers(capsys)[0] == 1
        assert not F.has_new_reply(F.load(JOB), rows, F.time.monotonic() + 5)
    part.append(missing)
    assert F.has_new_reply(F.load(JOB), rows, F.time.monotonic() + 5)
    assert len(answers(capsys)[1]["answers"]) == expected
    assert "latest_reply_id" not in F.load(JOB)["answered"]
    assert call(F.cmd_defer_answer, JOB) == 0
    assert not F.has_new_reply(F.load(JOB), rows, F.time.monotonic() + 5)
    rows.append(reply(root, "newer", PRIVATE, "2026-11-24T11:05:00Z"))
    monkeypatch.setattr(F, "answer_pr", lambda *a: pytest.fail("unnecessary GitHub read"))
    assert F.has_new_reply(F.load(JOB), rows, F.time.monotonic() + 5)
