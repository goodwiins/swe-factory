"""GOO-1156. Run only under ./run-tests.sh with the disposable Factory fixture."""
from dataclasses import dataclass, field, replace
import datetime
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
from unittest.mock import patch

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
sys.path.insert(0, str(Path.cwd()))
from owner_mode import ModeChange, ModeTarget
from test_factory import F, as_owner, jobs  # noqa: F401


class Day(datetime.date):
    @classmethod
    def today(cls):
        return cls(2026, 12, 22)


@dataclass
class Confirmation:
    """One independent fixture decision, with a synthetic age in seconds."""
    expected: ModeChange
    token: object = field(default_factory=object)
    age: int = 0

    def redeem(self, change, token):
        if token is None or token is not self.token or not 0 <= self.age < 60 or change != self.expected:
            raise ValueError("unexpected, expired or spent confirmation")
        self.token = None


@dataclass(frozen=True)
class Comparison:
    target: ModeTarget
    confirmation: Confirmation

    def apply(self, token):
        target = self.target
        field, path = target.setting()
        previous = target.current(F)
        # Only the native command interprets flags, dates and slot counts.
        # Its own update still requires the native terminal and OS gates.
        with tempfile.TemporaryDirectory(dir=target.root) as folder:
            staged = Path(folder) / path.name
            if previous is not None:
                staged.write_bytes(previous)
            with patch.object(F, field, staged):
                F.dispatch(F.repo_flag(list(target.argv)))
            change = ModeChange(target, previous, staged.read_bytes())
            change.check(F, staged)
            self.confirmation.redeem(change, token)
            change.check(F, staged)
            staged.replace(path)


@pytest.fixture
def comparison(jobs, monkeypatch):
    as_owner(monkeypatch)
    monkeypatch.setattr(F, "dt", SimpleNamespace(date=Day))
    prompts = []
    monkeypatch.setattr(F, "_owner_authenticate", lambda request: prompts.append(request) or True)

    def setup(command="parallel on", previous=None, replacement=b"on 2 2026-12-22\n"):
        argv = ("--repo", "nous", *command.split())
        target = ModeTarget(jobs.parent, "mini", "nous", "goodwiins/NOUS-Research-Assistant", argv)
        monkeypatch.setattr(sys, "argv", ["factory", *argv])
        path = target.setting()[1]
        if previous is not None:
            path.write_bytes(previous)
        decision = Confirmation(ModeChange(target, previous, replacement))
        return Comparison(target, decision), path, prompts

    return setup


@pytest.mark.parametrize("command,previous,replacement", [
    ("verify-mode gate", None, b"gate 2026-12-22\n"),
    ("verify-mode gate --since 2026-12-01", b"shadow\n", b"gate 2026-12-01\n"),
    ("ci-stale on", b"shadow\n", b"on\n"),
    ("parallel on", None, b"on 2 2026-12-22\n"),
    ("parallel on --slots 0", b"on 3 2026-12-01\n", b"on 0 2026-12-01\n"),
])
def test_one_use(comparison, command, previous, replacement):
    consumer, path, prompts = comparison(command, previous, replacement)
    token = consumer.confirmation.token
    consumer.apply(token)
    assert path.read_bytes() == replacement
    assert prompts == [["factory --repo nous " + command]]
    # A matching previous state must not make the token usable again.
    if previous is None:
        path.unlink()
    else:
        path.write_bytes(previous)
    with pytest.raises(ValueError, match="spent"):
        consumer.apply(token)
    assert (path.read_bytes() if path.exists() else None) == previous


@pytest.mark.parametrize("fault", ["host", "repository", "argv", "previous", "slots", "date", "expiry", "future",
                                   "terminal", "os", "lost-reply", "during-redemption", "midnight"])
def test_refused(comparison, monkeypatch, fault):
    consumer, path, _ = comparison()
    decision = consumer.confirmation
    token = decision.token
    if fault == "host":
        monkeypatch.setenv("FACTORY_HOST", "other")
    elif fault == "repository":
        monkeypatch.setattr(F.CTX, "GH_REPO", "other/repo")
    elif fault == "argv":
        # Explicit default produces identical bytes but is a different request.
        target = replace(consumer.target, argv=consumer.target.argv + ("--slots", "2"))
        decision.expected = replace(decision.expected, target=target)
    elif fault == "previous":
        path.write_bytes(b"off\n")
    elif fault == "slots":
        decision.expected = replace(decision.expected, replacement=b"on 3 2026-12-22\n")
    elif fault == "date":
        decision.expected = replace(decision.expected, replacement=b"on 2 2026-12-21\n")
    elif fault in {"expiry", "future"}:
        decision.age = 60 if fault == "expiry" else -1
    elif fault == "terminal":
        monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "synthetic")
    elif fault == "os":
        monkeypatch.setattr(F, "_owner_authenticate", lambda request: False)
    else:
        redeem = decision.redeem

        def interrupt(*args):
            redeem(*args)
            if fault == "lost-reply":
                raise InterruptedError()
            if fault == "midnight":
                monkeypatch.setattr(Day, "today", lambda: Day(2026, 12, 23))
            else:
                path.write_bytes(b"shadow\n")

        decision.redeem = interrupt

    error = {"os": SystemExit, "lost-reply": InterruptedError}.get(fault, ValueError)
    with pytest.raises(error):
        consumer.apply(token)
    if fault in {"lost-reply", "during-redemption", "midnight"}:
        assert decision.token is None
    else:
        assert decision.token is token
    prior = {"previous": b"off\n", "during-redemption": b"shadow\n"}.get(fault)
    assert (path.read_bytes() if path.exists() else None) == prior


@pytest.mark.parametrize("command,replacement", [
    ("verify-mode gate --since 2026-12-01", b"gate 2026-12-02\n"),
    ("ci-stale on", b"shadow\n"),
])
def test_wrong_replacement(comparison, command, replacement):
    consumer, path, _ = comparison(command, b"off\n", replacement)
    with pytest.raises(ValueError, match="unexpected"):
        consumer.apply(consumer.confirmation.token)
    assert path.read_bytes() == b"off\n"
