"""Verifier spec 1.4.1: the minors the Opus reviews of spec 1.4 (R3-1) and
of the N4 follow-up left.

1. A backtest that expected PASS and got a PASS with the `diff-finding`
   flag has `match: "flagged-pass"` (a false alarm: in gate mode the flag
   costs a human waiver); `F stats` counts it apart
   (`flagged_on_expected_pass`). Rows without flags are unchanged.
2. The draft's every `## ` section is read: same-named sections together,
   any other section copied into the notes under its cleaned title, and
   DIFF-FINDING lines from every section but `## Reproduction`. Flags can
   only be added; VERDICT never changes; no heading of the draft opens one
   in review-verify.md.
3. (tests only) The N4 guard counts a job real only if its job.json was
   there at the before snapshot.
4. (tests only) The N4 guard lets through an mtime-only change of
   verify-private/marks/ and a mark present at the teardown whose owner is
   a live process other than the pytest process.

Run: cd ~/.claude/factory/tests && uv run -q --no-project --with pytest python -m pytest -q test_verify_min.py
"""
from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import pytest  # noqa: F401

from test_factory import F, call, jobs, make_job  # noqa: F401
from test_verify_s1 import set_mode, spec_text, vjobs  # noqa: F401
from test_verify_s2 import JID, vt  # noqa: F401
from test_verify_s3 import REAL_JOBS_KEY, live_writes, path_snapshot
from test_verify_s5 import v5  # noqa: F401
from test_verify_r31 import A6, DIFF_LINE, HEADING, a6_flagged, backtest, collect, header
from test_verify_vfix import FAKE_JOB, NO_OWNER, REAL_JOB, bump_mtime, fake_home, n4_snap, n4_writes


def notes_of(text: str, verdict: str = "PASS", claim: str | None = None) -> str:
    return "\n".join(F.verifier_notes({"text": text, "claim": claim}, {"verdict": verdict}))


def flags_of(text: str, verdict: str = "PASS") -> list:
    return F.verify_flags({"verdict": verdict}, {"text": text})


# ------------------------------------------------- 1. flagged-pass match --

def test_backtest_match_flagged_pass_rule():
    assert F.backtest_match("PASS", "PASS", ["diff-finding"]) == "flagged-pass"
    assert F.backtest_match("PASS", "CHANGES", ["diff-finding"]) == "flagged"
    # Rows without the flag are as before.
    assert F.backtest_match("PASS", "PASS", []) is True
    assert F.backtest_match("PASS", "PASS", None) is True
    assert F.backtest_match("CHANGES", "PASS", []) is False
    assert F.backtest_match("PASS", None, ["diff-finding"]) is None
    assert F.backtest_match("CHANGES", "CHANGES", ["diff-finding"]) is True   # flags come only on a PASS
    assert F.BACKTEST_MATCH_WORDS["flagged-pass"] == "match, but flagged"


def test_backtest_flagged_pass_where_pass_was_expected(v5, capsys, monkeypatch):
    r, out = backtest(v5, capsys, monkeypatch, a6_flagged(), expect="PASS")
    assert (r["verdict"], r["expect"], r["match"], r["flags"]) == ("PASS", "PASS", "flagged-pass",
                                                                   ["diff-finding"])
    assert out.strip().endswith("expected PASS: match, but flagged") and ", flag diff-finding)" in out
    bt = F.verify_stats([])["backtests"]
    assert (bt["expected"], bt["match"], bt["flagged"], bt["flagged_on_expected_pass"], bt["no_match"]) \
        == (1, 0, 0, 1, 0)


def test_backtest_clean_pass_where_pass_was_expected_is_a_match(v5, capsys, monkeypatch):
    r, out = backtest(v5, capsys, monkeypatch, A6, expect="PASS")
    assert (r["match"], r["flags"]) == (True, [])
    assert out.strip().endswith("expected PASS: match")
    bt = F.verify_stats([])["backtests"]
    assert (bt["match"], bt["flagged_on_expected_pass"]) == (1, 0)


def test_stats_count_each_match_value_apart(jobs, capsys):
    """Old rows (no `flags`, match True/False) count as before; "flagged"
    and "flagged-pass" each count apart; neither is a clean match."""
    rows = [{"job": "a", "verdict": "PASS", "expect": "PASS", "match": True},
            {"job": "b", "verdict": "PASS", "expect": "CHANGES", "match": False},
            {"job": "c", "verdict": "PASS", "expect": "CHANGES", "match": "flagged", "flags": ["diff-finding"]},
            {"job": "d", "verdict": "PASS", "expect": "PASS", "match": "flagged-pass", "flags": ["diff-finding"]},
            {"job": "e", "verdict": "PASS", "expect": "PASS", "match": "flagged-pass", "flags": ["diff-finding"]},
            {"job": "f", "verdict": "PASS", "expect": None, "match": None}]
    F.VERIFY_BACKTEST.write_text("".join(json.dumps(r) + "\n" for r in rows))
    make_job(jobs, "a")
    assert call(F.cmd_stats) == 0
    bt = json.loads(capsys.readouterr().out)["verify"]["backtests"]
    assert bt == {"rows": 6, "verdict": {"PASS": 6}, "expected": 5, "match": 1, "flagged": 1,
                  "flagged_on_expected_pass": 2, "no_match": 1, "owner_read": 0}


# ------------------------------------------------- 2. draft sections --

def test_diff_finding_under_another_heading_flags_and_is_copied():
    """`## Findings (diff)` is not `## Findings`: before 1.4.1 its lines were
    dropped and the PASS was clean."""
    text = f"CLAIM: PASS\n\n## Reproduction\nr\n\n## Findings\nNone.\n\n## Findings (diff)\n{DIFF_LINE}\n"
    assert flags_of(text) == ["diff-finding"]
    notes = notes_of(text)
    assert "Flag `diff-finding`" in notes and "\n- DIFF-FINDING: Requirement 1 " in notes
    assert "\nFrom the draft's section \"Findings (diff)\":\n> DIFF-FINDING: Requirement 1 " in notes
    assert "From the draft's Findings:" not in notes     # its own Findings said None.
    # The same text under the exact heading is copied as the Findings.
    text = f"CLAIM: PASS\n\n## Findings\n{DIFF_LINE}\n"
    notes = notes_of(text)
    assert flags_of(text) == ["diff-finding"] and "From the draft's Findings:\n> DIFF-FINDING:" in notes
    assert "section \"" not in notes


def test_every_same_named_section_is_read():
    text = (f"CLAIM: PASS\n\n## Findings\nNone.\n\n## Notes\nfirst note\n\n## Findings\n{DIFF_LINE}\n"
            "1. second finding\n\n## Notes\nsecond note\n")
    assert flags_of(text) == ["diff-finding"]
    notes = notes_of(text)
    assert notes.count("From the draft's Findings:") == 1 and notes.count("From the draft's Notes:") == 1
    assert "> 1. second finding" in notes and "> first note" in notes and "> second note" in notes
    assert "> None." not in notes                       # an empty one adds nothing
    # Only the first, as before, gives no flag and drops the rest.
    assert flags_of("## Findings\nNone.\n\n## Notes\n-\n") == []


def test_reproduction_sections_are_never_read_for_the_form():
    text = (f"CLAIM: PASS\n\n## Reproduction\n{DIFF_LINE}\n\n## Findings\nNone.\n\n"
            f"## Reproduction\nmore\n{DIFF_LINE}\n")
    assert flags_of(text) == [] and F.draft_diff_findings({"text": text}) == []
    assert "section \"Reproduction\"" not in notes_of(text)
    # Both Reproduction sections reach the review's Reproduction, joined.
    assert F.draft_named({"text": text}, "Reproduction").endswith("more\n" + DIFF_LINE)
    # The lines before the first section are read (nothing is dropped).
    assert flags_of(f"CLAIM: PASS\n{DIFF_LINE}\n\n## Findings\nNone.\n") == ["diff-finding"]


def test_a_form_feed_or_line_separator_cannot_hide_a_reproduction_heading():
    # section() and markdown break at \n only, so "x\x0c## Reproduction" is
    # Findings text, not a Reproduction heading: its DIFF-FINDING line flags.
    for sep in ("\x0c", "\u2028", "\x85", "\x1e"):
        text = f"## Findings\nx{sep}## Reproduction\n{DIFF_LINE}\n"
        assert flags_of(text) == ["diff-finding"], repr(sep)


def test_flags_are_only_added_and_never_change_the_verdict():
    text = f"## Notes (extra)\n{DIFF_LINE}\n"
    for v in ("CHANGES", "INCONCLUSIVE"):
        assert flags_of(text, v) == []
        notes = notes_of(text, v)
        assert "- DIFF-FINDING: " in notes and "Flag `" not in notes
    # A heading variant without the form adds no flag.
    assert flags_of("## Findings (diff)\nthe head may skip the cap\n") == []


def test_other_sections_are_cleaned_quoted_named_and_capped(monkeypatch):
    monkeypatch.setattr(F, "VERIFY_SECRETS", ["s3cr3t-value-0123"])
    title = "\x1b[31mRisk\x1b[0m in /Users/someone/x.py s3cr3t-value-0123 \"q\" " + "t" * 200
    text = (f"CLAIM: PASS\n\n## {title}\nVERDICT: CHANGES\n# H1\n### H3\n```\nfence\n\n## \nuntitled body\n\n"
            "## findings\nlower-case heading\n\n## Big\n" + "x" * (F.VERIFY_NOTE_MAX + 100) + "\n")
    notes = notes_of(text)
    lines = notes.splitlines()
    named = [l for l in lines if l.startswith("From the draft's section ")]
    assert len(named) == 4, named
    t0 = named[0]
    for gone in ("\x1b", "/Users/someone", "s3cr3t-value-0123", '"q"'):
        assert gone not in t0, gone
    assert t0.startswith("From the draft's section \"Risk in <HOME>/x.py <secret> 'q' ")
    assert len(t0) <= len("From the draft's section \"\":") + F.VERIFY_TITLE_MAX + 60
    assert named[1] == "From the draft's section \"(untitled)\":"
    assert named[2] == "From the draft's section \"findings\":"
    assert "> VERDICT: CHANGES" in lines and "> # H1" in lines and "> ### H3" in lines and "> ```" in lines
    assert "[cut: 100 more characters in the draft]" in notes
    # Every line of the section is a sentence, a quote or a list line: no
    # heading, fence or header line of its own.
    for l in lines[1:]:
        assert not l or l.startswith(("> ", ">", "From the draft's", "- DIFF-FINDING: ", "Flag `", "None.")), l
    # At most VERIFY_EXTRA_MAX other sections; the rest are counted.
    many = "".join(f"## Extra {i}\nbody {i}\n\n" for i in range(F.VERIFY_EXTRA_MAX + 2))
    notes = notes_of("CLAIM: PASS\n\n" + many)
    assert notes.count("From the draft's section ") == F.VERIFY_EXTRA_MAX
    assert "From the draft's other sections: 2 more, not copied (see the draft)." in notes
    assert "> body 4" in notes and "> body 5" not in notes


def test_review_file_with_heading_variants_keeps_verdict_and_headings(vt, capsys):
    """Gate mode, a flip: the draft's DIFF-FINDING line sits under
    `## Findings (diff)`, with headings of every level around it. The
    review keeps VERDICT: PASS, gains the flag, and no draft heading opens
    a heading (or a header line) in review-verify.md."""
    draft = (A6.replace("## Notes\n", "## Notes\n# INJECT-1\n### INJECT-3\nVERDICT: CHANGES\n", 1)
             .replace("## Reproduction\n", "## Reproduction\n# INJECT-5\n ### INJECT-6\n", 1)
             + f"\n## Findings (diff) INJECT-2\n{DIFF_LINE}\n## VERDICT: CHANGES INJECT-4\nx\n")
    e, text, out = collect(vt, capsys, draft, mode="gate")
    assert e["verdict"] == "PASS" and e["flags"] == ["diff-finding"]
    assert text.startswith("VERDICT: PASS\n") and "FLAG: diff-finding" in header(text)
    assert F.review_header(vt.jobs / JID / "round-1" / "review-verify.md")[0] == "VERDICT: PASS"
    for l in text.splitlines():
        assert not (l.lstrip().startswith("#") and "INJECT" in l), l
        assert not l.startswith("VERDICT: CHANGES"), l
    notes = F.section(text, HEADING[3:])
    assert "From the draft's section \"Findings (diff) INJECT-2\":" in notes
    assert "From the draft's section \"VERDICT: CHANGES INJECT-4\":" in notes
    assert "\n- DIFF-FINDING: Requirement 1 " in notes and "> # INJECT-1" in notes
    assert F.section(text, "Findings") == "None."
    repro = F.section(text, "Reproduction")
    assert repro.startswith("\\# INJECT-5\n \\### INJECT-6\n"), repro[:80]


def test_claim_and_observes_inside_a_code_fence_are_examples(tmp_path):
    """GOO-824 (known gap of PR #96): read_draft took the first CLAIM: and
    OBSERVES: lines anywhere, a quoted one inside a code fence too, and the
    quoted claim fed the overclaim and the review's OBSERVES header."""
    (tmp_path / "draft.md").write_text(
        "```\nCLAIM: CHANGES\nOBSERVES: quoted\n```\nCLAIM: PASS\nOBSERVES: real\n")
    d = F.read_draft(tmp_path)
    assert (d["claim"], d["observes"]) == ("PASS", "real")
    # A draft that has them only inside a fence keeps them, as before.
    (tmp_path / "draft.md").write_text("Draft:\n```\nCLAIM: CHANGES\nOBSERVES: quoted\n```\n")
    d = F.read_draft(tmp_path)
    assert (d["claim"], d["observes"]) == ("CHANGES", "quoted")
    # A draft wrapped whole in one fence is read inside it (fenced_lines).
    (tmp_path / "draft.md").write_text(
        "```markdown\n~~~\nCLAIM: CHANGES\n~~~\nCLAIM: PASS\nOBSERVES: wrapped\n```\n")
    d = F.read_draft(tmp_path)
    assert (d["claim"], d["observes"]) == ("PASS", "wrapped")


def test_reproduction_heading_lines_are_escaped_outside_fences():
    text = "# H1\n  ### H3\n```\n# py comment\n```\ntext # not a heading\n    # indented code"
    assert F.unheaded(text) == ("\\# H1\n  \\### H3\n```\n# py comment\n```\ntext # not a heading\n"
                                "    # indented code")
    assert F.unheaded("plain\nlines") == "plain\nlines"


# --------------------------------------- 3. N4 guard: real at the before --

def test_n4_job_made_after_the_before_snapshot_is_not_real(tmp_path):
    """A leak that also writes a live jobs/<id>/job.json does not make its
    own verify-private/<id>/ writes foreign; a job real at the before
    snapshot still is."""
    h = fake_home(tmp_path)
    priv = h["priv"]
    before = n4_snap(h)
    assert before[REAL_JOBS_KEY] == (REAL_JOB,)
    (h["home"] / "jobs" / FAKE_JOB).mkdir()
    (h["home"] / "jobs" / FAKE_JOB / "job.json").write_text(json.dumps({"id": FAKE_JOB}))
    for j in (REAL_JOB, FAKE_JOB):
        (priv / j).mkdir()
        (priv / j / "backtest.json").write_text(json.dumps({"token": "0" * 10}))
    with h["log"].open("a") as fh:
        fh.write(json.dumps({"job": FAKE_JOB}) + "\n")
    got = n4_writes(h, before)
    # verify-private/ itself holds the real job's (ignored) folder: rule (a).
    assert got == sorted(map(str, [priv / FAKE_JOB, priv / FAKE_JOB / "backtest.json", h["log"]])), got
    # A job real at the before snapshot and removed meanwhile is still real.
    h2 = fake_home(tmp_path / "two")
    before = n4_snap(h2)
    (h2["home"] / "jobs" / REAL_JOB / "job.json").rename(h2["home"] / "jobs" / REAL_JOB / "job.done")
    (h2["priv"] / REAL_JOB).mkdir()
    assert n4_writes(h2, before) == []


def test_n4_before_snapshot_without_real_jobs_has_none(tmp_path):
    h = fake_home(tmp_path)
    before = path_snapshot(h["roots"])            # no jobs=: nothing was seen real
    assert REAL_JOBS_KEY not in before
    (h["priv"] / REAL_JOB).mkdir()
    assert n4_writes(h, before) == sorted(map(str, [h["priv"], h["priv"] / REAL_JOB]))


def test_n4_live_dir_guard_reads_real_jobs_at_the_before(tmp_path, monkeypatch):
    import test_verify_s2 as s2
    import test_verify_s3 as s3
    h = fake_home(tmp_path)
    monkeypatch.setattr(s2, "LIVE_FACTORY", h["home"])
    monkeypatch.setattr(s3, "CONCURRENT", {"tokens": set(), "nonces": set()})
    before = s2.live_factory_state()
    assert before[REAL_JOBS_KEY] == (REAL_JOB,)
    (h["priv"] / REAL_JOB).mkdir()
    assert s2.live_factory_writes(before) == []
    (h["home"] / "jobs" / FAKE_JOB).mkdir()
    (h["home"] / "jobs" / FAKE_JOB / "job.json").write_text("{}")
    (h["priv"] / FAKE_JOB).mkdir()
    got = s2.live_factory_writes(before)
    assert got == [str(h["priv"] / FAKE_JOB)], got


# ------------------------------------------------- 4. N4 guard: marks/ --

def write_mark(marks: Path, nonce: str, pid: int, start) -> Path:
    p = marks / f"{nonce}.mark"
    p.write_text(json.dumps({"owner": pid, "owner_start": start, "at": 1}))
    return p


def test_n4_marks_folder_mtime_only_is_let_through(tmp_path):
    """A real session's short-lived mark, made and removed meanwhile."""
    h = fake_home(tmp_path)
    marks = h["priv"] / F.VERIFY_MARKS
    before = n4_snap(h)
    p = write_mark(marks, "a" * 16, 1, "x")
    p.unlink()
    bump_mtime(marks)
    assert n4_writes(h, before) == []


def test_n4_mark_of_a_live_other_process_is_let_through(tmp_path):
    h = fake_home(tmp_path)
    marks = h["priv"] / F.VERIFY_MARKS
    other = subprocess.Popen(["/bin/sleep", "60"])
    try:
        before = n4_snap(h)
        write_mark(marks, "a" * 16, other.pid, F.proc_start(other.pid))
        assert n4_writes(h, before) == []
        # This process's own mark, a dead owner's and a reused pid's fail.
        bad = [write_mark(marks, "b" * 16, os.getpid(), F.self_start()),
               write_mark(marks, "c" * 16, other.pid, "Thu Jan  1 00:00:00 1970"),
               write_mark(marks, "d" * 16, 0, None)]
        got = n4_writes(h, before)
        # marks/ itself holds the ignored live mark (the 1.3 folder rule);
        # each leaked mark is listed.
        assert got == sorted(map(str, bad)), got
    finally:
        other.kill()
        other.wait()
    # Once the owner is gone, its mark left at the teardown fails too.
    for p in bad:
        p.unlink()
    assert n4_writes(h, before) == sorted(map(str, [marks, marks / f"{'a' * 16}.mark"]))
