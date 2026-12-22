"""Inactive GOO-1079 comparison. No issuer, dispatcher, CLI or writes."""
import re

from owner_consumer import canonical, digest, read_state


class ReplyComparison:
    """A protected caller supplies all dependencies, including a one-use consumer.

    consume(expected_bytes, token) must independently check the exact confirmed
    bytes and atomically spend the token. Only an explicit True confirms it.
    The resolve signer does not support these requests.
    """

    def __init__(self, engine, target, reader, allowed_signers, consume):
        self.engine = engine
        self.target = target
        self.reader = reader
        self.allowed_signers = allowed_signers
        self.consume = consume

    def request(self):
        """Return an immutable comparison key. A local dialog is only a candidate."""
        return self._snapshot()[1]

    def _snapshot(self):
        engine, target = self.engine, self.target
        if (engine.sys.argv[1:] != ["answers", target.job]
                or engine._OWNER_GRANT["job"] is not None or not engine.owner_terminal()):
            raise ValueError("expected a separate terminal check for this job")
        doc = read_state(engine, target, self.reader, self.allowed_signers)
        head = doc.get("pushed_head")
        if (engine.CTX.REPO_NAME != target.repo or engine.CTX.GH_REPO != target.github
                or not engine.dialog_consistent(doc)
                or engine.dialog_unavailable(doc) or not doc.get("asked_q") or engine.question_changed(doc)
                or doc.get("asked_local") is not None or engine.active_pr_rework(doc)
                or not isinstance(head, str) or not re.fullmatch("[0-9a-f]{40}", head)
                or (doc.get("decision") or {}).get("head") != head):
            raise ValueError("expected a current ordinary dialog on the recorded head")
        spec = engine.file_sha(engine.JOBS / target.job / "spec.md")
        question = engine.chat_question(doc)
        asked = engine.epoch(engine.answer_scope(doc)["asked"])
        if not spec or not question or not asked:
            raise ValueError("missing specification or question")
        rows = engine.chat_answers(doc, asked)
        if rows["rejected"] or len(rows["accepted"]) != 1:
            raise ValueError("expected one unambiguous local dialog")
        row, = rows["accepted"]
        rec = row["rec"]
        if (rec["id"] != target.job or not engine.dialog_record(rec) or row["used"]
                or engine.CHAT_MARKER.sub("", rec["question"]).strip() != question):
            raise ValueError("expected a complete unused reply for this question")
        # Claude preflight checksums predate the answer. Include the completed
        # result, its notes, the options and the exact client event as well.
        return doc, canonical({
            "assignment_sha256": digest(canonical(vars(target))),
            "operation": "owner-reply-shadow-v1", "repo": target.repo, "job": target.job,
            "client": {"ask": "claude", "codex": "codex"}[rec["source"]], "session": rec["session_id"],
            "phase": doc["phase"], "rev": doc["rev"], "head": head, "spec_sha256": spec,
            "question_sha256": digest(question.encode()), "answer_sha256": digest(rec["answer"].encode()),
            "event_sha256": digest(canonical([rec, row["entry"], row["t"]])),
            "state_sha256": digest(canonical(doc)),
        })

    def compare(self, token):
        """Exercise both gates. A match never invokes answers or grants authority."""
        doc, expected = self._snapshot()
        if (not self.engine.is_owner(doc, "shadow reply sha256 " + digest(expected))
                or self.request() != expected):
            raise ValueError("reply changed during owner confirmation")
        if self.consume(expected, token) is not True or self.request() != expected:
            raise ValueError("reply redemption unconfirmed or stale")
