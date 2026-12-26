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


def test_goo1222_a_mutant_run_leaves_the_callers_repository_alone(tmp_path, monkeypatch):
    """`git init` for the stand-in repo follows GIT_DIR when it is set."""
    stage, theirs = tmp_path / "stage", tmp_path / "theirs.git"
    (stage / "factory" / "bin").mkdir(parents=True)
    (stage / "factory" / "tests").mkdir()
    (stage / "factory" / "bin" / "gh-guard").write_text("X = 1\n")
    (stage / "factory" / "tests" / "test_x.py").write_text("def test_x():\n    pass\n")
    (tmp_path / "out").mkdir()
    monkeypatch.setenv("GIT_DIR", str(theirs))
    res = guard_mutants.run_one({"id": "m", "group": "g", "pairs": [("1", "2")],
                                 "tests": ["test_x.py"]}, stage, tmp_path / "out")
    assert res["status"] == "survived", res
    assert not theirs.exists()
    assert (tmp_path / "out" / "m" / "factorytester" / "development" / "RAG_system"
            / ".git").is_dir()
