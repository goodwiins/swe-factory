"""Run the source consumer against the isolated Factory dispatcher and temporary keys."""
from copy import deepcopy
from dataclasses import replace
import json
from pathlib import Path
import subprocess
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
sys.path.insert(0, str(Path(__file__).resolve().parent / "plugin"))
sys.path.insert(0, str(Path.cwd()))
from owner_checkpoint import LocalCheckpoint  # noqa: E402
from owner_consumer import canonical, digest  # noqa: E402
from owner_consumer import Assignment, Resolve, ResolveConsumer, STATE_NAMESPACE, read_state  # noqa: E402
from owner_rework import Rework, ReworkComparison  # noqa: E402
from test_owner_grant import signer  # noqa: F401
from test_resolve import F, call, changes_on, esc, jobs, prompts, snapshot  # noqa: F401


REPAIR_SPEC = b"## Files\n- `tests/example.py`\n\n## Decisions needed\nNone.\n"


def prepare_spend(jobs, monkeypatch, case):
    folder = jobs / "j"
    doc = F.load("j")
    head = doc["pushed_head"]
    doc.update(phase="approve", lenses_round={"3": ["code", "security", "xmodel"]})
    for key in ("kind", "escalated_at", "escalated_stage", "pr_review_changes"):
        del doc[key]
    prior = dict(round=2, head="a" * 40, base=doc["base_sha"], at=F.stamp(), findings=1,
                 signatures=["f" * 64], sites=["tests/example.py:2"])
    grant = dict(source="owner-terminal", host=F.host(), at=F.stamp(), spec_sha=digest(REPAIR_SPEC),
                 rounds=1 if case == "exhausted" else 2, uses=[prior])
    if case == "previous":
        previous = folder / "round-2/review-xmodel.md"
        previous.parent.mkdir()
        previous.write_text(f"VERDICT: PASS\nHEAD: {prior['head']}\nBASE: {prior['base']}\n")
    elif case == "invalidated":
        grant["invalidated_at"] = F.stamp()
    elif case == "same-round":
        prior["round"] = doc["round"]
    elif case == "leased":
        doc["lease"] = dict(session="another", host=F.host(), beat=F.now(), expires=F.now() + 100)
    doc["review_rework"] = grant
    (folder / "spec.md").write_bytes(REPAIR_SPEC)
    (folder / "decision.md").write_text(
        f"ESCALATE\nKIND: DEFECT\nHEAD: {head}\nREWORK: REVIEW\n\n## For the human\nFix the record.\n")
    headers = f"HEAD: {head}\nBASE: {doc['base_sha']}\n"
    (folder / "round-3/review-xmodel.md").write_text(f"VERDICT: PASS\n{headers}")
    (folder / "round-3/review-code.md").write_text(
        f"VERDICT: CHANGES\n{headers}\n## Findings\n1. tests/example.py:10 [P1] Keep distinct records\n")
    monkeypatch.setattr(F, "changed_files", lambda d, **kw: ["tests/example.py"])
    F.save(doc)


def sign_state(signer, message, namespace=STATE_NAMESPACE):
    return subprocess.check_output(
        [signer.KEYGEN, "-q", "-Y", "sign", "-n", namespace, "-f", signer.PRIVATE / "owner"],
        input=message, env={}, timeout=10).decode("ascii")


def sign(signer, node, relation, namespace=STATE_NAMESPACE):
    message = json.dumps([node, relation], sort_keys=True, separators=(",", ":"), allow_nan=False)
    node["metadata"]["shadow_signature"] = sign_state(signer, message.encode("ascii"), namespace)
    return {**node, "issue": relation}


class Reader:
    def __init__(self, node):
        self.page = {"nodes": [node], "pageInfo": {"hasNextPage": False}}

    def gql(self, query, variables):
        assert "attachmentsForURL(url:$u, first:2)" in query and "pageInfo{hasNextPage}" in query
        assert "nodes{id url metadata issue{id identifier team{id} project{id}}}" in query
        assert variables == {"u": F.CTX.JOB_URL + "j"}
        return {"attachmentsForURL": self.page}


@pytest.fixture
def prepare(esc, jobs, signer, monkeypatch, request):
    prompts(monkeypatch)
    if getattr(request, "param", None) in (
            "spend", "previous", "invalidated", "exhausted", "same-round", "leased"):
        prepare_spend(jobs, monkeypatch, request.param)
        esc.events.clear()
    if getattr(request, "param", None) == "security":
        changes_on(jobs, "security")
        esc.events.clear()
    if getattr(request, "param", None) in ("repair", "renew"):
        decision = jobs / "j/decision.md"
        decision.write_text(decision.read_text().replace("KIND: POLICY", "KIND: DEFECT"))
        (jobs / "j/spec.md").write_bytes(REPAIR_SPEC)
        doc = F.load("j")
        doc["kind"] = "DEFECT"
        if request.param == "renew":
            doc["review_rework"] = dict(source="owner-terminal", host=F.host(), at=F.stamp(),
                                        rounds=1, spec_sha=digest(REPAIR_SPEC), invalidated_at=F.stamp(),
                                        uses=[{"round": 2, "head": "a" * 40}])
        F.save(doc)
        esc.events.clear()
    note = jobs / "note.md"
    note.write_text("Synthetic approval.")
    assert esc.get("j")["linear"] == "GOO-1"

    # Seed trusted fixture state once. A restart must load it without signing again.
    root = jobs.parent.resolve() / "checkpoint"
    doc = esc.get("j")
    initial = Assignment(repo="nous", github=F.CTX.GH_REPO, job="j", url=F.CTX.JOB_URL + "j",
                         attachment="attachment-a", identifier="GOO-1", issue="fixture-GOO-1",
                         team="team-a", project="project-a", revision=doc["rev"],
                         write_token=doc["write_token"])
    sign(signer, {"id": initial.attachment, "url": initial.url, "metadata": doc}, initial.relation())
    esc.docs["j"] = deepcopy(doc)
    esc._ids = {"j": initial.attachment}
    LocalCheckpoint(root).provision(initial, digest(canonical(doc)))

    def make(waivers=("pr_review",), with_note=True, explicit_repo=False):
        checkpoints = LocalCheckpoint(root)
        target = checkpoints.load()
        reader = Reader({"id": target.attachment, "url": target.url, "metadata": esc.get("j"),
                         "issue": target.relation()})
        plan = Resolve(target, waivers, note if with_note else None, explicit_repo)
        monkeypatch.setattr(sys, "argv", ["factory", *plan.argv()])

        def update(previous, payload):
            assert previous.attachment == "attachment-a" and previous.url == F.CTX.JOB_URL + "j"
            assert previous.relation() == target.relation()
            assert previous.revision == esc.docs["j"]["rev"]
            assert previous.write_token == esc.docs["j"]["write_token"]
            doc = json.loads(payload)
            assert not set(F.LOCAL_FIELDS).intersection(doc)
            esc.write(doc)
            stored = esc.get(previous.job)
            reader.page["nodes"][0]["metadata"] = deepcopy(stored)
            attachment = {"id": esc._ids[stored["id"]], "url": F.CTX.JOB_URL + stored["id"],
                          "metadata": {k: stored[k] for k in ("rev", "write_token")}}
            return {"success": True, "attachment": attachment}

        return ResolveConsumer(F, plan, reader, signer.ALLOWED, signer.redeem,
                               sign_state=lambda data: sign_state(signer, data), update=update,
                               checkpoints=checkpoints)

    return make


def issue(consumer, signer):
    return signer.issue(consumer.request(), lambda text: True)


@pytest.mark.parametrize("waivers,with_note,prefix", [
    (("pr_review",), True, False),
    (("pr_review", "screenshots", "verify_ok"), False, True),
])
def test_exact_dispatch_and_waivers(prepare, signer, esc, jobs, waivers, with_note, prefix):
    consumer = prepare(waivers, with_note, prefix)
    grant = issue(consumer, signer)
    original = F.is_owner
    assert esc.events == []
    assert call(consumer.apply, grant) == 0
    assert esc.events == ["waive", "comment", "answers", "reopen", "label"]
    result = esc.get("j")
    assert result["phase"] == "approve" and "shadow_signature" in result
    assert consumer.checkpoint.revision == consumer.plan.target.revision + 3
    assert read_state(F, consumer.checkpoint, consumer.reader, signer.ALLOWED) == result
    assert F.read_local("j")["cache"] == result
    assert LocalCheckpoint(consumer.checkpoints.path).load() == consumer.checkpoint
    for key in waivers:
        assert result[key] == "waived:" + result["pushed_head"]
    if with_note:
        assert "Synthetic approval." in (jobs / "j/answers-1.md").read_text()
    assert F._OWNER_GRANT["job"] is None and F.is_owner is original


@pytest.mark.parametrize("change", [
    "command", "revision", "state", "note", "decision", "expired", "terminal", "native", "target",
])
def test_mismatched_input_never_gets_a_write(prepare, signer, esc, jobs, monkeypatch, change):
    consumer = prepare()
    grant = issue(consumer, signer)
    if change == "command":
        sys.argv.extend(["--waive", "screenshots"])
    elif change == "revision":
        esc.docs["j"]["rev"] += 1
    elif change == "state":
        esc.docs["j"]["max_rounds"] += 1
    elif change == "note":
        consumer.plan.note.write_text("Changed.")
    elif change == "decision":
        path = jobs / "j/decision.md"
        path.write_text(path.read_text().replace("rename", "different change"))
    elif change == "expired":
        monkeypatch.setattr(signer.time, "time", lambda: grant["issued"] + signer.TTL)
    elif change == "terminal":
        monkeypatch.setattr(F, "owner_terminal", lambda: False)
    elif change == "native":
        monkeypatch.setattr(F, "_owner_authenticate", lambda prompt: False)
    elif change == "target":
        # A new, correctly signed assignment still needs its own operation grant.
        target = replace(consumer.plan.target, project="project-b")
        consumer.plan = replace(consumer.plan, target=target)
        node = {"id": target.attachment, "url": target.url, "metadata": esc.get("j")}
        node["metadata"].pop("shadow_signature")
        consumer.reader = Reader(sign(signer, node, target.relation()))
        esc.docs["j"] = deepcopy(node["metadata"])
    before = snapshot(esc, jobs)
    original = F.is_owner
    if change == "native":
        assert call(consumer.apply, grant) == 1
    else:
        with pytest.raises(ValueError):
            consumer.apply(grant)
    assert snapshot(esc, jobs) == before and not esc.events
    assert signer.pending(grant["nonce"], grant["issued"]).exists()
    assert F.is_owner is original


@pytest.mark.parametrize("fault", ["lost-reply", "writer", "reader"])
def test_grant_spent_before_the_first_write(prepare, signer, esc, jobs, fault):
    consumer = prepare()
    grant = issue(consumer, signer)

    def interrupt(*args):
        signer.redeem(*args)
        if fault == "lost-reply":
            raise InterruptedError()
        if fault == "writer":
            esc.docs["j"]["max_rounds"] += 1
        else:
            consumer.reader.page["nodes"][0]["issue"]["team"]["id"] = "other"

    before = snapshot(esc, jobs)
    consumer.redeem = interrupt
    with pytest.raises(InterruptedError if fault == "lost-reply" else ValueError):
        consumer.apply(grant)
    if fault == "writer":
        esc.docs["j"]["max_rounds"] -= 1
    with pytest.raises(ValueError, match="redeemed"):
        prepare().apply(grant)
    assert snapshot(esc, jobs) == before and not esc.events


@pytest.mark.parametrize("prepare,waivers", [
    (None, ("pr_review",)), ("security", ("security", "pr_review")),
], indirect=["prepare"])
def test_interrupted_operation_needs_a_new_grant_to_resume(prepare, signer, esc, jobs, waivers):
    consumer = prepare(waivers)
    grant = issue(consumer, signer)
    esc.failing.add("post_comment")
    assert call(consumer.apply, grant) == 4
    assert esc.events == ["waive"] and F._OWNER_GRANT["job"] is None
    esc.failing.clear()
    assert consumer.checkpoint.revision == consumer.plan.target.revision + 1
    assert read_state(F, consumer.checkpoint, consumer.reader, signer.ALLOWED) == esc.get("j")
    previous = consumer.checkpoint
    saved_waivers = esc.get("j").get("waived")
    consumer = prepare(waivers)
    assert consumer.plan.target == previous
    before = snapshot(esc, jobs)
    with pytest.raises(ValueError, match="signature"):
        consumer.apply(grant)
    assert snapshot(esc, jobs) == before
    assert call(consumer.apply, issue(consumer, signer)) == 0
    assert esc.get("j").get("waived") == saved_waivers
    assert esc.events == ["waive", "comment", "answers", "reopen", "label"]


@pytest.mark.parametrize(("fault", "error"), [
    ("refusal", ValueError("signing refused")),
    ("invalid-signature", ValueError("invalid shared signature")),
    ("interrupt", KeyboardInterrupt("signing interrupted")),
])
def test_refused_reopen_restores_question_for_a_fresh_grant(prepare, signer, esc, jobs, fault, error):
    consumer = prepare()
    grant = issue(consumer, signer)
    decision = jobs / "j/decision.md"
    original = decision.read_bytes()
    sign_next = consumer.sign_state
    save = F.save
    attempts = []

    def refuse_reopen(message):
        doc = json.loads(message)[0]["metadata"]
        attempts.append(doc["phase"])
        if len(attempts) == 3:
            if fault == "invalid-signature":
                return "not a signature"
            raise error
        return sign_next(message)

    consumer.sign_state = refuse_reopen
    with pytest.raises(type(error), match=str(error)):
        consumer.apply(grant)
    assert F.save is save
    assert attempts == ["escalated", "escalated", "approve"]
    assert esc.events == ["waive", "comment", "answers"]
    assert esc.get("j")["phase"] == "escalated" and F._OWNER_GRANT["job"] is None
    assert decision.read_bytes() == original and not (jobs / "j/decision-1.md").exists()
    assert not signer.pending(grant["nonce"], grant["issued"]).exists()

    consumer.sign_state = sign_next
    consumer.plan = replace(consumer.plan, target=consumer.checkpoint)
    assert call(consumer.apply, issue(consumer, signer)) == 0
    assert esc.events == ["waive", "comment", "answers", "reopen", "label"]
    assert (jobs / "j/decision-1.md").read_bytes() == original and not decision.exists()
    assert F.save is save


@pytest.mark.parametrize("error", [
    ValueError("wrong shared update receipt"),
    KeyboardInterrupt("update interrupted"),
    OSError("connection lost after update"),
    SystemExit(5),
])
def test_lost_reopen_receipt_stops_without_replaying_or_advancing(prepare, signer, esc, jobs, error):
    consumer = prepare()
    grant = issue(consumer, signer)
    update = consumer.update
    decision = jobs / "j/decision.md"
    original = decision.read_bytes()

    def lost_reply(previous, payload):
        receipt = update(previous, payload)
        if json.loads(payload)["phase"] != "approve":
            return receipt
        if isinstance(error, ValueError):
            return None
        raise error

    consumer.update = lost_reply
    with pytest.raises(type(error), match=str(error)):
        consumer.apply(grant)
    assert esc.events == ["waive", "comment", "answers", "reopen"]
    assert esc.get("j")["rev"] == consumer.checkpoint.revision + 1
    assert consumer.checkpoint.revision == consumer.plan.target.revision + 2
    assert not signer.pending(grant["nonce"], grant["issued"]).exists()
    assert not decision.exists() and (jobs / "j/decision-1.md").read_bytes() == original
    with pytest.raises(ValueError, match="pending shared update requires independent reconciliation"):
        consumer.checkpoints.load()


def test_changed_during_native_confirmation_keeps_grant_unspent(prepare, signer, esc, jobs, monkeypatch):
    consumer = prepare()
    grant = issue(consumer, signer)

    def confirm(prompt):
        consumer.reader.page["nodes"][0]["issue"]["project"] = None
        return True

    monkeypatch.setattr(F, "_owner_authenticate", confirm)
    before = snapshot(esc, jobs)
    with pytest.raises(ValueError, match="issue mismatch"):
        consumer.apply(grant)
    assert snapshot(esc, jobs) == before and not esc.events
    assert signer.pending(grant["nonce"], grant["issued"]).exists()


@pytest.mark.parametrize("prepare", ["security"], indirect=True)
class TestSecurityWaiver:
    waivers = ("security", "pr_review")

    def test_current_round_only(self, prepare, signer, esc):
        consumer = prepare(self.waivers)
        grant = issue(consumer, signer)
        assert call(consumer.apply, grant) == 0
        doc = esc.get("j")
        assert F.lens_waived(doc, "security", doc["pushed_head"], "3")
        assert not F.lens_waived(doc, "security", doc["pushed_head"], "2")
        assert not F.lens_waived(doc, "security", "e" * 40, "3")
        assert set(doc["waived"]) == {"security"}
        assert esc.events == ["waive", "comment", "answers", "reopen", "label"]

    @pytest.mark.parametrize("change", ["body", "head", "link", "truncated"])
    def test_review_drift_before_redemption(self, prepare, signer, esc, jobs, change):
        consumer = prepare(self.waivers)
        grant = issue(consumer, signer)
        review = jobs / "j/round-3/review-security.md"
        if change == "body":
            review.write_text(review.read_text() + "Different finding.\n")
        elif change == "head":
            review.write_text(review.read_text().replace("c" * 40, "e" * 40))
        elif change == "link":
            review.symlink_to(review.rename(jobs / "other-review.md"))
        else:
            review.write_bytes(review.read_bytes() + b"x" * (4 * F.DOC_MAX))
        before = snapshot(esc, jobs)
        with pytest.raises(ValueError, match="signature|security review"):
            consumer.apply(grant)
        assert snapshot(esc, jobs) == before and not esc.events
        assert signer.pending(grant["nonce"], grant["issued"]).exists()

    def test_change_while_signing_stops_write_and_cannot_replay(self, prepare, signer, esc, jobs):
        consumer = prepare(self.waivers)
        grant = issue(consumer, signer)
        review = jobs / "j/round-3/review-security.md"
        original = review.read_bytes()
        before = snapshot(esc, jobs)

        def sign_and_change(data):
            review.write_bytes(original + b"Changed during signing.\n")
            return sign_state(signer, data)

        consumer.sign_state = sign_and_change
        with pytest.raises(ValueError, match="before publication"):
            consumer.apply(grant)
        review.write_bytes(original)
        with pytest.raises(ValueError, match="redeemed"):
            prepare(self.waivers).apply(grant)
        assert snapshot(esc, jobs) == before and not esc.events

    @pytest.mark.parametrize("change", ["owner", "round", "extra"])
    def test_wrong_waiver_fields_cannot_be_saved(self, prepare, signer, esc, monkeypatch, change):
        consumer = prepare(self.waivers)
        grant = issue(consumer, signer)
        save = F.save

        def diverge(data):
            entry = data["waived"]["security"]
            if change == "extra":
                data["waived"]["code"] = dict(entry)
            else:
                entry["by" if change == "owner" else "round"] = "other"
            save(data)

        monkeypatch.setattr(F, "save", diverge)
        consumer.sign_state = lambda _: pytest.fail("unexpected signing request")
        with pytest.raises(ValueError, match="security waiver|resolve transition"):
            consumer.apply(grant)
        assert not esc.events and consumer.checkpoint == consumer.plan.target


def test_local_changes_cannot_replace_a_signed_security_pass(prepare, jobs):
    consumer = prepare(("security", "pr_review"))
    review = jobs / "j/round-3/review-security.md"
    review.write_text(review.read_text().replace("PASS", "CHANGES"))
    with pytest.raises(ValueError, match="security CHANGES"):
        consumer.request()


def repair_consumer(prepare, monkeypatch, rounds=2):
    transport = prepare()
    plan = Rework(transport.plan.target, digest(REPAIR_SPEC), rounds)
    monkeypatch.setattr(sys, "argv", ["factory", *plan.argv()])
    pending = {}

    def approve(preview):
        token = object()
        pending[token] = preview
        return token

    def consume(preview, token):
        if pending.get(token) != preview:
            return False
        del pending[token]
        return True

    return ReworkComparison(F, plan, transport.reader, transport.allowed_signers, consume,
                            sign_state=transport.sign_state, update=transport.update,
                            checkpoints=transport.checkpoints), approve


@pytest.mark.parametrize("prepare", ["repair", "renew"], indirect=True)
def test_rework_dispatch_preserves_prior_use(prepare, esc, signer, monkeypatch):
    consumer, approve = repair_consumer(prepare, monkeypatch)
    asked = prompts(monkeypatch)
    preview = consumer.request()
    prior = esc.get("j").get("review_rework")
    assert json.loads(preview)["used"] == int(bool(prior))
    with pytest.raises(ValueError, match="resolve"):
        signer.operation(json.loads(preview))
    if prior:
        exhausted, _ = repair_consumer(prepare, monkeypatch, rounds=1)
        with pytest.raises(ValueError, match="renew"):
            exhausted.request()
        monkeypatch.setattr(sys, "argv", ["factory", *consumer.plan.argv()])
    token = approve(preview)
    assert call(consumer.apply, token) == 0
    assert len(asked) == 1 and asked[0][0] == "factory authorize-rework j 2"
    assert asked[0][-1] == "spec sha256 " + consumer.plan.spec_sha
    stored = read_state(F, consumer.checkpoints.load(), consumer.reader, signer.ALLOWED)
    assert stored == F.read_local("j")["cache"] == esc.get("j")
    assert stored["phase"] == "escalated" and "answered" not in stored
    grant = stored["review_rework"]
    assert grant["rounds"] == 2 and grant["spec_sha"] == consumer.plan.spec_sha
    assert grant["uses"] == (prior["uses"] if prior else [])
    if prior:
        assert grant["renewals"] == [{k: prior[k] for k in ("at", "host", "rounds", "invalidated_at")}]
    with pytest.raises(ValueError, match="stale"):
        consumer.apply(token)
    assert F._OWNER_GRANT["job"] is None and esc.events == ["write"]


@pytest.mark.parametrize("prepare", ["renew"], indirect=True)
@pytest.mark.parametrize("fault,error", [
    ("argv", "isolated owner"), ("rounds", "missing or spent"), ("prior", "divergent writer"),
    ("revision", "divergent writer"), ("target", "issue mismatch"), ("terminal", "isolated owner"),
    ("native", None), ("head", "head changed"), ("spec", "changed agreed spec"),
    ("projection", "cannot publish documents"), ("uses", "unexpected repair transition"),
])
def test_rework_refuses_unapproved_writes(prepare, esc, jobs, monkeypatch, fault, error):
    consumer, approve = repair_consumer(prepare, monkeypatch)
    token = approve(consumer.request())
    if fault == "argv":
        sys.argv[-1] = "3"
    elif fault == "rounds":
        consumer.plan = replace(consumer.plan, rounds=3)
        sys.argv[-1] = "3"
    elif fault == "revision":
        esc.docs["j"]["rev"] += 1
    elif fault == "prior":
        esc.docs["j"]["review_rework"]["uses"].clear()
    elif fault == "target":
        consumer.reader.page["nodes"][0]["issue"]["project"]["id"] = "other"
    elif fault == "terminal":
        monkeypatch.setattr(F, "owner_terminal", lambda: False)
    elif fault == "native":
        monkeypatch.setattr(F, "_owner_authenticate", lambda prompt: False)
    elif fault == "projection":
        (jobs / "j/build.md").write_text("Unrelated change")
    elif fault == "uses":
        save = F.save

        def reset_uses(doc):
            doc["review_rework"]["uses"].clear()
            save(doc)

        monkeypatch.setattr(F, "save", reset_uses)
    else:
        sign = consumer.sign_state

        def drift(message):
            if fault == "head":
                monkeypatch.setattr(F, "pr_head", lambda doc: "d" * 40)
            else:
                (jobs / "j/spec.md").write_text("Changed during signing")
            return sign(message)

        consumer.sign_state = drift
    before, calls = esc.get("j"), esc.doc_calls
    original = F.is_owner
    if fault == "native":
        assert call(consumer.apply, token) == 1
    else:
        with pytest.raises(ValueError, match=error):
            consumer.apply(token)
    assert esc.events == [] and esc.get("j") == before and esc.doc_calls == calls
    assert F.is_owner is original and F.STORE is esc and F._OWNER_GRANT["job"] is None


@pytest.mark.parametrize("prepare", ["repair"], indirect=True)
def test_rework_signing_failure_spends_approval_before_write(prepare, esc, monkeypatch):
    consumer, approve = repair_consumer(prepare, monkeypatch)
    token = approve(consumer.request())
    sign = consumer.sign_state
    consumer.sign_state = lambda message: "invalid"
    with pytest.raises(ValueError, match="signature"):
        consumer.apply(token)
    consumer.sign_state = sign
    with pytest.raises(ValueError, match="spent"):
        consumer.apply(token)
    assert not esc.events
    assert call(consumer.apply, approve(consumer.request())) == 0
    assert esc.events == ["write"]


def spend_consumer(prepare, monkeypatch, rounds=2):
    consumer, _ = repair_consumer(prepare, monkeypatch, rounds)
    consumer.consume = lambda *args: pytest.fail("spending is not a new authorization")
    monkeypatch.setattr(sys, "argv", ["factory", "cap", "j", "3", "--repair"])
    return consumer


@pytest.mark.parametrize("prepare", ["spend", "previous"], indirect=True)
def test_repair_spend_and_retry_use_one_round(prepare, jobs, esc, signer, monkeypatch, capsys):
    consumer = spend_consumer(prepare, monkeypatch)
    asked = prompts(monkeypatch)
    before = esc.get("j")
    assert call(consumer.spend, 3) == 0
    reply = json.loads(capsys.readouterr().out)
    assert reply == {"action": "repair", "max_rounds": 4, "remaining": 0}
    after = read_state(F, consumer.checkpoints.load(), consumer.reader, signer.ALLOWED)
    assert after == F.read_local("j")["cache"] == esc.get("j")
    uses = after["review_rework"]["uses"]
    assert uses[:-1] == before["review_rework"]["uses"]
    assert uses[-1]["round"] == 3 and uses[-1]["head"] == before["pushed_head"]
    assert uses[-1]["sites"] == ["tests/example.py:10"]
    assert after["max_rounds"] == 4 and after["phase"] == "approve"
    assert after["rev"] == before["rev"] + 1
    with pytest.raises(ValueError, match="stale"):
        consumer.spend(3)
    # Native cap returns a confirmed result before checking the prior head again.
    previous = jobs / "j/round-2/review-xmodel.md"
    previous.parent.mkdir(exist_ok=True)
    previous.write_bytes((jobs / "j/round-3/review-xmodel.md").read_bytes())
    retry = spend_consumer(prepare, monkeypatch)
    assert call(retry.spend, 3) == 0
    assert json.loads(capsys.readouterr().out) == reply
    assert esc.get("j") == after and esc.events == ["write"] and not asked


@pytest.mark.parametrize("prepare", ["invalidated", "exhausted", "same-round"], indirect=True)
def test_repair_spend_rejects_lapsed_budget(prepare, esc, monkeypatch):
    consumer = spend_consumer(prepare, monkeypatch, esc.get("j")["review_rework"]["rounds"])
    with pytest.raises(ValueError, match="authorization|budget"):
        consumer.spend(3)
    assert not esc.events


@pytest.mark.parametrize("prepare", ["leased"], indirect=True)
def test_repair_spend_keeps_native_lease_refusal(prepare, esc, monkeypatch):
    consumer = spend_consumer(prepare, monkeypatch)
    assert call(consumer.spend, 3) == 3
    assert not esc.events and F.STORE is esc


@pytest.mark.parametrize("prepare", ["spend"], indirect=True)
@pytest.mark.parametrize("fault", ["claim", "round", "files", "prior", "grant", "extra", "site", "base"])
def test_repair_spend_rejects_unapproved_change(prepare, esc, monkeypatch, fault):
    consumer = spend_consumer(prepare, monkeypatch)
    before = esc.get("j")
    consumer.sign_state = lambda *args: pytest.fail("unexpected signing request")
    if fault == "claim":
        F.PAR_MODE_FILE.write_text("on 2 2026-01-01\n")
        monkeypatch.setattr(F, "_owner_authenticate", lambda lines: False)
        assert call(consumer.spend, 3) == 1
    elif fault == "round":
        sys.argv[3] = "4"
        with pytest.raises(ValueError):
            consumer.spend(4)
    elif fault == "files":
        monkeypatch.setattr(F, "changed_files", lambda d, **kw: ["other.py"])
        with pytest.raises(ValueError, match="scope|outside"):
            consumer.spend(3)
    else:
        save = F.save

        def alter(doc):
            grant = doc["review_rework"]
            if fault == "prior":
                grant["uses"].pop(0)
            elif fault == "grant":
                grant["rounds"] += 1
            elif fault == "extra":
                doc["max_rounds"] += 1
            elif fault == "site":
                grant["uses"][-1]["sites"] = ["tests/example.py:12"]
            else:
                grant["uses"][-1]["base"] = "d" * 40
            save(doc)

        monkeypatch.setattr(F, "save", alter)
        with pytest.raises(ValueError, match="repair transition"):
            consumer.spend(3)
    assert F.STORE is esc and esc.get("j") == before and not esc.events


@pytest.mark.parametrize("prepare", ["spend"], indirect=True)
@pytest.mark.parametrize("fault", ["spec", "pr", "candidate", "finding", "decision", "files", "reader"])
def test_repair_spend_rechecks_after_signing(prepare, jobs, esc, monkeypatch, fault):
    consumer = spend_consumer(prepare, monkeypatch)
    sign = consumer.sign_state

    def drift(message):
        if fault == "spec":
            (jobs / "j/spec.md").write_bytes(REPAIR_SPEC + b"\n")
        elif fault in ("pr", "candidate"):
            monkeypatch.setattr(F, "pr_head" if fault == "pr" else "head", lambda d: "d" * 40)
        elif fault in ("finding", "decision"):
            path = jobs / "j" / ("decision.md" if fault == "decision" else "round-3/review-code.md")
            path.write_text(path.read_text().replace("record", "item"))
        elif fault == "files":
            monkeypatch.setattr(F, "changed_files", lambda d, **kw: ["outside.py"])
        else:
            consumer.reader.page["nodes"][0]["metadata"]["review_rework"]["uses"].clear()
        return sign(message)

    consumer.sign_state = drift
    with pytest.raises(ValueError):
        consumer.spend(3)
    assert F.STORE is esc and consumer.checkpoints.load() == consumer.plan.target and not esc.events


@pytest.mark.parametrize("prepare,change", [
    ("spend", "appears"), ("previous", "changed"), ("previous", "removed"),
], indirect=["prepare"])
def test_repair_spend_rechecks_previous_xmodel(prepare, jobs, esc, monkeypatch, change, capsys):
    consumer = spend_consumer(prepare, monkeypatch)
    previous = jobs / "j/round-2/review-xmodel.md"
    sign = consumer.sign_state

    def drift(message):
        if change == "appears":
            previous.parent.mkdir()
            previous.write_bytes((jobs / "j/round-3/review-xmodel.md").read_bytes())
        elif change == "changed":
            previous.write_bytes(previous.read_bytes() + b"Late notes.\n")
        else:
            previous.unlink()
        return sign(message)

    consumer.sign_state = drift
    with pytest.raises(ValueError, match="repair changed before publication"):
        consumer.spend(3)
    if change == "appears":
        # With those bytes in place before dispatch, native cap refuses the repeated head.
        assert call(consumer.spend, 3) == 1
        assert "already went back for a repair" in capsys.readouterr().out
    assert not esc.events and consumer.checkpoints.load() == consumer.plan.target


@pytest.mark.parametrize("prepare", ["spend"], indirect=True)
def test_repair_spend_uncertain_write_requires_reconciliation(prepare, esc, monkeypatch):
    consumer = spend_consumer(prepare, monkeypatch)
    update = consumer.update

    def lose_reply(*args):
        update(*args)
        raise F.LinearTransportError("synthetic missing reply")

    consumer.update = lose_reply
    with pytest.raises(ValueError, match="unconfirmed"):
        consumer.spend(3)
    with pytest.raises(ValueError, match="reconciliation"):
        spend_consumer(prepare, monkeypatch)
    assert esc.events == ["write"] and len(esc.get("j")["review_rework"]["uses"]) == 2
