"""Synthetic local receipts plus independently signed shared state. No live clients."""
from copy import deepcopy
import json
import sys

import pytest

from owner_grant_consumer import Assignment, F, jobs, prompts, sign, signer, snapshot  # noqa: F401
from test_owner_chat import (ASKED, ASK_Q, H, JOB, LATER, Q1, SID, ask_entries, chat,  # noqa: F401
                             codex_parents, prepare_choice, write_transcript)
from owner_consumer import canonical
from owner_reply import ReplyComparison


class Confirmation:
    """Simulated separate owner confirmation. A local record never issues one."""
    def __init__(self):
        self.pending = {}

    def confirm(self, expected):
        token = object()
        self.pending[token] = expected
        return token

    def consume(self, expected, token):
        if self.pending.get(token) != expected:
            raise ValueError("missing, changed or spent confirmation")
        del self.pending[token]
        return True


@pytest.fixture(params=["claude", "codex"])
def reply(request, chat, jobs, signer, monkeypatch, capsys):
    store = chat["store"]
    path = jobs / JOB
    head = "c" * 40
    decision = path / "decision.md"
    decision.write_text(decision.read_text().replace("KIND: POLICY", f"KIND: POLICY\nHEAD: {head}"))
    (path / "spec.md").write_text("Synthetic specification.\n")
    doc = F.load(JOB)
    question = F.chat_question(doc)
    doc.update(asked_q=F.chat_qhash(question), pr=5, pushed_head=head)
    F.save(doc)
    answer = "Only for synthetic examples."
    if request.param == "claude":
        prepare_choice(chat, monkeypatch, capsys)
        write_transcript(chat["tp"], ask_entries(ASK_Q, {"questions": [ASK_Q], "answers": {Q1: answer}}))
    else:
        rec = {"source": "codex", "id": JOB, "session_id": SID, "tool_use_id": "d" * 32,
               "chain": codex_parents(), "question": question, "answer": answer, "options": [],
               "field": "custom", "binding": F.dialog_binding(doc), "deferred_at": None, "ts": LATER}
        H.append(dict(rec, sha256=F.chat_sha(rec)))
    doc = store.get(JOB)
    assert len(F.chat_answers(doc, F.epoch(ASKED))["accepted"]) == 1
    target = Assignment("nous", F.CTX.GH_REPO, JOB, F.CTX.JOB_URL + JOB, "att", "GOO-1",
                        "fixture-GOO-1", "team", "project", doc["rev"], doc["write_token"])
    node = sign(signer, {"id": "att", "url": target.url, "metadata": doc}, target.relation())
    store.docs[JOB] = deepcopy(doc)
    store._ids = {JOB: "att"}

    class Reader:
        def gql(self, query, variables):
            assert variables == {"u": target.url}
            return {"attachmentsForURL": {"nodes": [node], "pageInfo": {"hasNextPage": False}}}

    asked = prompts(monkeypatch)
    monkeypatch.setattr(sys, "argv", ["factory", "answers", JOB])
    confirmation = Confirmation()
    check = ReplyComparison(F, target, Reader(), signer.ALLOWED, confirmation.consume)
    before = snapshot(store, jobs)
    yield check, confirmation, asked, request.param
    assert snapshot(store, jobs) == before and not store.removed
    assert F._OWNER_GRANT["job"] is None


def test_reply_needs_a_separate_exact_confirmation(reply, signer):
    check, owner, asked, client = reply
    expected = check.request()
    fields = json.loads(expected)
    assert fields["client"] == client and fields["session"] == SID and fields["job"] == JOB
    assert b"Only for synthetic examples" not in expected
    with pytest.raises(ValueError, match="resolve"):
        signer.operation(fields)
    with pytest.raises(ValueError):
        check.compare(object())
    for key in ("operation", "assignment_sha256", "answer_sha256", "question_sha256", "session", "client",
                "event_sha256", "job", "repo", "phase", "head", "spec_sha256", "state_sha256", "rev"):
        changed = dict(fields, **{key: str(fields[key]) + "x"})
        with pytest.raises(ValueError, match="changed"):
            check.compare(owner.confirm(canonical(changed)))
    token = owner.confirm(expected)
    assert check.compare(token) is None
    with pytest.raises(ValueError, match="spent"):
        check.compare(token)
    assert "phase escalated" in asked[-1][1] and "Only for synthetic examples" not in str(asked)


def test_native_checks_and_state_races(reply, jobs, monkeypatch):
    check, owner, _, _ = reply
    token = owner.confirm(check.request())
    with monkeypatch.context() as m:
        m.setattr(sys, "argv", ["factory", "resolve", JOB])
        with pytest.raises(ValueError):
            check.compare(token)
    with monkeypatch.context() as m:
        m.setattr(F, "owner_terminal", lambda: False)
        with pytest.raises(ValueError):
            check.compare(token)
    with monkeypatch.context() as m:
        m.setattr(F, "_owner_authenticate", lambda _: False)
        with pytest.raises(SystemExit):
            check.compare(token)
    with monkeypatch.context() as m:
        m.setitem(F._OWNER_GRANT, "job", JOB)
        with pytest.raises(ValueError):
            check.compare(token)
    with monkeypatch.context() as m:
        m.setattr(F, "_owner_authenticate", lambda _: (jobs / JOB / "spec.md").write_text("Different"))
        with pytest.raises(ValueError):
            check.compare(token)
    assert token in owner.pending
    (jobs / JOB / "spec.md").write_text("Synthetic specification.\n")
    consume = check.consume

    def race(expected, grant):
        consume(expected, grant)
        (jobs / JOB / "spec.md").write_text("Different")
        return True

    check.consume = race
    with pytest.raises(ValueError):
        check.compare(token)
    (jobs / JOB / "spec.md").write_text("Synthetic specification.\n")
    assert token not in owner.pending


def test_a_different_locally_accepted_choice_has_no_independent_confirmation(reply, chat):
    check, owner, _, client = reply
    token = owner.confirm(check.request())
    answer = "Different synthetic choice."
    if client == "claude":
        write_transcript(chat["tp"], ask_entries(ASK_Q, {"questions": [ASK_Q], "answers": {Q1: answer}}))
    else:
        receipt = F.owner_chat_dir() / f"{JOB}.jsonl"
        event = json.loads(receipt.read_text())
        event["answer"] = answer
        receipt.write_text(json.dumps(dict(event, sha256=F.chat_sha(event))) + "\n")
    assert F.chat_answers(F.load(JOB), F.epoch(ASKED))["accepted"][0]["rec"]["answer"] == answer
    with pytest.raises(ValueError, match="changed"):
        check.compare(token)
    assert token in owner.pending


def test_missing_confirmation_and_unsigned_state(reply, chat):
    check, owner, _, _ = reply
    token = owner.confirm(check.request())
    check.consume = lambda *args: None
    with pytest.raises(ValueError, match="unconfirmed"):
        check.compare(token)
    check.consume = owner.consume
    state = chat["store"].docs[JOB]
    signature = state.pop("shadow_signature")
    try:
        with pytest.raises(ValueError, match="writer"):
            check.compare(token)
        assert token in owner.pending
    finally:
        state["shadow_signature"] = signature
