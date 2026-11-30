"""FACTORY_BUDGET_LIMITS: the owner's pacing knob for one session. It moves
the named windows' limits of `F budget` / budget_state() (and so of every
caller: verify-env shadow and backtest, the by-design attempt); a bad value
fails closed to the defaults and says why in `limits_error`.

Run: cd ~/.claude/factory/tests && uv run -q --no-project --with pytest python -m pytest -q
"""
from __future__ import annotations

import json
import time
from pathlib import Path

import pytest

from test_factory import F, call, jobs  # noqa: F401
from test_verify_s1 import vjobs  # noqa: F401
from test_verify_s2 import JID, last_json, rec_of
from test_verify_s5 import BT, parked, v5  # noqa: F401

# The real budget_state, before any fixture stubs it (v5 does).
REAL_BUDGET_STATE = F.budget_state
ENV = "FACTORY_BUDGET_LIMITS"
SID = "S1"


def reading(folder: Path, five_hour=None, seven_day=None, resets_at=None) -> None:
    """This session's status-line reading, as statusline-tap writes it."""
    later = resets_at or int(time.time()) + 3600
    rl = {}
    for win, pct in (("five_hour", five_hour), ("seven_day", seven_day)):
        if pct is not None:
            rl[win] = {"used_percentage": pct, "resets_at": later}
    (folder / "usage").mkdir(exist_ok=True)
    (folder / "usage" / f"{SID}.json").write_text(json.dumps(
        {"seen_at": int(time.time()), "rate_limits": rl}))


@pytest.fixture
def own(jobs, tmp_path, monkeypatch):  # noqa: F811
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", SID)
    monkeypatch.delenv(ENV, raising=False)
    return tmp_path


def budget(monkeypatch, capsys, value=None) -> tuple[int, dict]:
    if value is None:
        monkeypatch.delenv(ENV, raising=False)
    else:
        monkeypatch.setenv(ENV, value)
    capsys.readouterr()
    code = call(F.cmd_budget)
    return code, json.loads(capsys.readouterr().out)


def test_seven_day_88_waits_by_default_and_goes_at_97(own, monkeypatch, capsys):
    reading(own, seven_day=88)
    code, out = budget(monkeypatch, capsys)
    assert code == 1 and out["why"] == "seven_day 88% >= 85%"
    # Unset: the JSON carries none of the knob's fields.
    assert not {"limits", "limits_source", "limits_error"} & set(out)
    code, out = budget(monkeypatch, capsys, "seven_day=97")
    assert code == 0 and out["go"] is True
    assert out["limits"] == {"five_hour": 75, "seven_day": 97}
    assert out["limits_source"] == "env" and "limits_error" not in out
    # An empty value is unset.
    code, out = budget(monkeypatch, capsys, "")
    assert code == 1 and not {"limits", "limits_source", "limits_error"} & set(out)


def test_both_windows_and_surrounding_spaces(own, monkeypatch, capsys):
    reading(own, five_hour=80, seven_day=96)
    assert budget(monkeypatch, capsys)[0] == 1
    code, out = budget(monkeypatch, capsys, " five_hour = 90 , seven_day=97 ")
    assert code == 0 and out["limits"] == {"five_hour": 90, "seven_day": 97}
    assert out["limits_source"] == "env"


def test_five_hour_only_override_keeps_seven_day_at_85(own, monkeypatch, capsys):
    reading(own, five_hour=80, seven_day=86)
    code, out = budget(monkeypatch, capsys, "five_hour=90")
    assert code == 1 and out["why"] == "seven_day 86% >= 85%"
    assert out["limits"] == {"five_hour": 90, "seven_day": 85}
    assert out["limits_source"] == "env"


def test_lowering_a_limit_waits_sooner(own, monkeypatch, capsys):
    reading(own, seven_day=60)
    assert budget(monkeypatch, capsys)[0] == 0
    code, out = budget(monkeypatch, capsys, "seven_day=50")
    assert code == 1 and out["why"] == "seven_day 60% >= 50%"
    assert out["limits"] == {"five_hour": 75, "seven_day": 50}


@pytest.mark.parametrize("value, why", [
    ("weekly=97", "unknown window"),
    ("seven_day=0", "1..100"),
    ("seven_day=101", "1..100"),
    ("abc", "not window=int"),
    ("seven_day=", "1..100"),
    ("seven_day=97,seven_day=90", "twice"),
    ("seven_day=9x", "1..100"),
    ("seven_day=-5", "1..100"),
    ("seven_day=97,", "empty item"),
    ("five_hour=90,bogus", "not window=int"),
])
def test_an_invalid_value_fails_closed_to_every_default(own, monkeypatch, capsys, value, why):
    """Any bad item: the defaults for every window (a valid item beside it
    moves nothing), and limits_error says why."""
    reading(own, five_hour=80, seven_day=88)
    code, out = budget(monkeypatch, capsys, value)
    assert code == 1
    assert out["why"] == "five_hour 80% >= 75%; seven_day 88% >= 85%"
    assert why in out["limits_error"] and out["limits_error"].startswith(ENV)
    assert "limits" not in out and "limits_source" not in out


def test_the_fields_ride_on_every_answer(own, monkeypatch, capsys):
    """No reading at all is GO; the knob's fields are there too."""
    code, out = budget(monkeypatch, capsys, "seven_day=97")
    assert code == 0 and "no reading" in out["reading"]
    assert out["limits"] == {"five_hour": 75, "seven_day": 97} and out["limits_source"] == "env"
    code, out = budget(monkeypatch, capsys, "seven_day=0")
    assert code == 0 and "1..100" in out["limits_error"]


def test_budget_state_reads_the_env_each_call(own, monkeypatch):
    reading(own, seven_day=88)
    monkeypatch.setenv(ENV, "seven_day=97")
    assert F.budget_state()["go"] is True
    monkeypatch.setenv(ENV, "seven_day=9x")
    st = F.budget_state()
    assert st["go"] is False and "limits_error" in st
    monkeypatch.delenv(ENV)
    assert F.budget_state()["go"] is False


def test_verify_env_backtest_honours_the_knob(v5, capsys, monkeypatch):
    """verify-env <job> backtest reads the real budget: a seven_day 88%
    reading skips it by default and with a bad value, and the session's
    seven_day=97 lets it start."""
    monkeypatch.setattr(F, "budget_state", REAL_BUDGET_STATE)
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", SID)
    monkeypatch.delenv(ENV, raising=False)
    reading(F.FACTORY, seven_day=88)
    parked(v5, monkeypatch, {"phase": "merged", "base_sha": v5.base, "pushed_head": v5.head,
                             "pr": None})
    argv = [BT, "--proof", "pytest"]
    capsys.readouterr()
    assert call(F.cmd_verify_env, JID, argv) == 1
    assert last_json(capsys) == {"run": "skip", "why": "budget"}
    assert not F.WORKTREES.exists() and rec_of(BT) in (None, {})
    monkeypatch.setenv(ENV, "seven_day=101")
    assert call(F.cmd_verify_env, JID, argv) == 1
    assert last_json(capsys) == {"run": "skip", "why": "budget"}
    monkeypatch.setenv(ENV, "seven_day=97")
    assert call(F.cmd_verify_env, JID, argv) == 0
    env = last_json(capsys)
    assert (env["run"], env["round"]) == ("agent", BT)
    assert rec_of(BT)["head"] == v5.head
