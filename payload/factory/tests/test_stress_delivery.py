"""Lost receipts in the stock in-memory Herdr world. No terminal or real job is used."""

import json
import subprocess

import pytest
import test_job_session as sim

js = sim.js


@pytest.mark.parametrize("existing", [False, True])
@pytest.mark.parametrize("stale_status", [False, True])
def test_accepted_prompt_loses_receipt(js, monkeypatch, capsys, existing, stale_status):
    world = sim.World()
    if existing:
        sim.with_session(js, world, monkeypatch, capsys)
    original = world.herdr
    accepted = []

    def lose_first_receipt(args):
        answer = original(args)
        if args[:2] == ["agent", "prompt"]:
            accepted.append(args[2])
            if len(accepted) == 1:
                if stale_status:
                    # The worker queue accepted the message; the next status read is still idle.
                    world.agents[args[2]]["agent_status"] = "idle"
                raise subprocess.TimeoutExpired(args, 150)
        return answer

    world.herdr = lose_first_receipt
    code, first = sim.opened(js, world, monkeypatch, capsys)
    reclaimed = sum(c[1:2] == ["claim"] for c in world.calls)
    again, second = sim.opened(js, world, monkeypatch, capsys)
    print(
        "AUDIT",
        json.dumps(
            {
                "kind": "lost-receipt",
                "existing": existing,
                "stale": stale_status,
                "accepted": len(accepted),
                "claim_attempts": reclaimed,
                "first": [code, first["action"]],
                "second": [again, second["action"]],
                "workspaces": len(world.workspaces),
            }
        ),
    )
    assert len(world.workspaces) == 1
    assert len(accepted) == 1, "the same resume message was accepted twice"
    assert not reclaimed, "attempted to reclaim a lease after an acknowledged-by-worker but timed-out send"


def test_many_busy_ticks_remain_quiet(js, monkeypatch, capsys):
    world = sim.World()
    sim.with_session(js, world, monkeypatch, capsys, status="working")
    results = [sim.opened(js, world, monkeypatch, capsys) for i in range(100)]
    assert all(code == 3 and r["action"] == "none" for code, r in results)
    assert not any(c[1:3] == ["agent", "prompt"] for c in world.calls)
    assert len(world.workspaces) == 1


@pytest.mark.parametrize(
    "rc,reply",
    [
        (0, ""),
        (0, "{}"),
        (1, ""),
        (1, '{"error":"timeout waiting for agent"}'),
        (0, '{"result":false}'),
        (0, "[]"),
        (0, '{"result":null}'),
    ],
)
def test_pending_survives_missing_receipt_and_requires_new_lease(js, monkeypatch, capsys, rc, reply):
    world = sim.World()
    original = world.herdr

    def uncertain(args):
        if args[:2] == ["agent", "prompt"]:
            assert sim.record(js)[sim.JOB]["pending_until"] > js.time.time()
            return subprocess.CompletedProcess(args, rc, reply, "")
        return original(args)

    world.herdr = uncertain
    code, got = sim.opened(js, world, monkeypatch, capsys)
    assert code == 3 and got["pending_until"] > js.time.time()
    assert ["claim", sim.JOB] not in world.helper_calls()
    world.herdr = original
    assert sim.opened(js, world, monkeypatch, capsys)[0] == 3
    assert len(world.prompts()) == 1
    monkeypatch.setattr(js.time, "time", lambda: got["pending_until"] + 1)
    world.handoff_rc = 3
    assert sim.opened(js, world, monkeypatch, capsys)[0] == 3
    assert len(world.prompts()) == 1
    world.handoff_rc = 0
    assert sim.opened(js, world, monkeypatch, capsys)[0] == 0
    assert len(world.prompts()) == 2
    assert "pending_until" not in sim.record(js)[sim.JOB]
