"""Inactive comparison for authorize-rework. No command issuer or runtime integration."""
from dataclasses import dataclass
import os
import re
import threading

from owner_consumer import Assignment, _SignedStore, _read_state, canonical, digest


@dataclass(frozen=True)
class Rework:
    target: Assignment
    spec_sha: str  # independently agreed bytes, never inferred from the requester's checkout
    rounds: int

    def argv(self):
        return ["authorize-rework", self.target.job, str(self.rounds)]


class ReworkComparison:
    """An isolated dispatcher with independently supplied inputs and a simulated approval."""

    def __init__(self, engine, plan, reader, allowed_signers, consume, *, sign_state, update, checkpoints):
        self.engine, self.plan = engine, plan
        self.reader, self.allowed_signers = reader, allowed_signers
        self.consume, self.sign_state, self.update = consume, sign_state, update
        self.checkpoints, self.checkpoint = checkpoints, checkpoints.load()

    def _inputs(self, doc):
        engine, plan = self.engine, self.plan
        target, head = plan.target, doc.get("pushed_head")
        if (engine.CTX.REPO_NAME != target.repo or engine.CTX.GH_REPO != target.github
                or engine.CTX.JOB_URL + target.job != target.url or engine._OWNER_GRANT["job"] is not None
                or doc.get("phase") != "escalated" or doc.get("escalated_stage") != "review"
                or engine.escalation_kind(doc, local=False) != "DEFECT"
                or doc.get("home") != engine.host() or doc.get("hold")
                or type(plan.rounds) is not int or not 1 <= plan.rounds <= engine.MAX_REPAIR_ROUNDS
                or not doc.get("pr") or not re.fullmatch("[0-9a-f]{40}", head or "")):
            raise ValueError("expected a parked review DEFECT on its home Mac")
        fd = engine._artifact_job_fd(target.job)
        try:
            raw = engine._artifact_raw(fd, "spec.md")
        finally:
            os.close(fd)
        if (not raw or len(raw) >= 4 * engine.DOC_MAX or digest(raw) != plan.spec_sha
                or engine.rework_spec(target.job)[0] != plan.spec_sha or engine.provisional_problem(doc)):
            raise ValueError("missing or changed agreed spec")
        prior = doc.get("review_rework")
        if prior is not None and (not isinstance(prior, dict) or not prior.get("invalidated_at")
                or prior.get("source") != "owner-terminal" or prior.get("spec_sha") != plan.spec_sha
                or not isinstance(prior.get("uses"), list) or len(prior["uses"]) >= plan.rounds):
            raise ValueError("cannot renew this repair authorization")
        if (engine.head(engine.merge(doc, engine.read_local(target.job))) != head
                or engine.pr_head(doc) != head):
            raise ValueError("repair head changed")
        return {"argv": plan.argv(), "assignment": dict(vars(target)), "state_sha256": digest(canonical(doc)),
                "head": head, "host": doc["home"], "spec_sha": plan.spec_sha, "rounds": plan.rounds,
                "used": len(engine.review_rework_uses(doc))}

    def _reconstruct(self, journal, writer):
        target, state = journal.current()
        if target != self.plan.target or target != self.checkpoint:
            raise ValueError("stale repair assignment")
        doc = _read_state(self.engine, target, self.reader, self.allowed_signers, writer)
        if digest(canonical(doc)) != state:
            raise ValueError("checkpoint metadata mismatch")
        return self._inputs(doc), doc

    def request(self):
        with self.checkpoints.locked() as journal:
            return canonical(self._reconstruct(journal, self.engine.STORE)[0])

    def apply(self, token):
        runtime = self.engine
        with self.checkpoints.locked() as journal:
            if (threading.active_count() != 1 or not runtime.owner_terminal()
                    or runtime.sys.argv[1:] != self.plan.argv()):
                raise ValueError("expected an isolated owner authorize-rework command")
            native, store, cache = runtime.is_owner, runtime.STORE, runtime.write_local
            expected, confirmed = self._reconstruct(journal, store)
            adapter = _ReworkStore(self, expected, confirmed, journal)

            def guarded(doc, *lines):
                shared = {k: v for k, v in doc.items() if k not in runtime.LOCAL_FIELDS}
                if (adapter.spent or canonical(shared) != canonical(confirmed)
                        or runtime.sys.argv[1:] != expected["argv"] or runtime._OWNER_GRANT["job"] is not None
                        or lines != ("spec sha256 " + expected["spec_sha"],) or not native(doc, *lines)
                        or self._reconstruct(journal, store)[0] != expected):
                    raise ValueError("repair refused or changed during owner confirmation")
                if self.consume(canonical(expected), token) is not True:
                    raise ValueError("missing or spent repair approval")
                if self._reconstruct(journal, store)[0] != expected:
                    raise ValueError("repair changed during redemption")
                adapter.spent = True
                return True

            runtime.is_owner, runtime.STORE, runtime.write_local = guarded, adapter, adapter.write_local
            try:
                runtime.dispatch(runtime.repo_flag(expected["argv"]))
                if not adapter.spent or self.checkpoint == self.plan.target:
                    raise ValueError("repair authorization did not complete")
            finally:
                runtime.is_owner, runtime.STORE, runtime.write_local = native, store, cache


class _ReworkStore(_SignedStore):
    grant_job = None  # Never use resolve's nested grant.
    spent = False

    def __init__(self, consumer, expected, confirmed, journal):
        super().__init__(consumer, expected, confirmed, journal)
        self.confirmed = confirmed

    def put_doc(self, *args, **kwargs):
        # Native save may try to publish changed artifacts before STORE.write.
        raise ValueError("repair authorization cannot publish documents")

    def _validate_change(self, candidate):
        engine = self.consumer.engine
        record = candidate.get("review_rework") or {}
        at = record.get("at")
        if (not self.spent or self.current != self.expected["state_sha256"]
                or not isinstance(at, str) or not engine.epoch(at)
                or candidate.get("updated_by") != self.expected["host"]
                or type(candidate.get("updated_at")) is not int):
            raise ValueError("invalid repair write")
        prior = self.confirmed.get("review_rework")
        approved = dict(source="owner-terminal", spec_sha=self.expected["spec_sha"], uses=[])
        if prior:
            history = {k: prior[k] for k in ("at", "host", "rounds", "invalidated_at")}
            approved.update(prior, renewals=[*prior.get("renewals", []), history])
            del approved["invalidated_at"]
        approved.update(host=self.expected["host"], rounds=self.expected["rounds"], at=at)
        # Everything except native write bookkeeping must match the approved transition.
        after = {**self.confirmed, "review_rework": approved}
        del after["shadow_signature"]
        for key in ("rev", "write_token", "updated_by", "updated_at"):
            after[key] = candidate[key]
        if canonical(after) != canonical(candidate):
            raise ValueError("unexpected repair transition")

    def _before_publish(self, candidate):
        if (self.consumer.engine.sys.argv[1:] != self.expected["argv"]
                or self.consumer._inputs(self.confirmed) != self.expected):
            raise ValueError("repair changed before publication")
