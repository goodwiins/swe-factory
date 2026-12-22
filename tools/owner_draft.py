"""Inactive comparison for pr-create JOB --confirm-absent. No CLI or approval issuer."""
from copy import deepcopy
import re
import threading

from owner_consumer import _SignedStore, _read_state, canonical, digest


class DraftComparison:
    """The isolated dispatcher and all dependencies belong to the trusted caller."""

    def __init__(self, engine, target, reader, allowed_signers, consume, *, sign_state, update, checkpoints):
        self.engine, self.target = engine, target
        self.reader, self.allowed_signers = reader, allowed_signers
        self.consume, self.sign_state, self.update = consume, sign_state, update
        self.checkpoints, self.checkpoint = checkpoints, checkpoints.load()

    def _reconstruct(self, journal, writer):
        engine, target = self.engine, self.target
        current, state = journal.current()
        if (target != current or target != self.checkpoint or engine._OWNER_GRANT["job"] is not None
                or engine.CTX.REPO_NAME != target.repo or engine.CTX.GH_REPO != target.github
                or engine.CTX.JOB_URL + target.job != target.url):
            raise ValueError("wrong draft assignment")
        # The provider may reuse nested objects, including draft_intent, on a later read.
        doc = deepcopy(_read_state(engine, target, self.reader, self.allowed_signers, writer))
        if digest(canonical(doc)) != state:
            raise ValueError("checkpoint metadata mismatch")
        intent = doc.get("draft_intent")
        if (not isinstance(intent, dict)
                or set(intent) != {"repository", "head_branch", "head_sha", "base", "marker"}
                or not doc.get("branch") or not doc.get("base")
                or not re.fullmatch("[0-9a-f]{40}", doc.get("pushed_head") or "")
                or intent["head_sha"] != doc["pushed_head"] or intent["base"] != doc["base"].split("/", 1)[-1]
                or not isinstance(intent["marker"], str)
                or not re.fullmatch(r"<!-- swe-factory-draft:[0-9a-f]{32} -->", intent["marker"])):
            raise ValueError("missing or inconsistent draft intent")
        engine.draft_clearable(doc)
        return {"argv": ["pr-create", target.job, "--confirm-absent"], "assignment": vars(target).copy(),
                "state_sha256": state, "host": doc["home"], "intent": intent}, doc

    def request(self):
        with self.checkpoints.locked() as journal:
            return canonical(self._reconstruct(journal, self.engine.STORE)[0])

    def apply(self, token):
        runtime = self.engine
        with self.checkpoints.locked() as journal:
            if threading.active_count() != 1 or not runtime.owner_terminal():
                raise ValueError("expected an isolated owner terminal")
            lookup, store, cache = runtime.draft_candidates, runtime.STORE, runtime.write_local
            expected, confirmed = self._reconstruct(journal, store)
            if runtime.sys.argv[1:] != expected["argv"]:
                raise ValueError("wrong draft command")
            adapter = _DraftStore(self, expected, confirmed, journal)

            def guarded(doc):
                # Native confirm_draft_absent reaches this point after is_owner
                # and while holding the job writer lock. It decides which PRs block.
                shared = {k: v for k, v in doc.items() if k not in runtime.LOCAL_FIELDS}
                if adapter.rows is not None or canonical(shared) != canonical(confirmed):
                    raise ValueError("unexpected draft lookup")
                adapter.recheck()
                if self.consume(canonical(expected), token) is not True:
                    raise ValueError("missing or spent draft confirmation")
                adapter.recheck()
                rows = lookup(doc)
                if any(row.get("state") not in ("OPEN", "CLOSED", "MERGED")
                       or not isinstance(row.get("body"), str) for row in rows):
                    raise ValueError("incomplete draft lookup")
                adapter.rows = canonical(rows)
                return rows

            runtime.draft_candidates, runtime.STORE, runtime.write_local = guarded, adapter, adapter.write_local
            try:
                runtime.dispatch(expected["argv"])
                if self.checkpoint == self.target:
                    raise ValueError("draft confirmation did not complete")
            finally:
                runtime.draft_candidates, runtime.STORE, runtime.write_local = lookup, store, cache


class _DraftStore(_SignedStore):
    grant_job = None

    def __init__(self, consumer, expected, confirmed, journal):
        super().__init__(consumer, expected, confirmed, journal)
        self.confirmed, self.lookup, self.rows = confirmed, consumer.engine.draft_candidates, None

    def put_doc(self, *args, **kwargs):
        raise ValueError("draft confirmation cannot publish documents")

    def recheck(self):
        engine = self.consumer.engine
        if (engine.job_writer_lock(self.consumer.target.job).fd is None
                or engine.sys.argv[1:] != self.expected["argv"]
                or self.consumer._reconstruct(self.journal, self.store)[0] != self.expected):
            raise ValueError("draft changed or writer lock missing")

    def _validate_change(self, candidate):
        if (self.rows is None or self.current != self.expected["state_sha256"]
                or candidate.get("updated_by") != self.expected["host"]
                or type(candidate.get("updated_at")) is not int):
            raise ValueError("invalid draft update")
        after = self.confirmed.copy()
        del after["shadow_signature"], after["draft_intent"]
        for key in ("rev", "write_token", "updated_by", "updated_at"):
            after[key] = candidate[key]
        if canonical(after) != canonical(candidate):
            raise ValueError("unexpected draft transition")

    def _before_publish(self, candidate):
        # Reuse the exact filtered list that the native check accepted. A
        # changed list, even an unrelated closed PR, needs a fresh comparison.
        self.recheck()
        if canonical(self.lookup(self.confirmed)) != self.rows:
            raise ValueError("GitHub drafts changed during signing")
        self.recheck()
