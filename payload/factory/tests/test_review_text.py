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
