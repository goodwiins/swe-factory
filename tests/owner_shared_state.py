"""GOO-1117. Exercise the independent reader with synthetic provider replies."""
from copy import deepcopy
import json

import pytest

from owner_grant_consumer import (F, call, esc, issue, jobs, prepare, sign, signer, sign_state, snapshot)  # noqa: F401
from owner_consumer import STATE_NAMESPACE


@pytest.mark.parametrize("change", [
    "valid", "unsigned", "edited", "wrong-namespace", "stale", "other-write", "job", "url",
    "issue", "issue-id", "identifier", "team", "project", "attachment", "duplicate", "partial",
    "missing-page", "missing-url", "missing-project", "repo", "wrong-key", "newer", "rollback",
    "unsafe-trust", "group-writable-trust", "same-reader", "unsigned-writer", "wrong-writer-signature",
    "writer-attachment", "writer-issue", *F.LOCAL_FIELDS,
])
def test_shared_state_before_resolve(change, prepare, signer, esc, jobs):
    consumer = prepare()
    grant = issue(consumer, signer)
    doc = esc.get("j")
    doc.pop("shadow_signature")
    assert not set(doc).intersection(F.LOCAL_FIELDS)
    node = {"id": "attachment-a", "url": F.CTX.JOB_URL + "j", "metadata": doc}
    relation = consumer.plan.target.relation()
    # Even properly signed documents are unusable against the wrong binding.
    if change in ("stale", "rollback"):
        doc["rev"] -= 1
    elif change == "newer":
        doc["rev"] += 1
    elif change == "repo":
        doc["repo"] = "other"
    elif change == "missing-project":
        relation["project"] = None
    elif change == "missing-url":
        del node["url"]
    elif change == "other-write":
        doc["write_token"] = "another-write"
    elif change == "job":
        doc["id"] = "k"
        node["url"] = F.CTX.JOB_URL + "k"
    elif change == "url":
        node["url"] += "-other"
    elif change == "issue":
        doc["linear"] = "GOO-2"
    elif change == "issue-id":
        relation["id"] = "issue-b"
    elif change == "identifier":
        relation["identifier"] = "GOO-2"
    elif change in ("team", "project"):
        relation[change] = {"id": "other"}
    if change == "unsigned":
        node["issue"] = relation
    else:
        node = sign(signer, node, relation, signer.NAMESPACE if change == "wrong-namespace" else STATE_NAMESPACE)
    if change == "edited":
        doc["max_rounds"] += 1
    elif change == "attachment":
        node["id"] = "attachment-b"
    elif change in F.LOCAL_FIELDS:
        doc[change] = 5555 if change == "port" else "/synthetic/other"
    assert F.job_state_ok(doc)
    page = consumer.reader.page
    page["nodes"] = [node, node] if change == "duplicate" else [node]
    if change == "partial":
        page["pageInfo"]["hasNextPage"] = True
    elif change == "missing-page":
        del page["pageInfo"]
    elif change == "unsafe-trust":
        signer.ALLOWED.chmod(0o666)
    elif change == "group-writable-trust":
        signer.ALLOWED.chmod(0o664)
    elif change == "same-reader":
        consumer.reader = F.STORE
    elif change == "writer-attachment":
        esc._ids["j"] = "other-attachment"
    elif change == "writer-issue":
        esc.issue_id = lambda linear: "other-issue"
    elif change == "unsigned-writer":
        del esc.docs["j"]["shadow_signature"]
    elif change == "wrong-writer-signature":
        esc.docs["j"]["shadow_signature"] = "different"
    elif change == "rollback":
        # Even when both sources agree, the independent checkpoint wins.
        esc.docs["j"] = dict(doc)
    elif change == "wrong-key":
        signer.ALLOWED.write_text("")
    if change == "valid":
        assert call(consumer.apply, grant) == 0
        assert esc.events == ["waive", "comment", "answers", "reopen", "label"]
    else:
        before = snapshot(esc, jobs)
        with pytest.raises(ValueError):
            consumer.apply(grant)
        assert snapshot(esc, jobs) == before and not esc.events
        assert signer.pending(grant["nonce"], grant["issued"]).exists()


def test_signed_response_uses_the_real_writer_lookup_shape(prepare, monkeypatch):
    consumer = prepare()
    expected = consumer.request()
    node = consumer.reader.page["nodes"][0]
    writer = F.LinearStore()

    def gql(query, variables):
        if "attachmentsForURL" in query:
            assert "nodes{id url metadata}" in query and variables == {"u": node["url"]}
            return {"attachmentsForURL": {"nodes": [{k: node[k] for k in ("id", "url", "metadata")}]}}
        assert "issue(id:$i){id}" in query and variables == {"i": node["issue"]["identifier"]}
        return {"issue": {"id": node["issue"]["id"]}}

    writer.gql = gql
    monkeypatch.setattr(F, "STORE", writer)
    assert consumer.request() == expected
    assert writer._ids["j"] == node["id"]


@pytest.mark.parametrize("fault", ["wrong-namespace", "old-signature", "writer", "reader"])
def test_signing_refusal_or_changed_destination_stops_before_publication(prepare, signer, esc, fault):
    consumer = prepare()
    grant = issue(consumer, signer)
    original = consumer.checkpoint

    def signing(message):
        node, relation = json.loads(message)
        assert node["id"] == original.attachment and node["url"] == original.url
        assert relation == original.relation()
        assert node["metadata"]["rev"] == original.revision + 1
        assert not set(node["metadata"]).intersection((*F.LOCAL_FIELDS, "shadow_signature"))
        if fault == "old-signature":
            return esc.docs["j"]["shadow_signature"]
        if fault == "wrong-namespace":
            return sign_state(signer, message, signer.NAMESPACE)
        if fault == "writer":
            esc._ids["j"] = "different"
        else:
            consumer.reader.page["nodes"][0]["issue"]["project"] = None
        return sign_state(signer, message)

    consumer.sign_state = signing
    with pytest.raises(ValueError):
        consumer.apply(grant)
    assert not esc.events and F.STORE is esc and consumer.checkpoint == original
    assert not signer.pending(grant["nonce"], grant["issued"]).exists()


@pytest.mark.parametrize("fault", [
    "transport", "no-success", "wrong-id", "wrong-url", "stale", "duplicate", "different-signed",
    "changed-writer", "lost-second-receipt",
])
def test_shared_update_requires_receipt_and_exact_fresh_confirmation(prepare, signer, esc, fault):
    consumer = prepare()
    grant = issue(consumer, signer)
    original = consumer.checkpoint
    cache = F.write_local
    update = consumer.update
    sent = []

    def deliver(target, payload):
        old = deepcopy(consumer.reader.page)
        sent.append(target)
        receipt = update(target, payload)
        node = consumer.reader.page["nodes"][0]
        if fault == "lost-second-receipt":
            return receipt if len(sent) == 1 else None
        if fault == "transport":
            raise F.LinearTransportError("lost response")
        if fault == "no-success":
            receipt["success"] = 1
        elif fault == "wrong-id":
            receipt["attachment"]["id"] = "wrong"
        elif fault == "wrong-url":
            receipt["attachment"]["url"] += "-other"
        elif fault == "stale":
            consumer.reader.page = old
        elif fault == "duplicate":
            consumer.reader.page["nodes"].append(deepcopy(node))
        elif fault == "changed-writer":
            esc.docs["j"]["max_rounds"] += 1
        elif fault == "different-signed":
            # Both readers agree on a valid signature, revision and token.
            # The content still differs from what the dispatcher sent.
            doc = node["metadata"]
            doc.pop("shadow_signature")
            doc["max_rounds"] += 1
            sign(signer, {"id": target.attachment, "url": target.url, "metadata": doc}, target.relation())
            esc.docs["j"] = deepcopy(doc)
        return receipt

    consumer.update = deliver
    with pytest.raises(ValueError):
        consumer.apply(grant)
    assert not signer.pending(grant["nonce"], grant["issued"]).exists()
    assert F.STORE is esc and F.write_local is cache and F._OWNER_GRANT["job"] is None
    if fault == "lost-second-receipt":
        assert esc.events == ["waive", "comment", "answers"]
        assert len(sent) == 2 and consumer.checkpoint == sent[1]
        assert consumer.checkpoint.revision == original.revision + 1
    else:
        assert esc.events == ["waive"] and sent == [original] and consumer.checkpoint == original
    assert F.read_local("j")["cache"]["rev"] == consumer.checkpoint.revision


@pytest.mark.parametrize("change", ["head", "waiver", "issue", "note"])
def test_writer_refuses_changes_outside_the_approved_resolve(prepare, signer, esc, monkeypatch, change):
    consumer = prepare()
    grant = issue(consumer, signer)
    save = F.save

    def diverge(data):
        if change == "head":
            data["pushed_head"] = "b" * 40
        elif change == "waiver":
            data["screenshots"] = "waived:" + data["pushed_head"]
        elif change == "issue":
            data["linear"] = "GOO-2"
        else:
            data["resolve"]["note_sha"] = "b" * 64
        save(data)

    monkeypatch.setattr(F, "save", diverge)
    consumer.sign_state = lambda data: pytest.fail("unexpected signing request")
    with pytest.raises(ValueError):
        consumer.apply(grant)
    assert not esc.events and consumer.checkpoint == consumer.plan.target
