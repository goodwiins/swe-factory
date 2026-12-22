"""Temporary keys, a private one-use comparison and two simulated providers."""
from contextlib import nullcontext
import json
import subprocess
import sys
from types import SimpleNamespace

import pytest

from owner_grant_consumer import F, call, jobs, prepare, prompts, signer  # noqa: F401
from owner_consumer import read_state
from owner_draft import DraftComparison
from test_factory import make_job
from test_resolve import ResolveLinear

MARKER = "<!-- swe-factory-draft:" + "d" * 32 + " -->"
HEAD = "c" * 40


@pytest.fixture
def esc(jobs, monkeypatch, request):
    # Use the existing signed attachment fixture with a pushed job in place of an escalation.
    store = ResolveLinear()
    monkeypatch.setattr(F, "STORE", store)
    intent = dict(repository=F.CTX.GH_REPO, head_branch="factory/j", head_sha=HEAD,
                  base="develop", marker=MARKER)
    intent.update(getattr(request, "param", {}))
    make_job(jobs, "j", phase="pushed", pushed_head=HEAD, draft_intent=intent)
    F.save(F.load("j"))
    store.events.clear()
    return store


@pytest.fixture
def draft(prepare, monkeypatch):
    transport = prepare()
    target = transport.plan.target
    monkeypatch.setattr(sys, "argv", ["factory", "pr-create", "j", "--confirm-absent"])
    pending, calls, rows = {}, [], []
    asked = prompts(monkeypatch)

    def approve(preview):
        token = object()
        pending[token] = preview
        return token

    def consume(preview, token):
        assert F.job_writer_lock("j").fd is not None and asked
        if pending.get(token) != preview:
            return False
        del pending[token]
        calls.append("consume")
        return True

    def github(*args, **kwargs):
        assert args[:8] == ("pr", "list", "--repo", target.github, "--head", "factory/j", "--state", "all")
        assert F.job_writer_lock("j").fd is not None
        calls.append("list")
        return subprocess.CompletedProcess(args, 0, json.dumps(rows), "")

    def update(previous, payload):
        assert F.job_writer_lock("j").fd is not None
        calls.append("update")
        return transport.update(previous, payload)

    monkeypatch.setattr(F, "gh", github)
    consumer = DraftComparison(F, target, transport.reader, transport.allowed_signers, consume,
                               sign_state=transport.sign_state, update=update, checkpoints=transport.checkpoints)
    return SimpleNamespace(consumer=consumer, approve=approve, calls=calls, rows=rows, asked=asked)


def candidate(state="OPEN", body=""):
    return {"state": state, "headRepository": {"nameWithOwner": F.CTX.GH_REPO},
            "headRefName": "factory/j", "body": body}


@pytest.mark.parametrize("esc", [{}, {"repository": F.GH_REPO_OLD}], indirect=True)
def test_clears_only_the_exact_attempt(draft, esc, signer):
    consumer = draft.consumer
    original = F.draft_candidates, F.write_local, F.is_owner
    before = esc.get("j")
    preview = consumer.request()
    assert json.loads(preview)["intent"] == before["draft_intent"]
    with pytest.raises(ValueError, match="resolve"):
        signer.operation(json.loads(preview))
    draft.rows.append(candidate("CLOSED", "an unrelated attempt"))
    token = draft.approve(preview)
    assert call(consumer.apply, token) == 0
    assert len(draft.asked) == 1 and draft.asked[0][0] == "factory pr-create j --confirm-absent"
    assert draft.calls == ["consume", "list", "list", "update"] and esc.events == ["write"]
    saved = read_state(F, consumer.checkpoints.load(), consumer.reader, signer.ALLOWED)
    assert saved == F.read_local("j")["cache"] == esc.get("j")
    assert saved["rev"] == before["rev"] + 1 and saved["write_token"] != before["write_token"]
    del before["draft_intent"]
    for field in ("rev", "write_token", "updated_at", "shadow_signature"):
        before[field] = saved[field]
    assert saved == before
    assert (F.draft_candidates, F.write_local, F.is_owner) == original and F.STORE is esc
    assert F.job_writer_lock("j").fd is None and F._OWNER_GRANT["job"] is None


@pytest.mark.parametrize("esc", [{"head_sha": "a" * 40}, {"base": "other"}, {"marker": "x"}, {"extra": 1}],
                         indirect=True)
def test_signed_but_inconsistent_attempt_has_no_preview(draft, esc):
    with pytest.raises(ValueError, match="intent"):
        draft.consumer.request()
    assert not draft.calls and not draft.asked and not esc.events


@pytest.mark.parametrize("change,error", [
    ("argv", "wrong draft command"), ("approval", "missing or spent"), ("writer", "divergent writer"),
    ("reader", "issue mismatch"), ("native", None), ("session", "isolated owner terminal"),
    ("during-auth", "invalid shared signature"), ("lock", "writer lock missing"), ("nested", "assignment"),
])
def test_refuses_before_spending(draft, esc, monkeypatch, change, error):
    consumer = draft.consumer
    preview = consumer.request()
    token = draft.approve(preview.replace(MARKER.encode(), b"other") if change == "approval" else preview)
    if change == "argv":
        sys.argv.extend(["--title", "other"])
    elif change == "writer":
        esc.docs["j"]["draft_intent"]["marker"] = "changed"
    elif change == "reader":
        consumer.reader.page["nodes"][0]["issue"]["project"] = None
    elif change == "native":
        monkeypatch.setattr(F, "_owner_authenticate", lambda request: False)
    elif change == "session":
        monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "fixture")
    elif change == "lock":
        lock = nullcontext()
        lock.fd = None
        monkeypatch.setattr(F, "job_writer_lock", lambda job: lock)
    elif change == "nested":
        monkeypatch.setitem(F._OWNER_GRANT, "job", "j")
    elif change == "during-auth":
        def drift(request):
            consumer.reader.page["nodes"][0]["metadata"]["draft_intent"]["base"] = "other"
            return True
        monkeypatch.setattr(F, "_owner_authenticate", drift)
    if change == "native":
        assert call(consumer.apply, token) == 1
    else:
        with pytest.raises(ValueError, match=error):
            consumer.apply(token)
    assert not draft.calls and not esc.events and F.STORE is esc


@pytest.mark.parametrize("change,error", [
    ("open", None), ("matched", None), ("incomplete", None), ("late", "GitHub drafts changed"),
    ("unavailable", None), ("extra-write", "unexpected draft transition"), ("document", "cannot publish"),
    ("during-lookup", "issue mismatch"), ("signature", "invalid shared signature"),
    ("during-redemption", "issue mismatch"),
    ("missing-state", "incomplete draft lookup"),
    ("missing-body", "incomplete draft lookup"),
    ("invalid-state", "incomplete draft lookup"),
    ("invalid-body", "incomplete draft lookup"),
])
def test_no_clear_or_replay_after_spending(draft, esc, jobs, monkeypatch, change, error):
    consumer = draft.consumer
    token = draft.approve(consumer.request())
    before, lookup = esc.get("j"), F.draft_candidates
    if change == "open":
        draft.rows.append(candidate())
    elif change in ("missing-state", "missing-body", "invalid-state", "invalid-body"):
        row = candidate("CLOSED")
        field = change.split("-")[1]
        if change.startswith("missing"):
            row.pop(field)
        else:
            row[field] = None
        draft.rows.append(row)
    elif change == "matched":
        draft.rows.append(candidate("CLOSED", f"body\n{MARKER}\n"))
    elif change == "incomplete":
        draft.rows.extend([candidate("CLOSED")] * 100)
    elif change == "document":
        (jobs / "j/spec.md").write_text("Unrelated document")
    elif change == "signature":
        consumer.sign_state = lambda message: "refused"
    elif change == "during-redemption":
        consume = consumer.consume

        def change_during_redemption(preview, approval):
            result = consume(preview, approval)
            consumer.reader.page["nodes"][0]["issue"]["project"] = None
            return result
        consumer.consume = change_during_redemption
    elif change == "during-lookup":
        github = F.gh

        def change_issue(*args, **kwargs):
            result = github(*args, **kwargs)
            if draft.calls.count("list") == 2:
                consumer.reader.page["nodes"][0]["issue"]["project"] = None
            return result
        monkeypatch.setattr(F, "gh", change_issue)
    elif change == "extra-write":
        save = F.save

        def change_head(doc):
            doc["pushed_head"] = "d" * 40
            save(doc)
        monkeypatch.setattr(F, "save", change_head)
    else:
        sign = consumer.sign_state

        def drift(message):
            if change == "late":
                draft.rows.append(candidate())
            else:
                monkeypatch.setattr(F, "gh", lambda *a, **kw: subprocess.CompletedProcess(a, 1, "", "offline"))
            return sign(message)
        consumer.sign_state = drift
    if error:
        with pytest.raises(ValueError, match=error):
            consumer.apply(token)
        assert not hasattr(esc, "pages")
        if change in ("during-lookup", "during-redemption"):
            consumer.reader.page["nodes"][0]["issue"] = consumer.target.relation()
    else:
        assert call(consumer.apply, token) == 5
    with pytest.raises(ValueError, match="spent"):
        consumer.apply(token)
    assert draft.calls[0] == "consume" and "update" not in draft.calls
    assert esc.get("j") == before and not esc.events and F.STORE is esc
    assert F.job_writer_lock("j").fd is None and F.draft_candidates is lookup


def test_uncertain_receipt_blocks_replay(draft, esc):
    consumer = draft.consumer
    token = draft.approve(consumer.request())
    update = consumer.update

    def lost(previous, payload):
        update(previous, payload)

    consumer.update = lost
    with pytest.raises(ValueError, match="receipt"):
        consumer.apply(token)
    with pytest.raises(ValueError, match="pending"):
        consumer.apply(token)
    assert esc.events == ["write"] and draft.calls.count("update") == 1
