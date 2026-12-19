"""Verifier v1, build step 5: the fix-only control, the mutants on every
PASS (VERIFY_MUTANT_GATE on since GOO-863), the similarity line, the
backtest (`verify-env <job> backtest`, `verify-collect <job> backtest`),
`F stats` and `F doctor` (VERIFIER-SPEC.md sections 4.6, 6.3, 6.7, 8.1,
8.2 and 8.4).

The numbers in the docstrings are the tests of section 9.1.

Unit tests fake the runner as test_verify_s2.py does (`Runner` replaces
`run_group`; the worktrees are real `git worktree add` of a toy repo in
tmp_path). Tests marked `live` run real pytest under the real sandbox in
real worktrees, all under scratchpad/tmp-verify-s5/; they skip unless
FACTORY_LIVE=1.

Run: cd ~/.claude/factory/tests && uv run -q --no-project --with pytest python -m pytest -q
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

from test_factory import F, call, jobs, make_job, sh  # noqa: F401
from test_verify_s1 import set_mode, spec_text, vjobs  # noqa: F401
from test_verify_s2 import (JID, LIB, REPRO, REPRO_BODY, VT, Runner, clone_add, clone_remove,
                            env_start, last_json, live, live_factory_owned, live_factory_state,
                            live_factory_writes, pin_for, rec_of, run,
                            toy_repo, write_repro)

# Live runs only (FACTORY_LIVE=1). The default was a session scratchpad
# that a /tmp cleanup wiped; it is now under the staging folder in HOME.
LIVE_ROOT = Path(os.environ.get(
    "FACTORY_LIVE_TMP_S5",
    str(Path.home() / "development" / "factory-staging" / "tmp-verify-s5")))
BT = F.VERIFY_BACKTEST_KEY

# The head of the toy change with three mutable lines in the fix, a
# test-side file (conftest.py, set back by the fix-only control) and files
# no mutant may touch: the conftest, the committed test, a frontend file.
CALC_HEAD = ("def add(a, b):\n    exact = True\n    neg = a < 0\n"
             "    return a + b if exact or neg else a - b\n")
CONFTEST = "FLAG = True\n"
EXTRA = {"backend/calc.py": CALC_HEAD, "backend/tests/conftest.py": CONFTEST,
         "frontend/src/flag.ts": "export const on = true;\n"}


# ------------------------------------------------------------ harness --

def _vt(vjobs, tmp_path, monkeypatch, extra=None, make_repo=None) -> VT:
    """test_verify_s2's `vt`, with a toy change of our own (`make_repo`
    builds another toy repo: fix round 1)."""
    t = VT()
    t.repo, t.base, t.head = (make_repo or toy_repo)(tmp_path / "toy", extra_head=extra)
    monkeypatch.setattr(F, "REPO", t.repo)
    monkeypatch.setattr(F, "WORKTREES", tmp_path / "wts")
    monkeypatch.setattr(F, "verify_worktree_add", clone_add)
    monkeypatch.setattr(F, "verify_worktree_remove", clone_remove)
    monkeypatch.setattr(F, "port_free", lambda port: True)
    monkeypatch.setattr(F, "budget_state", lambda: {"go": True})
    set_mode("shadow")
    make_job(vjobs, JID, phase="review", round=1, worktree=str(t.repo), branch="factory/j",
             base_sha=t.base, created="2026-11-25T10:00:00")
    (vjobs / JID / "spec.md").write_text(spec_text())
    F.STORE.docs[JID]["verify_pin"] = pin_for(JID)
    t.venv = tmp_path / "venv"
    (t.venv / "bin").mkdir(parents=True)
    t.prepared = []

    def fake_prepare(job, key, rec, runner, base_tree, deadline=None):
        t.prepared.append((job, key, runner))
        return {"venvs": {"base": str(t.venv), "head": str(t.venv)}}, None

    monkeypatch.setattr(F, "prepare", fake_prepare)
    t.runner = Runner(t.base)
    monkeypatch.setattr(F, "run_group", t.runner)
    t.jobs = vjobs
    t.tmp = tmp_path
    return t


@pytest.fixture
def v5(vjobs, tmp_path, monkeypatch):
    return _vt(vjobs, tmp_path, monkeypatch, EXTRA)


def red_and_flip(t, capsys, key="1", body=REPRO_BODY) -> dict:
    env = env_start(t, capsys, key)
    write_repro(Path(env["folder"]), body=body)
    assert call(F.cmd_verify_prep, JID, key) == 0
    for want in ("red", "flip"):
        code, last, out = run(env["token"], capsys)
        assert (code, last["outcome"]) == (0, want), out
    return env


def head_calc(call_) -> str:
    p = Path(call_["cwd"]) / "backend" / "calc.py"
    return p.read_text() if p.exists() else ""


def fail_next_head(t, when) -> None:
    """The fake runner answers assert-fail on a head invocation for which
    `when(call)` holds, and its default otherwise."""
    def hook(c):
        if c["side"] == "head" and when(c):
            t.runner.plan["head"].insert(0, "assert-fail")
    t.runner.hook = hook


def confirm_and_collect(t, capsys, key="1", last_attempt=False) -> tuple[dict, str]:
    assert call(F.cmd_verify_confirm, JID, key) == 0
    capsys.readouterr()
    if last_attempt:   # no repair attempt (4.6): the INCONCLUSIVE is recorded
        F.rec_update(JID, key, lambda r: r.update(attempts=F.VERIFY_ATTEMPTS))
    assert call(F.cmd_verify_collect, JID, [key]) == 0
    return rec_of(key), capsys.readouterr().out


# ----------------------------------------------------------- fix-only --

def test_fix_only_control_fails_a_reproduction_that_needs_test_files(v5, capsys):
    """9.1 test 42: the change's test-side files (VERIFY_TEST_INFRA) set back
    to the base; the reproduction fails there, so the result is
    INCONCLUSIVE depends-on-test-files (row 7), not a PASS."""
    assert F.fix_only_paths(v5.base, v5.head) == ["backend/tests/conftest.py"]
    env = red_and_flip(v5, capsys)
    seen = []

    def when(c):
        gone = not (Path(c["cwd"]) / "backend/tests/conftest.py").exists()
        seen.append((gone, (Path(c["cwd"]) / "backend/tests/unit/test_calc.py").exists(), head_calc(c)))
        return gone
    fail_next_head(v5, when)
    rec, out = confirm_and_collect(v5, capsys, last_attempt=True)
    ctl = rec["confirm"]["controls"]
    assert ctl["fix_only"].startswith("fails: assert-fail: test_add"), ctl
    assert out.startswith("VERIFY: INCONCLUSIVE (shadow, depends-on-test-files"), out
    e = F.STORE.docs[JID]["verify_shadow"]["1"]
    assert (e["verdict"], e["why"]) == ("INCONCLUSIVE", "depends-on-test-files")
    assert e["controls"]["fix_only"] == ctl["fix_only"]
    assert set(e["controls"]) == {"fix_only", "mutants", "killed", "total", "candidates"}
    text = (v5.jobs / JID / "round-1" / "shadow-verify.md").read_text()
    assert f"Fix-only tree: {ctl['fix_only']}" in text
    # The control ran once in the confirmation's head tree, with the
    # conftest gone and the committed test (not test-side) still there.
    assert [s for s in seen if s[0]] == [(True, True, CALC_HEAD)]
    assert not Path(env["folder"]).exists() and list(F.WORKTREES.iterdir()) == []
    # Fix round 1: no mutant runs once the fix-only tree fails (the result
    # can no longer be a PASS; 8.4 runs controls only on a would-be PASS).
    assert ctl["mutants"] == "not run: the fix-only tree fails" and ctl["mutant_rows"] == []
    assert all(head_calc_seen == CALC_HEAD for _, _, head_calc_seen in seen)
    assert e["controls"]["total"] == 0


def test_fix_only_passes_and_is_not_needed_without_test_side_files(vjobs, tmp_path, monkeypatch, capsys):
    """9.1 test 42, the other rows: a reproduction that passes without the
    change's test-side files is a PASS; a change with none says so."""
    t = _vt(vjobs, tmp_path, monkeypatch, EXTRA)
    seen = []
    t.runner.hook = lambda c: seen.append((Path(c["cwd"]) / "backend/tests/conftest.py").exists())
    red_and_flip(t, capsys)
    rec, out = confirm_and_collect(t, capsys)
    assert rec["confirm"]["controls"]["fix_only"] == "passes"
    assert out.startswith("VERIFY: PASS (shadow, flip"), out
    assert False in seen   # one head run had no conftest


def test_fix_only_not_needed_when_the_change_has_no_test_side_file(vjobs, tmp_path, monkeypatch, capsys):
    t = _vt(vjobs, tmp_path, monkeypatch)
    red_and_flip(t, capsys)
    rec, _ = confirm_and_collect(t, capsys)
    assert rec["confirm"]["controls"]["fix_only"] == "not needed (the change touches no test-side file)"


def test_fix_only_removes_files_new_on_the_head_and_restores_them(vjobs, tmp_path, monkeypatch, capsys):
    """Test-side files the base lacks (in a new folder too) are gone during
    the control and back for what follows (the mutants)."""
    t = _vt(vjobs, tmp_path, monkeypatch, {**EXTRA, "backend/tests/fixtures/data.json": "{\"v\": 2}\n"})
    seen = []

    def hook(c):
        p = Path(c["cwd"]) / "backend/tests/fixtures/data.json"
        seen.append((head_calc(c) != CALC_HEAD and c["side"] == "head",
                     p.read_text() if p.exists() else None,
                     (Path(c["cwd"]) / "backend/tests/conftest.py").exists()))
    t.runner.hook = hook
    red_and_flip(t, capsys)
    rec, _ = confirm_and_collect(t, capsys)
    assert rec["confirm"]["controls"]["fix_only"] == "passes"
    # The fix-only run: neither file of the head; every mutant run: both.
    assert (False, None, False) in seen
    mutant_runs = [s for s in seen if s[0]]
    assert len(mutant_runs) == 3 and all(s[1:] == ("{\"v\": 2}\n", True) for s in mutant_runs)


def base_and_head(base_extra: dict, head_delete: list[str], head_extra: dict | None = None):
    """A `make_repo` for `_vt`: toy_repo, with `base_extra` on the base
    (develop) and a head that is the toy fix plus `head_extra`, minus
    `head_delete` (fix round 1: changes that delete or move test-side
    files)."""
    def make(root: Path, extra_head=None):
        repo, _, head0 = toy_repo(root, extra_head=extra_head)
        for p, text in base_extra.items():
            (repo / p).parent.mkdir(parents=True, exist_ok=True)
            (repo / p).write_text(text)
        sh("git", "add", "-A", cwd=repo)
        sh("git", "commit", "-qm", "base: test-side files", cwd=repo)
        base = sh("git", "rev-parse", "HEAD", cwd=repo)
        sh("git", "checkout", "-qb", "h2", cwd=repo)
        sh("git", "checkout", "-q", head0, "--", ".", cwd=repo)
        for p in head_delete:
            sh("git", "rm", "-rq", p, cwd=repo)
        for p, text in (head_extra or {}).items():
            (repo / p).parent.mkdir(parents=True, exist_ok=True)
            (repo / p).write_text(text)
        sh("git", "add", "-A", cwd=repo)
        sh("git", "commit", "-qm", "fix, test-side files changed", cwd=repo)
        head = sh("git", "rev-parse", "HEAD", cwd=repo)
        sh("git", "update-ref", "refs/heads/factory/j", head, cwd=repo)
        sh("git", "checkout", "-q", "develop", cwd=repo)
        return repo, base, head
    return make


def watch(t, *rels):
    """Record, per run, whether the run is a control on the head (calc is
    not the head's, or a test-side file is set back) and the text of each
    of `rels` (None: missing)."""
    seen = []

    def hook(c):
        texts = []
        for r in rels:
            p = Path(c["cwd"]) / r
            texts.append(p.read_text() if p.is_file() else ("<dir>" if p.is_dir() else None))
        seen.append((c["side"], head_calc(c) == CALC_HEAD, tuple(texts)))
    t.runner.hook = hook
    return seen


OLD = "backend/tests/fixtures/old/data.json"


def test_fix_only_sets_back_a_file_whose_whole_folder_the_head_deleted(vjobs, tmp_path, monkeypatch, capsys):
    """Fix round 1 (review major): the head deletes the only file of a
    test-side folder. The fix-only control makes the folder (no link
    followed), puts the base's file back for its run and removes both
    after; it is not read as a link on the way (was: INCONCLUSIVE
    tampered). 9.1 test 42."""
    t = _vt(vjobs, tmp_path, monkeypatch, EXTRA,
            make_repo=base_and_head({OLD: "{\"v\": 1}\n"}, ["backend/tests/fixtures"]))
    assert F.fix_only_paths(t.base, t.head) == ["backend/tests/conftest.py", OLD]
    seen = watch(t, OLD, "backend/tests/fixtures")
    red_and_flip(t, capsys)
    rec, out = confirm_and_collect(t, capsys)
    assert rec["state"] == "collected" and "tampered" not in json.dumps(rec.get("confirm")), rec
    assert rec["confirm"]["controls"]["fix_only"] == "passes", rec["confirm"]["controls"]
    assert out.startswith("VERIFY: PASS (shadow, flip"), out
    heads = [s for s in seen if s[0] == "head"]
    # The fix-only run saw the base's file; every other head run (the
    # reproduction's and the mutants') saw no such folder.
    assert [s[2] for s in heads].count(("{\"v\": 1}\n", "<dir>")) == 1
    assert all(s[2] == (None, None) for s in heads if s[2][0] is None)
    mutant_runs = [s for s in heads if not s[1]]
    assert len(mutant_runs) == 3 and all(s[2] == (None, None) for s in mutant_runs)


def test_fix_only_sets_back_a_moved_fixtures_folder(vjobs, tmp_path, monkeypatch, capsys):
    """Fix round 1: a moved test-side folder (`--no-renames`: a deletion and
    an addition). The fix-only run sees the old folder and not the new one;
    the mutants see the head's tree again. 9.1 test 42."""
    new = "backend/tests/fixtures/new/data.json"
    t = _vt(vjobs, tmp_path, monkeypatch, {**EXTRA, new: "{\"v\": 1}\n"},
            make_repo=base_and_head({OLD: "{\"v\": 1}\n"}, ["backend/tests/fixtures/old"]))
    assert F.fix_only_paths(t.base, t.head) == ["backend/tests/conftest.py", new, OLD]
    seen = watch(t, OLD, new)
    red_and_flip(t, capsys)
    rec, out = confirm_and_collect(t, capsys)
    assert rec["confirm"]["controls"]["fix_only"] == "passes", rec["confirm"]["controls"]
    assert out.startswith("VERIFY: PASS (shadow, flip"), out
    heads = [s for s in seen if s[0] == "head"]
    assert [s[2] for s in heads].count(("{\"v\": 1}\n", None)) == 1
    mutant_runs = [s for s in heads if not s[1]]
    assert len(mutant_runs) == 3 and all(s[2] == (None, "{\"v\": 1}\n") for s in mutant_runs)


def test_fix_only_sets_back_a_folder_the_head_made_a_file(vjobs, tmp_path, monkeypatch, capsys):
    """Fix round 1: the base has fixtures/old/ (a folder), the head a file
    of that name. The head's file goes first, so the base's folder can be
    made; afterwards the head's file is back."""
    t = _vt(vjobs, tmp_path, monkeypatch, EXTRA,
            make_repo=base_and_head({OLD: "{\"v\": 1}\n"}, ["backend/tests/fixtures/old"],
                                    {"backend/tests/fixtures/old": "plain\n"}))
    assert F.fix_only_paths(t.base, t.head) == ["backend/tests/conftest.py", "backend/tests/fixtures/old",
                                                OLD]
    seen = watch(t, OLD, "backend/tests/fixtures/old")
    red_and_flip(t, capsys)
    rec, _ = confirm_and_collect(t, capsys)
    assert rec["confirm"]["controls"]["fix_only"] == "passes", rec["confirm"]["controls"]
    heads = [s for s in seen if s[0] == "head"]
    assert [s[2] for s in heads].count(("{\"v\": 1}\n", "<dir>")) == 1
    mutant_runs = [s for s in heads if not s[1]]
    assert len(mutant_runs) == 3 and all(s[2] == (None, "plain\n") for s in mutant_runs)


def test_fix_only_still_refuses_a_link_on_the_way_of_a_base_only_file(vjobs, tmp_path, monkeypatch, capsys):
    """Fix round 1: the pre-check now covers only the head's paths, so a
    link planted where a base-only file goes is caught by safe_write
    (O_NOFOLLOW) and still ends `tampered`; nothing is written through
    it."""
    t = _vt(vjobs, tmp_path, monkeypatch, EXTRA,
            make_repo=base_and_head({OLD: "{\"v\": 1}\n"}, ["backend/tests/fixtures"]))
    outside = tmp_path / "outside"
    outside.mkdir()
    rec0 = {"head": t.head, "base": t.base}
    hwt = tmp_path / "hwt"
    clone_add(hwt, t.head)
    try:
        (hwt / "backend/tests/fixtures").symlink_to(outside)
        ctl, tampered = F.run_controls(JID, "1", rec0, "pytest", hwt, tmp_path, [], [], None,
                                       tmp_path / "envd", tmp_path / "ev", 1e18, ["test_add"], False)
        assert tampered == f"a link on the way of {OLD}", (tampered, ctl)
        assert list(outside.iterdir()) == [] and t.runner.calls == []
        # The head's conftest was set back to the base (absent) and is back.
        assert (hwt / "backend/tests/conftest.py").read_text() == CONFTEST
    finally:
        clone_remove(hwt)
    # A plain file in the way (not a link) is no breach: the control is not
    # run. (No mutants: they would see the planted file as an unknown one.)
    monkeypatch.setattr(F, "verify_mutants", lambda *a: [])
    hwt2 = tmp_path / "hwt2"
    clone_add(hwt2, t.head)
    try:
        (hwt2 / "backend/tests/fixtures").write_text("x")
        ctl, tampered = F.run_controls(JID, "1", rec0, "pytest", hwt2, tmp_path, [], [], None,
                                       tmp_path / "envd", tmp_path / "ev", 1e18, ["test_add"], False)
        assert tampered is None and ctl["fix_only"].startswith(f"not run: could not set {OLD} back"), ctl
    finally:
        clone_remove(hwt2)


# ------------------------------------------------------------ mutants --

def test_mutant_control_reports_killed_and_gates_only_when_switched_on(v5, capsys, monkeypatch):
    """9.1 test 43: up to three one-line mutants of the fix, each one run of
    the frozen reproduction on the head; killed when a flipped test stops
    passing. Reported k/n; with VERIFY_MUTANT_GATE False it never decides.
    GOO-863: the gate is on, so a PASS with no killed mutant is INCONCLUSIVE."""
    cands = F.verify_mutants(JID, "pytest", v5.base, v5.head)
    assert {c["file"] for c in cands} == {"backend/calc.py"} and len(cands) == 3
    assert cands == F.verify_mutants(JID, "pytest", v5.base, v5.head)   # a fixed order
    assert {c["file"] for c in F.verify_mutants(JID, "vitest", v5.base, v5.head)} == {"frontend/src/flag.ts"}
    red_and_flip(v5, capsys)
    v5.runner.mutant = None   # only the hook below kills one
    stale = []

    def when(c):
        # Every control starts with an empty pycache (a mutant of the same
        # size in the same second would run the last one's bytecode).
        cache = Path(c["env"]["PYTHONPYCACHEPREFIX"])
        if head_calc(c) != CALC_HEAD:
            stale.append(cache.is_dir() and any(cache.iterdir()))
        cache.mkdir(parents=True, exist_ok=True)
        (cache / "calc.cpython-311.pyc").write_text("x")
        return "exact = False" in head_calc(c)
    fail_next_head(v5, when)
    rec, out = confirm_and_collect(v5, capsys)
    assert stale == [False, False, False]
    ctl = rec["confirm"]["controls"]
    assert ctl["mutants"] == "killed 1 of 3" and (ctl["mutants_killed"], ctl["mutants_total"]) == (1, 3)
    res = {r["line"]: r["result"] for r in ctl["mutant_rows"]}
    assert res[2].startswith("killed (assert-fail: test_add") and res[3] == res[4] == "survived"
    assert out.startswith("VERIFY: PASS (shadow, flip"), out
    e = F.STORE.docs[JID]["verify_shadow"]["1"]
    assert e["controls"] == {"fix_only": "passes", "mutants": "killed 1 of 3", "killed": 1, "total": 3,
                             "candidates": 3}
    text = (v5.jobs / JID / "round-1" / "shadow-verify.md").read_text()
    assert "Mutants: killed 1 of 3\n" in text
    assert any(l.startswith("- `backend/calc.py:2` `") and "killed (" in l for l in text.splitlines())
    # The gate (on since GOO-863): a PASS needs a killed mutant, so none
    # killed is INCONCLUSIVE no-mutant-killed; switched off, it stays a
    # PASS; none possible never gates.
    rec["confirm"]["controls"].update(mutants_killed=0, mutants="killed 0 of 3")
    assert F.VERIFY_MUTANT_GATE is True and F.VERIFY_COMMITTED_FLIP is False
    v = F.verify_verdict(rec)
    assert (v["verdict"], v["why"], v["row"]) == ("INCONCLUSIVE", "no-mutant-killed", 7)
    monkeypatch.setattr(F, "VERIFY_MUTANT_GATE", False)
    assert F.verify_verdict(rec)["verdict"] == "PASS"
    monkeypatch.setattr(F, "VERIFY_MUTANT_GATE", True)
    rec["confirm"]["controls"].update(mutants_killed=1)
    assert F.verify_verdict(rec)["verdict"] == "PASS"
    rec["confirm"]["controls"].update(mutants_killed=0, mutant_candidates=0, mutants="none possible")
    assert F.verify_verdict(rec)["verdict"] == "PASS"


def test_mutants_skip_a_line_that_does_not_match_and_need_a_flip(v5, capsys, monkeypatch):
    """A candidate whose line differs in the head blob is not applied; with
    no flip the controls do not run."""
    cands = F.verify_mutants(JID, "pytest", v5.base, v5.head)
    tree = v5.tmp / "t"
    clone_add(tree, v5.head)
    try:
        assert F.apply_mutant(tree, v5.head, {**cands[0], "before": "nope"}) == \
            "the line does not match the file"
        assert F.apply_mutant(tree, v5.head, {**cands[0], "file": "backend/none.py"}) == \
            "the file is not in the head"
        assert F.apply_mutant(tree, v5.head, cands[0]) is None
        assert (tree / "backend/calc.py").read_text() != CALC_HEAD
    finally:
        clone_remove(tree)
    rec = {"head": v5.head, "base": v5.base}
    ctl, tampered = F.run_controls(JID, "1", rec, "pytest", v5.tmp, v5.tmp, [], [], None, v5.tmp,
                                   v5.tmp, 1e18, [], False)
    assert tampered is None and ctl["mutants"] == "not run: the reproduction does not flip"
    assert ctl["fix_only"] == "not run: the reproduction does not flip"
    assert v5.runner.calls == []


def test_mutant_outcome_counts_only_an_assertion_as_a_kill():
    """GOO-863 (3): a mutant whose run timed out, crashed or gave no result
    was read as killed (control_failure's "no result" is not None). Only a
    flipped test that fails by assertion kills a mutant now."""
    flips = ["backend/tests/unit/test_verify_calc.py::test_add"]
    t = flips[0]

    def res(status, invalid=None):
        return {"exit": 1, "invalid": invalid, "tests": {t: {"status": status, "why": "w", "line": "l"}}}
    assert F.mutant_outcome(res("assert-fail"), flips).startswith("killed (assert-fail: test_add")
    assert F.mutant_outcome(res("pass"), flips) == "survived"
    for got in (None, res("wrong-fail"), res("pass", invalid="timeout: the helper stopped the run"),
                {"exit": None, "invalid": "no readable report (a crash or a kill)", "tests": {}}):
        out = F.mutant_outcome(got, flips)
        assert out.startswith("not killed ("), (got, out)


def test_a_mutant_that_times_out_or_crashes_is_not_killed(v5, capsys, monkeypatch):
    """GOO-863 (3), through verify-confirm: every mutant run times out or
    crashes; none is killed, and with the gate on (now the default) the
    result is INCONCLUSIVE no-mutant-killed, not a PASS."""
    red_and_flip(v5, capsys)
    v5.runner.mutant = None
    steps = iter(["timeout", "wrong-fail", "timeout"])

    def hook(c):
        if c["side"] == "head" and head_calc(c) != CALC_HEAD:
            v5.runner.plan["head"].insert(0, next(steps))
    v5.runner.hook = hook
    rec, out = confirm_and_collect(v5, capsys, last_attempt=True)
    ctl = rec["confirm"]["controls"]
    assert ctl["mutants"] == "killed 0 of 3" and ctl["mutants_killed"] == 0, ctl
    assert all(r["result"].startswith("not killed (") for r in ctl["mutant_rows"]), ctl["mutant_rows"]
    assert F.VERIFY_MUTANT_GATE is True
    assert out.startswith("VERIFY: INCONCLUSIVE (shadow, no-mutant-killed"), out


def test_controls_not_run_for_time_are_inconclusive(v5, capsys, monkeypatch):
    """GOO-863 (3): a fix-only tree or mutants not run for time leave the
    result unproven: INCONCLUSIVE controls-not-run, not a PASS."""
    red_and_flip(v5, capsys)
    rec = rec_of("1")
    red, green = F.agent_counted(rec)
    rec["confirm"] = {"results": {"base": list(red), "head": list(green)},
                      "committed": {"files": ["backend/tests/unit/test_calc.py"], "rows": {}},
                      "controls": {"fix_only": "not run: time", "mutants": "killed 1 of 1",
                                   "mutants_killed": 1, "mutants_total": 1, "mutant_candidates": 3}}
    v = F.verify_verdict(rec)
    assert (v["verdict"], v["why"], v["row"]) == ("INCONCLUSIVE", "controls-not-run", 7), v
    rec["confirm"]["controls"].update(fix_only="passes", mutants="not run: time", mutants_killed=0,
                                      mutants_total=0)
    v = F.verify_verdict(rec)
    assert (v["verdict"], v["why"]) == ("INCONCLUSIVE", "controls-not-run"), v
    rec["confirm"]["controls"].update(mutants="killed 1 of 3", mutants_killed=1, mutants_total=3)
    assert F.verify_verdict(rec)["verdict"] == "PASS"


# ------------------------------------------------------ the wall (44) --

def test_controls_are_dropped_first_at_the_confirm_wall(v5, capsys, monkeypatch):
    """9.1 test 44: the committed tests run, then time runs short: the
    fix-only tree and every mutant are `not run: time`. GOO-863 (3): the
    result is then INCONCLUSIVE controls-not-run, no longer a PASS. With
    less time the committed tests go too."""
    skew = {"s": 0.0}
    real = F.control_fits
    monkeypatch.setattr(F, "control_fits", lambda wall, need: real(wall - skew["s"], need))

    def hook(c):
        if c["env"]["FACTORY_VERIFY_TARGETS"] == "backend/tests/unit/test_calc.py":
            skew["s"] += 150   # each committed-test invocation takes 150 s
    v5.runner.hook = hook
    monkeypatch.setattr(F, "VERIFY_CONFIRM_WALL", 2 * F.control_worst("pytest") + F.VERIFY_CONTROL_RESERVE + 40)
    red_and_flip(v5, capsys)
    rec, out = confirm_and_collect(v5, capsys, last_attempt=True)
    conf = rec["confirm"]
    assert conf["committed"]["note"] is None and conf["committed"]["rows"]
    assert conf["controls"]["fix_only"] == "not run: time"
    assert conf["controls"]["mutants"] == "not run: time"
    assert [r["result"] for r in conf["controls"]["mutant_rows"]] == ["not run: time"] * 3
    assert out.startswith("VERIFY: INCONCLUSIVE (shadow, controls-not-run"), out


def test_less_time_drops_the_committed_tests_and_every_control(v5, capsys, monkeypatch):
    """9.1 test 44, the other row: once a step is dropped for time, every
    later one is too."""
    monkeypatch.setattr(F, "VERIFY_CONFIRM_WALL", 2 * F.control_worst("pytest"))
    red_and_flip(v5, capsys)
    assert call(F.cmd_verify_confirm, JID, "1") == 0
    conf = rec_of("1")["confirm"]
    assert conf["committed"]["note"] == "not run: time"
    assert conf["controls"]["fix_only"] == "not run: time"
    assert conf["controls"]["mutants"] == "not run: time"


# --------------------------------------------------------- similarity --

def test_similarity_line_names_a_close_test_file(v5, capsys):
    """Section 4.6: the reproduction file most like a test file of the
    change, a report only."""
    body = "from calc import add\n\n\ndef test_add_two():\n    assert add(2, 2) == 4\n"
    red_and_flip(v5, capsys, body=body)
    rec, _ = confirm_and_collect(v5, capsys)
    sim = rec["confirm"]["similarity"]
    assert (sim["path"], sim["ratio"], sim["repro"]) == ("backend/tests/unit/test_calc.py", 1.0, REPRO)
    text = (v5.jobs / JID / "round-1" / "shadow-verify.md").read_text()
    assert "Similarity to a test file of the change: backend/tests/unit/test_calc.py 1.00." in text
    assert F.similarity_line({"ratio": 0.5, "path": "x"}) == "none above 0.80"
    assert F.similarity_line(None) == "not computed: no confirmation"


# ----------------------------------------------------------- backtest --

class NoLinear:
    def __getattr__(self, name):
        raise AssertionError(f"the backtest touched Linear ({name})")


def parked(t, monkeypatch, cache: dict) -> bytes:
    """The job as a parked or merged job looks on this Mac: no worktree, no
    venv, the shared state only in job.json's cache; Linear unreachable."""
    jf = t.jobs / JID / "job.json"
    jf.write_text(json.dumps({"worktree": str(t.tmp / "gone"), "port": 4100, "cache": cache}))
    monkeypatch.setattr(F, "STORE", NoLinear())
    monkeypatch.setattr(F, "load", lambda *a, **k: (_ for _ in ()).throw(AssertionError("load")))
    monkeypatch.setattr(F, "save", lambda *a, **k: (_ for _ in ()).throw(AssertionError("save")))
    return jf.read_bytes()


def test_backtest_runs_without_worktree_and_venv_and_writes_no_state(v5, capsys, monkeypatch):
    """9.1 test 62: no lease, no Linear, no job state; its own worktrees;
    one row appended to verify-backtest.jsonl and the files kept beside it."""
    jbytes = parked(v5, monkeypatch, {"phase": "merged", "base_sha": v5.base, "pushed_head": v5.head,
                                      "pr": None})
    assert not (v5.tmp / "gone").exists() and not F.VENVS.exists()
    assert call(F.cmd_verify_env, JID, [BT, "--proof", "pytest", "--expect", "PASS"]) == 0
    env = last_json(capsys)
    assert (env["run"], env["round"], env["base_sha"], env["proof"]) == ("agent", BT, v5.base, "pytest")
    rec = rec_of(BT)
    assert (rec["key"], rec["mode"], rec["head"], rec["expect"], rec["head_from"]) == (
        BT, "backtest", v5.head, "PASS", "pushed_head")
    assert rec["pin"]["backtest"] is True and rec["pin"]["kind"] is None
    assert Path(env["base_worktree"]).parent == F.WORKTREES
    assert (Path(env["folder"]) / "spec.md").read_text() == (v5.jobs / JID / "spec.md").read_text()
    # A second verify-env resumes the open env.
    assert call(F.cmd_verify_env, JID, [BT, "--proof", "pytest"]) == 0
    assert last_json(capsys)["resumed"] is True
    write_repro(Path(env["folder"]))
    assert call(F.cmd_verify_prep, JID, BT) == 0
    assert v5.prepared[-1] == (JID, BT, "pytest")
    for want in ("red", "flip"):
        assert run(env["token"], capsys)[1]["outcome"] == want
    (Path(env["folder"]) / "draft.md").write_text("CLAIM: PASS\nOBSERVES: add(2, 2) returns 4\n")
    assert call(F.cmd_verify_confirm, JID, BT) == 0
    capsys.readouterr()
    assert call(F.cmd_verify_collect, JID, [BT, "--tokens", "900", "--agent-secs", "60"]) == 0
    out = capsys.readouterr().out
    assert out.startswith("VERIFY: PASS (backtest, flip, ") and out.strip().endswith(
        "expected PASS: match"), out
    rows = [json.loads(l) for l in F.VERIFY_BACKTEST.read_text().splitlines()]
    assert len(rows) == 1
    r = rows[0]
    assert (r["job"], r["head"], r["base"], r["proof"], r["verdict"], r["why"]) == (
        JID, v5.head, v5.base, "pytest", "PASS", "flip")
    assert (r["tokens"], r["agent_secs"], r["expect"], r["match"], r["claimed"]) == (900, 60, "PASS", True, "PASS")
    assert r["owner_verdict"] is None and r["owner_note"] is None
    # The fake runner fails the reproduction on every mutant (GOO-863: the gate needs a kill).
    assert r["controls"]["mutants"] == "killed 3 of 3" and r["controls"]["fix_only"] == "passes"
    review = F.VERIFY_BACKTEST.parent / r["review"]
    assert review.parent.parent == F.backtest_dir()
    text = review.read_text()
    assert text.startswith("VERDICT: PASS\n") and r["review_sha"] == hashlib.sha256(text.encode()).hexdigest()
    assert "MODE: agent" in text and "- evidence/ (logs" in text
    assert (review.parent / "repro" / REPRO).read_text() == REPRO_BODY
    assert any((review.parent / "evidence").rglob("*.log"))
    # No job state: no round folder, no verify copies, job.json untouched.
    assert (v5.jobs / JID / "job.json").read_bytes() == jbytes
    assert sorted(p.name for p in (v5.jobs / JID).iterdir()) == ["job.json", "spec.md"]
    assert rec_of(BT)["state"] == "collected"
    assert not Path(env["folder"]).exists() and list(F.WORKTREES.iterdir()) == []
    # A collected backtest is not collected twice; a new one starts afresh.
    assert call(F.cmd_verify_collect, JID, [BT]) == 1
    capsys.readouterr()
    assert call(F.cmd_verify_env, JID, [BT, "--proof", "pytest", "--head", v5.head[:12],
                                        "--base", v5.base]) == 0
    env2 = last_json(capsys)
    assert env2["token"] != env["token"] and rec_of(BT)["attempts"] == 1
    assert call(F.cmd_verify_env, JID, [BT, "--remove"]) == 0
    assert rec_of(BT)["state"] == "removed" or not Path(env2["folder"]).exists()


def test_backtest_retries_once_then_appends_inconclusive(v5, capsys, monkeypatch):
    """Section 8.1 with 4.6: the repair attempt; RETRY is the first stdout
    line and no row is written until the second attempt ends."""
    parked(v5, monkeypatch, {"phase": "closed", "base_sha": v5.base, "pushed_head": v5.head})
    assert call(F.cmd_verify_env, JID, [BT, "--proof", "pytest", "--expect", "CHANGES"]) == 0
    env = last_json(capsys)
    write_repro(Path(env["folder"]))
    assert call(F.cmd_verify_confirm, JID, BT) == 0
    capsys.readouterr()
    assert call(F.cmd_verify_collect, JID, [BT]) == 2
    out = capsys.readouterr().out.splitlines()
    assert out[0] == "RETRY" and out[1].startswith("VERIFY: RETRY base-not-reproduced")
    assert not F.VERIFY_BACKTEST.exists()
    assert call(F.cmd_verify_env, JID, [BT, "--proof", "pytest", "--expect", "CHANGES"]) == 0
    env2 = last_json(capsys)
    assert (Path(env2["folder"]) / "prior" / "why.txt").exists() and rec_of(BT)["attempts"] == 2
    assert call(F.cmd_verify_confirm, JID, BT) == 0
    capsys.readouterr()
    assert call(F.cmd_verify_collect, JID, [BT]) == 0
    assert "expected CHANGES: no match" in capsys.readouterr().out
    r = json.loads(F.VERIFY_BACKTEST.read_text())
    assert (r["verdict"], r["why"], r["attempts"], r["match"]) == (
        "INCONCLUSIVE", "base-not-reproduced", 2, False)


def test_backtest_row_and_review_scrub_a_secret_in_a_test_id(v5, capsys, monkeypatch):
    """GOO-908, review of #85: a test whose id carries a session secret (the
    record keeps test ids raw) still fails on the head. The backtest row's
    failing test, its VERIFY line and the review file show `<secret>`. The
    canary is a fake value."""
    canary = "canary-not-a-real-secret-0123456789"
    monkeypatch.setattr(F, "VERIFY_SECRETS", [canary])
    parked(v5, monkeypatch, {"phase": "merged", "base_sha": v5.base, "pushed_head": v5.head, "pr": None})
    step = {f"leak_{canary}": "assert-fail"}
    v5.runner.default = {"base": step, "head": step}
    v5.runner.mutant = None
    assert call(F.cmd_verify_env, JID, [BT, "--proof", "pytest", "--expect", "CHANGES"]) == 0
    env = last_json(capsys)
    write_repro(Path(env["folder"]))
    assert call(F.cmd_verify_prep, JID, BT) == 0
    for want in ("red", "no flip"):
        assert run(env["token"], capsys)[1]["outcome"] == want
    assert call(F.cmd_verify_confirm, JID, BT) == 0
    capsys.readouterr()
    assert call(F.cmd_verify_collect, JID, [BT]) == 0
    out = capsys.readouterr().out
    assert out.startswith("VERIFY: CHANGES (backtest, still-fails"), out
    row_text = F.VERIFY_BACKTEST.read_text()
    r = json.loads(row_text)
    assert r["failing"] == ["test_leak_<secret>"], r
    review = (F.VERIFY_BACKTEST.parent / r["review"]).read_text()
    assert "test_leak_<secret>" in review
    for text in (out, row_text, review):
        assert canary not in text, text

def test_backtest_usage_spec_head_and_budget(v5, capsys, monkeypatch):
    """The backtest's refusals: usage errors (exit 2, stderr, never RETRY),
    no head, no spec, and the budget's WAIT (exit 1, nothing made)."""
    parked(v5, monkeypatch, {"phase": "merged", "base_sha": v5.base})
    for argv in ([BT], [BT, "--proof", "jest"], [BT, "--proof", "pytest", "--head", "xyz"],
                 [BT, "--proof", "pytest", "--expect", "MAYBE"], [BT, "--proof"],
                 [BT, "--proof", "pytest", "--proof", "pytest"], [BT, "--remove", "--proof", "pytest"]):
        assert call(F.cmd_verify_env, JID, argv) == 2, argv
        cap = capsys.readouterr()
        assert cap.out == "" and cap.err, argv
    assert call(F.cmd_verify_env, "../x", [BT, "--proof", "pytest"]) == 2
    capsys.readouterr()
    # No pushed head, no PR: the head must be passed.
    assert call(F.cmd_verify_env, JID, [BT, "--proof", "pytest"]) == 2
    assert "no head" in capsys.readouterr().err
    assert call(F.cmd_verify_env, JID, [BT, "--proof", "pytest", "--head", "f" * 40]) == 2
    capsys.readouterr()
    # No spec in the job folder: --spec.
    (v5.jobs / JID / "spec.md").rename(v5.tmp / "spec.md")
    assert call(F.cmd_verify_env, JID, [BT, "--proof", "pytest", "--head", v5.head]) == 2
    assert "--spec" in capsys.readouterr().err
    monkeypatch.setattr(F, "budget_state", lambda: {"go": False})
    assert call(F.cmd_verify_env, JID, [BT, "--proof", "pytest", "--head", v5.head,
                                        "--spec", str(v5.tmp / "spec.md")]) == 1
    assert last_json(capsys) == {"run": "skip", "why": "budget"}
    assert not F.WORKTREES.exists() and rec_of(BT) in (None, {})
    monkeypatch.setattr(F, "budget_state", lambda: {"go": True})
    assert call(F.cmd_verify_env, JID, [BT, "--proof", "pytest", "--head", v5.head,
                                        "--spec", str(v5.tmp / "spec.md")]) == 0
    env = last_json(capsys)
    assert (Path(env["folder"]) / "spec.md").read_text() == (v5.tmp / "spec.md").read_text()
    assert call(F.cmd_verify_collect, JID, [BT, "--bogus"]) == 2
    assert capsys.readouterr().out == ""


def test_a_second_backtest_of_other_commits_waits_for_the_running_one(v5, capsys, monkeypatch):
    """Fix round 1 (review minor): a job has one backtest key. A backtest
    of other commits refuses (exit 1, skip) while the open one is inside
    its walls, has a live helper in its groups or a command holds its call
    lock; it never removes that env. Past the walls it replaces it."""
    parked(v5, monkeypatch, {"phase": "merged", "base_sha": v5.base, "pushed_head": v5.head})
    assert call(F.cmd_verify_env, JID, [BT, "--proof", "pytest"]) == 0
    env = last_json(capsys)
    sh("git", "commit", "-q", "--allow-empty", "-m", "another base", cwd=v5.repo)
    other = sh("git", "rev-parse", "HEAD", cwd=v5.repo)
    assert other not in (v5.head, v5.base)
    argv = [BT, "--proof", "pytest", "--head", v5.head, "--base", other]
    assert call(F.cmd_verify_env, JID, argv) == 1
    got = last_json(capsys)
    assert got["run"] == "skip" and got["why"].startswith(f"a backtest of {JID} is running ({v5.head[:9]})")
    assert f"verify-env {JID} backtest --remove" in got["why"]
    rec = rec_of(BT)
    assert (rec["token"], rec["state"], rec["base"]) == (env["token"], "open", v5.base)
    assert Path(env["folder"]).is_dir()
    # Past the attempt and confirm walls, but a command holds the call lock.
    F.rec_update(JID, BT, lambda r: r.update(
        started=F.now() - F.VERIFY_ATTEMPT_WALL - F.VERIFY_CONFIRM_WALL - 1))
    lock = F.verify_call_lock(JID, BT)
    try:
        assert call(F.cmd_verify_env, JID, argv) == 1
        assert last_json(capsys)["run"] == "skip" and rec_of(BT)["token"] == env["token"]
    finally:
        lock.close()
    # A live helper process in its groups (this test's parent stands in).
    F.rec_update(JID, BT, lambda r: r.update(groups=[
        {"pgid": 99999999, "role": "run", "owner": os.getppid(), "owner_start": F.proc_start(os.getppid())}]))
    monkeypatch.setattr(F, "verify_kill_groups", lambda *a, **k: [])
    assert call(F.cmd_verify_env, JID, argv) == 1
    assert last_json(capsys)["run"] == "skip" and rec_of(BT)["token"] == env["token"]
    # Over: the walls passed, no owner, no lock. The new backtest replaces it.
    F.rec_update(JID, BT, lambda r: r.update(groups=[]))
    assert call(F.cmd_verify_env, JID, argv) == 0
    env2 = last_json(capsys)
    assert env2["token"] != env["token"] and env2["base_sha"] == other
    assert not Path(env["folder"]).exists()
    assert call(F.cmd_verify_env, JID, [BT, "--remove"]) == 0


def test_backtest_base_comes_from_the_rounds_verdicts(vjobs, tmp_path, monkeypatch, capsys):
    t = _vt(vjobs, tmp_path, monkeypatch, EXTRA)
    other = sh("git", "rev-parse", "develop~0", cwd=t.repo)
    parked(t, monkeypatch, {"phase": "merged", "base_sha": "0" * 40, "pushed_head": t.head,
                            "verdicts": {"1": {"code": {"verdict": "PASS", "head": t.head, "base": other}}}})
    assert call(F.cmd_verify_env, JID, [BT, "--proof", "pytest"]) == 0
    assert last_json(capsys)["base_sha"] == other


def test_gc_keeps_the_store_and_venvs_of_a_finished_job_with_a_live_backtest(v5, capsys, monkeypatch):
    """Build step 5: gc removes a finished job's private store, except while
    a backtest env of it is live."""
    F.STORE.docs[JID]["phase"] = "merged"
    (F.VENVS / f"{JID}-verify-base").mkdir(parents=True)
    assert call(F.cmd_verify_env, JID, [BT, "--proof", "pytest", "--head", v5.head, "--base", v5.base]) == 0
    capsys.readouterr()
    assert F.verify_live_jobs() == {JID}
    assert call(F.cmd_gc, False) == 0
    out = capsys.readouterr().out
    assert "verify store" not in out and "remove venv" not in out, out
    F.rec_update(JID, BT, lambda r: r.update(state="collected"))
    assert F.verify_live_jobs() == set()
    assert call(F.cmd_gc, False) == 0
    out = capsys.readouterr().out
    assert f"remove verify store of {JID}" in out and f"remove venv {JID}-verify-base" in out, out


# -------------------------------------------------------------- stats --

def _entry(**kw):
    e = {"verdict": "PASS", "why": "flip", "mode": "agent", "runs": 3, "secs": 100, "agent_secs": 400,
         "tokens": 50000, "overclaim": None, "revised": False, "attempts": 1,
         "controls": {"fix_only": "passes", "mutants": "killed 1 of 3", "killed": 1, "total": 3,
                      "candidates": 3}}
    e.update(kw)
    return e


def test_stats_reports_verify_and_shadow_counts(jobs, capsys, monkeypatch, tmp_path):
    """9.1 test 64: the verify block of `F stats`: gate and shadow counts by
    verdict, why and mode; skips; the agent's INCONCLUSIVE rate; overclaims;
    mutants k/n per PASS; the agreement table with the other lenses; kinds;
    the owner's readings; the backtest rows. Entries with only `skipped`,
    `head` or `plan_disputed` are counted, not read as results."""
    pv = {"kind": "bug", "proof": "pytest"}
    make_job(jobs, "a", phase="merged", verify_pin=pv, verify_review="real",
             verify_shadow={"1": _entry(),
                            "2": _entry(verdict="INCONCLUSIVE", why="flaky", overclaim="PASS",
                                        controls=None, secs=300, tokens=None),
                            "3": {"skipped": "budget"}, "4": {"head": "abc"},
                            "5": {"skipped": "plan changed: Proof", "plan_disputed": True}},
             verdicts={"1": {"code": {"verdict": "PASS"}, "security": {"verdict": "PASS"}},
                       "2": {"code": {"verdict": "PASS"}}})
    make_job(jobs, "b", phase="review", verify_pin={"kind": "behaviour", "proof": "vitest"},
             verify_review="false-alarm",
             verify_runs={"1": _entry(verdict="CHANGES", why="still-fails", controls=None, runs=4),
                          "2": _entry(controls={"fix_only": "fails: assert-fail: t", "mutants": "killed 0 of 2",
                                                "killed": 0, "total": 2, "candidates": 2})},
             verdicts={"1": {"code": {"verdict": "CHANGES"}, "verify": {"verdict": "CHANGES"}}})
    make_job(jobs, "c", phase="build", verify_pin={"kind": None, "reason": "no-runtime"},
             verify_shadow={"1": _entry(verdict="INCONCLUSIVE", why="by-design:needs-live-service",
                                        mode="by-design", runs=0, controls=None)})
    make_job(jobs, "d", phase="build")
    F.VERIFY_BACKTEST.write_text("\n".join(json.dumps(r) for r in (
        {"job": "a", "verdict": "PASS", "expect": "PASS", "match": True, "owner_verdict": "PASS"},
        {"job": "b", "verdict": "INCONCLUSIVE", "expect": "CHANGES", "match": False},
        {"job": "c", "verdict": "CHANGES", "expect": None, "match": None})) + "\nnot json\n")
    F.VERIFY_MODE_FILE.write_text("shadow\n")
    assert call(F.cmd_stats) == 0
    v = json.loads(capsys.readouterr().out)["verify"]
    assert v["mode"] == "shadow"
    sh_ = v["shadow"]
    assert sh_["results"] == 3 and sh_["skipped"] == {"budget": 1, "plan changed": 1}
    assert sh_["plan_disputed"] == 1
    assert sh_["verdict"] == {"PASS": 1, "INCONCLUSIVE": 2}
    assert sh_["why"] == {"flip": 1, "flaky": 1, "by-design:needs-live-service": 1}
    assert sh_["mode"] == {"agent": 2, "by-design": 1}
    assert sh_["agent_inconclusive"] == {"n": 1, "of": 2, "rate": 0.5, "why": {"flaky": 1}}
    assert sh_["overclaim"] == {"PASS": 1, "CHANGES": 0}
    assert sh_["mutants"] == {"pass_results": 1, "with_mutants": 1, "none_killed": 0, "killed": 1,
                              "run": 3, "per_pass": ["1/3"]}
    assert sh_["bydesign"] == {"results": 1, "attempted": 0, "reproduced": 0}
    assert sh_["agreement"]["verify PASS, others PASS"] == 1
    assert sh_["agreement"]["verify not, others PASS"] == 1
    assert sh_["agreement"]["others unknown"] == 1
    assert sh_["read_these"] == ["a round 2: verify INCONCLUSIVE (flaky)"]
    assert sh_["secs"] == {"n": 2, "median": 200.0, "p90": 300.0}
    assert sh_["tokens"] == {"n": 1, "median": 50000.0, "p90": 50000.0}
    g = v["gate"]
    assert g["results"] == 2 and g["verdict"] == {"CHANGES": 1, "PASS": 1}
    assert g["mutants"]["none_killed"] == 1 and g["mutants"]["per_pass"] == ["0/2"]
    assert g["fix_only"] == {"run": 1, "fails": 1}
    assert g["agreement"]["verify not, others not"] == 1 and g["agreement"]["others unknown"] == 1
    assert v["kinds"] == {"bug": 1, "behaviour": 1, "no plan": 2}
    assert v["kind_share"] == {"bug": 0.5, "behaviour": 0.5}
    assert v["owner_review"] == {"real": 1, "false-alarm": 1}
    assert v["backtests"] == {"rows": 3, "verdict": {"PASS": 1, "INCONCLUSIVE": 1, "CHANGES": 1},
                              "expected": 2, "match": 1, "flagged": 0, "flagged_on_expected_pass": 0,
                              "no_match": 1, "owner_read": 1}


def test_stats_with_no_verify_data(jobs, capsys):
    make_job(jobs, "a")
    assert call(F.cmd_stats) == 0
    v = json.loads(capsys.readouterr().out)["verify"]
    assert v["mode"] == "off" and v["gate"]["results"] == 0 and v["backtests"]["rows"] == 0
    assert v["shadow"]["agent_inconclusive"]["rate"] is None
    assert v["shadow"]["secs"] == {"n": 0, "median": None, "p90": None}


# ------------------------------------------------------------- doctor --

def test_doctor_reports_the_verify_mode_tools_and_leftovers(jobs, capsys, monkeypatch, tmp_path):
    """Section 6.7: doctor's verify block. Missing tools are problems, not a
    failing exit (the exit stays Linear's)."""
    F.VERIFY_MODE_FILE.write_text("gate 2026-11-01\n")
    monkeypatch.setattr(F, "KEY_FILE", tmp_path / "key")
    monkeypatch.setattr(F.shutil, "which", lambda name, path=None: "/x/" + name if name == "uv" else None)
    monkeypatch.setattr(F, "node_version", lambda deadline=None: "22.1.0")
    monkeypatch.setattr(F, "chromium_missing", lambda: True)
    monkeypatch.setattr(F, "VERIFY_SANDBOX", str(tmp_path / "no-sandbox-exec"))
    monkeypatch.setattr(F, "WORKTREES", tmp_path / "wts")
    (tmp_path / "wts" / f"verify-{'a' * 10}-0000").mkdir(parents=True)
    (tmp_path / "wts" / "feature-x").mkdir()
    (F.VERIFY_DIR / ("b" * 10)).mkdir(parents=True)
    F.rec_write({"job": "j", "key": "1", "state": "red", "token": "b" * 10, "groups": [{"pgid": 99999999}]})
    F.rec_write({"job": "k", "key": "1", "state": "collected", "token": "c" * 10, "groups": []})
    # A killed verify-confirm's private folder (fix round 1); not a token name: not listed.
    (F.VERIFY_PRIV / F.VERIFY_ENVS / ("d" * 10)).mkdir(parents=True)
    (F.VERIFY_PRIV / F.VERIFY_ENVS / "env").mkdir()
    assert call(F.cmd_doctor) == 0
    out = json.loads(capsys.readouterr().out)
    v = out["verify"]
    assert (v["mode"], v["since"]) == ("gate", "2026-11-01")
    assert v["tools"] == {"uv": True, "corepack": False, "sandbox_exec": False, "node": "22.1.0",
                          "node_24": False, "chromium": False, "tiktoken_cache": False,
                          "sandbox_check": True}
    assert len(v["problems"]) == 5 and any("sandbox-exec" in p for p in v["problems"])
    # Review r2: no process is left in a sandbox of this (scratch) install.
    assert v["leftovers"] == {"worktrees": [f"verify-{'a' * 10}-0000"], "env_folders": ["b" * 10],
                              "private_env_folders": ["d" * 10], "open_envs": ["j 1 (red)"],
                              "live_groups": 0, "sandboxed_orphans": []}
    # All tools there: no problems.
    monkeypatch.setattr(F.shutil, "which", lambda name, path=None: "/x/" + name)
    monkeypatch.setattr(F, "node_version", lambda deadline=None: "24.11.0")
    monkeypatch.setattr(F, "chromium_missing", lambda: False)
    (tmp_path / "no-sandbox-exec").write_text("")
    (F.VERIFY_TIKTOKEN_CACHE / F.VERIFY_TIKTOKEN_FILE).parent.mkdir(parents=True)
    (F.VERIFY_TIKTOKEN_CACHE / F.VERIFY_TIKTOKEN_FILE).write_text("x")
    assert call(F.cmd_doctor) == 0
    assert json.loads(capsys.readouterr().out)["verify"]["problems"] == []


# --------------------------------------------------------------- live --

@pytest.fixture
def live5(request, monkeypatch):
    """test_verify_s2's live_dir, under scratchpad/tmp-verify-s5/."""
    LIVE_ROOT.mkdir(parents=True, exist_ok=True)
    d = LIVE_ROOT / f"{request.node.name[:40]}-{os.urandom(3).hex()}"
    d.mkdir()
    for name, rel in (("FACTORY", "factory"), ("JOBS", "jobs"), ("VENVS", "venvs"), ("WORKTREES", "wts"),
                      ("VERIFY_DIR", "v"), ("VERIFY_PRIV", "vp"), ("VERIFY_MODE_FILE", "verify.mode"),
                      ("VERIFY_BACKTEST", "verify-backtest.jsonl"), ("VERIFY_TIKTOKEN_CACHE", "tiktoken")):
        monkeypatch.setattr(F, name, d / rel)
    monkeypatch.setattr(F, "VERIFY_LIB", LIB)
    live_factory_owned()
    before = live_factory_state()
    yield d
    repo = d / "toy" / "repo"
    if repo.is_dir():
        for line in sh("git", "worktree", "list", "--porcelain", cwd=repo).splitlines():
            if line.startswith("worktree ") and line[9:] != str(repo):
                subprocess.run(["git", "worktree", "remove", "--force", line[9:]], cwd=repo,
                               capture_output=True)
    shutil.rmtree(d, ignore_errors=True)
    changed = live_factory_writes(before)
    assert not changed, f"a live test wrote under ~/.claude/factory: {changed}"


@pytest.fixture(scope="module")
def live_venv5():
    """A Python 3.11 venv with pytest and pytest-cov, under tmp-verify-s5."""
    v = LIVE_ROOT / "venv-pytest"
    if not (v / "bin" / "python").exists():
        LIVE_ROOT.mkdir(parents=True, exist_ok=True)
        subprocess.run(["uv", "venv", "--quiet", "--python", "3.11", str(v)], check=True)
        args = ["uv", "pip", "install", "--quiet", "--python", str(v / "bin" / "python"),
                "pytest", "pytest-cov"]
        res = subprocess.run(args, env={**os.environ, "UV_OFFLINE": "1"}, capture_output=True)
        if res.returncode != 0:
            subprocess.run(args, check=True)
    return v


@live
@pytest.mark.parametrize("flagged", [False, True], ids=["clean", "heading-variant"])
def test_live_backtest_with_controls_real_pytest_sandbox_and_worktrees(
        live5, live_venv5, monkeypatch, capsys, flagged):
    """9.1 tests 42, 43 and 62 live: a backtest of a merged job with no
    worktree, venv or Linear; real worktrees, real pytest under the real
    sandbox; the fix-only tree passes, two of three mutants are killed;
    one row appended, nothing left behind."""
    calc = ("def add(a, b):\n    exact = True\n    neg = a < 0\n"
            "    return a + b if exact or neg else a - b\n")
    repo, base, head = toy_repo(live5 / "toy", extra_head={"backend/calc.py": calc,
                                                          "backend/tests/conftest.py": "FLAG = True\n"})
    monkeypatch.setattr(F, "REPO", repo)
    jobs_dir = F.JOBS
    (jobs_dir / JID).mkdir(parents=True)
    (jobs_dir / JID / "spec.md").write_text(spec_text())
    (jobs_dir / JID / "job.json").write_text(json.dumps(
        {"worktree": str(live5 / "gone"), "port": 4100,
         "cache": {"phase": "merged", "base_sha": base, "pushed_head": head}}))
    monkeypatch.setattr(F, "STORE", NoLinear())
    monkeypatch.setattr(F, "budget_state", lambda: {"go": True})
    monkeypatch.setattr(F, "prepare", lambda job, key, rec, runner, bt, deadline=None: (
        {"venvs": {"base": str(live_venv5), "head": str(live_venv5)}}, None))
    assert call(F.cmd_verify_env, JID, [BT, "--proof", "pytest", "--expect", "PASS"]) == 0
    env = last_json(capsys)
    assert Path(env["base_worktree"]).parent == live5 / "wts"
    assert "/wts/verify-" in sh("git", "worktree", "list", cwd=repo)
    write_repro(Path(env["folder"]))
    assert call(F.cmd_verify_prep, JID, BT) == 0
    for want in ("red", "flip"):
        code, last, out = run(env["token"], capsys)
        assert (code, last["outcome"]) == (0, want), (out, last)
    if flagged:
        # GOO-824: a passing reproduction can still carry a diff-only finding.
        (Path(env["folder"]) / "draft.md").write_text(
            "CLAIM: PASS\nOBSERVES: add(2, 2) returns 4\n\n"
            "## Findings (diff)\nDIFF-FINDING: Requirement 1: leaves a dead subtraction branch.\n"
            "## Notes\nThe run covers addition.\n")
    assert call(F.cmd_verify_confirm, JID, BT) == 0, capsys.readouterr()
    capsys.readouterr()
    ctl = rec_of(BT)["confirm"]["controls"]
    assert ctl["fix_only"] == "passes", ctl
    assert ctl["mutants"] == "killed 2 of 3", ctl
    killed = {r["line"] for r in ctl["mutant_rows"] if r["result"].startswith("killed")}
    assert killed == {2, 4}, ctl
    assert call(F.cmd_verify_collect, JID, [BT]) == 0
    out = capsys.readouterr().out
    assert out.startswith("VERIFY: PASS (backtest, flip") and "expected PASS: match" in out, out
    row = json.loads(F.VERIFY_BACKTEST.read_text())
    assert (row["verdict"], row["controls"]["killed"], row["controls"]["total"]) == ("PASS", 2, 3)
    text = (F.VERIFY_BACKTEST.parent / row["review"]).read_text()
    if flagged:
        assert row["match"] == "flagged-pass" and row["flags"] == ["diff-finding"]
        assert "expected PASS: match, but flagged" in out
        assert "FLAG: diff-finding" in text and "dead subtraction branch" in text
    else:
        assert row["match"] is True and not row["flags"]
    assert "Mutants: killed 2 of 3" in text and "python 3.11" in text
    wl = sh("git", "worktree", "list", "--porcelain", cwd=repo)
    assert "/wts/" not in wl and wl.count("worktree ") == 1
    assert not (live5 / "wts").exists() or list((live5 / "wts").iterdir()) == []
    assert not Path(env["folder"]).exists()
    assert sorted(p.name for p in (jobs_dir / JID).iterdir()) == ["job.json", "spec.md"]


VITEST_CALC_FIX = ("export function add(a: number, b: number): number {\n  const exact = true;\n"
                   "  const neg = a < 0;\n  return exact || neg ? a + b : a - b;\n}\n")
VITEST_SETUP = "frontend/src/test/verifyS5Setup.ts"


@live
def test_live_vitest_controls_in_real_worktrees(live5, vjobs, monkeypatch, capsys):
    """9.1 tests 42 and 43 live with a Node proof: a --shared clone of the
    repo with frozen installs, real vitest under the real Node sandbox; the
    fix-only tree (a new frontend/src/test/ file removed) passes; two of
    three mutants of the .ts fix are killed; the round ends PASS and
    nothing is left behind."""
    from test_verify_s4 import (CALC, CALC_BUG, CALC_TEST, CALC_TEST_BODY, FRONTEND_SRC, LIVE_VITEST,
                                LIVE_VITEST_BODY, git_commit, write_files)
    dev = sh("git", "rev-parse", "origin/develop", cwd=FRONTEND_SRC)
    repo = live5 / "toy" / "repo"
    repo.parent.mkdir(parents=True)
    sh("git", "clone", "--quiet", "--shared", "--no-checkout", str(FRONTEND_SRC), str(repo), cwd=live5)
    base = git_commit(repo, dev, {CALC: CALC_BUG}, "base: a bug")
    head = git_commit(repo, base, {CALC: VITEST_CALC_FIX, CALC_TEST: CALC_TEST_BODY,
                                   VITEST_SETUP: "export const verifyS5 = 1;\n"}, "fix")
    sh("git", "update-ref", "refs/heads/factory/j", head, cwd=repo)
    # `vjobs` (for its fake store) pointed the paths at tmp_path: back into live5.
    for name, rel in (("FACTORY", "factory"), ("JOBS", "jobs"), ("VENVS", "venvs"), ("WORKTREES", "wts"),
                      ("VERIFY_DIR", "v"), ("VERIFY_PRIV", "vp"), ("VERIFY_MODE_FILE", "verify.mode"),
                      ("VERIFY_BACKTEST", "verify-backtest.jsonl"), ("VERIFY_TIKTOKEN_CACHE", "tiktoken")):
        monkeypatch.setattr(F, name, live5 / rel)
    monkeypatch.setattr(F, "VERIFY_LIB", LIB)
    jobs_dir = F.JOBS
    jobs_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(F, "REPO", repo)
    set_mode("shadow")
    make_job(jobs_dir, JID, phase="review", round=1, worktree=str(repo), branch="factory/j",
             base_sha=base, created="2026-11-25T10:00:00")
    (jobs_dir / JID / "spec.md").write_text(spec_text().replace("Proof: pytest", "Proof: vitest"))
    F.STORE.docs[JID]["verify_pin"] = pin_for(JID)
    monkeypatch.setattr(F, "budget_state", lambda: {"go": True})
    assert [c["line"] for c in F.verify_mutants(JID, "vitest", base, head)] != []
    env = env_start(type("T", (), {})(), capsys)
    folder = Path(env["folder"])
    assert call(F.cmd_verify_prep, JID, "1") == 0
    write_files(folder, {LIVE_VITEST: LIVE_VITEST_BODY}, "vitest", [LIVE_VITEST])
    for want in ("red", "flip"):
        code, last, out = run(env["token"], capsys)
        assert (code, last["outcome"]) == (0, want), (out, last)
    assert call(F.cmd_verify_confirm, JID, "1") == 0, capsys.readouterr()
    capsys.readouterr()
    ctl = rec_of()["confirm"]["controls"]
    assert ctl["fix_only"] == "passes", ctl
    assert ctl["mutants"] == "killed 2 of 3", ctl
    assert {r["line"] for r in ctl["mutant_rows"] if r["result"].startswith("killed")} == {2, 4}, ctl
    assert call(F.cmd_verify_collect, JID, ["1"]) == 0
    out = capsys.readouterr().out
    assert out.startswith("VERIFY: PASS (shadow, flip"), out
    wl = sh("git", "worktree", "list", "--porcelain", cwd=repo)
    assert "/wts/" not in wl and wl.count("worktree ") == 1
    assert not (live5 / "wts").exists() or list((live5 / "wts").iterdir()) == []


def test_goo1072_fix_only_sets_back_the_runners_config_and_plugins(vjobs, tmp_path, monkeypatch):
    """GOO-1072 (owner decision (a), 2026-12-18): the runners' config and the
    plugin modules pytest's addopts load run in the runner process before any
    test, so the fix-only control sets them back to the base like conftest.py,
    and no mutant is drawn from them. A pyproject.toml, tox.ini or setup.cfg
    counts only when its pytest section changes; `-p no:x` loads nothing."""
    repo = tmp_path / "r"
    repo.mkdir()
    sh("git", "init", "-q", "-b", "develop", cwd=repo)

    def put(files):
        for rel, text in files.items():
            (repo / rel).parent.mkdir(parents=True, exist_ok=True)
            (repo / rel).write_text(text)
        sh("git", "add", "-A", cwd=repo)
        sh("git", "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "c", cwd=repo)
        return sh("git", "rev-parse", "HEAD", cwd=repo)

    pyproject = '[project]\nname = "x"\n\n[tool.pytest.ini_options]\naddopts = "-p tests.plug -p no:plugx"\n'
    base = put({"backend/pyproject.toml": pyproject, "backend/tests/plug.py": "A = 1\n",
                "backend/src/app.py": "X = 1\n", "backend/src/plugx.py": "Y = 1\n", "setup.cfg": "[metadata]\nname = x\n",
                "frontend/vitest.config.ts": "export default {}\n", "frontend/playwright.config.ts": "export default {}\n"})
    head = put({"backend/pyproject.toml": pyproject.replace('"x"', '"y"'), "backend/tests/plug.py": "def a(x):\n    return x > 1\n",
                "backend/src/app.py": "def f(x):\n    return x > 1\n", "backend/src/plugx.py": "Y = 2\n",
                "setup.cfg": "[metadata]\nname = x\n[tool:pytest]\nfilterwarnings = ignore\n",
                "tox.ini": "[tox]\n[pytest]\naddopts = -pshared.boot --strict-markers\n",
                "shared/boot/__init__.py": "B = 1\n", "shared/bootx.py": "C = 1\n",
                "frontend/vitest.config.ts": "export default {plugins: []}\n",
                "frontend/vite.config.mts": "export default {}\n",
                "frontend/playwright.config.ts": "export default {retries: 1}\n"})
    monkeypatch.setattr(F, "REPO", repo)
    assert F.fix_only_paths(base, head) == [
        "backend/tests/plug.py", "frontend/playwright.config.ts", "frontend/vite.config.mts",
        "frontend/vitest.config.ts", "setup.cfg", "shared/boot/__init__.py", "tox.ini"]
    # The pytest section of pyproject.toml changes: the file is test-side too.
    head2 = put({"backend/pyproject.toml": pyproject.replace("-p tests.plug", "-p tests.plug -x")})
    assert "backend/pyproject.toml" in F.fix_only_paths(base, head2)
    # No mutant from a plugin module: only the source files are candidates.
    files = {c["file"] for c in F.verify_mutants("j", "pytest", base, head)}
    assert files <= {"backend/src/app.py", "backend/src/plugx.py", "shared/bootx.py"}
    assert "backend/src/app.py" in files
