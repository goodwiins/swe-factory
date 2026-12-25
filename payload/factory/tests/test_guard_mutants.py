"""The mutant sweep (guard_mutants.py) is run by hand and stops at the first
mutant it cannot apply, so a guard edit that moves an anchor is caught here."""
from pathlib import Path

import guard_mutants

GUARD = Path(__file__).resolve().parents[1] / "bin" / "gh-guard"


def test_goo1222_every_mutant_applies_to_the_current_guard():
    text, bad = GUARD.read_text(), []
    for m in guard_mutants.mutants():
        try:
            new = guard_mutants.apply(text, m["pairs"])
        except SystemExit as e:
            bad.append(f"{m['id']}: {e}")
            continue
        if new == text:
            bad.append(f"{m['id']}: no change")
    assert not bad, "\n".join(bad)
