"""Rules the owner delegated on 2026-11-29 (policy.md "Rules the owner
delegated"): provisional decisions at the spec stage (F decisions), and the
round-cap rule (F cap, with the push, evidence and reopen gates). Both rest
on `answered`, the owner answer F answers found, given after F push put the
question on a [needs decision] draft PR (`asked`)."""
import json
import subprocess

import pytest

from test_factory import (F, LINEAR_ME, as_owner, call, git_repo, jobs, make_job, answers_job,  # noqa: F401
                          gh_comment, gui_terminal, sh)

H = "c" * 40
B = "b" * 40
ASKED = "2026-11-29T12:00:00+00:00"
BEFORE = "2026-11-29T11:00:00Z"
AFTER = "2026-11-29T13:00:00Z"

P1_TWO = """1. **Delete the eleven Dockerfiles?** Rule P1. Options: (a, recommended) delete them
   and repoint the dev Compose services; (b) delete only the unused six.
2. **Keep `Dockerfile.lint`?** Rule P3. Options:
   - (a, recommended) keep it;
   - (b) delete it and rewrite the lint stage."""


def spec(jobs, body, jid="j"):
    (jobs / jid / "spec.md").write_text(
        f"# T\n\n## Acceptance criteria\n1. x\n\n## Decisions needed\n{body}\n\n## Out of scope\nx\n")


# ------------------------------------------------- provisional decisions --

@pytest.mark.parametrize("body", [
    P1_TWO,
    "1. **Point the PDB at the worker?** Rule P1. Options: (a) yes, as specified "
    "(recommended); (b) no.",
    "- Raise the lint ratchet? P3. Options: (a) keep (recommended); (b) raise.",
    # The forms spec writers used on 2026-11-24..29:
    "1. **Fix the gaps now?** Rule P1.\n   Options:\n   - **B (recommended): record accepted "
    "dev risk**.\n   - A: a new node group.",
    "1. **Move it?** Rule P1.\n   - (a) **Recommended:** yes.\n   - (b) No, keep it.",
    "1. **Delete them?** Rule P1. Options: (a) delete; (b) keep.\n   Recommended: (a).",
    # More forms from the 11 real P1/P3-only specs (all 11 build):
    "1. **Approve it?** Rule P1. Options:\n   - (a) **Recommended.** Yes, ship as specified.\n"
    "   - (b) No.",
    "1. **May the builder?** Rule P3. Options:\n   - **(a) Recommended.** Rename the keys.\n"
    "   - **(b)** Keep the floors.",
    "1. **May it change addopts?** Rule P3. Options:\n   - **(a) Yes, change `addopts` only.** "
    "Recommended.\n   - (b) No. Leave it.",
    "1. **May it tighten the ratchet?** Rule P3. Options: **yes** (recommended; this is the "
    "request), or no.",
    "1. **Approve batch 1?** Rule P3.\n   - (a) **Yes, recommended:** delete all 28.\n"
    "   - (b) Yes, but leave out five.",
    "1. **Change the image?** Rule P1. Options: (a) yes, as specified (recommended: smaller "
    "image); (b) keep wget; (c) no.",
])
def test_provisional_when_only_delegated_rules_and_each_item_recommends(jobs, capsys, body):
    make_job(jobs, "j", phase="spec", round=0)
    spec(jobs, body)
    assert call(F.cmd_decisions, "j") == 0
    out = json.loads(capsys.readouterr().out)
    assert out["needed"] == [] and out["provisional"]["rules"]
    assert set(out["provisional"]["rules"]) <= set(F.PROVISIONAL_RULES)
    text = (jobs / "j" / "provisional.md").read_text()
    assert body.strip() in text and "not owner decisions" in text
    rec = F.load("j")["provisional"]
    assert rec["count"] == len(F.provisional_items(body, F.cited_rules(body)))
    assert rec["spec_sha"] == F.file_sha(jobs / "j" / "spec.md")
    assert "asked" not in rec  # F push records the ask, on the draft PR


@pytest.mark.parametrize("body,why", [
    ("1. **Delete the job?** P2. (a, recommended) delete.", "P2 is not delegated"),
    ("1. **Delete?** P1 and P2. (a, recommended) delete.", "one rule outside the set"),
    ("1. **Widen a role?** S1, P1. (a, recommended) yes.", "SENSITIVE"),
    (P1_TWO.replace("(a, recommended) keep it", "(a) keep it"), "the second item has no pick"),
    ("1. **Delete them?** P1. Options: (a) yes; (b) no.", "no recommended option"),
    ("Delete the Dockerfiles? P1, recommended: yes.", "not a list"),
    ("Some context first, P1.\n1. **Delete?** P1 (recommended: yes).", "prose before the list"),
    ("1. **Delete?** Recommended: yes.", "no rule cited"),
    # Fable audit 2026-11-29 (B4): probes the first matcher let through.
    ("1. **Delete?** P1. Options: (a) yes (not recommended); (b) no.", "a negated pick"),
    ("1. **Delete?** P1. Neither option is recommended: (a) yes; (b) no.", "no pick at all"),
    ("1. **Delete?** P1. (a, recommended against) yes; (b) no.", "recommended against"),
    ("1. **Delete?** P1. (a) yes (recommended); (b) no (recommended).", "two picks"),
    ("1. **Delete?** P1. (a, recommended) yes.\n2. **And the lint file?** (a, recommended) keep.",
     "an item with no rule of its own"),
    ("1. **Delete the AWS S3 bucket policy?** P1. (a, recommended) yes.", "an S rule RULE_ID skips"),
    ("1. **Delete?** P1, SENSITIVE if it holds keys. (a, recommended) yes.", "the word SENSITIVE"),
    # Fable re-review 2026-11-29: probes the second matcher let through.
    ("1. **Q?** Rule P1. Options: (a, recommended) x; (b) y.\n\nSeparately, should this job "
     "drop the legacy column?", "a trailing question"),
    ("1. **Q?** Rule P1. (a, recommended) x.\n### Not delegated\nDrop the column?", "a heading"),
    ("1. **Q?** Rule P1. (a, recommended) x.\n 2. **Change pricing copy?** (a, recommended) yes.",
     "an item indented one space"),
    ("1. **Q?** Rule P1. Options: (a, recommended) pin it and make the scan blocking (a "
     "P2-type change); (b) pin only.", "a P rule RULE_ID skips"),
    ("1. **Q?** Rule P1, see policy.md/P2. (a, recommended) x.", "a P rule after a slash"),
    ("1. **Q?** Rule P1. s1 keys are rotated. (a, recommended) x.", "a lowercase S rule"),
    ("1. **Q?** Rule P1, S-1. (a, recommended) x.", "a hyphenated S rule"),
    ("1. **Q?** Rule P1; sensitive: changes auth. (a, recommended) x.", "the word in lowercase"),
    ("1. **Q?** Rule P1. Options: (a) x; (b) y.\n   - Recommended: none. The trade-off is "
     "the owner's.", "a Recommended line that picks nothing"),
    ("1. **Q?** Rule P1. Options: (a) x; (b) y.\n   Recommended: (a) or (b); the owner "
     "must choose.", "a Recommended line that picks two"),
    ("1. **Q?** Rule P1. Options: (a+b, recommended) both; (c) neither.", "a joined label"),
    ("1. **Q?** Rule P1. The marker `(recommended)` is not used here. Options: (a) x; (b) y.",
     "a marker in a code span"),
    ("1. **Q?** Rule P1.\n   - (a) Ship it.\n   - (b) Keep it. Not recommended.", "only a negation"),
    ("1. **Q?** Rule P1.\n   - (a) Ship it. Recommended.\n   - (b) Keep it. Recommended.",
     "two option lines ending Recommended"),
])
def test_asks_as_before_otherwise(jobs, capsys, body, why):
    make_job(jobs, "j", phase="spec", round=0)
    spec(jobs, body)
    assert call(F.cmd_decisions, "j") == 1, why
    out = json.loads(capsys.readouterr().out)
    assert "provisional" not in out and out["needed"], why
    assert not (jobs / "j" / "provisional.md").exists()
    assert "provisional" not in F.load("j")


def test_a_later_spec_clears_the_provisional_record(jobs, capsys):
    make_job(jobs, "j", phase="spec", round=0)
    spec(jobs, P1_TWO)
    assert call(F.cmd_decisions, "j") == 0
    spec(jobs, "1. **Delete?** P2. (a, recommended) yes.")  # a re-spec asks the owner
    assert call(F.cmd_decisions, "j") == 1
    assert not (jobs / "j" / "provisional.md").exists() and "provisional" not in F.load("j")
    spec(jobs, P1_TWO)
    assert call(F.cmd_decisions, "j") == 0
    spec(jobs, "None.")
    assert call(F.cmd_decisions, "j") == 0
    assert not (jobs / "j" / "provisional.md").exists() and "provisional" not in F.load("j")


def test_a_resume_on_the_same_spec_keeps_the_ask(jobs, capsys):
    make_job(jobs, "j", phase="spec", round=0)
    spec(jobs, P1_TWO)
    assert call(F.cmd_decisions, "j") == 0
    F.STORE.docs["j"]["provisional"]["asked"] = ASKED
    assert call(F.cmd_decisions, "j") == 0  # same spec.md
    assert F.load("j")["provisional"]["asked"] == ASKED
    spec(jobs, P1_TWO.replace("unused six", "unused five"))  # a new spec: a new question
    assert call(F.cmd_decisions, "j") == 0
    assert "asked" not in F.load("j")["provisional"]


@pytest.mark.parametrize("edit", ["None.", "1. **Delete?** P2. (a, recommended) yes.",
                                  P1_TWO.replace("unused six", "unused five")])
def test_the_decisions_are_fixed_once_the_build_started(jobs, capsys, edit):
    # Fable re-review: editing spec.md and running F decisions in build or
    # later cleared the record the APPROVE gate reads.
    make_job(jobs, "j", phase="spec", round=0)
    spec(jobs, P1_TWO)
    assert call(F.cmd_decisions, "j") == 0
    F.STORE.docs["j"].update(phase="approve", round=1)
    F.STORE.docs["j"]["provisional"]["asked"] = ASKED
    rec = F.load("j")["provisional"]
    assert call(F.cmd_decisions, "j") == 0  # unchanged spec: a resume, nothing moves
    spec(jobs, edit)
    capsys.readouterr()
    assert call(F.cmd_decisions, "j") == 2
    assert "F reopen --to spec" in json.loads(capsys.readouterr().out)["error"]
    assert F.load("j")["provisional"] == rec and (jobs / "j" / "provisional.md").exists()
    # Deleting provisional.md first clears nothing: the record stays, and the
    # APPROVE gate refuses the changed spec.
    (jobs / "j" / "provisional.md").unlink()
    if edit != "1. **Delete?** P2. (a, recommended) yes.":
        call(F.cmd_decisions, "j")
        d = F.load("j")
        assert d["provisional"]["spec_sha"] == rec["spec_sha"] or "asked" not in d["provisional"]
        assert F.provisional_problem(d)


def test_session_cannot_set_the_delegated_records(jobs):
    make_job(jobs, "j", phase="review", round=3)
    keys = ("provisional", "cap_extended", "xmodel_dissent", "answer_round", "answered")
    for k in keys:
        assert call(F.cmd_set, "j", [f"{k}=x"]) == 2, k  # kept by the helper, as `verdicts`
    assert call(F.cmd_set, "j", ["max_rounds=4"]) == 1  # still the owner's
    d = F.load("j")
    assert not any(k in d for k in keys) and d["max_rounds"] == 3


def test_provisional_md_travels_with_the_spec_document(jobs):
    make_job(jobs, "j", phase="spec", round=0)
    spec(jobs, P1_TWO)
    assert call(F.cmd_decisions, "j") == 0
    assert "Provisional decisions" in F.doc_bodies("j")["spec"]


# ------------------------------------------------------------ round cap --

def review(jobs, rnd, lens, verdict, findings=0, jid="j", head=H, numbered=True, base=B):
    folder = jobs / jid / f"round-{rnd}"
    folder.mkdir(exist_ok=True)
    items = "".join((f"{i}. " if numbered else "") + f"a.py:{i} [P1] finding {i}\n   Failure: x\n"
                    for i in range(1, findings + 1))
    (folder / f"review-{lens}.md").write_text(
        f"VERDICT: {verdict}\nHEAD: {head}\nBASE: {base}\n\n## Findings\n{items or 'None.'}\n\n"
        "## Notes\n1. not a finding\n")


def cap_job(jobs, monkeypatch, rnd=3, cap=3, lenses=None, **kw):
    lenses = lenses or {str(r): ["code", "security", "xmodel"] for r in range(1, rnd + 1)}
    d = make_job(jobs, "j", phase="review", round=rnd, max_rounds=cap, lenses_round=lenses, **kw)
    monkeypatch.setattr(F, "head", lambda d: H)
    return d


def test_cap_extends_once_when_findings_fell(jobs, monkeypatch, capsys):
    cap_job(jobs, monkeypatch)
    review(jobs, 2, "code", "CHANGES", 3)
    review(jobs, 2, "security", "PASS")
    review(jobs, 2, "xmodel", "CHANGES", 2)
    review(jobs, 3, "code", "CHANGES", 1)
    review(jobs, 3, "security", "PASS")
    review(jobs, 3, "xmodel", "PASS")
    assert call(F.cmd_cap, "j", "3") == 0
    out = json.loads(capsys.readouterr().out)
    assert out.pop("growth")["rebuild"] is False  # no round-1 data: never a rebuild
    assert out == {"action": "extend", "max_rounds": 4, "findings": {"previous": 5, "now": 1}}
    d = F.load("j")
    assert d["max_rounds"] == 4 and d["cap_extended"]["round"] == 3
    assert call(F.cmd_set, "j", ["round=4"]) == 0  # the rework round is allowed now
    # Round 4 at the new cap, findings fell again: no second extension.
    F.STORE.docs["j"]["lenses_round"]["4"] = ["code", "security", "xmodel"]
    review(jobs, 4, "code", "CHANGES", 0 + 1)
    review(jobs, 4, "security", "PASS")
    review(jobs, 4, "xmodel", "PASS")
    review(jobs, 3, "code", "CHANGES", 2)
    capsys.readouterr()
    assert call(F.cmd_cap, "j", "4") == 1
    assert json.loads(capsys.readouterr().out)["why"] == "the one extra round is used"


def test_cap_escalates_when_findings_did_not_fall(jobs, monkeypatch, capsys):
    cap_job(jobs, monkeypatch)
    review(jobs, 2, "code", "CHANGES", 1)
    for lens in ("security", "xmodel"):
        review(jobs, 2, lens, "PASS")
    review(jobs, 3, "code", "CHANGES", 2)
    for lens in ("security", "xmodel"):
        review(jobs, 3, lens, "PASS")
    assert call(F.cmd_cap, "j", "3") == 1
    out = json.loads(capsys.readouterr().out)
    assert out["action"] == "escalate" and out["changes"] == ["code"]
    assert F.load("j")["max_rounds"] == 3 and "xmodel_dissent" not in F.load("j")


def test_cap_counts_only_the_lenses_both_rounds_ran(jobs, monkeypatch, capsys):
    # Added this round: the new lens's findings are not a rise.
    cap_job(jobs, monkeypatch, lenses={"2": ["code", "security"], "3": ["code", "security", "ux"]})
    review(jobs, 2, "code", "CHANGES", 3)
    review(jobs, 2, "security", "PASS")
    review(jobs, 3, "code", "CHANGES", 2)
    review(jobs, 3, "security", "PASS")
    review(jobs, 3, "ux", "CHANGES", 5)
    assert call(F.cmd_cap, "j", "3") == 0
    assert json.loads(capsys.readouterr().out)["findings"] == {"previous": 3, "now": 2}
    # Dropped this round: its old findings are not a fall.
    cap_job(jobs, monkeypatch, lenses={"2": ["code", "security", "ux"], "3": ["code", "security"]})
    review(jobs, 2, "code", "CHANGES", 1)
    review(jobs, 2, "ux", "CHANGES", 4)
    review(jobs, 3, "code", "CHANGES", 2)
    assert call(F.cmd_cap, "j", "3") == 1
    assert "did not fall (1 then 2)" in json.loads(capsys.readouterr().out)["why"]


def test_cap_counts_findings_not_the_numbered_steps_inside_one(jobs, monkeypatch, capsys):
    # Fable re-review: fix steps as a column-0 numbered list inflated round 2.
    cap_job(jobs, monkeypatch)
    folder = jobs / "j" / "round-2"
    folder.mkdir()
    (folder / "review-code.md").write_text(
        f"VERDICT: CHANGES\nHEAD: {H}\nBASE: {B}\n\n## Findings\n1. a.py:1 [P1] x\n"
        "1. do this\n2. do that\n3. and that\n\n## Notes\nNone.\n")
    review(jobs, 3, "code", "CHANGES", 2)
    for r in (2, 3):
        for lens in ("security", "xmodel"):
            review(jobs, r, lens, "PASS")
    assert F.count_findings("j", 2, ["code"]) == 1
    assert call(F.cmd_cap, "j", "3") == 1  # 1 then 2: no extension
    assert F.load("j")["max_rounds"] == 3


def test_cap_never_extends_on_findings_it_could_not_count(jobs, monkeypatch, capsys):
    cap_job(jobs, monkeypatch)
    review(jobs, 2, "code", "CHANGES", 3)
    review(jobs, 3, "code", "CHANGES", 2, numbered=False)  # 0 counted, still CHANGES
    for r in (2, 3):
        for lens in ("security", "xmodel"):
            review(jobs, r, lens, "PASS")
    assert call(F.cmd_cap, "j", "3") == 1
    assert F.load("j")["max_rounds"] == 3


def test_cap_records_xmodel_only_dissent_once_per_head(jobs, monkeypatch, capsys):
    cap_job(jobs, monkeypatch)
    for lens in ("code", "security"):
        review(jobs, 2, lens, "PASS")
        review(jobs, 3, lens, "PASS")
    review(jobs, 2, "xmodel", "CHANGES", 1)
    review(jobs, 3, "xmodel", "CHANGES", 1)  # did not fall: no extension
    assert call(F.cmd_cap, "j", "3") == 0
    assert json.loads(capsys.readouterr().out)["action"] == "dissent"
    first = F.load("j")["xmodel_dissent"]["3"]
    assert first["head"] == H and F.epoch(first["at"]) is not None
    F.STORE.docs["j"]["xmodel_dissent"]["3"]["asked"] = ASKED
    assert call(F.cmd_cap, "j", "3") == 0  # run again on the same head
    assert F.load("j")["xmodel_dissent"]["3"] == {**first, "asked": ASKED}


# ---------------------------------------------- scope growth (GOO-856) --

def grown_repo(tmp_path):
    """base, then a round-1 head adding 100 lines, then a head adding 300
    more plus a 5000-line payload.lock.json the count leaves out."""
    wt = git_repo(tmp_path)
    base = sh("git", "rev-parse", "HEAD", cwd=wt)
    heads = []
    for name, n in (("a.py", 100), ("b.py", 300)):
        (wt / name).write_text("x\n" * n)
        if name == "b.py":
            (wt / "payload.lock.json").write_text("{}\n" * 5000)
        sh("git", "add", ".", cwd=wt)
        sh("git", "commit", "-qm", name, cwd=wt)
        heads.append(sh("git", "rev-parse", "HEAD", cwd=wt))
    return wt, base, heads


def row(code="PASS", xmodel="CHANGES", head=H, base=B):
    return {"code": {"verdict": code, "head": head, "base": base},
            "security": {"verdict": "PASS", "head": head, "base": base},
            "xmodel": {"verdict": xmodel, "head": head, "base": base}}


def test_growth_compares_the_round_one_head_with_now_without_the_lockfile(jobs, tmp_path):
    wt, base, (first, now) = grown_repo(tmp_path)
    d = make_job(jobs, "j", worktree=str(wt), base_sha=base,
                 verdicts={"1": row("CHANGES", head=first, base=base)})
    g = F.growth(d, now)
    assert (g["first_added"], g["now_added"], g["ratio"]) == (100, 400, 4.0)
    assert g["xmodel_only_streak"] == 0 and g["rebuild"] is True
    assert F.growth({**d, "verdicts": {"1": row("CHANGES", head=first, base=base)}},
                    first)["rebuild"] is False  # 1x


def test_growth_counts_the_latest_xmodel_only_rounds():
    v = {"1": row("CHANGES"), "2": row(), "3": row("CHANGES"), "4": row(), "5": row()}
    assert F.growth({"verdicts": v}, "")["xmodel_only_streak"] == 2
    v["6"] = row()
    g = F.growth({"verdicts": v}, "")
    assert g["xmodel_only_streak"] == 3 and g["rebuild"] is True
    v["7"] = row(xmodel="PASS")  # every lens PASS ends the run
    assert F.growth({"verdicts": v}, "")["xmodel_only_streak"] == 0


def test_cap_escalates_a_rebuild_even_when_findings_fell(jobs, tmp_path, monkeypatch, capsys):
    wt, base, (first, now) = grown_repo(tmp_path)
    cap_job(jobs, monkeypatch, worktree=str(wt), base_sha=base,
            verdicts={"1": row("CHANGES", head=first, base=base)})
    monkeypatch.setattr(F, "head", lambda d: now)
    review(jobs, 2, "code", "CHANGES", 3, head=now, base=base)
    review(jobs, 3, "code", "CHANGES", 1, head=now, base=base)  # fell: would extend
    for r in (2, 3):
        for lens in ("security", "xmodel"):
            review(jobs, r, lens, "PASS", head=now, base=base)
    assert call(F.cmd_cap, "j", "3") == 1
    out = json.loads(capsys.readouterr().out)
    assert out["action"] == "escalate" and out["growth"]["rebuild"] is True
    assert out["why"] == ("scope grew 4.0x since round 1 (100 → 400 added lines); "
                          "xmodel-only rounds: 0: rebuild narrow from base")
    assert F.load("j")["max_rounds"] == 3 and "cap_extended" not in F.load("j")


def test_growth_without_round_one_data_never_rebuilds(jobs, tmp_path, capsys):
    wt, base, (first, now) = grown_repo(tmp_path)
    make_job(jobs, "j", worktree=str(wt), base_sha=base, verdicts={"2": row("CHANGES")})
    assert call(F.dispatch, ["growth", "j"]) == 0
    assert json.loads(capsys.readouterr().out) == {
        "first_added": None, "now_added": 400, "ratio": None, "xmodel_only_streak": 0,
        "rebuild": False}
    d = make_job(jobs, "k", base_sha=base, verdicts={"1": row(head="d" * 40, base=base)})
    g = F.growth(d, "e" * 40)  # git cannot resolve either head
    assert (g["first_added"], g["now_added"], g["ratio"], g["rebuild"]) == (None, None, None, False)


@pytest.mark.parametrize("rnd,cap,code", [(2, 3, 2), (3, 3, 0)])
def test_cap_only_at_the_cap(jobs, monkeypatch, rnd, cap, code):
    cap_job(jobs, monkeypatch, rnd=rnd, cap=cap)
    for lens in ("code", "security"):
        review(jobs, rnd, lens, "PASS")
    review(jobs, rnd, "xmodel", "CHANGES", 1)
    assert call(F.cmd_cap, "j", str(rnd)) == code


def test_cap_refuses_a_round_that_is_not_plain_changes(jobs, monkeypatch):
    cap_job(jobs, monkeypatch)
    for lens in ("code", "security", "xmodel"):
        review(jobs, 3, lens, "PASS")
    assert call(F.cmd_cap, "j", "3") == 2  # all PASS: approve instead
    review(jobs, 3, "xmodel", "CHANGES", 1, head="d" * 40)  # stale review
    assert call(F.cmd_cap, "j", "3") == 2


@pytest.mark.parametrize("phase", ["build", "approve", "pr-open", "escalated"])
def test_cap_runs_only_in_review(jobs, monkeypatch, phase):
    cap_job(jobs, monkeypatch)
    F.STORE.docs["j"]["phase"] = phase
    for lens in ("code", "security"):
        review(jobs, 3, lens, "PASS")
    review(jobs, 3, "xmodel", "CHANGES", 1)
    assert call(F.cmd_cap, "j", "3") == 2
    assert "xmodel_dissent" not in F.load("j")


# ------------------------------------- the gates on an owner's answer --

def dissent_job(jobs, monkeypatch, decision):
    """Round 3 at the cap: code and security PASS, xmodel CHANGES, recorded
    by F cap in review; the job then moves on to the approver."""
    lenses = ["code", "security", "xmodel"]
    make_job(jobs, "j", phase="review", round=3, max_rounds=3, lenses_round={"3": lenses})
    monkeypatch.setattr(F, "head", lambda d: H)
    monkeypatch.setattr(F, "changed_files", lambda d: ["backend/a.py"])
    for lens in ("code", "security"):
        review(jobs, 3, lens, "PASS")
    review(jobs, 3, "xmodel", "CHANGES", 1)
    (jobs / "j" / "decision.md").write_text(decision)


@pytest.fixture
def repair_job(jobs, monkeypatch):
    cap_job(jobs, monkeypatch, rnd=4, cap=4, cap_extended={"round": 3})
    (jobs / "j" / "spec.md").write_text(
        "## Acceptance criteria\n1. Confirm every handoff write.\n\n"
        "## Files\n- `skills/factory.md`\n- `tests/test_sync.py`\n\n"
        "## Decisions needed\nNone.\n")
    monkeypatch.setattr(F, "changed_files", lambda d, **kw: ["skills/factory.md", "tests/test_sync.py"])
    return jobs / "j"


def grant_repair(monkeypatch, capsys, rounds="2"):
    with monkeypatch.context() as owner:
        for key in F.CODEX_ENV:
            owner.delenv(key, raising=False)
        as_owner(owner)
        owner.setattr(F, "process_ancestor", lambda commands: None, raising=False)
        assert call(F.dispatch, ["authorize-rework", "j", rounds]) == 0
    capsys.readouterr()


def confirmed_review(folder, monkeypatch, capsys, rnd, sha, finding, kind="DEFECT", code_finding=None):
    monkeypatch.setattr(F, "head", lambda d: sha)
    monkeypatch.setattr(F, "job_worktree", lambda d: folder)
    lenses = ["code", "security", "xmodel"]
    assert call(F.cmd_set, "j", ["phase=review", f"round={rnd}", f"lenses:{rnd}=" + ",".join(lenses)]) == 0
    capsys.readouterr()
    for lens in lenses[:2]:
        review(folder.parent, rnd, lens, "PASS", head=sha)
    (folder / f"round-{rnd}" / "review-xmodel.md").write_text(
        f"VERDICT: CHANGES\nHEAD: {sha}\nBASE: {B}\n\n## Findings\n1. {finding}\n")
    if code_finding:
        (folder / f"round-{rnd}" / "review-code.md").write_text(
            f"VERDICT: CHANGES\nHEAD: {sha}\nBASE: {B}\n\n## Findings\n1. {code_finding}\n")
    assert call(F.cmd_cap, "j", str(rnd)) == 0
    assert json.loads(capsys.readouterr().out)["action"] == ("adjudicate" if code_finding else "dissent")
    assert call(F.cmd_set, "j", ["phase=approve"]) == 0
    capsys.readouterr()
    tag = "REWORK: REVIEW\n" if kind == "DEFECT" else ""
    (folder / "decision.md").write_text(
        f"ESCALATE\nKIND: {kind}\nHEAD: {sha}\n{tag}\n## Why\nThe finding is real.\n\n"
        "## For the human\nRepair the handoff.\n")


def cap_repair(rnd, capsys, expected=0):
    assert call(F.dispatch, ["cap", "j", str(rnd), "--repair"]) == expected
    return json.loads(capsys.readouterr().out)


def test_a_repair_past_the_claim_gate_asks_the_owner(repair_job, monkeypatch, capsys):
    """GOO-907: in parallel mode on, F cap --repair sends a job with no
    current claim back to build only for the owner. From a terminal that
    does not authenticate it asks once, exits 1 and changes nothing."""
    grant_repair(monkeypatch, capsys)
    confirmed_review(repair_job, monkeypatch, capsys, 4, H,
                     "skills/factory.md:10 [P1] Discover a remote handoff")
    assert call(F.cmd_release, "j") == 0   # the session that drove it lets go
    capsys.readouterr()
    F.PAR_MODE_FILE.write_text("on 2 2026-01-01\n")
    before = dict(F.STORE.docs["j"])
    asked = gui_terminal(monkeypatch)
    assert call(F.dispatch, ["cap", "j", "4", "--repair"]) == 1 and len(asked) == 1
    assert F.STORE.docs["j"] == before


def test_one_grant_covers_successive_confirmed_defects_until_exhausted(repair_job, monkeypatch, capsys):
    grant_repair(monkeypatch, capsys, "4")
    rounds = [(4, H, "skills/factory.md:10 [P1] Discover a remote handoff\n"
                     "2. skills/factory.md:22 [P1] Settle superseded writes"),
              (5, "d" * 40, "skills/factory.md:32 [P1] Confirm comment writes"),
              (6, "e" * 40, "skills/factory.md:43 [P1] Restore In Review\n"
                            "2. skills/factory.md:55 [P1] Recover an interrupted start"),
              (7, "f" * 40, "skills/factory.md:66 [P1] Defer an unsettled comment\n"
                            "2. tests/test_sync.py:27 [P1] Cover dispatch ordering"),
              (8, "a" * 40, "skills/factory.md:77 [P1] Coordinate simultaneous handoffs")]
    for rnd, sha, finding in rounds:
        code = {4: "skills/factory.md:10 [P1] Avoid reprocessing settled handoffs",
                5: "skills/factory.md:37 [P1] Handle a second close"}.get(rnd)
        confirmed_review(repair_job, monkeypatch, capsys, rnd, sha, finding, code_finding=code)
        if code:
            assert str(rnd) not in F.load("j").get("xmodel_dissent", {})
        assert any("only APPROVE" in p for p in F.approval_problems(F.load("j")))
        if rnd == 8:
            assert "exhausted" in cap_repair(rnd, capsys, 1)["why"]
            assert call(F.cmd_escalate, "j", "DEFECT") == 0
            break
        accepted = cap_repair(rnd, capsys)
        assert accepted["action"] == "repair" and accepted["max_rounds"] == rnd + 1
        assert accepted["remaining"] == 7 - rnd
        assert cap_repair(rnd, capsys) == accepted  # lost acknowledgement, same charge
        assert call(F.cmd_set, "j", ["phase=build", f"round={rnd + 1}"]) == 0
        assert not (repair_job / "decision.md").exists()
    state = F.load("j")
    assert state["phase"] == "escalated" and state["max_rounds"] == 8
    assert state["review_rework"]["invalidated_at"]
    assert not any(k in state for k in ("reopens", "answered", "answer_round"))


@pytest.mark.parametrize("case,why", [
    ("no grant", "authorization"),
    ("new spec", "approved spec"),
    ("out of scope", "outside"),
    ("policy", "DEFECT"),
    ("sensitive", "DEFECT"),
    ("other blocker", "REWORK: REVIEW"),
    ("stale decision", "current head"),
    ("stale lens", "all required reviews current"),
    ("stale base", "all required reviews current"),
    ("security changes", "only code and cross-model"),
    ("P0", "P0"),
    ("repeated finding", "repeated"),
    ("unchanged head", "already"),
    ("more findings", "increased"),
])
def test_cap_repair_stops_when_owner_attention_is_needed(repair_job, monkeypatch, capsys, case, why):
    if case != "no grant":
        grant_repair(monkeypatch, capsys)
    first = "skills/factory.md:10 [P1] Confirm state writes"
    kind = case.upper() if case in ("policy", "sensitive") else "DEFECT"
    finding = "other/factory.md:10 [P1] Confirm state writes" if case == "out of scope" else first
    if case == "P0":
        finding = first.replace("[P1]", "[P0]")
    confirmed_review(repair_job, monkeypatch, capsys, 4, H, finding, kind)
    if case == "new spec":
        path = repair_job / "spec.md"
        path.write_text(path.read_text() + "\nThe scope was revised.\n")
    if case == "stale decision":
        path = repair_job / "decision.md"
        path.write_text(path.read_text().replace(H, "a" * 40))
    if case == "other blocker":
        path = repair_job / "decision.md"
        path.write_text(path.read_text().replace("REWORK: REVIEW\n", ""))
    if case == "stale lens":
        review(repair_job.parent, 4, "code", "PASS", head="a" * 40)
    if case == "stale base":
        path = repair_job / "round-4" / "review-code.md"
        path.write_text(path.read_text().replace(B, "a" * 40))
    if case == "security changes":
        review(repair_job.parent, 4, "security", "CHANGES", 1)
    rnd = 4
    if case in ("repeated finding", "unchanged head", "more findings"):
        cap_repair(4, capsys)
        assert call(F.cmd_set, "j", ["phase=build", "round=5"]) == 0
        rnd = 5
        sha = H if case == "unchanged head" else "d" * 40
        finding = (first.replace(":10", ":40") if case == "repeated finding"
                   else "tests/test_sync.py:9 [P2] Confirm labels")
        if case == "more findings":
            finding += "\n2. skills/factory.md:45 [P1] Confirm comments"
        confirmed_review(repair_job, monkeypatch, capsys, rnd, sha, finding)
    assert why in cap_repair(rnd, capsys, 1)["why"]
    state = F.load("j")
    assert state["phase"] == "approve" and state["max_rounds"] == rnd


def test_cap_repair_accepts_a_decision_with_trailing_blanks(repair_job, monkeypatch, capsys):
    grant_repair(monkeypatch, capsys)
    confirmed_review(repair_job, monkeypatch, capsys, 4, H, "skills/factory.md:10 [P1] Confirm state writes")
    path = repair_job / "decision.md"
    text = path.read_text()
    for line in ("ESCALATE", "KIND: DEFECT", "REWORK: REVIEW"):
        text = text.replace(f"{line}\n", f"{line}  \n", 1)
    path.write_text(text)
    lines = path.read_text().splitlines()
    assert lines[:2] == ["ESCALATE  ", "KIND: DEFECT  "] and lines[3] == "REWORK: REVIEW  "
    assert cap_repair(4, capsys)["action"] == "repair"
    assert F.load("j")["max_rounds"] == 5


def test_cap_repair_authorization_requires_owner_and_is_helper_kept(repair_job, monkeypatch, capsys):
    assert call(F.dispatch, ["authorize-rework", "j", "2"]) == 1
    as_owner(monkeypatch)
    monkeypatch.setattr(F, "process_ancestor", lambda commands: None, raising=False)
    monkeypatch.setenv("CODEX_THREAD_ID", "")
    assert call(F.dispatch, ["authorize-rework", "j", "2"]) == 1
    capsys.readouterr()
    grant_repair(monkeypatch, capsys)
    assert call(F.dispatch, ["authorize-rework", "j", "2"]) == 1  # the Codex marker is restored
    assert call(F.cmd_set, "j", ["review_rework=x"]) == 2
    assert "answered" not in F.load("j")


def test_parked_defect_can_receive_a_grant_and_reopen_through_the_usual_path(repair_job, monkeypatch, capsys):
    confirmed_review(repair_job, monkeypatch, capsys, 4, H, "skills/factory.md:10 [P1] Fix retry")
    assert call(F.cmd_escalate, "j", "DEFECT") == 0
    grant_repair(monkeypatch, capsys)
    state = F.load("j")
    assert state["phase"] == "escalated" and "answered" not in state
    note = repair_job / "answers.md"
    note.write_text("The owner removed the label without a reply. Try again.\n")
    assert call(F.cmd_reopen, "j", ["--note", str(note)]) == 0
    confirmed_review(repair_job, monkeypatch, capsys, 5, "d" * 40, "skills/factory.md:20 [P1] Fix sync")
    assert cap_repair(5, capsys)["remaining"] == 1
    state = F.load("j")
    assert len(state["reopens"]) == 1 and "answered" not in state


def test_recorded_defect_head_stays_blocked_after_the_repair_round_advances(repair_job, monkeypatch, capsys):
    grant_repair(monkeypatch, capsys)
    confirmed_review(repair_job, monkeypatch, capsys, 4, H, "skills/factory.md:10 [P1] Fix retry")
    cap_repair(4, capsys)
    assert call(F.cmd_set, "j", ["phase=build", "round=5"]) == 0
    assert call(F.cmd_set, "j", ["phase=review", "lenses:5=code,security,xmodel"]) == 0
    for lens in ("code", "security", "xmodel"):
        review(repair_job.parent, 5, lens, "PASS")
    assert call(F.cmd_set, "j", ["phase=approve"]) == 0
    capsys.readouterr()
    (repair_job / "decision.md").write_text(f"APPROVE\nHEAD: {H}\n")
    monkeypatch.setattr(F, "remote_head", lambda d: pytest.fail("push reached GitHub with a defect"))
    assert call(F.cmd_push, "j") == 1
    assert "confirmed defect" in capsys.readouterr().out
    F.STORE.docs["j"].update(phase="pr-open", pr=7, decision={"verdict": "APPROVE", "head": H})
    monkeypatch.setattr(F, "gh", lambda *args, **k: subprocess.CompletedProcess(
        args, 0, json.dumps({"headRefName": "factory/j", "headRefOid": H}), ""))
    assert call(F.cmd_evidence, "7") == 1
    assert "confirmed defect" in capsys.readouterr().out
    fresh = "d" * 40
    monkeypatch.setattr(F, "head", lambda d: fresh)
    assert F.approval_problems(F.load("j"))  # old review is stale
    for lens in ("code", "security", "xmodel"):
        review(repair_job.parent, 5, lens, "PASS", head=fresh)
    (repair_job / "decision.md").write_text(f"APPROVE\nHEAD: {fresh}\n")
    assert F.approval_problems(F.load("j")) == []
    F.STORE.docs["j"]["lenses_round"]["5"] = ["code", "security"]
    assert any("fresh cross-model review" in p for p in F.approval_problems(F.load("j")))


def test_authorized_repair_commit_refuses_files_outside_the_approved_spec(repair_job, tmp_path, monkeypatch, capsys):
    grant_repair(monkeypatch, capsys)
    confirmed_review(repair_job, monkeypatch, capsys, 4, H, "skills/factory.md:10 [P1] Fix retry")
    cap_repair(4, capsys)
    assert call(F.cmd_set, "j", ["phase=build", "round=5"]) == 0
    capsys.readouterr()
    wt = git_repo(tmp_path)
    monkeypatch.setattr(F, "job_worktree", lambda d: wt)
    monkeypatch.setattr(F, "staged_secrets", lambda *a, **kw: False)
    (wt / "README").write_text("Outside the repair scope\n")
    assert call(F.cmd_commit, "j", ["-m", "fix: repair retry"]) == 1
    assert "outside the approved Files list" in capsys.readouterr().out
    assert sh("git", "log", "-1", "--format=%s", cwd=wt) == "base"
    sh("git", "restore", "README", cwd=wt)
    (wt / "skills").mkdir()
    (wt / "skills" / "factory.md").write_text("Scoped repair\n")
    assert call(F.cmd_commit, "j", ["-m", "fix: repair retry"]) == 0


def test_repair_scope_lists_both_sides_of_a_rename(jobs, tmp_path, monkeypatch):
    wt = git_repo(tmp_path)
    base = sh("git", "rev-parse", "HEAD", cwd=wt)
    (wt / "skills").mkdir()
    sh("git", "mv", "README", "skills/factory.md", cwd=wt)
    sh("git", "commit", "-qm", "Move file", cwd=wt)
    d = make_job(jobs, "j", worktree=str(wt), base_sha=base)
    monkeypatch.setattr(F, "job_worktree", lambda d: wt)
    assert set(F.changed_files(d, include_rename_sources=True)) == {"README", "skills/factory.md"}


def test_push_gate_carries_recorded_dissent_only_on_needs_decision(jobs, monkeypatch, capsys):
    dissent_job(jobs, monkeypatch, f"ESCALATE\nKIND: POLICY\nHEAD: {H}\n")
    assert any("xmodel review is not PASS" in p for p in F.approval_problems(F.load("j")))
    assert call(F.cmd_cap, "j", "3") == 0
    F.STORE.docs["j"]["phase"] = "approve"
    d = F.load("j")
    assert F.approval_problems(d) == []
    (jobs / "j" / "decision.md").write_text(f"APPROVE\nHEAD: {H}\n")  # no owner answer yet
    assert any("xmodel review is not PASS" in p for p in F.approval_problems(d))
    (jobs / "j" / "decision.md").write_text(f"ESCALATE\nKIND: DEFECT\nHEAD: {H}\n")
    assert any("xmodel review is not PASS" in p for p in F.approval_problems(d))
    (jobs / "j" / "decision.md").write_text(f"APPROVE\nHEAD: {H}\n")
    # B3: a session's reopen after the dissent is no owner answer.
    d["reopens"] = [{"from": "pr-open", "to": "approve", "at": "2999-01-01T00:00:00"}]
    assert any("xmodel review is not PASS" in p for p in F.approval_problems(d))
    d["xmodel_dissent"]["3"]["asked"] = ASKED
    d["answered"] = {"at": BEFORE}  # an answer to an earlier question
    assert any("xmodel review is not PASS" in p for p in F.approval_problems(d))
    d["answered"] = {"at": AFTER}
    assert F.approval_problems(d) == []
    d["xmodel_dissent"]["3"]["head"] = "d" * 40  # recorded for another head
    assert any("xmodel review is not PASS" in p for p in F.approval_problems(d))


def test_evidence_takes_dissent_only_after_owner_answer_and_approve(jobs, monkeypatch, capsys):
    dissent_job(jobs, monkeypatch, f"ESCALATE\nKIND: POLICY\nHEAD: {H}\n")
    assert call(F.cmd_cap, "j", "3") == 0
    d = F.load("j")
    d.update(phase="pr-open", pr=7, pr_review=H)
    F.save(d)
    monkeypatch.setattr(F, "gh", lambda *a, **k: subprocess.CompletedProcess(
        a, 0, json.dumps({"headRefOid": H, "headRefName": "factory/j", "files": []}), ""))
    monkeypatch.setattr(F, "ci_check", lambda *a: None)
    capsys.readouterr()
    assert call(F.cmd_evidence, "7") == 1  # ESCALATE: the owner has not answered
    assert "decision is ESCALATE" in capsys.readouterr().out
    (jobs / "j" / "decision.md").write_text(f"APPROVE\nHEAD: {H}\n")
    d = F.load("j")
    d["reopens"] = [{"from": "pr-open", "to": "approve", "at": "2999-01-01T00:00:00"}]
    F.save(d)
    assert call(F.cmd_evidence, "7") == 1  # APPROVE after a reopen but no owner answer
    assert "xmodel review does not PASS" in capsys.readouterr().out
    F.STORE.docs["j"]["xmodel_dissent"]["3"]["asked"] = ASKED
    F.STORE.docs["j"]["answered"] = {"at": AFTER}
    capsys.readouterr()
    assert call(F.cmd_evidence, "7") == 0, capsys.readouterr().out


def provisional_job(jobs, monkeypatch, decision, **kw):
    make_job(jobs, "j", phase="approve", round=1, lenses_round={"1": ["code", "security"]}, **kw)
    spec(jobs, P1_TWO)
    F.STORE.docs["j"]["provisional"] = {"rules": ["P1", "P3"], "count": 2, "at": "2026-11-29T10:00:00+00:00",
                                        "spec_sha": F.file_sha(jobs / "j" / "spec.md")}
    monkeypatch.setattr(F, "head", lambda d: H)
    monkeypatch.setattr(F, "changed_files", lambda d: ["backend/a.py"])
    for lens in ("code", "security"):
        review(jobs, 1, lens, "PASS")
    (jobs / "j" / "decision.md").write_text(decision)


def test_push_gate_holds_provisional_decisions_until_the_owner_answers(jobs, monkeypatch):
    # B2: nothing in F held a provisional job from APPROVE to the merge.
    provisional_job(jobs, monkeypatch, f"APPROVE\nHEAD: {H}\n")
    d = F.load("j")
    assert any("provisional decisions" in p for p in F.approval_problems(d))
    (jobs / "j" / "decision.md").write_text(f"ESCALATE\nKIND: POLICY\nHEAD: {H}\n")
    assert F.approval_problems(d) == []  # the [needs decision] draft PR that asks them
    (jobs / "j" / "decision.md").write_text(f"APPROVE\nHEAD: {H}\n")
    d["answered"] = {"at": AFTER}  # an answer, but the question was never asked
    assert any("provisional decisions" in p for p in F.approval_problems(d))
    d["provisional"]["asked"] = ASKED
    d["answered"] = {"at": BEFORE}
    assert any("provisional decisions" in p for p in F.approval_problems(d))
    d["answered"] = {"at": AFTER}
    assert F.approval_problems(d) == []
    spec(jobs, P1_TWO.replace("unused six", "unused five"))
    assert any("spec.md changed" in p for p in F.approval_problems(d))


def test_evidence_holds_provisional_decisions_until_the_owner_answers(jobs, monkeypatch, capsys):
    provisional_job(jobs, monkeypatch, f"APPROVE\nHEAD: {H}\n", pr=7, pr_review=H)
    d = F.load("j")
    d["phase"] = "pr-open"
    F.save(d)
    monkeypatch.setattr(F, "gh", lambda *a, **k: subprocess.CompletedProcess(
        a, 0, json.dumps({"headRefOid": H, "headRefName": "factory/j", "files": []}), ""))
    monkeypatch.setattr(F, "ci_check", lambda *a: None)
    capsys.readouterr()
    assert call(F.cmd_evidence, "7") == 1
    assert "provisional decisions" in capsys.readouterr().out
    F.STORE.docs["j"]["provisional"]["asked"] = ASKED
    F.STORE.docs["j"]["answered"] = {"at": AFTER}
    assert call(F.cmd_evidence, "7") == 0, capsys.readouterr().out
    # Another Mac, without the job's spec.md: the spec check stands aside.
    (jobs / "j" / "spec.md").unlink()
    assert call(F.cmd_evidence, "7") == 0, capsys.readouterr().out


def test_push_records_when_the_delegated_questions_were_asked(jobs, monkeypatch):
    provisional_job(jobs, monkeypatch, f"ESCALATE\nKIND: POLICY\nHEAD: {H}\n\n## For the human\nx\n")
    F.STORE.docs["j"]["xmodel_dissent"] = {"1": {"head": H, "at": "2026-11-29T10:00:00+00:00"}}
    monkeypatch.setattr(F, "remote_head", lambda d: d.get("pushed_head"))  # GitHub has what was pushed
    monkeypatch.setattr(F, "cmd_preflight", lambda job, **k: None)
    monkeypatch.setattr(F.subprocess, "run", lambda *a, **k: subprocess.CompletedProcess(a, 0, "", ""))
    F.STORE.docs["j"]["lenses_round"]["1"] = ["code", "security"]
    assert call(F.cmd_push, "j") == 0
    d = F.load("j")
    asked = d["provisional"]["asked"]
    assert F.epoch(asked) and d["xmodel_dissent"]["1"]["asked"] == asked
    F.STORE.docs["j"]["phase"] = "approve"
    assert call(F.cmd_push, "j") == 0  # a rework of the draft PR keeps the first ask
    assert F.load("j")["provisional"]["asked"] == asked


def test_answers_records_the_latest_owner_answer_for_a_parked_job(jobs, monkeypatch, capsys):
    answers_job(jobs, monkeypatch, [gh_comment("Owner: (a) for both.", "2026-11-24T12:00:00Z")],
                [{"body": "Owner: yes", "createdAt": "2026-11-24T11:30:00.000Z", "user": LINEAR_ME},
                 {"body": "Factory: still waiting", "createdAt": "2026-11-24T13:00:00.000Z"}])
    assert call(F.cmd_answers, "j") == 0
    rec = F.load("j")["answered"]
    assert rec["at"] == "2026-11-24T12:00:00Z" and rec["count"] == 2
    assert rec["sha"] == F.file_sha(jobs / "j" / "answers.md")
    rev = F.load("j")["rev"]
    assert call(F.cmd_answers, "j") == 0  # nothing new: no write
    assert F.load("j")["rev"] == rev


@pytest.mark.parametrize("delegated,code", [({}, 0),
                                             ({"provisional": {"rules": ["P1"]}}, 5)])
def test_answers_fails_loudly_when_a_gate_needs_the_record(jobs, monkeypatch, capsys,
                                                           delegated, code):
    # Fable re-review: a swallowed failure was followed by reopen, after which
    # the record could never be written.
    answers_job(jobs, monkeypatch, [gh_comment("Owner: (a).", "2026-11-24T12:00:00Z")], [],
                **delegated)
    monkeypatch.setattr(F, "save", lambda d: F.die("a concurrent write won", 5))
    assert call(F.cmd_answers, "j") == code
    assert (jobs / "j" / "answers.md").exists()


def test_answers_leaves_an_active_job_alone(jobs, monkeypatch, capsys):
    answers_job(jobs, monkeypatch, [gh_comment("Owner: (a).", "2026-11-24T12:00:00Z")], [],
                phase="build")
    assert call(F.cmd_answers, "j") == 0
    assert "answered" not in F.load("j")


def test_reopen_gives_one_owner_answer_round_past_the_cap(jobs, monkeypatch, tmp_path):
    note = tmp_path / "answers.md"
    note.write_text("## The factory asked\nx\n\n## The owner answered\nBuild option (b).\n")
    ci = tmp_path / "ci.md"
    ci.write_text("CI failed: test_a\n")
    sha = F.file_sha(note)
    monkeypatch.setattr(F, "sync_worktree", lambda d: None)
    asks = f"ESCALATE\nKIND: POLICY\nHEAD: {H}\n\n## For the human\nx\n"

    def reopen(jid, n=note):
        return call(F.cmd_reopen, jid, ["--to", "build", "--note", str(n)])

    def needs_decision(jid, **kw):
        make_job(jobs, jid, phase="pr-open", round=3, max_rounds=3, pushed_head=H, **kw)
        (jobs / jid / "decision.md").write_text(asks)

    needs_decision("j", pr=7)
    assert reopen("j") == 1  # plain job
    needs_decision("k", pr=8, provisional={"rules": ["P1"], "count": 1, "asked": ASKED})
    assert reopen("k") == 1  # B5: a rework note alone is no owner answer
    F.STORE.docs["k"]["answered"] = {"at": BEFORE, "sha": sha}
    assert reopen("k") == 1  # an answer to an earlier question
    F.STORE.docs["k"]["answered"] = {"at": AFTER, "sha": sha}
    assert reopen("k", ci) == 1  # re-review: a CI note does not spend the owner's round
    (jobs / "k" / "decision.md").write_text(f"APPROVE\nHEAD: {H}\n")
    assert reopen("k") == 1  # the PR no longer asks
    (jobs / "k" / "decision.md").write_text(asks)
    assert "answer_round" not in F.load("k")
    assert reopen("k") == 0
    d = F.load("k")
    assert d["round"] == 4 and d["max_rounds"] == 4 and d["answer_round"] == 3
    d.update(phase="pr-open", pushed_head="e" * 40)
    F.save(d)
    assert reopen("k") == 1  # once per job
    # The dissent at the cap: only for the head the draft PR asked about.
    needs_decision("m", pr=9, xmodel_dissent={"3": {"head": "e" * 40, "asked": ASKED}},
                   answered={"at": AFTER, "sha": sha})
    assert reopen("m") == 1
    F.STORE.docs["m"]["xmodel_dissent"]["3"]["head"] = H
    assert reopen("m") == 0


def test_a_respec_archives_the_dissent_and_keeps_the_once_per_job_records(jobs, monkeypatch,
                                                                          tmp_path):
    note = tmp_path / "answers.md"
    note.write_text("## The factory asked\nx\n\n## The owner answered\nRewrite the spec.\n")
    monkeypatch.setattr(F, "sync_worktree", lambda d: None)
    make_job(jobs, "j", phase="escalated", kind="POLICY", escalated_stage="build", round=4,
             max_rounds=4, lenses_round={"4": ["code", "xmodel"]}, answer_round=3,
             cap_extended={"round": 3, "from": 3, "findings": [5, 1]},
             xmodel_dissent={"4": {"head": H, "asked": ASKED}})
    assert call(F.cmd_reopen, "j", ["--to", "spec", "--note", str(note)]) == 0
    d = F.load("j")
    # Once per job, as policy.md says: the new spec gets no second extension
    # or owner round, and keeps the rounds the old one was given.
    assert d["round"] == 0 and d["max_rounds"] == 4
    assert d["cap_extended"]["round"] == 3 and d["answer_round"] == 3
    assert "xmodel_dissent" not in d
    assert d["pre_respec"]["1"]["xmodel_dissent"] == {"4": {"head": H, "asked": ASKED}}


# ------------------------------------------------------ standing rules --

def test_standing_rules_are_in_the_policy_and_the_spec_writer_uses_them():
    """policy.md "Standing rules" records the owner's repeated answers; the
    spec writer decides them up front under `## Decisions made`, and the
    approver checks the rule's own text."""
    root = F.BIN.parent
    policy = (root / "policy.md").read_text()
    rules = F.section(policy, "Standing rules: questions the owner has already answered")
    for sr in ("SR1", "SR2", "SR3"):
        assert f"**{sr} " in rules
    assert "never\ncovers a SENSITIVE rule (S1-S3), a P4-P7 decision" in rules
    agents = root.parent / "agents"
    writer = (agents / "factory-spec-writer.md").read_text()
    assert "`SR<n>: <what the job does>`" in writer and "Standing rules" in writer
    approver = (agents / "factory-approver.md").read_text()
    assert "An `SR<n>:` entry never\n  allows a verify `DIFF-FINDING:`" in approver


def test_a_standing_rule_in_decisions_needed_still_asks(jobs, capsys):
    """An SR id is not a delegated rule: cited under `## Decisions needed`
    it asks the owner, as any other id does."""
    make_job(jobs, "j", phase="spec", round=0)
    spec(jobs, "1. **Delete the dead job?** Rule SR1. (a, recommended) delete.")
    call(F.cmd_decisions, "j")
    out = json.loads(capsys.readouterr().out)
    assert out["needed"] and not out.get("provisional")


# ------------------------------------------- convergence and F findings --

def write_review(jobs, rnd, lens, items, verdict="CHANGES", jid="j"):
    folder = jobs / jid / f"round-{rnd}"
    folder.mkdir(exist_ok=True)
    body = "".join(f"{i}. {t}\n" for i, t in enumerate(items, 1)) or "None.\n"
    (folder / f"review-{lens}.md").write_text(
        f"VERDICT: {verdict}\nHEAD: {H}\nBASE: {B}\n\n## Findings\n{body}\n## Notes\n1. not a finding\n")


def test_cap_escalates_when_the_round_is_not_converging(jobs, monkeypatch, capsys):
    """Findings fell, but every one of round 3 is in a file no earlier round
    named: the fixes uncover new defects, so no extra round (GOO-815 ran to
    round 7 that way)."""
    cap_job(jobs, monkeypatch)
    write_review(jobs, 1, "code", ["`a.py:3` x", "`a.py:40` y", "`b.py:1` z"])
    write_review(jobs, 2, "code", ["`b.py:9` z again", "`a.py:7` x again"])
    write_review(jobs, 3, "code", ["`c.py:5` brand new"])
    for r in (1, 2, 3):
        write_review(jobs, r, "security", [], "PASS")
        write_review(jobs, r, "xmodel", [], "PASS")
    assert call(F.cmd_cap, "j", "3") == 1
    out = json.loads(capsys.readouterr().out)
    assert out["action"] == "escalate" and out["why"].startswith("not converging") and "c.py" in out["why"]
    assert F.load("j")["max_rounds"] == 3 and not F.load("j").get("cap_extended")
    # one finding still on a file seen before: converging, the extension stands
    write_review(jobs, 3, "code", ["`c.py:5` brand new", "`b.py:9` z still"])
    write_review(jobs, 2, "code", ["`b.py:9` z again", "`a.py:7` x again", "`a.py:9` w"])
    assert call(F.cmd_cap, "j", "3") == 0
    assert json.loads(capsys.readouterr().out)["action"] == "extend"


def test_findings_is_one_deduplicated_list_marked_new_or_seen(jobs, capsys):
    make_job(jobs, "j", phase="review", round=2)
    write_review(jobs, 1, "code", ["`a.py:3` old bug"])
    write_review(jobs, 2, "code", ["`a.py:10` off by one\n   Fix: use <=", "`b.py:4` leak"])
    write_review(jobs, 2, "xmodel", ["a.py:12 [P1] the same off by one", "no location [P1] vague"])
    write_review(jobs, 2, "security", ["`z.py:1` would count"], verdict="PASS")
    assert call(F.cmd_findings, "j", "2") == 0
    out = capsys.readouterr().out
    lines = out.splitlines()
    assert lines[0] == "FINDINGS: 3 distinct (4 across the lenses); new files: 1"
    assert "1. [code, xmodel; file seen in round 1] a.py:10" in out
    assert "   also (xmodel): a.py:12 [P1] the same off by one" in out
    assert "[code; new] b.py:4" in out and "[xmodel; unplaced] (no path:line)" in out
    assert "Fix: use <=" in out and "z.py" not in out  # a PASS review adds nothing
    assert "findings" in F.RO_COMMANDS and "findings" in F.JOB_COMMANDS
    assert call(F.cmd_findings, "j", "9") == 2


@pytest.mark.parametrize("stage", ["build", "review"])
def test_defect_pause_preserves_unused_grant_for_same_spec(repair_job, monkeypatch, capsys, stage):
    grant_repair(monkeypatch, capsys)
    d = F.load("j")
    d["phase"] = stage
    F.save(d)
    (repair_job / "decision.md").write_text("ESCALATE\nKIND: DEFECT\n\n## For the human\nRetry validation.\n")
    assert call(F.cmd_escalate, "j", "DEFECT") == 0
    parked = F.load("j")
    assert parked["phase"] == "escalated"
    assert F.active_repair_grant(parked) == d["review_rework"]
    note = repair_job / "answers.md"
    note.write_text("The owner removed the label without a reply: try again.\n")
    assert call(F.cmd_reopen, "j", ["--to", "build", "--note", str(note)]) == 0
    rnd = F.load("j")["round"]
    confirmed_review(repair_job, monkeypatch, capsys, rnd, "d" * 40,
                     "skills/factory.md:20 [P1] Confirm the sync",
                     code_finding="skills/factory.md:20 [P1] Confirm the sync")
    assert cap_repair(rnd, capsys)["remaining"] == 1


@pytest.mark.parametrize("case", ["changed spec", "policy", "sensitive", "hold", "exhausted total", "active grant"])
def test_owner_cannot_renew_with_ineligible_evidence(repair_job, monkeypatch, capsys, case):
    grant_repair(monkeypatch, capsys, "2")
    confirmed_review(repair_job, monkeypatch, capsys, 4, H, "skills/factory.md:10 [P1] Confirm retry")
    cap_repair(4, capsys)
    d = F.load("j")
    d.update(phase="escalated", escalated_stage="review", kind="DEFECT")
    if case != "active grant":
        d["review_rework"]["invalidated_at"] = F.stamp()
    if case == "changed spec":
        with (repair_job / "spec.md").open("a") as spec:
            spec.write("\nRevised acceptance criteria.\n")
    if case in ("policy", "sensitive"):
        d["kind"] = case.upper()
    if case == "hold":
        d["hold"] = "owner hold"
    F.save(d)
    before = F.load("j")
    for key in F.CODEX_ENV:
        monkeypatch.delenv(key, raising=False)
    as_owner(monkeypatch)
    monkeypatch.setattr(F, "process_ancestor", lambda commands: None)
    total = "1" if case == "exhausted total" else "4"
    assert call(F.dispatch, ["authorize-rework", "j", total]) == 1
    assert F.load("j") == before


def test_legacy_grant_renewal_preserves_spent_round_and_rejected_head(repair_job, monkeypatch, capsys):
    grant_repair(monkeypatch, capsys, "4")
    confirmed_review(repair_job, monkeypatch, capsys, 4, H, "skills/factory.md:10 [P1] Confirm retry")
    cap_repair(4, capsys)
    d = F.load("j")
    d.update(phase="escalated", escalated_stage="review", kind="DEFECT")
    d["review_rework"]["invalidated_at"] = F.stamp()
    F.save(d)
    assert call(F.dispatch, ["authorize-rework", "j", "4"]) == 1
    grant_repair(monkeypatch, capsys, "4")
    renewed = F.load("j")
    assert renewed["phase"] == "escalated" and "answered" not in renewed
    grant = F.active_repair_grant(renewed)
    assert grant["rounds"] - len(grant["uses"]) == 3
    assert grant["uses"] == d["review_rework"]["uses"]
    assert grant["renewals"][0]["invalidated_at"] == d["review_rework"]["invalidated_at"]
    assert F.repair_head_problem(renewed, H)
