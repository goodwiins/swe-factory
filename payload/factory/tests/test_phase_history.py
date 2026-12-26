"""Phase history: every change of a job's phase, recorded with the save.

Run from the checkout: ./run-tests.sh test_phase_history.py
"""
import json
import subprocess

import pytest

from test_factory import (F, SameIdStore, as_host, as_owner, call, jobs, make_job,  # noqa: F401  (jobs is a fixture)
                          recorded_note, stub_git)


def history(job: str):
    return F.STORE.docs[job].get("phase_history")


def moves(job: str) -> list:
    return [(row["from"], row["to"]) for row in history(job) or []]


def test_a_save_that_changes_the_phase_records_the_change(jobs):
    make_job(jobs, "j", phase="build")
    d = F.load("j")
    d["phase"] = "review"
    F.save(d)
    stored = F.STORE.docs["j"]
    assert type(stored["updated_at"]) is int
    assert stored["phase_history"] == [{"at": stored["updated_at"], "from": "build", "to": "review"}]
    # The caller's document and this Mac's cache hold the rows as written.
    assert d["phase_history"] == stored["phase_history"]
    cache = json.loads((jobs / "j" / "job.json").read_text())["cache"]
    assert cache["phase_history"] == stored["phase_history"]


def test_a_save_that_keeps_the_phase_adds_no_history(jobs):
    make_job(jobs, "j", phase="build")
    d = F.load("j")
    d["round"] = 2
    F.save(d)
    assert "phase_history" not in F.STORE.docs["j"] and "phase_history" not in d


def test_each_change_adds_one_row_after_the_stored_ones(jobs):
    make_job(jobs, "j", phase="build")
    for phase in ("review", "build", "review", "approve"):
        d = F.load("j")
        d["phase"] = phase
        F.save(d)
    assert moves("j") == [("build", "review"), ("review", "build"), ("build", "review"), ("review", "approve")]


def test_the_stored_rows_win_over_the_callers_copy(jobs):
    kept = [{"at": 100, "from": None, "to": "spec"}, {"at": 200, "from": "spec", "to": "build"}]
    make_job(jobs, "j", phase="build", phase_history=kept)
    d = F.load("j")
    d["phase_history"] = [{"at": 1, "from": "merged", "to": "build"}]
    d["phase"] = "review"
    F.save(d)
    assert history("j")[:2] == kept and moves("j")[2:] == [("build", "review")]
    # A save that keeps the phase writes the stored rows back too.
    d = F.load("j")
    d.pop("phase_history")
    d["round"] = 2
    F.save(d)
    assert len(history("j")) == 3 and d["phase_history"] == history("j")


def test_a_caller_cannot_add_rows_where_none_are_stored(jobs):
    make_job(jobs, "j", phase="build")
    d = F.load("j")
    d["phase_history"] = [{"at": 1, "from": "spec", "to": "build"}]
    d["round"] = 2
    F.save(d)
    assert "phase_history" not in F.STORE.docs["j"] and "phase_history" not in d


def test_the_newest_rows_are_kept(jobs):
    full = [{"at": n, "from": "build", "to": "review"} for n in range(F.PHASE_HISTORY_MAX)]
    make_job(jobs, "j", phase="build", phase_history=full)
    d = F.load("j")
    d["phase"] = "review"
    F.save(d)
    rows = history("j")
    assert len(rows) == F.PHASE_HISTORY_MAX and rows[:-1] == full[1:]
    assert (rows[-1]["from"], rows[-1]["to"]) == ("build", "review")


def test_a_refused_save_records_nothing(jobs):
    make_job(jobs, "j", phase="build")
    d = F.load("j")
    F.STORE.docs["j"]["rev"] = 7          # another writer landed since the read
    d["phase"] = "review"
    assert call(F.save, d) == 5
    assert "phase_history" not in F.STORE.docs["j"] and "phase_history" not in d


@pytest.mark.parametrize("stored", ["x", 7, {"at": 1}, None])
def test_a_malformed_stored_history_never_hides_the_job(jobs, stored):
    make_job(jobs, "j", phase="build", phase_history=stored)
    d = F.load("j")                       # the job still loads
    d["phase"] = "review"
    F.save(d)
    assert moves("j") == [("build", "review")]


def test_rows_already_stored_are_written_back_as_they_are(jobs):
    make_job(jobs, "j", phase="build", phase_history=["x", 3])
    d = F.load("j")
    d["phase"] = "review"
    F.save(d)
    assert history("j")[:2] == ["x", 3] and history("j")[2]["to"] == "review"


@pytest.mark.parametrize("owner", [False, True], ids=["session", "owner"])
def test_no_one_sets_the_history_by_hand(jobs, monkeypatch, capsys, owner):
    if owner:
        as_owner(monkeypatch)
    make_job(jobs, "j", phase="build", phase_history=[{"at": 100, "from": None, "to": "build"}])
    before = json.dumps(F.STORE.docs, sort_keys=True)
    for value in ("null", "x"):
        assert call(F.cmd_set, "j", [f"phase_history={value}"]) == 2
        assert "phase_history is kept by the helper" in capsys.readouterr().err
    assert json.dumps(F.STORE.docs, sort_keys=True) == before


# --------------------------------------------------- the commands' moves --

def test_set_records_the_move(jobs):
    make_job(jobs, "j", phase="approve", round=2)
    assert call(F.cmd_set, "j", ["phase=build", "round=3"]) == 0
    assert moves("j") == [("approve", "build")]


def test_reopen_records_the_move(jobs, tmp_path):
    make_job(jobs, "j", phase="escalated", kind="DEFECT", round=2, pr=5,
             lenses_round={"1": ["code", "security"]}, escalated_stage="build")
    note = tmp_path / "answers.md"
    note.write_text("Owner: the tool refusal is fixed, go on")
    recorded_note("j", note)
    assert call(F.cmd_reopen, "j", ["--note", str(note)]) == 0
    assert moves("j") == [("escalated", "build")]


def test_gc_records_the_finish_of_each_job_it_moves(jobs, tmp_path, monkeypatch):
    make_job(jobs, "esc", phase="escalated", kind="DEFECT", pr=1)
    make_job(jobs, "blk", phase="blocked", pr=2)
    make_job(jobs, "open", phase="escalated", kind="DEFECT", pr=3)
    monkeypatch.setattr(F, "WORKTREES", tmp_path / "wt")
    states = {"1": "MERGED", "2": "CLOSED", "3": "OPEN"}
    monkeypatch.setattr(F, "gh", lambda *a, **k: subprocess.CompletedProcess(
        a, 0, json.dumps({"state": states[a[2]]}) if a[:2] == ("pr", "view") else "{}", ""))
    assert call(F.cmd_gc, True) == 0
    assert moves("esc") == [("escalated", "merged")]
    assert moves("blk") == [("blocked", "closed")]
    assert "phase_history" not in F.STORE.docs["open"]


def test_init_records_the_first_phase_from_nothing(jobs, tmp_path, monkeypatch):
    stub_git(monkeypatch, {"rev-parse": "b" * 40})
    monkeypatch.setattr(F, "WORKTREES", tmp_path / "wts")
    assert call(F.cmd_init, ["fix", "it"]) == 0
    (job,) = F.STORE.docs
    assert moves(job) == [(None, "spec")]


def test_an_init_rolled_back_around_save_records_the_abandon(jobs, tmp_path, monkeypatch):
    """Two Macs pick one job id: the loser marks its own document abandoned
    with a direct write, which save() never sees."""
    stub_git(monkeypatch, {"rev-parse": "b" * 40})
    monkeypatch.setattr(F, "WORKTREES", tmp_path / "wts")
    store = SameIdStore()
    monkeypatch.setattr(F, "STORE", store)
    as_host(monkeypatch, tmp_path, "mbp")

    def mini_lands(doc):         # the mini wrote first: get() finds its document
        store.atts.insert(0, {**doc, "linear": "GOO-1", "home": "mini", "lease": None,
                              "registered_at": doc["registered_at"] - 1, "write_token": "x"})
    store.on_write = mini_lands
    assert call(F.cmd_init, ["fix", "it"]) == 5
    mini, mbp = store.atts
    assert mini["phase"] == "spec" and mbp["phase"] == "abandoned"
    assert [(row["from"], row["to"]) for row in mbp["phase_history"]] == [
        (None, "spec"), ("spec", "abandoned")]
    assert mbp["phase_history"][-1]["at"] == mbp["updated_at"]
