"""GOO-1117. Exercise the independent reader with synthetic provider replies."""
import pytest

from owner_grant_consumer import (F, call, esc, issue, jobs, prepare, sign, signer, snapshot)  # noqa: F401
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
