"""GOO-1156. Fixture-only consumer. Run via ./run-tests.sh in a temporary home."""
import hashlib
import json
from pathlib import Path
import shlex
import sys
from unittest.mock import patch

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent / "plugin"))
sys.path.insert(0, str(Path.cwd()))
from test_owner_grant import signer  # noqa: F401
from test_resolve import (F, RESOLVE, ResolveLinear, as_owner, call, esc, jobs, snapshot)  # noqa: F401


def digest(data):
    return hashlib.sha256(data).hexdigest()


def request(doc, argv, details):
    return {"argv": argv, "repo": F.job_repo(doc), "job": doc["id"], "linear": doc["linear"],
            "phase": doc["phase"], "rev": doc["rev"], "head": doc["pushed_head"],
            "state_sha256": digest(json.dumps(doc, sort_keys=True).encode()),
            "details": [*details, "dialog sha256 " + F.dialog_binding(doc)]}


class ResolveConsumer:
    """Run one fixed operation against the fake store. Accept only a grant."""

    def __init__(self, store, signer, jobs):
        assert isinstance(store, ResolveLinear) and F.STORE is store and F.JOBS == jobs
        self.store = store
        self.signer = signer
        self.note = jobs / "note.md"

    def apply(self, grant):
        argv = ["resolve", "j", *RESOLVE, "--note", str(self.note)]

        def authorize(details):
            # Factory read and checked the checkout, reviews, PR head and
            # note for this dispatch. Fetch authoritative state separately.
            def current():
                doc = self.store.get("j")
                note_sha = digest(self.note.read_text().strip().encode())
                if "note sha256 " + note_sha not in details:
                    raise ValueError("note changed")
                return request(doc, argv, details)

            expected = current()
            self.signer.redeem(expected, grant)
            # Reject a change during redemption even at the same revision.
            return current() == expected

        # The consumer keeps control through the write. No transferable
        # authorization result leaves this scope.
        with patch.object(sys, "argv", ["factory", *argv]), patch.object(F, "_owner_authenticate", authorize):
            return call(F.dispatch, argv)


@pytest.fixture
def consumer(esc, jobs, signer, monkeypatch):
    as_owner(monkeypatch)
    monkeypatch.setattr(F, "_owner_authenticate", lambda details: False)
    target = ResolveConsumer(esc, signer, jobs)
    target.note.write_text("Synthetic approval.")
    return target


def issue(consumer, *, extra_args=()):
    # Reproduce the signer's view independently of the consumer's dispatch.
    d = consumer.store.get("j")
    argv = ["resolve", "j", *RESOLVE, "--note", str(consumer.note), *extra_args]
    details = ["factory " + shlex.join(argv),
               f"job j: phase escalated, revision {d['rev']}, pushed head {d['pushed_head']}",
               "waive pr_review on head " + d["pushed_head"],
               f"then: the Owner: answer on {d['linear']}, F answers, F reopen j --to approve, "
               "and factory-escalated off",
               "note sha256 " + digest(consumer.note.read_bytes())]
    return consumer.signer.issue(request(d, argv, details), lambda text: True)


def test_only_the_consumer_completes_the_authorized_operation(consumer, esc, jobs):
    grant = issue(consumer)
    assert esc.events == []
    assert consumer.apply(grant) == 0
    assert esc.events == ["waive", "comment", "answers", "reopen", "label"]
    assert esc.get("j")["phase"] == "approve"
    assert "Synthetic approval." in (jobs / "j/answers-1.md").read_text()
    assert F._OWNER_GRANT["job"] is None


@pytest.mark.parametrize("change", ["command", "revision", "state", "note", "decision", "expired"])
def test_mismatched_input_never_gets_a_write(consumer, esc, jobs, monkeypatch, change):
    grant = issue(consumer, extra_args=("--waive", "screenshots") if change == "command" else ())
    if change == "revision":
        esc.docs["j"]["rev"] += 1
    elif change == "state":
        esc.docs["j"]["max_rounds"] += 1
    elif change == "note":
        consumer.note.write_text("Changed.")
    elif change == "decision":
        path = jobs / "j/decision.md"
        path.write_text(path.read_text().replace("rename", "different change"))
    elif change == "expired":
        monkeypatch.setattr(consumer.signer.time, "time", lambda: grant["issued"] + consumer.signer.TTL)
    before = snapshot(esc, jobs)
    with pytest.raises(ValueError, match="signature|expired"):
        consumer.apply(grant)
    assert snapshot(esc, jobs) == before and not esc.events


@pytest.mark.parametrize("fault", ["lost-reply", "changed-during-redemption"])
def test_grant_spent_before_the_first_write(consumer, esc, jobs, monkeypatch, fault):
    grant = issue(consumer)
    redeem = consumer.signer.redeem

    def interrupt(*args):
        redeem(*args)
        if fault == "lost-reply":
            raise InterruptedError()
        esc.docs["j"]["max_rounds"] += 1

    before = snapshot(esc, jobs)
    with monkeypatch.context() as m:
        m.setattr(consumer.signer, "redeem", interrupt)
        if fault == "lost-reply":
            with pytest.raises(InterruptedError):
                consumer.apply(grant)
        else:
            assert consumer.apply(grant) == 1
            esc.docs["j"]["max_rounds"] -= 1
    with pytest.raises(ValueError, match="redeemed"):
        consumer.apply(grant)
    assert snapshot(esc, jobs) == before and not esc.events


def test_interrupted_operation_needs_a_new_grant_to_resume(consumer, esc, jobs):
    grant = issue(consumer)
    esc.failing.add("post_comment")
    assert consumer.apply(grant) == 4
    assert esc.events == ["waive"] and F._OWNER_GRANT["job"] is None
    esc.failing.clear()
    before = snapshot(esc, jobs)
    with pytest.raises(ValueError, match="signature"):
        consumer.apply(grant)
    assert snapshot(esc, jobs) == before
    assert consumer.apply(issue(consumer)) == 0
    assert esc.events == ["waive", "comment", "answers", "reopen", "label"]
