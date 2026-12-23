"""Inactive GOO-1079 and GOO-1118 comparisons. No issuer, dispatcher, CLI or writes."""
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
        """Return an immutable comparison key. A shared account or local receipt is only a candidate."""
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
        return doc, canonical({
            "assignment_sha256": digest(canonical(vars(target))),
            "repo": target.repo, "job": target.job,
            "phase": doc["phase"], "rev": doc["rev"], "head": head, "spec_sha256": spec,
            "question_sha256": digest(question.encode()), "state_sha256": digest(canonical(doc)),
            **self._event(doc, asked, question),
        })

    def _event(self, doc, asked, question):
        engine, target = self.engine, self.target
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
        return {
            "operation": "owner-reply-shadow-v1",
            "client": {"ask": "claude", "codex": "codex"}[rec["source"]], "session": rec["session_id"],
            "answer_sha256": digest(rec["answer"].encode()),
            "event_sha256": digest(canonical([rec, row["entry"], row["t"]])),
        }

    def compare(self, token):
        """Exercise both gates. A match never invokes answers or grants authority."""
        doc, expected = self._snapshot()
        if (not self.engine.is_owner(doc, "shadow reply sha256 " + digest(expected))
                or self.request() != expected):
            raise ValueError("reply changed during owner confirmation")
        if self.consume(expected, token) is not True or self.request() != expected:
            raise ValueError("reply redemption unconfirmed or stale")


class LinearReplyComparison(ReplyComparison):
    """Require independent human authorship of the exact ordinary reply at redemption.

    The protected reader supplies complete LinearStore-format issue comments.
    The shared account id in those rows is a constraint, never proof of origin.
    """

    def _event(self, doc, asked, question):
        engine, target = self.engine, self.target
        if doc.get("answered") or doc.get("provisional") or doc["phase"] != "escalated":
            raise ValueError("expected a fresh ordinary escalation")
        comments = self.reader.comments(target.issue)
        if canonical(comments) != canonical(engine.STORE.comments(target.identifier)):
            raise ValueError("divergent issue comments")
        rows, thread = engine.owner_replies(doc, asked, [], comments)
        if (not thread or len(rows) != 1 or not isinstance(rows[0].get("reply_id"), str)
                or not rows[0]["reply_id"].strip()):
            raise ValueError("expected a single direct reply to the current question")
        row, = rows
        roots = [c for c in comments if c.get("id") == thread]
        replies = [c for c in comments if c.get("parentId") == thread]
        if (len(roots) != 1 or len(replies) != 1 or replies[0]["id"] == thread
                or sum(c.get("id") == row["reply_id"] for c in comments) != 1
                or any(c.get("bot") is not False or c.get("editedAt", True) is not None
                       for c in roots + replies)
                or engine.epoch(roots[0]["createdAt"]) < asked or row["t"] > engine.time.time()
                or not engine.direct_reply(row["body"])):
            raise ValueError("ambiguous or ineligible Linear event")
        return {
            "operation": "linear-reply-shadow-v1", "command": ["answers", target.job],
            "issue": target.issue, "thread": thread, "comment": row["reply_id"],
            "author": replies[0]["user"], "created": row["at"],
            "answer_sha256": digest(row["body"].encode()),
            "event_sha256": digest(canonical([roots[0], replies[0], row])),
        }
