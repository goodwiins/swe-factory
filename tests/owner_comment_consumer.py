"""Source-only comparison. Run through run-tests.sh with its disposable home."""
from dataclasses import replace
import json
import subprocess
import sys
from types import SimpleNamespace

import pytest

from owner_grant_consumer import F, call, esc, jobs, prepare, prompts, signer  # noqa: F401
from owner_comment import CommentConsumer


@pytest.fixture
def scenario(prepare, monkeypatch):
    signed = prepare()  # Reuse the independent reader and freshly signed, checkpointed job.
    target = signed.plan.target
    path = signed.plan.note
    path.write_bytes(b"Owner: Use the recorded plan.\r\n")
    view = {"number": 5, "headRefName": "factory/j", "headRefOid": "c" * 40,
            "headRepository": {"nameWithOwner": target.github}, "comments": []}
    state = SimpleNamespace(view=view, prompts=prompts(monkeypatch), sent=[], pending={}, reply="ok")

    def github(*args, **kwargs):
        assert args[2:5] == ("5", "--repo", target.github)
        assert kwargs["timeout"] == F.PR_GH_TIMEOUT
        if args[:2] == ("pr", "view"):
            return subprocess.CompletedProcess(args, 0, json.dumps(view), "")
        assert args == ("pr", "comment", "5", "--repo", target.github, "--body-file", "-")
        state.sent.append(kwargs["input"])
        url = f"https://github.com/{target.github}/pull/5#issuecomment-7"
        if state.reply != "missing":
            view["comments"].append({"body": kwargs["input"], "url": url})
        if state.reply == "timeout":
            raise subprocess.TimeoutExpired(args, 60)
        if state.reply == "lost":
            return None
        return subprocess.CompletedProcess(args, 0, url if state.reply != "wrong" else "other", "")

    def redeem(request, grant):
        # No comment signer exists. A simulated independent authority consumes only an exact request.
        if state.pending.get(grant) != request:
            return False
        del state.pending[grant]
        return True

    consumer = CommentConsumer(F, target, path, signed.checkpoints, signed.reader, signed.allowed_signers,
                               github, redeem)
    monkeypatch.setattr(sys, "argv", ["factory", *consumer.argv()])
    state.consumer = consumer
    state.pending["grant"] = consumer.request()
    return state


@pytest.mark.parametrize("prefix", [False, True])
def test_native_comment_and_duplicate(scenario, prefix, esc, monkeypatch, capsys):
    c = replace(scenario.consumer, explicit_repo=prefix)
    monkeypatch.setattr(sys, "argv", ["factory", *c.argv()])
    if prefix:
        c.path.write_bytes(b"Owner: Use the recorded plan.")
    request = c.request()
    scenario.pending["grant"] = request
    operation = json.loads(request)
    assert operation["assignment"] == vars(c.target) and operation["argv"] == c.argv()
    native = F.is_owner, F.gh
    assert call(c.apply, "grant") == 0
    assert not scenario.pending and not esc.events and c.checkpoints.load() == c.target
    newline = "\n" if prefix else "\r\n"
    assert scenario.sent == [f"Owner: Use the recorded plan.{newline}\n{operation['marker']}\n"]
    assert len(scenario.prompts) == 1
    assert scenario.prompts[0][-1] == "comment sha256 " + operation["text_sha256"]
    assert c.request() is None
    assert call(c.apply, "grant") == 0
    assert "not posted again" in capsys.readouterr().out
    assert len(scenario.sent) == len(scenario.prompts) == 1
    assert (F.is_owner, F.gh) == native


@pytest.mark.parametrize("change", [
    "argv", "prefix", "text", "owner", "approval", "state", "assignment", "pr", "head", "branch",
    "repo", "terminal", "authentication", "privacy", "conflict", "incomplete",
])
def test_refusal_before_consumption(scenario, change, esc, monkeypatch):
    c = scenario.consumer
    native = F.is_owner, F.gh
    if change == "argv":
        sys.argv[1:1] = ["--repo", "nous"]
    elif change == "prefix":
        c = replace(c, explicit_repo=True)
        monkeypatch.setattr(sys, "argv", ["factory", *c.argv()])
    elif change == "conflict":
        marker = json.loads(scenario.pending["grant"])["marker"]
        scenario.view["comments"].append({"body": "Different text " + marker})
    elif change == "incomplete":
        del scenario.view["comments"]
    elif change == "text":
        c.path.write_text("Owner: Use a different plan.")
    elif change == "owner":
        c.path.write_text("No owner answer.")
    elif change == "approval":
        scenario.pending["grant"] = b"other"
    elif change == "state":
        esc.docs["j"]["round"] += 1
    elif change == "assignment":
        c = replace(c, target=replace(c.target, project="another"))
    elif change == "pr":
        scenario.view["number"] += 1
    elif change == "head":
        scenario.view["headRefOid"] = "d" * 40
    elif change == "branch":
        scenario.view["headRefName"] = "other"
    elif change == "repo":
        scenario.view["headRepository"]["nameWithOwner"] = "other/repo"
    elif change == "terminal":
        monkeypatch.setattr(F, "owner_terminal", lambda: False)
    elif change == "authentication":
        monkeypatch.setattr(F, "_owner_authenticate", lambda request: False)
    elif change == "privacy":
        monkeypatch.setattr(F, "secrets", lambda text, where: ["synthetic refusal"])
    if change in ("branch", "repo", "authentication", "privacy"):
        assert call(c.apply, "grant") == 1
    else:
        with pytest.raises(ValueError):
            c.apply("grant")
    assert scenario.pending and not scenario.sent and not esc.events
    assert (F.is_owner, F.gh) == native


@pytest.mark.parametrize("change", ["destination", "body", "marker"])
def test_exact_native_write_required_before_redemption(scenario, monkeypatch, change):
    original = F.gh_pr

    def altered(*args, **kwargs):
        if args[:2] == ("pr", "comment"):
            if change == "destination":
                args = (*args[:2], "6", *args[3:])
            elif change == "body":
                kwargs["input"] = kwargs["input"].replace("recorded", "different")
            else:
                kwargs["input"] = kwargs["input"].split("<!--")[0]
        return original(*args, **kwargs)

    monkeypatch.setattr(F, "gh_pr", altered)
    with pytest.raises(ValueError, match="unexpected comment write"):
        scenario.consumer.apply("grant")
    assert len(scenario.prompts) == 1 and scenario.pending and not scenario.sent


@pytest.mark.parametrize("change", ["file", "state", "head", "duplicate", "lost-approval"])
def test_recheck_during_confirmation(scenario, change, esc, monkeypatch):
    c = scenario.consumer

    def confirm(request):
        if change == "file":
            c.path.write_text("Owner: Changed while confirming.")
        return True

    def redeem(request, grant):
        assert c.redeem(request, grant)
        if change == "state":
            esc.docs["j"]["rev"] += 1
        elif change == "head":
            scenario.view["headRefOid"] = "d" * 40
        elif change == "duplicate":
            marker = json.loads(request)["marker"]
            scenario.view["comments"].append({"body": c.path.read_bytes().decode() + "\n" + marker + "\n"})
        elif change == "lost-approval":
            return None
        return True

    monkeypatch.setattr(F, "_owner_authenticate", confirm)
    with pytest.raises(ValueError):
        replace(c, redeem=redeem).apply("grant")
    assert bool(scenario.pending) == (change == "file")
    assert not scenario.sent and not esc.events


@pytest.mark.parametrize("reply", ["timeout", "missing", "wrong", "lost"])
def test_unconfirmed_write_is_never_replayed(scenario, reply):
    c = scenario.consumer
    scenario.reply = reply
    if reply == "timeout":
        assert call(c.apply, "grant") == 5
    else:
        with pytest.raises(ValueError, match="unconfirmed GitHub"):
            c.apply("grant")
    assert not scenario.pending and len(scenario.sent) == 1
    if reply == "missing":
        with pytest.raises(ValueError, match="unconfirmed approval"):
            c.apply("grant")
    else:
        assert call(c.apply, "grant") == 0  # native marker finds the landed comment
    assert len(scenario.sent) == 1
