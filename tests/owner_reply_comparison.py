"""Synthetic local and Linear replies with independently signed shared state. No live clients."""
from copy import deepcopy
import json
import sys

import pytest

from owner_grant_consumer import Assignment, F, jobs, prompts, sign, signer, snapshot  # noqa: F401
from test_owner_chat import (ASKED, ASK_Q, H, JOB, LATER, Q1, SID, ask_entries, chat,  # noqa: F401
                             codex_parents, prepare_choice, write_transcript)
from owner_consumer import canonical
from owner_reply import LinearReplyComparison, ReplyComparison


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


class LinearConfirmation(Confirmation):
    """Simulated protected event log independent of the shared Linear account."""
    human = object()

    def __init__(self):
        super().__init__()
        self.spent = set()

    def confirm(self, expected, actor=human, purpose="ordinary reply"):
        return super().confirm((actor, purpose, expected))

    def consume(self, expected, token):
        event = json.loads(expected)
        identity = event["issue"], event["comment"]
        if identity in self.spent:
            raise ValueError("spent event")
        # Only the attester sees the authenticated origin and the owner's intent.
        super().consume((self.human, "ordinary reply", expected), token)
        self.spent.add(identity)
        return True


@pytest.fixture(params=[("claude", "POLICY"), ("codex", "POLICY")])
def reply(request, chat, jobs, signer, monkeypatch, capsys):
    client, kind = request.param
    store = chat["store"]
    path = jobs / JOB
    head = "c" * 40
    decision = path / "decision.md"
    decision.write_text(decision.read_text().replace("KIND: POLICY", f"KIND: {kind}\nHEAD: {head}"))
    (path / "spec.md").write_text("Synthetic specification.\n")
    doc = F.load(JOB)
    question = F.chat_question(doc)
    doc.update(kind=kind, asked_q=F.chat_qhash(question), pr=5, pushed_head=head)
    F.save(doc)
    answer = "Only for synthetic examples."
    if client == "claude":
        prepare_choice(chat, monkeypatch, capsys)
        write_transcript(chat["tp"], ask_entries(ASK_Q, {"questions": [ASK_Q], "answers": {Q1: answer}}))
    elif client == "codex":
        rec = {"source": "codex", "id": JOB, "session_id": SID, "tool_use_id": "d" * 32,
               "chain": codex_parents(), "question": question, "answer": answer, "options": [],
               "field": "custom", "binding": F.dialog_binding(doc), "deferred_at": None, "ts": LATER}
        H.append(dict(rec, sha256=F.chat_sha(rec)))
    doc = store.get(JOB)
    if client == "linear":
        root = F.question_id(doc)
        common = dict(user=store.viewer_id(), bot=False, editedAt=None)
        store.notes["GOO-1"] = [
            dict(common, id=root, parentId=None, body=F.question_body(doc), createdAt=ASKED),
            dict(common, id="reply", parentId=root, body=answer, createdAt=LATER),
        ]
    else:
        assert len(F.chat_answers(doc, F.epoch(ASKED))["accepted"]) == 1
    target = Assignment("nous", F.CTX.GH_REPO, JOB, F.CTX.JOB_URL + JOB, "att", "GOO-1",
                        "fixture-GOO-1", "team", "project", doc["rev"], doc["write_token"])
    node = sign(signer, {"id": "att", "url": target.url, "metadata": doc}, target.relation())
    store.docs[JOB] = deepcopy(doc)
    store._ids = {JOB: "att"}

    class Reader:
        def comments(self, issue):
            assert issue == target.issue
            return deepcopy(store.notes[target.identifier])

        def gql(self, query, variables):
            assert variables == {"u": target.url}
            return {"attachmentsForURL": {"nodes": [node], "pageInfo": {"hasNextPage": False}}}

    asked = prompts(monkeypatch)
    monkeypatch.setattr(sys, "argv", ["factory", "answers", JOB])
    confirmation = LinearConfirmation() if client == "linear" else Confirmation()
    comparison = LinearReplyComparison if client == "linear" else ReplyComparison
    check = comparison(F, target, Reader(), signer.ALLOWED, confirmation.consume)
    before = snapshot(store, jobs)
    yield check, confirmation, asked, client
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


@pytest.mark.parametrize("reply", [("claude", "POLICY"), ("codex", "POLICY"), ("linear", "POLICY")], indirect=True)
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


@pytest.mark.parametrize("reply", [("claude", "DEFECT"), ("codex", "DEFECT"), ("linear", "DEFECT")], indirect=True)
class TestDefect:
    def test_exact_reply_only_once_without_dispatch(self, reply, monkeypatch):
        check, owner, _, _ = reply
        monkeypatch.setattr(F, "dispatch", lambda *a: pytest.fail("comparison must never dispatch"))
        token = owner.confirm(check.request())
        for op in ("resolve", "reopen", "adopt", "authorize-rework"):
            with monkeypatch.context() as m:
                m.setattr(sys, "argv", ["factory", op, JOB])
                with pytest.raises(ValueError, match="terminal check"):
                    check.compare(token)
        assert check.compare(token) is None
        with pytest.raises(ValueError, match="spent"):
            check.compare(token)

    @pytest.mark.parametrize("change", ["sensitive", "active", "hold", "revision"])
    def test_scope_changed_during_confirmation(self, reply, chat, jobs, signer, monkeypatch, change):
        check, owner, _, _ = reply
        target = check.target
        token = owner.confirm(check.request())
        decision = jobs / JOB / "decision.md"
        original = decision.read_text()
        node, = check.reader.gql("", {"u": target.url})["attachmentsForURL"]["nodes"]

        def change_state(_):
            doc = deepcopy(node["metadata"])
            del doc["shadow_signature"]
            if change == "sensitive":
                doc["kind"] = doc["decision"]["kind"] = "SENSITIVE"
                decision.write_text(original.replace("KIND: DEFECT", "KIND: SENSITIVE"))
            elif change == "active":
                doc["escalated_stage"] = "build"
                assert F.active_pr_rework(doc)
            elif change == "hold":
                doc["hold"] = True
            else:
                doc.update(rev=target.revision + 1, write_token="different")
            # Both sources agree and the new signature is valid.
            sign(signer, {"id": target.attachment, "url": target.url, "metadata": doc}, target.relation())
            m.setitem(node, "metadata", doc)
            m.setitem(chat["store"].docs, JOB, deepcopy(doc))
            return True

        reason = "stale or misbound" if change == "revision" else "current ordinary dialog"
        with monkeypatch.context() as m:
            m.setattr(F, "_owner_authenticate", change_state)
            try:
                with pytest.raises(ValueError, match=reason):
                    check.compare(token)
            finally:
                decision.write_text(original)
        assert token in owner.pending


@pytest.mark.parametrize("reply", [("linear", "POLICY"), ("linear", "DEFECT")], indirect=True)
class TestLinear:
    def test_shared_account_is_not_independent_authorship(self, reply, signer, monkeypatch):
        check, owner, asked, _ = reply
        monkeypatch.setattr(F, "dispatch", lambda *a: pytest.fail("never dispatch"))
        expected = check.request()
        fields = json.loads(expected)
        assert fields["command"] == ["answers", JOB] and fields["author"] == F.STORE.viewer_id()
        assert fields["created"] == LATER and fields["comment"] == "reply"
        assert b"Only for synthetic" not in expected
        with pytest.raises(ValueError, match="resolve"):
            signer.operation(fields)
        for actor, purpose in [(fields["author"], "ordinary reply"), (owner.human, "authorize-rework")]:
            with pytest.raises(ValueError, match="changed"):
                check.compare(owner.confirm(expected, actor, purpose))
        token = owner.confirm(expected)
        assert check.compare(token) is None
        for replay in (token, owner.confirm(expected)):
            with pytest.raises(ValueError, match="spent"):
                check.compare(replay)
        assert "Only for synthetic" not in str(asked)

    def test_rejects_stale_or_ambiguous_sources(self, reply, chat, monkeypatch):
        check, _, _, _ = reply
        comments = chat["store"].notes["GOO-1"]
        root, event = comments
        for field, value in [("parentId", "other"), ("user", "other"), ("bot", True),
                             ("createdAt", ASKED), ("editedAt", LATER), ("body", "> quoted only"),
                             ("body", "Owner: session\n(from chat, test, 2026-11-24T11:00:00Z)")]:
            with monkeypatch.context() as m:
                m.setitem(event, field, value)
                with pytest.raises(ValueError):
                    check.request()
        with monkeypatch.context() as m:
            m.setitem(root, "editedAt", LATER)
            with pytest.raises(ValueError):
                check.request()
        with monkeypatch.context() as m:
            m.setattr(check.reader, "comments", lambda _: [root])
            with pytest.raises(ValueError, match="divergent"):
                check.request()
        comments.append(dict(event, id="another"))
        with pytest.raises(ValueError):
            check.request()

    def test_deferred_or_provisional_state_is_ineligible(self, reply, chat, signer, monkeypatch):
        check, _, _, _ = reply
        target = check.target
        node, = check.reader.gql("", {"u": target.url})["attachmentsForURL"]["nodes"]
        deferred = {"scope": F.answer_scope(node["metadata"]), "at": LATER, "deferred": True}
        for key, value in [("answered", deferred), ("provisional", ASKED)]:
            with monkeypatch.context() as m:
                doc = dict(node["metadata"], **{key: value})
                del doc["shadow_signature"]
                sign(signer, {"id": target.attachment, "url": target.url, "metadata": doc}, target.relation())
                m.setitem(node, "metadata", doc)
                m.setitem(chat["store"].docs, JOB, deepcopy(doc))
                with pytest.raises(ValueError, match="fresh ordinary"):
                    check.request()

    def test_reply_changes_during_and_after_confirmation(self, reply, chat, monkeypatch):
        check, owner, _, _ = reply
        root, event = chat["store"].notes["GOO-1"]
        token = owner.confirm(check.request())
        for row, key, value in [(root, "body", root["body"] + " "), (event, "id", "different"),
                                (event, "createdAt", "2026-11-24T11:01:00Z"),
                                (event, "body", "> example\n" + event["body"]), (event, "body", "Different")]:
            with monkeypatch.context() as m:
                m.setattr(F, "_owner_authenticate", lambda _: m.setitem(row, key, value) or True)
                with pytest.raises(ValueError, match="changed"):
                    check.compare(token)
        assert token in owner.pending

        def race(expected, grant):
            owner.consume(expected, grant)
            event["editedAt"] = LATER
            return True

        check.consume = race
        with pytest.raises(ValueError):
            check.compare(token)
        assert token not in owner.pending
