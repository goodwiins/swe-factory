"""Exercise the owner's rollout with fake hosts and no SSH or live job writes."""
from pathlib import Path
import runpy
import sys

import pytest


@pytest.fixture
def fleet(monkeypatch, request):
    interrupt = getattr(request, "param", False)
    script = Path(__file__).resolve().parents[2] / "scripts/activate-two-macs"
    main = runpy.run_path(str(script))["main"]
    modes = {"mini": {"mode": "on", "slots": 2}, "mbp": {"mode": "shadow", "slots": None}}
    stores = {"mini": "off", "mbp": "off"}
    jobs = {"mini": "free", "mbp": "remote"}
    changes = []

    def inspect(host):
        return "matching package", modes[host], stores[host]

    def factory(host, command, *args, change=False):
        if change:
            changes.append((host, command))
            if command == "parallel":
                assert args == ("on", "--slots", "1")
                modes[host] = {"mode": "on", "slots": 1}
            else:
                assert command == "lease-store" and args == ("on",)
                if interrupt and host == "mbp" and len(changes) == 3:
                    raise OSError("interrupted")
                stores[host] = "on"
        elif command == "--read-only":
            assert args == ("list", "--json")
            if host not in jobs:
                return {"jobs": [], "offline": None}
            row = dict(id="job", linear="issue", phase="build", home="mini", lease=jobs[host])
            return {"jobs": [row], "offline": None}
        elif command == "parallel":
            return modes[host]
        else:
            assert command == "lease-store"
            return {"lease_store": stores[host]}

    monkeypatch.setitem(main.__globals__, "inspect", inspect)
    monkeypatch.setitem(main.__globals__, "factory", factory)
    monkeypatch.setattr(sys, "argv", [str(script)])
    monkeypatch.setattr(sys.stdin, "isatty", lambda: True)
    monkeypatch.setattr("builtins.input", lambda prompt: "PAUSED")
    return main, jobs, changes


def test_empty_fleet_can_preflight_and_activate(fleet):
    main, jobs, changes = fleet
    jobs.clear()
    main()
    assert not changes
    sys.argv.append("--apply")
    main()
    assert changes == [("mini", "parallel"), ("mini", "lease-store"),
                       ("mbp", "lease-store"), ("mbp", "parallel")]


def test_empty_offline_cache_stops_activation(fleet, monkeypatch):
    main, _, changes = fleet
    monkeypatch.setitem(main.__globals__, "factory", lambda *args: {"offline": "unreachable", "jobs": []})
    sys.argv.append("--apply")
    with pytest.raises(SystemExit, match="cannot verify live jobs"):
        main()
    assert not changes


def test_only_one_empty_host_stops_activation(fleet):
    main, jobs, changes = fleet
    del jobs["mini"]
    sys.argv.append("--apply")
    with pytest.raises(SystemExit, match="views disagree"):
        main()
    assert not changes


def test_preflight_and_held_lease(fleet):
    main, jobs, changes = fleet
    main()
    assert not changes
    sys.argv.append("--apply")
    jobs["mbp"] = "other"
    with pytest.raises(SystemExit, match="held job"):
        main()
    assert not changes


@pytest.mark.parametrize("fleet", [True], indirect=True)
def test_retry_keeps_macbook_in_shadow_until_both_stores_are_ready(fleet):
    main, _, changes = fleet
    sys.argv.append("--apply")
    with pytest.raises(OSError, match="interrupted"):
        main()
    assert changes == [("mini", "parallel"), ("mini", "lease-store"), ("mbp", "lease-store")]
    main()
    assert changes[3:] == [("mbp", "lease-store"), ("mbp", "parallel")]
    main()
    assert len(changes) == 5
