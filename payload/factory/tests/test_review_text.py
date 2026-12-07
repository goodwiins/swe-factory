"""The text of the merge-loop and review-loop skills: the rules an audit found
missing or wrong (a draft factory PR never reads CLEAN, factory-mode pacing,
every profile's PRs, a failed check that belongs to the base, home-Mac
screenshots, profile-generic git and gh commands).

The two helpers are copies of test_parallel_text's `skill` and `part`: that
module skips itself when the helper has no parallel layer, which would skip
these tests too. The tree is the staged one (run-tests.sh), which mirrors
~/.claude, or a repo checkout's payload/: both hold skills/ beside factory/.

Run: cd ~/.claude/factory/tests && uv run -q --no-project --with pytest python -m pytest -q
"""
from __future__ import annotations

from pathlib import Path

TREE = Path(__file__).resolve().parent.parent.parent


def flat(text: str) -> str:
    return " ".join(text.split())


def skill(name: str) -> str:
    return (TREE / "skills" / name / "SKILL.md").read_text()


def part(text: str, start: str, end: str) -> str:
    assert text.count(start) == 1, f"{start!r} must occur once, not {text.count(start)} times"
    return flat(text.split(start, 1)[1].split(end, 1)[0])


# --- nous-merge-loop -------------------------------------------------------

def test_merge_loop_classifies_a_draft_before_merging():
    """Every factory PR is a draft, and GitHub reports a draft's
    mergeStateStatus as DRAFT, never CLEAN: the table needs a row that marks it
    ready, and the merge row must name a non-draft."""
    ml = skill("nous-merge-loop")
    assert "isDraft" in part(ml, "gh pr view N --repo", "Classify:")
    table = part(ml, "| Condition | Action |", "**Check-run quirk:**")
    ready = table.index("| `isDraft == true`")
    merge = table.index("| `isDraft == false` + ")
    assert ready < merge
    row = table[ready:merge]
    assert "`isDraft == true`" in row
    assert "`mergeable == MERGEABLE`" in row and "`F evidence` OK" in row
    assert "`gh pr ready N --repo goodwiins/NOUS-Research-Assistant`" in row
    assert "reads `mergeStateStatus` DRAFT until then" in row
    assert "`mergeStateStatus == CLEAN`" in table[merge:].split("| `mergeable == CONFLICTING`", 1)[0]


def test_merge_loop_factory_mode_covers_every_profile_and_paces_itself():
    ml = skill("nous-merge-loop")
    factory = part(ml, "## Factory mode", "## Ground rules")
    assert "re-listed at every tick for each profile in `F profile --list`" in factory
    assert "`gh pr list --repo <gh_repo> --state open --json number,headRefName,title`" in factory
    assert "on `goodwiins/NOUS-Research-Assistant` whose head branch" not in factory
    assert ("**Pacing (factory mode).** Pass `/nous-merge-loop factory` back verbatim, never a "
            "carried-state prompt. Wake in 300 seconds while a factory PR waits on running checks, "
            "else 1800. Step 4 and Termination do not apply: factory mode never cancels its loop."
            ) in factory
    assert factory.endswith("never cancels its loop.")


def test_merge_loop_step_4_and_termination_are_not_factory_mode():
    ml = skill("nous-merge-loop")
    assert "\n### 4. Waiting between ticks (not factory mode)\n" in ml
    assert "\n## Termination (not factory mode)\n" in ml
    assert "\n## Termination\n" not in ml


def test_merge_loop_ci_refresh_exits_4_and_6():
    ml = skill("nous-merge-loop")
    refresh = part(ml, "- `EVIDENCE: NONE <reason>` (exit 1)", "- `EVIDENCE: NONE CI running:")
    assert "Exit 4: hold it and try next tick." in refresh
    assert "Exit 5: hold it and try next tick." in refresh
    assert "Exit 6: as for `F evidence` exit 6." in refresh


# --- swe-review ------------------------------------------------------------

def test_review_failed_checks_look_for_an_open_ci_issue_first():
    sr = skill("swe-review")
    s3 = part(sr, "## 3. Open factory PRs: rework", "## 4. Bugs on the base branch")
    step = part(s3, "3. **Failed required checks.**", "The factory loop resumes a reopened job next")
    sentence = ("Before writing the note, search Linear (`list_issues`, team `Goodwiinz`, `query` "
                "`[CI]` plus the failing test or check name, state not Canceled or Done). If an "
                "open `[CI]` issue covers it, the failure is the base's: skip the rework and "
                "comment as in section 4 step 3.")
    assert sentence in step
    assert step.index(sentence) < step.index("Otherwise write `<job folder>/rework-note.md`")
    # the section it points at holds that comment step
    s4 = part(sr, "## 4. Bugs on the base branch", "### Develop red: bisect to the culprit PR")
    assert "3. On each affected PR, comment once with `F --repo <profile> pr-comment" in s4


def test_review_screenshot_paragraphs_act_on_the_home_mac_only():
    sr = skill("swe-review")
    shots = part(sr, "**Screenshots.**", "**Verifier screenshots.**")
    # part() drops the start marker, so each paragraph begins at "For each"
    assert shots.startswith('For each `pr-open` factory job with `"here": true` '
                            'whose final round ran the `ui` lens')
    verifier = part(sr, "**Verifier screenshots.**", "## 7. Report what waits")
    assert verifier.startswith('For each `pr-open` factory job with '
                               '`"here": true` whose `verify_shots` is unset')


def test_review_commands_name_the_jobs_repo_and_path():
    sr = skill("swe-review")
    s3 = part(sr, "## 3. Open factory PRs: rework", "## 4. Bugs on the base branch")
    assert "`gh run view <run-id> --repo <gh_repo of the job> --log-failed`" in s3
    assert "gh run view <run-id> --log-failed" not in flat(sr)
    # the conflict listing runs in the profile's checkout, against its base
    # (test_parallel_text pins the NOUS wording "after `git fetch origin develop`")
    assert ("`git merge-tree --write-tree origin/develop <head>` after `git fetch origin develop`, "
            "both run as `git -C <path from F profile <id>> ...` and, for another profile, with "
            "the job's own base in place of `develop`") in s3
    s5 = part(sr, "## 5. Claude Code review of factory PRs", "## 6. Owner answers and screenshots")
    assert "`git -C <path from F profile <id>> worktree add --detach`" in s5


def test_review_comment_template_tells_findings_from_rounds():
    sr = skill("swe-review")
    s5 = part(sr, "## 5. Claude Code review of factory PRs", "## 6. Owner answers and screenshots")
    assert ("`Code review on <short head>: <k> finding(s); sent back to the factory as rework "
            "round <n>.` (`<k>` is the number of findings, `<n>` the `round` that reopen printed.)"
            ) in s5
    assert "<n> finding(s)" not in s5


# --- GOO-869 ---------------------------------------------------------------

def test_merge_loop_factory_mode_keys_on_evidence_and_templates_the_profile():
    """GOO-869 findings 4 and 5: a `[needs decision]` PR is held through
    `F evidence` (its ESCALATE decision), never through the title, and the
    evidence and merge commands name the PR's own profile and repo."""
    factory = part(skill("nous-merge-loop"), "## Factory mode", "## Ground rules")
    assert "Skip any whose title starts with" not in factory
    assert ("A PR whose job waits on the owner (`F evidence` prints `EVIDENCE: NONE decision is "
            "ESCALATE, needs the human`;") in factory
    assert "Key on `F evidence`, never on the title." in factory
    assert "`~/.claude/factory/bin/factory --repo <profile> evidence <pr-number>`" in factory \
        or "~/.claude/factory/bin/factory --repo <profile> evidence <pr-number>" in factory
    assert "~/.claude/factory/bin/factory evidence <pr-number>" not in factory
    assert "`gh pr merge N --repo <gh_repo> --squash --match-head-commit <that head sha>`" in factory
    assert "gh pr merge N --repo goodwiins/NOUS-Research-Assistant" not in factory
    # the helper's own text for a held escalation is what the skill quotes
    helper = (TREE / "factory" / "bin" / "factory").read_text()
    assert 'EVIDENCE: NONE decision is {first or \'missing\'}, needs the human' in helper


def test_swe_review_gates_on_the_helper_host_and_lists_every_write():
    """GOO-869 findings 3 and 8: the Linear sync asks the helper for the host
    name, and the "only writes" list names the issues, the digest and the git
    writes in the primary checkout."""
    sr = skill("swe-review")
    sync = part(sr, "## 2. Sync Linear with the PR", "## 3. Open factory PRs: rework")
    assert "when `~/.claude/factory/bin/factory --read-only host` does not print `mini`" in sync
    assert "cat ~/.config/nous-factory/host" not in flat(sr)
    writes = flat(sr.split("Its only writes are", 1)[1].split("Every Linear comment it writes", 1)[0])
    for item in ("the `[CI]` Linear issues it files", "`~/.claude/factory/review-digest.md` (section 7)",
                 "`git fetch` in a profile's primary checkout (section 3)",
                 "a throwaway `git worktree add --detach` there for a review (section 5"):
        assert item in writes, item
    s3 = part(sr, "## 3. Open factory PRs: rework", "## 4. Bugs on the base branch")
    assert "On the Linear issue: add the label" not in s3


def test_factory_setup_checks_the_job_session_rule_and_the_host():
    """GOO-869 findings 3 and 7."""
    guide = (TREE / "skills" / "factory-setup" / "SKILL.md").read_text()
    allow = flat(guide.split("**Allow rules**", 1)[1].split("\n- **", 1)[0])
    assert "`Bash(~/.claude/factory/bin/factory-job-session:*)`" in allow
    host = flat(guide.split("**Host name**", 1)[1].split("\n- **", 1)[0])
    assert "`~/.claude/factory/bin/factory --read-only host`" in host
    assert "must print `mini`" in host and "`~/.config/nous-factory/host`" in host


def test_autonomous_steps_are_a_numbered_and_build_nous_only():
    """GOO-869 findings 2 and 6: the autonomous steps are A1..A8, so "step 7"
    always means `## Steps`; non-NOUS profiles are manual-only (the SWE
    Factory project exclusion stays)."""
    sf = skill("swe-factory")
    auto = sf.split("## Autonomous mode: `/swe-factory next`", 1)[1].split("**Waiting on the human.**", 1)[0]
    heads = [line.split(".", 1)[0] for line in auto.splitlines() if line[:1] == "A" and ". **" in line[:8]]
    assert heads == ["A1", "A2", "A3", "A4", "A5", "A6", "A7", "A8"]
    assert "**A2b. Room for a job.**" in auto
    assert "\n1. **Resume first.**" not in auto and "\n7. **Resume or start one job**" not in auto
    for old in ("autonomous step 7", "autonomous step 4", "autonomous\nstep 3", "autonomous\n  step 4"):
        assert old not in sf, old
    a3 = flat(auto.split("A3. **Find candidates.**", 1)[1].split("A4. **Windows.**", 1)[0])
    assert "exclude every issue in the `SWE Factory` project (`P-GOO-4`)" in a3
    assert "`dbb4d8da-28a9-4d01-9371-d1308ae15f44`" in a3
    assert ("Autonomous mode builds NOUS issues only. The other profiles (`F profile --list`) are "
            "manual-only: the owner starts their jobs with `/swe-factory <request> --repo NAME`") in a3
    assert "belongs to that profile" not in a3
    assert "--repo NAME claimable" not in flat(auto)


def test_escalation_label_and_needs_decision_prefix_are_the_helpers():
    """GOO-869 findings 1 and 4: the model never writes the escalation label
    or the `[needs decision]` prefix; F escalate and pr-create/pr-edit do."""
    sf = skill("swe-factory")
    s6 = part(sf, "### 6. Push and open the draft PR", "### 7. Escalate")
    assert "prefix the title with `[needs decision] `" not in s6
    assert '--title "<title without [needs decision] >"' not in flat(sf)
    assert ("Never write `[needs decision]` yourself: `F pr-create` and `F pr-edit` add that prefix "
            "when decision.md is `ESCALATE` and drop it when it is `APPROVE`.") in s6
    auto = flat(sf.split("## Autonomous mode: `/swe-factory next`", 1)[1])
    assert "re-add `factory-escalated`" not in auto
    assert "run `F escalate <job> <KIND>` again" in auto
