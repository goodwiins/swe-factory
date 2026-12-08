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

import re
from pathlib import Path

TREE = Path(__file__).resolve().parent.parent.parent


def flat(text: str) -> str:
    return " ".join(text.split())


def skill(name: str) -> str:
    return (TREE / "skills" / name / "SKILL.md").read_text()


def part(text: str, start: str, end: str) -> str:
    assert text.count(start) == 1, f"{start!r} must occur once, not {text.count(start)} times"
    return flat(text.split(start, 1)[1].split(end, 1)[0])


def sf_file(file: str) -> str:
    """One file of the swe-factory skill (GOO-881: SKILL.md routes; job.md,
    loop.md and reference.md hold the text)."""
    return (TREE / "skills" / "swe-factory" / file).read_text()


def sf_all() -> str:
    """Every file of the swe-factory skill, for text that must appear in none."""
    return "\n".join(sf_file(f) for f in ("SKILL.md", "job.md", "loop.md", "reference.md"))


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
    assert "`gh pr ready N --repo <gh_repo>`" in row   # GOO-885: the profile's repo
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
    sentence = ("Before writing the note, search Linear (`list_issues`, team `<team>`, `query` "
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
    # (GOO-885: read from the profile, never NOUS's `develop`)
    assert ("`git -C <path> merge-tree --write-tree <base> <head>` after `git -C <path> fetch "
            "origin <base branch>`, with `<path>` from `F profile <id>`, `<base>` the job's base "
            "and `<base branch>` that without `origin/`") in s3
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
    # GOO-885: the sync Mac is the profile's `sync_host`, not a name in the text
    assert ("when `~/.claude/factory/bin/factory --read-only host` does not print the profile's "
            "`sync_host`") in sync
    assert "does not print `mini`" not in sync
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
    assert "the profiles' `sync_host`" in host


def test_autonomous_steps_are_a_numbered_and_skip_manual_only_profiles():
    """GOO-869 findings 2 and 6: the autonomous steps are A1..A8, so "step 7"
    always means `## Steps`. GOO-879: a profile's `autonomous: false` (not a
    rule about NOUS) makes it manual-only; the SWE Factory project exclusion
    stays, with the project's id read from the profile (GOO-885)."""
    sf = sf_all()
    auto = sf_file("loop.md").split("## Autonomous mode: `/swe-factory next`", 1)[1].split("**Waiting on the human.**", 1)[0]
    heads = [line.split(".", 1)[0] for line in auto.splitlines() if line[:1] == "A" and ". **" in line[:8]]
    assert heads == ["A1", "A2", "A3", "A4", "A5", "A6", "A7", "A8"]
    assert "**A2b. Room for a job.**" in auto
    assert "\n1. **Resume first.**" not in auto and "\n7. **Resume or start one job**" not in auto
    for old in ("autonomous step 7", "autonomous step 4", "autonomous\nstep 3", "autonomous\n  step 4"):
        assert old not in sf, old
    a3 = flat(auto.split("A3. **Find candidates.**", 1)[1].split("A4. **Windows.**", 1)[0])
    assert ("exclude every issue in the Linear project of a manual-only profile (`\"autonomous\": "
            "false`; today `swe-factory`, project `SWE Factory`), even without a `factory-skip` "
            "label. Match the issue's `projectId` against the profile's `linear.project_id`. When "
            "either ID is unavailable, match the exact `project` name against its `linear.project`."
            ) in a3
    assert "dbb4d8da" not in sf and "Autonomous mode builds NOUS issues only" not in sf
    assert ("The owner starts a manual-only profile's jobs with `/swe-factory <request> --repo NAME`"
            ) in a3
    assert "`F claimable` lists them as taken, and `F init --autonomous` refuses them." in a3
    assert "Every other issue is the default profile's, `nous`, without `--repo`." in a3
    free = flat(auto.split("**A `free` id.**", 1)[1].split("Never add `--parallel`.", 1)[0])
    assert "with `--autonomous --linear GOO-n` before the `--`" in free


def test_escalation_label_and_needs_decision_prefix_are_the_helpers():
    """GOO-869 findings 1 and 4: the model never writes the escalation label
    or the `[needs decision]` prefix; F escalate and pr-create/pr-edit do."""
    sf = sf_all()
    s6 = part(sf_file("job.md"), "### 6. Push and open the draft PR", "### 7. Escalate")
    assert "prefix the title with `[needs decision] `" not in s6
    assert '--title "<title without [needs decision] >"' not in flat(sf)
    assert ("Never write `[needs decision]` yourself: `F pr-create` and `F pr-edit` add that prefix "
            "when decision.md is `ESCALATE` and drop it when it is `APPROVE`.") in s6
    auto = flat(sf_file("loop.md").split("## Autonomous mode: `/swe-factory next`", 1)[1])
    assert "re-add `factory-escalated`" not in auto
    assert "run `F escalate <job> <KIND>` again" in auto


# --- GOO-881 ---------------------------------------------------------------

# Every section heading the one-file skill had, and the file that holds it now.
SF_SECTIONS = {
    "## Inputs": "SKILL.md",
    "## Ground rules": "reference.md", "### 1. Create the job": "reference.md",
    "## Job inventory and health": "reference.md",
    "## Steps": "job.md", "### 2. Spec": "job.md", "### 2b. Owner decisions before building": "job.md",
    "### 3. Build": "job.md", "### 4. Review round N": "job.md",
    "### 4b. Canary: a hidden test of the reviewers": "job.md", "### 5. Approve": "job.md",
    "### 6. Push and open the draft PR": "job.md", "### 7. Escalate": "job.md",
    "#### Owner answers from chat": "job.md", "### Outside reviews": "job.md",
    "### Resuming a job": "job.md",
    "## Autonomous mode: `/swe-factory next`": "loop.md",
}


def test_swe_factory_skill_routes_the_loop_past_the_job_text():
    """GOO-881: `/loop /swe-factory next` loaded the whole skill on every
    pass. SKILL.md now only routes: `next` to loop.md, every other input to
    job.md, both of which name reference.md for what they share. The loop
    pass (SKILL.md and loop.md) carries no job step, the frontmatter keeps
    every trigger, and each old section sits in exactly one file."""
    files = {f: sf_file(f) for f in ("SKILL.md", "job.md", "loop.md", "reference.md")}
    router, loop = files["SKILL.md"], files["loop.md"]
    head = flat(router.split("---", 2)[1])
    assert head.startswith("name: swe-factory description:")
    for trigger in ('"factory"', '"swe factory"', '"/swe-factory <request>"', '"run this through the factory"',
                    '"factory job for GOO-nnn"', '"resume factory job <id>"', '"/swe-factory next"',
                    '"run the factory autonomously"',
                    "Do NOT use for merging PRs (that is /nous-merge-loop) or for the self-improvement tick "
                    "(that is /nous-loop)."):
        assert trigger in head, trigger
    route = part(router, "## Where the rules are", "## The helper")
    to_loop, to_job = route.split("- Every other input", 1)
    assert "`/swe-factory next [--slot K]`" in to_loop and "`~/.claude/skills/swe-factory/loop.md`" in to_loop
    assert "never reads `job.md`" in to_loop
    for form in ("a request", "`--linear GOO-nnn`", "`resume <job-id>` with or without `--unattended`", "`answers`"):
        assert form in to_job, form
    assert "`~/.claude/skills/swe-factory/job.md`" in to_job
    assert "`~/.claude/skills/swe-factory/reference.md` whole" in flat(files["job.md"]).split("## Steps", 1)[0]
    assert "`~/.claude/skills/swe-factory/reference.md` whole" in flat(loop).split("## Autonomous mode", 1)[0]
    # Each section of the old SKILL.md is in one file, the one the map names.
    for heading, home in SF_SECTIONS.items():
        found = [f for f, text in files.items() if f"\n{heading}\n" in text]
        assert found == [home], (heading, found)
    # What a loop pass loads holds no job step and stays a fraction of the skill.
    for heading, home in SF_SECTIONS.items():
        if home in ("job.md", "reference.md"):
            assert f"\n{heading}\n" not in router + loop, heading
    pass_bytes = len((router + loop).encode())
    assert pass_bytes * 3 < sum(len(t.encode()) for t in files.values()), pass_bytes
    # `F` is defined where every run reads it.
    assert "- Helper `~/.claude/factory/bin/factory` (call it `F` below)." in router


# --- GOO-885 ---------------------------------------------------------------

# A command an agent runs: a shell line or an inline span that starts with
# gh, git, cd, the helper (F, factory, ~/.claude/factory/bin/...) or B.
COMMAND = re.compile(r"(?:gh|git|cd|B|F|factory|~/\.claude/factory/bin/\S+)(?:\s|$)")
# What only NOUS has: its GitHub repo, its checkout and its base branch.
NOUS_ONLY = re.compile(r"NOUS-Research-Assistant|RAG_system|\bdevelop\b", re.I)


def commands(text: str) -> list[str]:
    """Every command in a skill or agent text: each line of a fenced block
    (a trailing backslash joins two), and each inline code span outside the
    blocks (across line breaks) that starts like a command."""
    out = []
    for block in re.findall(r"```[a-z]*\n(.*?)```", text, re.S):
        out += [ln.strip() for ln in block.replace("\\\n", " ").splitlines() if COMMAND.match(ln.strip())]
    prose = flat(re.sub(r"```.*?```", " ", text, flags=re.S))
    out += [span.strip() for span in re.findall(r"`([^`]+)`", prose) if COMMAND.match(span.strip())]
    return out


def test_skill_commands_read_the_repo_and_base_from_the_profile():
    """GOO-885: a command in a skill or agent that names NOUS's GitHub repo,
    its checkout or `develop` works for NOUS only. Such commands take the
    profile's values (`<gh_repo>`, `<path>`, `<base>`, from `F profile`)
    instead; NOUS's values may appear as examples in the prose around them."""
    # Every file of a skill, not only SKILL.md: GOO-881 moved the swe-factory
    # skill's commands into job.md, loop.md and reference.md.
    texts = {p.relative_to(TREE).as_posix(): p.read_text()
             for p in sorted((TREE / "skills").glob("*/*.md")) + sorted((TREE / "agents").glob("*.md"))}
    assert len(texts) >= 10 and "skills/nous-merge-loop/SKILL.md" in texts
    assert {"skills/swe-factory/job.md", "skills/swe-factory/loop.md", "skills/swe-factory/reference.md"} <= set(texts)
    found = {name: commands(text) for name, text in texts.items()}
    # The scan sees the commands it guards: the merge loop's gh calls, the
    # review loop's merge-tree and bisect detection, the builder's merge.
    every = [c for cs in found.values() for c in cs]
    for seen in ("gh pr merge N --repo <gh_repo> --squash", "cd <path>",
                 "gh pr view N --repo <gh_repo> --json state,isDraft,mergeable,mergeStateStatus,"
                 "statusCheckRollup,headRefName,title",
                 "git -C <path> merge-tree --write-tree <base> <head>",
                 'gh run list --repo <gh_repo> --branch <base> --workflow "Test Pipeline" --event push '
                 "--limit 30 --json databaseId,status,conclusion,headSha,createdAt",
                 "cd <worktree> && git fetch origin <base branch> && git merge --no-commit --no-ff <base>"):
        assert any(flat(c) == flat(seen) for c in every), seen
    bad = [f"{name}: {c}" for name, cs in found.items() for c in cs if NOUS_ONLY.search(c)]
    assert bad == []
    # And the rule the scan cannot see: no Linear project id in the text.
    uuid = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
    assert [name for name, text in texts.items() if uuid.search(text)] == []


def test_the_command_scan_catches_a_hard_coded_nous_command():
    """The scan above fails on the text this PR replaced."""
    old = ("Read it:\n\n```bash\ngh pr view N --repo goodwiins/NOUS-Research-Assistant \\\n"
           "  --json state\n```\n\nThen `git fetch origin develop` and `cd ~/development/RAG_system`; "
           "the base (`origin/develop` for NOUS) is an example.\n")
    hits = [c for c in commands(old) if NOUS_ONLY.search(c)]
    assert hits == ["gh pr view N --repo goodwiins/NOUS-Research-Assistant    --json state",
                    "git fetch origin develop", "cd ~/development/RAG_system"]
