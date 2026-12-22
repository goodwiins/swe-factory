"""GOO-1117. Synthetic shared state checked before an isolated resolve."""
import json
import subprocess
import tempfile

import pytest

from owner_grant_consumer import (F, consumer, esc, issue, jobs, signer, snapshot)  # noqa: F401

NAMESPACE = "swe-factory-shared-state-shadow-v1"
ISSUE = {"id": "issue-a", "identifier": "GOO-1", "team": {"id": "team-a"},
         "project": {"id": "project-a"}}


def message(node, relation):
    return json.dumps([node, relation], sort_keys=True, separators=(",", ":"),
                      allow_nan=False).encode("ascii")


def sign(signer, node, relation, namespace=NAMESPACE):
    result = subprocess.check_output(
        [signer.KEYGEN, "-q", "-Y", "sign", "-n", namespace, "-f", signer.PRIVATE / "owner"],
        input=message(node, relation), env={}, timeout=10)
    node["metadata"]["shadow_signature"] = result.decode("ascii")


def resolve(consumer, grant, nodes, relations):
    # The independent fixture store pins the current revision and write token.
    # The issue relation is deliberately separate from attachment metadata.
    lookup = F.LinearStore()
    url = F.CTX.JOB_URL + "j"

    def gql(query, variables):
        assert "attachmentsForURL(url:$u){nodes{id url metadata}}" in query
        return {"attachmentsForURL": {"nodes": nodes if variables["u"] == url else []}}

    lookup.gql = gql
    doc = lookup.get("j", linear=ISSUE["identifier"])
    if not doc or len(nodes) != 1 or F.job_repo(doc) != "nous":
        raise ValueError("unexpected attachment")
    node = nodes[0]
    relation = relations.get(lookup._ids["j"])
    if node["url"] != url or relation != ISSUE or doc != node["metadata"]:
        raise ValueError("unexpected issue, URL or machine-local data")
    signature = doc.pop("shadow_signature", None)
    if not isinstance(signature, str) or not signature:
        raise ValueError("missing signature")
    # Only the public trust file is used to verify the independent read.
    with tempfile.NamedTemporaryFile() as temp:
        temp.write(signature.encode("ascii"))
        temp.flush()
        verified = subprocess.run(
            [consumer.signer.KEYGEN, "-Y", "verify", "-n", NAMESPACE, "-I", "owner",
             "-f", consumer.signer.ALLOWED, "-s", temp.name],
            input=message(dict(node, metadata=doc), relation), env={}, capture_output=True, timeout=10)
    if verified.returncode or doc != consumer.store.get("j"):
        raise ValueError("unauthenticated or stale document")
    return consumer.apply(grant)


@pytest.mark.parametrize("change", [
    "valid", "unsigned", "edited", "wrong-namespace", "stale", "other-write", "job", "url",
    "issue", "issue-id", "identifier", "team", "project", "attachment", "duplicate", *F.LOCAL_FIELDS,
])
def test_shared_state_before_resolve(change, consumer, signer, esc, jobs):
    grant = issue(consumer)
    doc = esc.get("j")
    assert not set(doc).intersection(F.LOCAL_FIELDS)
    node = {"id": "attachment-a", "url": F.CTX.JOB_URL + "j", "metadata": doc}
    relation = dict(ISSUE)
    # Even properly signed documents are unusable against the wrong binding.
    if change == "stale":
        doc["rev"] -= 1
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
    if change != "unsigned":
        sign(signer, node, relation, signer.NAMESPACE if change == "wrong-namespace" else NAMESPACE)
    if change == "edited":
        doc["max_rounds"] += 1
    elif change == "attachment":
        node["id"] = "attachment-b"
    elif change in F.LOCAL_FIELDS:
        doc[change] = 5555 if change == "port" else "/synthetic/other"
    assert F.job_state_ok(doc)
    nodes = [node, node] if change == "duplicate" else [node]
    relations = {node["id"]: relation}
    if change == "valid":
        assert resolve(consumer, grant, nodes, relations) == 0
        assert esc.events == ["waive", "comment", "answers", "reopen", "label"]
    else:
        before = snapshot(esc, jobs)
        with pytest.raises(ValueError):
            resolve(consumer, grant, nodes, relations)
        assert snapshot(esc, jobs) == before and not esc.events
        assert signer.pending(grant["nonce"], grant["issued"]).exists()
