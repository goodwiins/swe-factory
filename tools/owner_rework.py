"""Inactive comparison for authorize-rework and cap --repair. No runtime integration."""
from dataclasses import dataclass
import os
import re
import threading

from owner_consumer import Assignment, _SignedStore, _read_state, canonical, digest


def _previous_review(engine, job_fd, rnd):
    """Pin the optional cross-model review that cap_repair checks before a fresh spend."""
    name = "review-xmodel.md"
    try:
        folder = engine._artifact_round_fd(job_fd, f"round-{rnd - 1}")
        try:
            size = os.stat(name, dir_fd=folder, follow_symlinks=False).st_size
            raw = engine._artifact_raw(folder, name)
        finally:
            os.close(folder)
    except FileNotFoundError:
        return None
    if raw is None or len(raw) != size:
        raise ValueError("incomplete previous cross-model review")
    return digest(raw)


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

    def _inputs(self, doc, rnd=None):
        engine, plan = self.engine, self.plan
        target, head = plan.target, doc.get("pushed_head")
        if (engine.CTX.REPO_NAME != target.repo or engine.CTX.GH_REPO != target.github
                or engine.CTX.JOB_URL + target.job != target.url or engine._OWNER_GRANT["job"] is not None
                or doc.get("home") != engine.host() or doc.get("hold")
                or type(plan.rounds) is not int or not 1 <= plan.rounds <= engine.MAX_REPAIR_ROUNDS
                or not doc.get("pr") or not re.fullmatch("[0-9a-f]{40}", head or "")):
            raise ValueError("expected a repair on its home Mac with a pushed PR")
        if rnd is None and (doc.get("phase") != "escalated" or doc.get("escalated_stage") != "review"
                            or engine.escalation_kind(doc, local=False) != "DEFECT"):
            raise ValueError("expected a parked review DEFECT on its home Mac")
        fd = engine._artifact_job_fd(target.job)
        try:
            raw = engine._artifact_raw(fd, "spec.md")
        finally:
            os.close(fd)
        if not raw or len(raw) >= 4 * engine.DOC_MAX or digest(raw) != plan.spec_sha:
            raise ValueError("missing or changed agreed spec")
        sha, allowed = engine.rework_spec(target.job)
        if sha != plan.spec_sha or engine.provisional_problem(doc):
            raise ValueError("missing or changed agreed spec")
        prior = doc.get("review_rework")
        if prior is not None and (not isinstance(prior, dict) or prior.get("source") != "owner-terminal"
                or prior.get("spec_sha") != plan.spec_sha or not isinstance(prior.get("uses"), list)):
            raise ValueError("invalid repair authorization")
        if rnd is None and prior and (not prior.get("invalidated_at") or len(prior["uses"]) >= plan.rounds):
            raise ValueError("cannot renew this repair authorization")
        local = engine.merge(doc, engine.read_local(target.job))
        if engine.head(local) != head or engine.pr_head(doc) != head:
            raise ValueError("repair head changed")
        expected = {"assignment": dict(vars(target)), "state_sha256": digest(canonical(doc)),
                    "head": head, "host": doc["home"], "spec_sha": plan.spec_sha, "rounds": plan.rounds}
        if rnd is not None:
            return {**expected, **self._spend_inputs(local, rnd, allowed)}
        return {**expected, "argv": plan.argv(), "used": len(engine.review_rework_uses(doc))}

    def _spend_inputs(self, doc, rnd, allowed):
        engine, plan = self.engine, self.plan
        job, head = plan.target.job, doc["pushed_head"]
        grant = engine.active_repair_grant(doc)
        uses = grant.get("uses")
        if (doc.get("phase") != "approve" or type(doc.get("round")) is not int or doc["round"] != rnd
                or grant.get("host") != doc["home"]
                or type(grant.get("rounds")) is not int or grant["rounds"] != plan.rounds
                or not isinstance(uses, list) or len(uses) > plan.rounds
                or any(not isinstance(old, dict) or type(old.get("round")) is not int for old in uses)):
            raise ValueError("missing or mismatched active repair authorization")
        files = sorted(engine.changed_files({**doc, "branch": head}, include_rename_sources=True))
        if set(files) - allowed:
            raise ValueError("candidate outside the agreed repair scope")
        # Bind all local evidence across signing, including the text beyond the verdict.
        lenses = doc.get("lenses_round", {}).get(str(rnd))
        recorded = doc.get("verdicts", {}).get(str(rnd))
        if (not isinstance(lenses, list) or not isinstance(recorded, dict)
                or any(not isinstance(recorded.get(lens), dict) for lens in lenses)):
            raise ValueError("missing signed repair reviews")
        cap = doc.get("max_rounds") or engine.MAX_ROUNDS
        fd = engine._artifact_job_fd(job)
        try:
            # A confirmed retry returns before the native previous-head check.
            previous = _previous_review(engine, fd, rnd) if cap == rnd else None
            evidence = [engine._artifact_raw(fd, "decision.md")]
            folder = engine._artifact_round_fd(fd, f"round-{rnd}")
            try:
                evidence.extend(engine._artifact_raw(folder, f"review-{lens}.md") for lens in lenses)
            finally:
                os.close(folder)
        finally:
            os.close(fd)
        if any(not raw or len(raw) >= 4 * engine.DOC_MAX for raw in evidence):
            raise ValueError("incomplete repair evidence")
        changes = [lens for lens in lenses if recorded[lens].get("verdict") == "CHANGES"]
        found = engine.round_findings(job, rnd, changes) or []
        if not found or any(f["file"] not in allowed for f in found):
            raise ValueError("missing findings or finding outside the agreed repair scope")
        # Reconstruct the exact use independently of the candidate handed to save.
        signatures = set()
        for finding in found:
            note = engine.FINDING_LOC.sub("", finding["text"].splitlines()[0])
            headline = re.sub(r"`|\[P\d+\]", "", note, flags=re.I)
            signatures.add(digest((finding["file"] + "\n" + " ".join(headline.casefold().split())).encode()))
        use = dict(round=rnd, head=head, base=doc["base_sha"], findings=len(engine.dedupe_findings(found)),
                   signatures=sorted(signatures), sites=sorted({f"{f['file']}:{f['line']}" for f in found}))
        retry = bool(uses and cap == rnd + 1 and {k: v for k, v in uses[-1].items() if k != "at"} == use)
        earlier = [old["round"] for old in (uses[:-1] if retry else uses)]
        if (not retry and (cap != rnd or len(uses) >= plan.rounds)
                or earlier != sorted(set(earlier)) or any(not 0 < n < rnd for n in earlier)):
            raise ValueError("exhausted repair budget or inconsistent prior rounds")
        return {"argv": ["cap", job, str(rnd), "--repair"], "round": rnd, "use": use, "retry": retry,
                "files": files, "evidence": [digest(raw) for raw in evidence], "previous_xmodel": previous}

    def _reconstruct(self, journal, writer, rnd=None):
        target, state = journal.current()
        if target != self.plan.target or target != self.checkpoint:
            raise ValueError("stale repair assignment")
        doc = _read_state(self.engine, target, self.reader, self.allowed_signers, writer)
        if digest(canonical(doc)) != state:
            raise ValueError("checkpoint metadata mismatch")
        return self._inputs(doc, rnd), doc

    def request(self):
        with self.checkpoints.locked() as journal:
            return canonical(self._reconstruct(journal, self.engine.STORE)[0])

    def spend(self, rnd):
        """Run the terminal path. The native dispatcher alone decides whether to ask the owner."""
        runtime = self.engine
        with self.checkpoints.locked() as journal:
            if (type(rnd) is not int or rnd < 1 or threading.active_count() != 1
                    or not runtime.owner_terminal()):
                raise ValueError("expected an isolated terminal repair command")
            store, cache = runtime.STORE, runtime.write_local
            expected, confirmed = self._reconstruct(journal, store, rnd)
            if runtime.sys.argv[1:] != expected["argv"]:
                raise ValueError("unexpected repair command")
            adapter = _ReworkStore(self, expected, confirmed, journal)
            runtime.STORE, runtime.write_local = adapter, adapter.write_local
            try:
                runtime.dispatch(runtime.repo_flag(expected["argv"]))
                if expected["retry"]:
                    if self._reconstruct(journal, store, rnd)[0] != expected:
                        raise ValueError("repair changed during retry")
                elif self.checkpoint == self.plan.target:
                    raise ValueError("missing confirmed repair spend")
            finally:
                runtime.STORE, runtime.write_local = store, cache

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
        prior = self.confirmed.get("review_rework")
        after = dict(self.confirmed)
        if "use" in self.expected:
            uses = record.get("uses") or []
            if self.expected["retry"] or not uses:
                raise ValueError("unexpected repair transition")
            at = uses[-1].get("at")
            after["max_rounds"] = self.expected["round"] + 1
            after["review_rework"] = {**prior, "uses": [*prior["uses"], {**self.expected["use"], "at": at}]}
        else:
            if not self.spent:
                raise ValueError("missing repair approval")
            at = record.get("at")
            approved = dict(source="owner-terminal", spec_sha=self.expected["spec_sha"], uses=[])
            if prior:
                history = {k: prior[k] for k in ("at", "host", "rounds", "invalidated_at")}
                approved.update(prior, renewals=[*prior.get("renewals", []), history])
                del approved["invalidated_at"]
            approved.update(host=self.expected["host"], rounds=self.expected["rounds"], at=at)
            after["review_rework"] = approved
        if (self.current != self.expected["state_sha256"]
                or not isinstance(at, str) or not engine.epoch(at)
                or candidate.get("updated_by") != self.expected["host"]
                or type(candidate.get("updated_at")) is not int):
            raise ValueError("invalid repair write")
        # Everything except native write bookkeeping must match the approved transition.
        del after["shadow_signature"]
        for key in ("rev", "write_token", "updated_by", "updated_at"):
            after[key] = candidate[key]
        if canonical(after) != canonical(candidate):
            raise ValueError("unexpected repair transition")

    def _before_publish(self, candidate):
        if (self.consumer.engine.sys.argv[1:] != self.expected["argv"]
                or self.consumer._inputs(self.confirmed, self.expected.get("round")) != self.expected):
            raise ValueError("repair changed before publication")
