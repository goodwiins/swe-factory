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
from test_owner_grant import signer  # noqa: F401
from test_resolve import F, call, changes_on, esc, jobs, prompts, snapshot  # noqa: F401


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
    if getattr(request, "param", None) == "security":
        changes_on(jobs, "security")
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


@pytest.mark.parametrize("fault", ["refusal", "invalid-signature"])
def test_refused_reopen_restores_question_for_a_fresh_grant(prepare, signer, esc, jobs, fault):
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
            if fault == "refusal":
                raise ValueError("signing refused")
            return "not a signature"
        return sign_next(message)

    consumer.sign_state = refuse_reopen
    error = "signing refused" if fault == "refusal" else "invalid shared signature"
    with pytest.raises(ValueError, match=error):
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


def test_lost_reopen_receipt_stops_without_replaying_or_advancing(prepare, signer, esc):
    consumer = prepare()
    grant = issue(consumer, signer)
    update = consumer.update

    def lost_reply(previous, payload):
        receipt = update(previous, payload)
        return None if json.loads(payload)["phase"] == "approve" else receipt

    consumer.update = lost_reply
    with pytest.raises(ValueError, match="wrong shared update receipt"):
        consumer.apply(grant)
    assert esc.events == ["waive", "comment", "answers", "reopen"]
    assert esc.get("j")["rev"] == consumer.checkpoint.revision + 1
    assert consumer.checkpoint.revision == consumer.plan.target.revision + 2
    assert not signer.pending(grant["nonce"], grant["issued"]).exists()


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
