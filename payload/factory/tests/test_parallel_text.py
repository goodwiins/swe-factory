"""Parallel jobs v1: the text the agents and skills read (PARALLEL-SPEC.md
3.1, 8.5; PARALLEL-PLAN.md steps 3, 5 and 7). Each build step adds the
contract of the text it changes. The files are the staged tree's, which
mirrors ~/.claude (BIN is <tree>/factory/bin).

Run: cd ~/.claude/factory/tests && uv run -q --no-project --with pytest python -m pytest -q
"""
from __future__ import annotations

import json
import subprocess
import sys

import pytest

from test_factory import BIN, F, doc_path, helper_text

if not hasattr(F, "PAR_VERSION"):
    pytest.skip("the helper under test has no parallel layer (FACTORY_BIN names an older one)",
                allow_module_level=True)

TREE = BIN.parent.parent


def flat(text: str) -> str:
    return " ".join(text.split())


def test_spec_writer_text_has_the_files_section_and_rules():
    """Step 3: the template has `## Files` after `## Acceptance criteria` and
    before `## Verification`, with an example the helper parses without a
    problem; the rules of spec 3.1, with the folder entry for Alembic
    (appendix 8)."""
    sw = (TREE / "agents" / "factory-spec-writer.md").read_text()
    tpl = sw.split("## Write spec.md", 1)[1].split("## Rules", 1)[0]
    assert tpl.index("## Acceptance criteria") < tpl.index("## Files") < tpl.index("## Verification")
    entries, sha = F.files_parse(tpl.split("```markdown", 1)[1].rsplit("```", 1)[0])
    assert sha and entries == ["backend/src/api/threads/threads.py", "backend/tests/api/threads/",
                               "backend/alembic/versions/", "backend/openapi.json"]
    paths, problems = F.files_normalize(entries)
    assert problems == [] and not F.files_exclusive(paths)
    rules = flat(sw.split("## Rules", 1)[1].split("### The Verification section", 1)[0])
    for s in ("list what the job changes, not what it reads. Files to read stay in `## Context`.",
              "`backend/openapi.json` and `frontend/src/types/generated/api.d.ts` when an endpoint, "
              "a parameter or a schema changes",
              "`pnpm-lock.yaml` with any `package.json`",
              "the folder entry `backend/alembic/versions/` when a model changes (never a guessed "
              "revision file name",
              "each requirements file it changes, by its full name (`backend/requirements.txt`, "
              "`backend/requirements-test.txt`), when a Python dependency changes; never a pattern",
              "`frontend/quality-baseline.json` when lint warnings will change",
              "No wildcards in `## Files`, and one path per line. A folder entry ends in `/` and is "
              "for new files only.",
              "write the top folders. The job then runs alone."):
        assert s in rules, s


def skill(name: str) -> str:
    return (TREE / "skills" / name / "SKILL.md").read_text()


def part(text: str, start: str, end: str) -> str:
    return flat(text.split(start, 1)[1].split(end, 1)[0])


# GOO-881 split the swe-factory skill: SKILL.md routes and holds the inputs,
# job.md steps 2 to 6, Owner answers from chat, Outside reviews and Resuming a
# job, loop.md the autonomous pass, reference.md what both read (the helper's
# conventions, Ground rules, steps 1 and 7, The owner's answer, Unattended
# differences, the job inventory).
SF_FILES = ("SKILL.md", "job.md", "loop.md", "reference.md")


def sf_file(file: str) -> str:
    return (TREE / "skills" / "swe-factory" / file).read_text()


def sf_all() -> str:
    """Every file of the swe-factory skill: for a rule that holds wherever it
    is written, and for text that must appear in none of them."""
    return "\n".join(sf_file(f) for f in SF_FILES)


def rest(text: str, start: str) -> str:
    """The flattened text after `start` to the end of its file: a file's last section."""
    assert text.count(start) == 1, f"start marker not found once: {start!r}"
    assert "\n## " not in text.split(start, 1)[1], f"{start!r} is not the file's last section"
    return flat(text.split(start, 1)[1])


def test_approved_review_repair_starts_build_before_the_escalation_path():
    sf = sf_file("job.md")
    repair = part(sf, "**Owner-authorized review repair.**", "### 6. Push")
    assert "`F cap <id> <N> --repair`" in repair
    success = repair.split('Exit 0 with `"action": "repair"`', 1)[1].split("Exit 1", 1)[0]
    assert "`<folder>/rework-<N+1>.md`" in success
    assert "`F set <id> phase=build round=<N+1>` and continue at step 3" in success
    assert "Keep the issue In Progress. Skip step 7 (reference.md) and leave `factory-escalated` off." in success
    assert "Run the full review and approval on the new candidate head." in success
    assert 'Exit 1 with `"action": "escalate"` goes to step 7 (reference.md)' in repair
    approver = flat((TREE / "agents" / "factory-approver.md").read_text())
    assert "`REWORK: REVIEW` on line 4, just after `HEAD:`" in approver
    assert "findings are the sole blockers" in approver


def test_skill_text_contract():
    """Step 5 (plan step 5's table): the staged swe-factory skill names
    `F slot`, `F files <id>` with its exit rows, `F claim <job>` in the
    reopen step and before a manual resume, `F wake`, the init exit 1 rule
    and `Never add `--parallel``, and says that mode off reads as today;
    the review skill names waiting jobs under Stale."""
    router, job, loop, ref = (sf_file(f) for f in SF_FILES)
    inputs = rest(router, "## Inputs")
    assert "`/swe-factory next [--slot K]`" in inputs
    assert ("With the mode `off`, or no mode file, `F slot` and `F files` return at once with no effect, "
            "the `F claim` after a reopen takes the lease as any helper call does (exit 4 or 5 as usual; "
            "the job is reopened either way), and every rule reads as the factory ran before parallel "
            "jobs: one job at a time per Mac.") in inputs
    rules = part(ref, "## Ground rules", "## Steps 1 and 7, shared with the loop")
    assert "In parallel mode `on` only `F init`, `F active`, `F claim` and `F wake` take a lease" in rules
    step1 = part(ref, "### 1. Create the job", "### 7. Escalate")
    assert "While parallel mode is `on`, `--parallel` has no effect" in step1 and "`INIT: REFUSED <reason>`" in step1
    s2b = part(job, "### 2b. Owner decisions before building", "### 3. Build")
    assert "| 0 | no decision needed | `F files <id>` (below), then step 3 |" in s2b
    assert "~/.claude/factory/bin/factory files <id>" in s2b
    for row in ("`F set <id> phase=build round=1`, step 3", "the helper parked the job as waiting",
                "a second exit 2 escalates DEFECT", "| 3 | another session holds the lease | stop touching the job |",
                "| 4 | Linear unreachable | stop the pass |", "run `F files <id>` again, at most twice"):
        assert row in s2b, row
    res = rest(job, "### Resuming a job")
    assert "`F wake <id>`: exit 0 with `\"respec\": false`" in res
    assert "exit 7 (parallel mode `on`: a holder still blocks it)" in res
    assert "Before you resume a job that is already active, run `F claim <id>`" in res
    auto = rest(loop, "## Autonomous mode")
    assert "`F active [--slot K]`" in auto and "`F slot [--slot K]`" in auto
    assert "On `F reopen` exit 0, run `F claim <job>` at once" in auto
    assert "`F init ... --linear GOO-n` exit 1, whatever the text: start nothing, print `Factory paused: <message>`" in auto
    assert "Never add `--parallel`." in auto
    assert "run `F wake <first id>`" in auto and "except \"In Progress\"" in auto
    # Fix round 1: F slot's own exits 4, 5 and 6, and the back-off on a
    # repeated refusal (F slot and INIT: REFUSED).
    s2 = auto.split("**A2b. Room for a job.**", 1)[1].split("A3. **Find candidates.**", 1)[0]
    s2 = s2.split("exit 0 with a `wake` id", 1)[0]
    assert "exit 4 or 6: as in A1." in s2 and "exit 5: go on; the next pass asks again." in s2
    assert "When the same `why` paused the previous pass too, wake after twice the previous wait" in s2
    assert ("except an `INIT: REFUSED <reason>` (parallel mode `on` only): wake in 1800 seconds, and when "
            "the same reason refused the previous pass too, after twice the previous wait, up to 3600 "
            "seconds.") in auto
    inv = rest(ref, "## Job inventory and health")
    assert "`F parallel`" in inv and "`F slot`" in inv
    rv = skill("swe-review")
    stale = flat(rv.split("## Stale", 1)[1].split("## Synced", 1)[0])
    assert "wake it on <home> with /swe-factory resume <id>" in stale and "for over 24 h" in stale
    assert "judge only the newest `pull_request` run, and ignore a CANCELLED run" in flat(rv)
    # Fix round 2 (review par5-2, major 1): the cancelled run's entries are
    # found by run id, never by time (its Release Gate starts after the
    # cancel); the closed row has gc's closedAt test and `ended`.
    s3 = part(rv, "## 3. Open factory PRs: rework", "A **factory PR**")
    assert ("skip every entry whose `workflowName` is `Test Pipeline` and whose `detailsUrl` names a run "
            "(`/actions/runs/<id>/`) with an id at or below `ci_refresh.run` in `F show`") in s3
    assert "Key on the run id, never on a time" in s3 and "never sends the job back" in s3
    assert "startedAt` is after `ci_refresh.at` (an epoch second" not in s3
    assert ("with `\"reopened\": false` and no `ended` in `F show`, and whose `closedAt` (`gh pr view <n> "
            "--json closedAt`) is no later than 900 seconds after `ci_refresh.at`") in flat(rv)
    assert ("was closed by `F ci-refresh` and is reopened by it, or by `F gc --apply` when that reopen "
            "failed: treat it as open. A later close is someone's own") in flat(rv)
    assert F.CI_REFRESH_GRACE == 900
    ml = flat(skill("nous-merge-loop").split("## Factory mode", 1)[1].split("## Ground rules", 1)[0])
    assert "Three reasons appear only when `F ci-stale` prints mode `on`" in ml
    assert "`~/.claude/factory/bin/factory ci-refresh <n>`" in ml
    assert "Never answer stale CI with `update-branch`, a push or a re-run" in ml
    assert "`CI-REFRESH: WAIT ...` (exit 1; develop moved a moment ago): hold it" in ml
    assert ("an entry whose `workflowName` is `Test Pipeline` and whose `detailsUrl` names a run "
            "(`/actions/runs/<id>/`) with an id at or below `ci_refresh.run` in `F show <job>`. Skip such "
            "entries: they are not a failed check, never stop the loop") in ml
    assert "When the same PR reads unknown on 3 ticks in a row, report it once" in ml
    s2b = part(job, "### 2b. Owner decisions before building", "### 3. Build")
    assert ("The exit code decides, never the printed JSON. In parallel mode `shadow` the JSON can list "
            "`problems`, hard `relations` or `\"lock_busy\": true` with exit 0") in s2b
    assert "With the mode `off` it prints `{\"mode\": \"off\"}` and exits 0, as before." in s2b


def test_step_6_text_contract():
    """Build step 6 and the third review of step 5 (minor 4): the reopen
    step's F claim stops the pass on exit 1 to 6 and F reopen owns its
    exit 1; the F set refusal of mode on; the FILES and OVERLAP lines; the
    merge loop's F ci-refresh is once per develop tip per PR with a literal
    number, never by hand; spec 9.4 starts with ci-stale off."""
    sf = sf_all()
    auto = rest(sf_file("loop.md"), "## Autonomous mode")
    assert ("`F claim` exit 1, 2, 3 (another session took the job, or in mode `on` there is no room to "
            "drive it now), 4, 5 or 6: stop the pass") in auto
    assert ("`F reopen` exit 1 (refused; also when the job already went back twice after an escalation "
            "with no owner answer, so only the owner can send it back): run `F escalate <job> <KIND>` again "
            "to put `factory-escalated` back") in auto
    s2b = part(sf_file("job.md"), "### 2b. Owner decisions before building", "### 3. Build")
    assert "`job <id> has no current claim: run F files <id>`" in s2b
    assert "(`comment` in the JSON, which ends with `To unblock: ...`)" in s2b
    assert "`OVERLAP:` line per job that also holds a file of this commit" in flat(sf)
    ml = flat(skill("nous-merge-loop").split("## Factory mode", 1)[1].split("## Ground rules", 1)[0])
    assert "with the PR number written out literally (see Ground rules)" in ml
    assert "at most once per develop tip per PR" in ml and "never close or reopen a factory PR by hand" in ml
    spec = flat(doc_path("PARALLEL-SPEC.md").read_text())
    rb = spec.split("### 9.4 Rollback", 1)[1].split("## 10.", 1)[0]
    assert rb.lstrip().startswith("Keep `bin/factory.pre-parallel`.")
    assert "Order: `F ci-stale off` on both Macs" in rb and "no job has a `ci_refresh` with `reopened` false" in rb
    # Mode off still reads as today.
    inputs = rest(sf_file("SKILL.md"), "## Inputs")
    assert "every rule reads as the factory ran before parallel jobs: one job at a time per Mac." in inputs


def test_m56_text_contract():
    """Fix round m56: the skill handles the mode-on claim refusal outside the
    spec stage, the waiting job's F set refusal and verify-env's exit 5;
    the spec states the gate on every way into the gated phases, the
    reopen's port pick under parallel.lock and the shared GitHub budget."""
    sf = flat(sf_all())
    assert ("In parallel mode `on` the same refusal can come from any other `F set <id> "
            "phase=build|review|approve|pushed` and from `F reopen --to build|review|approve`; outside "
            "the spec stage, escalate DEFECT with its message") in sf
    assert "`F set` on a waiting job exits 1 with `job <id> waits: only F wake sends it back`" in sf
    assert ("| exit 5 (parallel mode `on`: `lock busy; run again`) | run the same `F verify-env <id> <N>` "
            "again, later if it repeats; never escalate it |") in sf
    spec = flat(doc_path("PARALLEL-SPEC.md").read_text())
    assert "The same claim gate holds on every way into `build`, `review`, `approve` and `pushed`" in spec
    assert "`F reopen` in mode `on` makes that repair and its save inside the same lock" in spec
    assert "`F verify-env` exits 5 (`lock busy; run again`) and records nothing, never a fatal skip" in spec
    assert "and so does `F set` for any change of a waiting job's phase by a session" in spec
    assert "GitHub counts as down for the rest of the command" in spec


def test_required_linear_writes_stop_the_pass():
    """GOO-843: a required Linear write counts only once confirmed; an
    unconfirmed one stops the pass with a report that needs no Linear write,
    and every step whose next action depends on a write names the rule with
    both halves: go on once confirmed, stop when not."""
    sf, rv = sf_all(), skill("swe-review")
    job, ref = sf_file("job.md"), sf_file("reference.md")
    assert "- **Required Linear writes.**" in sf, "swe-factory has no required-Linear-write rule"
    assert "**Required Linear writes.**" in rv, "swe-review has no required-Linear-write rule"
    rules = {"swe-factory": part(ref, "- **Required Linear writes.**", "- A step that fails twice"),
             "swe-review": part(rv, "**Required Linear writes.**", "**Holds.**")}
    for name, rule in rules.items():
        for s in ("counts only once confirmed for the intended issue and write.",
                  "when the result omits them, read the issue (`get_issue`) and go on only if it carries them.",
                  "A comment is confirmed by the created comment's ID.",
                  "An upload is confirmed by a `prepare_file_upload` result with its upload URL, then "
                  "`F put-upload` exit 0.",
                  "A Linear MCP error, a denial (including a hook or permission denial of `F put-upload`), "
                  "a timeout, a missing result or an acknowledgement that names another issue or write is "
                  "**unconfirmed**: stop the pass there. Take no later step, and keep the job folder and "
                  "an already-opened draft PR as they are.",
                  "Print the stopped-pass report in the chat; it never depends on another Linear write:",
                  "stopped: Linear write unconfirmed. Issue: <GOO-n>. Operation: <the intended write, with "
                  "its state, label or comment text>. Reason: <one line; no token, signed URL or home "
                  "path>. Done so far: <the draft PR #<n> <url> already opened, the writes confirmed, or "
                  "nothing>.`",
                  "On a later pass, read the issue, its comments and attachments first, and repeat a write "
                  "only when Linear shows it is absent; never blindly replay a comment, attachment or "
                  "issue create whose result is unknown."):
            assert s in rule, (name, s)
    step1 = part(ref, "### 1. Create the job", "### 7. Escalate")
    assert ("set it to **In Progress** and comment `Factory job <id> started on branch factory/<id>.` Both "
            "are required Linear writes (Ground rules): go on to step 2 only once the state and the "
            "comment ID are confirmed; if either is unconfirmed, stop the pass with the stopped-pass "
            "report.") in step1
    shots = part(job, "4. **Screenshots**", "5. Linear: set the issue")
    gate = ("These are required Linear writes (Ground rules). Only when every sheet has a confirmed "
            "`prepare_file_upload` result and `F put-upload` exit 0, post the comment; only when that "
            "comment's ID is confirmed, run the `F set` below. If any of them is unconfirmed, leave "
            "`screenshots` (or `verify_shots`) unset and stop the pass; the stopped-pass report names "
            "draft PR #<pr>.")
    assert (shots.index("`F put-upload <sheet path> <folder>/upload.json`") < shots.index(gate)
            < shots.index("Then post one Linear comment: `Factory screenshots for #<pr>")
            < shots.index("Then `F set <id> screenshots=<number of states>`."))
    assert (shots.index("upload them the same way, under the same confirmation rule, and post one more comment")
            < shots.index("Then `F set <id> verify_shots=<number of states>`."))
    done = part(job, "5. Linear: set the issue", "`F gc` (run by the watchdog)")
    stop = ("The state, the label and the comment are required Linear writes (Ground rules): go on to step "
            "6 only once the state, the label and the comment ID are confirmed. If any is unconfirmed, "
            "stop the pass and give the stopped-pass report, which names draft PR #<n>, instead of step "
            "6's report.")
    assert done.index(stop) < done.index("6. Report: `Factory job <id>: draft PR #<n> <url>.")
    spec_q = " ".join(part(job, "### 2b. Owner decisions before building", "### 3. Build").split())
    assert ("It puts the label `factory-escalated` on the Linear issue and sets the state to **Todo** "
            "itself, before it parks the job; never write that label or state yourself. Its exit 4 means "
            "Linear did not confirm them and the job is unchanged") in spec_q
    assert ("The comment is a required Linear write (Ground rules): if it is unconfirmed, stop the pass "
            "with the stopped-pass report, which also carries the `## For the human` section. Once it is "
            "confirmed, for POLICY in an attended session the owner started directly, ask the owner here") in spec_q
    assert "add the label `factory-escalated`" not in spec_q
    # GOO-881: step 7 is in reference.md (the loop escalates too); its chat
    # question is job.md's "Owner answers from chat".
    esc = part(ref, "### 7. Escalate", "## The owner's answer")
    assert ("`F escalate` puts the label `factory-escalated` on the Linear issue and sets the state to "
            "**Todo** itself, before it parks the job; never write that label or state yourself.") in esc
    assert ("The comment is a required Linear write (Ground rules): if it is unconfirmed, stop the pass "
            "with the stopped-pass report, which also carries the `## For the human` section. Once it is "
            "confirmed, for POLICY and DEFECT, when the owner started this attended session directly, ask "
            "them here (\"Owner answers from chat\", job.md).") in esc
    assert "Add the label `factory-escalated`" not in esc
    sync = part(rv, "## 2. Sync Linear with the PR", "## 3. Open factory PRs: rework")
    assert ("The writes of this section run only on the sync Mac of the issue's profile (section 1): "
            "when `~/.claude/factory/bin/factory --read-only host` does not print the profile's "
            "`sync_host` (`mini`, the Mac mini, in every shipped profile), or the profile has none, "
            "skip that issue's writes, and go on to section 3 after the last issue. Each is a required Linear write "
            "(above): go on to the next issue, and then to section 3, only once the state, the label and "
            "the comment ID are confirmed. If one is unconfirmed, stop the pass with the stopped-pass "
            "report before any PR maintenance or another issue.") in sync
    assert "runs on either Mac" not in sync
    rework = part(rv, "## 3. Open factory PRs: rework", "## 4. Bugs on the base branch")
    assert ("`F escalate <id> DEFECT`. It adds the label `factory-escalated` and sets the state to "
            "**Todo** (section 2 keeps it there) itself, before it parks the job; never write them "
            "yourself.") in rework
    assert ("This is a required Linear write (above): if the comment ID is unconfirmed, stop the pass "
            "with the stopped-pass report. 4. Once it is confirmed, report it under \"Needs your "
            "decision\".") in rework
    s6 = part(rv, "## 6. Owner answers and screenshots", "## 7. Report what waits")
    for field, lead in (("screenshots", "These are required Linear writes (above)"), ("verify_shots", "The same rule holds")):
        assert (f"{lead}: set `{field}` only once every sheet's `prepare_file_upload` result and "
                f"`F put-upload` exit 0, and then the comment's ID, are confirmed; if any is unconfirmed, "
                f"leave `{field}` unset and stop the pass with the stopped-pass report.") in s6, field


PLAYWRIGHT = ("Run Playwright only as `PORT=<your port> BASE_URL=http://localhost:<your port>`, with both "
              "variables set, and only after your dev server answers on that port. Never start or use a "
              "server on port 3000 or 8000, and never run the `tests/e2e` Playwright project: it is fixed "
              "to port 3000. Never run `tools/nous-playwright/playwright.config.ts` either: it ignores "
              "`BASE_URL` and defaults to the production site.")
FILES_RULE = ("When the spec has a `## Files` section, stay inside it. Change another file only when "
              "the spec cannot be met without it, and say why in build.md's Log. Never add a database "
              "migration that the section does not list: write STATUS: BLOCKED instead.")
FETCH_RETRY = "A git fetch that fails on a lock: wait 5 seconds and run it once more."


def agent(name: str) -> str:
    return (TREE / "agents" / f"factory-{name}.md").read_text()


def bullet(text: str, start: str) -> str:
    """The `- ` bullet that starts with `start`, up to the next bullet or
    heading, flattened."""
    rest = text.split("\n- " + start, 1)[1]
    end = min(i for i in (rest.find("\n- "), rest.find("\n#"), len(rest)) if i >= 0)
    return flat(start + rest[:end])


def paragraph(text: str, start: str) -> str:
    """The blank-line paragraph that holds `start`, flattened."""
    return next(flat(p) for p in text.split("\n\n") if start in p)


def test_agent_text_contract():
    """Step 7 (spec 8.5, 5.4, 5.5): the builder and the UI and UX reviewers
    carry the Playwright line with both variables and never 3000 or 8000,
    at their dev-server text; the builder has the `## Files` rule with the
    migration sentence right after "Make the simplest change"; S2 counted
    lock failures of a plain fetch, so the builder's conflict rework and the
    review loop's conflict step carry the retry line."""
    b = agent("builder")
    build = part(b, "## Build", "## Conflict rework")
    simplest = build.index("Make the simplest change that fully meets the spec.")
    files_rule = FILES_RULE
    assert build.index(files_rule) > simplest
    assert build.index(files_rule) < build.index("Use the toolchain versions and commands AGENTS.md gives.")
    test_part = part(b, "## Test against the acceptance criteria", "## Screenshots for UI changes")
    assert PLAYWRIGHT in test_part
    assert test_part.index("start the dev server from AGENTS.md") < test_part.index(PLAYWRIGHT)
    conflict = part(b, "## Conflict rework", "## Test against the acceptance criteria")
    assert conflict.index("git fetch origin <base branch> && git merge") < conflict.index(FETCH_RETRY)
    for lens in ("reviewer-ui", "reviewer-ux"):
        look = part(agent(lens), "## Look at it", "## Before/after screenshots")
        nous, other = look.split("For other profiles only", 1)
        assert "never start Next.js in the job worktree" in nous
        assert "Never restore or stash files" in nous
        assert "Missing visual evidence still means `VERDICT: CHANGES`" in nous
        assert "Start the dev server from AGENTS.md" in other
        assert look.index("Start the dev server from AGENTS.md") < look.index(PLAYWRIGHT), lens
    for text in (b, agent("reviewer-ui"), agent("reviewer-ux")):
        f = flat(text)
        assert f.count("BASE_URL=") == 1 and "PORT=<your port> BASE_URL=" in f
    # Final minors round (review par-s7-1, nit 4): the whole rule, so no
    # later sentence undoes it. The Files bullet is the spec 8.5 text and
    # nothing more; the Playwright line ends the builder's dev-server bullet
    # and each lens's dev-server paragraph.
    raw_build = b.split("## Build", 1)[1].split("## Conflict rework", 1)[0]
    assert bullet(raw_build, "When the spec has a `## Files` section") == FILES_RULE
    raw_test = b.split("## Test against the acceptance criteria", 1)[1].split("## Screenshots for UI changes", 1)[0]
    assert bullet(raw_test, "For criteria you can see on a page").endswith(" " + PLAYWRIGHT)
    for lens in ("reviewer-ui", "reviewer-ux"):
        assert paragraph(agent(lens), "Run Playwright only as").endswith(" " + PLAYWRIGHT), lens
    spec = flat(doc_path("PARALLEL-SPEC.md").read_text())
    s85 = spec.split("### 8.5 Text changes outside the helper", 1)[1].split("## 9. ", 1)[0]
    assert f'"{FILES_RULE}"' in s85 and f'"{PLAYWRIGHT}"' in s85
    s54 = spec.split("**Default ports of the repo's tools.**", 1)[1].split("Nothing else is shared", 1)[0]
    assert "nor `tools/nous-playwright/playwright.config.ts`, which ignores `BASE_URL`" in s54
    review = part(skill("swe-review"), "2. **Conflicts.**", "3. **Failed required checks.**").lower()
    assert review.index("after `git -c <path> fetch origin <base branch>`") < review.index(FETCH_RETRY.lower().rstrip("."))
    # Only these files change: the other lenses, the approver and the
    # spec writer carry none of the new lines.
    for other in ("reviewer-code", "reviewer-security", "approver", "spec-writer", "verifier"):
        f = flat(agent(other))
        assert "BASE_URL=" not in f and FETCH_RETRY not in f, other


def test_spec_names_the_watchdog_rules():
    """Spec 5.6 states what the step 7 watchdog does: the mode through
    `F parallel` with a 20 s timeout, a failed read as off, and factory-2 left
    alone outside `on` with 2 slots."""
    spec = flat(doc_path("PARALLEL-SPEC.md").read_text())
    s56 = spec.split("### 5.6 The orchestrator: one session per slot", 1)[1].split("### 5.7", 1)[0]
    assert "reads the mode by running `F parallel` (20 s timeout), never the mode file itself" in s56
    assert "A failed read (an exit other than 0, bad JSON, the timeout) counts as `off`" in s56
    assert "`factory-2: parallel is <mode>; left alone`" in s56


def test_rework_runs_growth_and_leads_with_the_rebuild_option():
    """GOO-856: every rework round checks scope growth first; a rebuild leads."""
    rework = part(sf_file("job.md"), "**Rework.**", "If `N >= max_rounds`")
    assert "factory growth <id>" in rework and "escalate POLICY" in rework
    assert rework.index("Rebuild narrow: abandon this job") < rework.index('"more rounds"')
    approver = flat((TREE / "agents" / "factory-approver.md").read_text())
    assert "factory --read-only growth <job id>" in approver and "Rebuild narrow" in approver


def bounded(text: str, start: str, end: str) -> str:
    """part() for a slice that must exist: part() splits the raw text, so an
    end marker that wraps over a line break never matches and the slice
    silently runs to the end of the file. Fail on a missing marker instead."""
    assert text.count(start) == 1, f"start marker not found once: {start!r}"
    assert end in text.split(start, 1)[1], f"end marker not found after the start: {end!r}"
    return part(text, start, end)


INIT_REQUEST = "Add a `flag`, keep $(date) literal.\n```py\nprint(1)\n```"


def run_gh_guard(tmp_path, command: str) -> str:
    """The shipped gh-guard's verdict on one Bash call, run as the hook runs
    it under a throwaway HOME: '' when the call is allowed, else the reason."""
    (tmp_path / ".claude" / "factory" / "jobs").mkdir(parents=True, exist_ok=True)
    res = subprocess.run([sys.executable, str(BIN / "gh-guard")],
                         input=json.dumps({"tool_name": "Bash", "tool_input": {"command": command}, "cwd": ""}),
                         capture_output=True, text=True, env={"HOME": str(tmp_path), "PATH": "/usr/bin:/bin"})
    assert res.returncode == 0, res.stderr
    return (json.loads(res.stdout)["hookSpecificOutput"]["permissionDecisionReason"]
            if res.stdout.strip() else "")


def test_init_passes_the_request_through_a_quoted_heredoc(tmp_path):
    """The request is Linear issue Markdown: inside double quotes the shell would run its backticks and
    $(). Step 1 and the autonomous free-id step use one quoted heredoc after `--`, and the shipped
    gh-guard lets that exact call through."""
    sf, ref = sf_all(), sf_file("reference.md")
    assert 'init "<request>"' not in sf
    for name in ("swe-review", "nous-merge-loop"):
        assert 'init "<request>"' not in skill(name), name
    step = bounded(ref, "### 1. Create the job", "`NAME` is a repo profile")
    assert ("factory init [--linear GOO-nnn] [--repo NAME] -- \"$(cat <<'FACTORY_REQUEST' "
            "<request> FACTORY_REQUEST )\"") in step
    assert ("Always pass the request through this quoted heredoc, after `--`; "
            "never inside double quotes.") in step
    free = bounded(sf_file("loop.md"), "**A `free` id.**", "Never add `--parallel`.")
    assert "step 1's heredoc form, with `--autonomous --linear GOO-n` before the `--`" in free
    assert "`--repo NAME` only for an issue of another autonomous profile" in free
    block = ref.split("### 1. Create the job", 1)[1].split("```bash\n", 1)[1].split("```", 1)[0]
    command = (block.replace("<request>", INIT_REQUEST)
               .replace("[--linear GOO-nnn] [--repo NAME]", "--linear GOO-1 --repo NOUS")).strip()
    assert command.startswith("~/.claude/factory/bin/factory init --linear GOO-1 --repo NOUS -- ")
    assert run_gh_guard(tmp_path, command) == ""
    # The autonomous free-id form (GOO-879) passes the guard the same way.
    loop = command.replace("init --linear GOO-1 --repo NOUS -- ", "init --autonomous --linear GOO-1 -- ")
    assert loop != command and run_gh_guard(tmp_path, loop) == ""


def test_init_request_text_avoids_the_names_gh_guard_refuses(tmp_path):
    """The step tells the orchestrator to reword two names inside the request, because the guard denies
    a helper call that names them even inside a quoted heredoc."""
    step = bounded(sf_file("reference.md"), "### 1. Create the job", "`NAME` is a repo profile")
    assert ("In the request, write `owner-chat` as `owner chat` and `.claude/projects` as "
            "`the Claude transcripts folder`: gh-guard refuses any helper call that names them.") in step
    cmd = "~/.claude/factory/bin/factory init -- \"$(cat <<'FACTORY_REQUEST'\n{}\nFACTORY_REQUEST\n)\""
    for named in ("owner-chat", ".claude/projects"):
        assert run_gh_guard(tmp_path, cmd.format(f"read {named} notes")) != "", named
    assert run_gh_guard(tmp_path, cmd.format("read owner chat and the Claude transcripts folder")) == ""


def test_autonomous_wake_exit_7_is_a_holder_and_4_is_linear():
    """A2b: `F wake` exit 7 (with `"woke": false` on stdout) is a holder still blocking the job (go
    on); exit 4 is only the store being down (as in A1). GOO-867 (12): both were exit 4. GOO-881:
    the wake bullet names the autonomous steps A6 and A1, never `## Steps`' step 6 or step 1."""
    step = bounded(sf_file("loop.md"), "**A2b. Room for a job.**", "A3. **Find candidates.**")
    wake = bounded(step, "Else run `F wake <first id>`", "exit 0 otherwise: go on")
    assert ('exit 7 with `"woke": false` on stdout (a holder still blocks it, so the slot\'s list was '
            "stale): go on without waking it; never set a hold for this.") in wake
    assert "exit 4 (Linear down) or 6: as in A1." in wake
    assert "exit 4 with" not in wake and "exit 4 or 6: as in step 1" not in wake
    assert "as in step 1" not in step and "step 6's" not in step
    assert "first run A6's Linear-side checks on the waiting job's issue, except \"In Progress\"" in step
    assert "exit 4 or 6: as in A1" in step.split("Else run `F wake <first id>`", 1)[0]
    assert "{still[0]['unblock']}\", 7)" in helper_text()
    assert '"woke": False, "blocked_by": still' in helper_text()


def test_answers_walk_starts_from_the_waiting_digest():
    """`/swe-factory answers` reads `F --read-only waiting`, not `F list`, and only POLICY or DEFECT jobs
    whose `F show` says `"here": true`."""
    walk = bounded(sf_file("job.md"), "`/swe-factory answers` walks the queue for them:",
                   "A SENSITIVE job is never asked")
    assert "`F --read-only waiting` (one line per job with its kind and where it waits)" in walk
    assert ("for each POLICY or DEFECT job waiting on the owner (escalated, or a `[needs decision]` PR; "
            '`F show <id>` must have `"here": true`)') in walk
    assert "F list" not in walk and "homed here" not in walk


def test_step_5_rewrites_decision_md_when_it_cannot_follow_the_approver():
    """A POLICY decision that fails the check, or a decision with no KIND, goes to step 7 as the
    orchestrator's own DEFECT escalation, so decision.md says so."""
    sf = sf_all()
    assert "Otherwise treat it as DEFECT" not in sf
    read = bounded(sf_file("job.md"), "- `APPROVE` → step 6.", "- Anything else → re-run once, then step 7 (reference.md).")
    rewrite = ("rewrite decision.md as your own escalation (step 7, reference.md): line 2 `KIND: DEFECT`, keep "
               "`HEAD:` and the approver's `## For the human`, then go to step 7 (reference.md).")
    assert f"Otherwise {rewrite}" in read
    assert ("A missing KIND: rewrite decision.md as above (line 2 `KIND: DEFECT`, keep `HEAD:` and the "
            "approver's `## For the human`), then go to step 7 (reference.md).") in read


def test_waiting_digest_is_printed_whole():
    """The digest has a `WAITING ON JOB` block after the human lines: every line is printed, also with
    no job waiting on a human."""
    digest = bounded(sf_file("loop.md"), "**Waiting on the human.**", "`/loop` pacing")
    assert "print every line, the `WAITING ON JOB` block included" in digest
    assert "print only that line" not in digest and "WAITING ON HUMAN: 0" not in digest


def test_in_review_comment_leaves_done_to_the_review_loop():
    sf = sf_all()
    assert "Leave Done to the merge loop" not in sf
    step = bounded(sf_file("job.md"), "5. Linear: set the issue to **In Review**", "comment the factory writes starts with")
    assert "Leave Done to the review loop (/swe-review section 2)." in step
    assert "\n## 2. Sync Linear with the PR\n" in (TREE / "skills" / "swe-review" / "SKILL.md").read_text()


def test_resume_review_row_and_rework_paragraph_cover_a_builder_cut_off_mid_rework():
    sf = sf_file("job.md")
    row = bounded(sf, "| `review` | step 4, same round", "| `approve` | step 5")
    assert ("When `round-<round>/` has no `review-*.md` and `round-<round-1>/` has a CHANGES review, the "
            "builder was mid-rework: follow step 4's 'If the builder can't be resumed' path for round "
            "<round>: write `rework-<round>.md` from `F findings <id> <round-1>`, run `F set <id> "
            "phase=build round=<round>`, and spawn a fresh builder.") in row
    rework = bounded(sf, "**Rework.**", "### 4b. Canary")
    assert "If the builder can't be resumed" in rework
    # The round bump comes before the message it belongs to, not after the gate that follows it.
    assert (rework.index("Before the SendMessage that resumes the builder")
            < rework.index("SendMessage to builder-<id>:")
            < rework.index("When the resumed builder returns"))


def test_ground_rules_and_canary_cover_their_edge_cases():
    sf = sf_file("job.md")
    rules = bounded(sf_file("reference.md"), "## Ground rules", "- The builder never commits.")
    assert "`rework-<N>.md` (steps 4 and 5), `rework-note.md` and `upload.json`" in rules
    canary = bounded(sf, "### 4b. Canary", "### 5. Approve")
    assert ("If the message is `this job already has a canary`, run `F canary-score <id>` (it removes "
            "the old canary's worktree), then go to step 5.") in canary
    assert "this job already has a canary" in helper_text()


def test_builder_and_lens_agents_name_the_files_they_write():
    builder = flat((TREE / "agents" / "factory-builder.md").read_text())
    assert "plus anything under its `scratch/` and `screenshots/` folders." in builder
    assert "write `build.md` (and `scratch/` and `screenshots/`), nothing else." in builder
    for lens in ("code", "security", "ui", "ux"):
        text = flat((TREE / "agents" / f"factory-reviewer-{lens}.md").read_text())
        assert "VERDICT: PASS | CHANGES HEAD: <head> BASE: <base sha>" in text, lens
    for lens in ("security", "ui", "ux"):
        text = flat((TREE / "agents" / f"factory-reviewer-{lens}.md").read_text())
        assert ("- Write `HEAD: <head>` and `BASE: <base sha>` as lines 2 and 3, exactly as your prompt "
                "gives `Head:` and `Base SHA:`. Never edit the file after writing it.") in text, lens
        assert "If your prompt gives `Head:` and `Base SHA:`" not in text, lens


def test_rebuild_narrow_answer_has_a_handler_and_the_cap_row_defers_to_it():
    """GOO-856: choosing Rebuild narrow abandons the job without `factory-skip`
    (autonomous step 7 and the chat path); the cap's escalate row sends a
    `growth.rebuild` job to POLICY instead of DEFECT. GOO-881: both act on an
    answer by reference.md's "The owner's answer", which loop.md A7's exit 0
    cites before its reopen."""
    sf = sf_all()
    exit0 = part(sf_file("loop.md"), "- exit 0: it wrote `<folder>/answers.md`", "- exit 1 (no answer), KIND `DEFECT`")
    assert exit0.index("\"The owner's answer\" in reference.md") < exit0.index("Otherwise reopen (below)")
    answer = part(sf_file("reference.md"), "## The owner's answer", "## Unattended differences")
    handler = ("An answer that picks Rebuild narrow: `F set <job> phase=abandoned rebuild=yes`, "
               "comment `Factory: job <id> abandoned for a narrow rebuild; the next pass starts a "
               "fresh job.`, and do not add `factory-skip`. `F claimable` then lists the issue as "
               "free, and A7 (`loop.md`) starts a new job from base on the spec's Requirements only.")
    assert handler in answer
    assert answer.index("declines the work") < answer.index(handler)
    # GOO-858: the shipped gh-guard denies a close with a comment on a factory
    # PR, so the session leaves the rebuilt job's PR to the owner.
    leave = "If the job has a PR, leave it; the owner closes it."
    assert answer.index(handler) < answer.index(leave)
    assert "pr close" not in exit0 and "pr close" not in answer
    chat = part(sf_file("job.md"), "3. Exit 0 with `chat.new` or `chat.accepted` at least 1", "4. Only rejected records, or exit 1")
    assert ("an answer that picks Rebuild narrow abandons it with `F set <job> phase=abandoned "
            "rebuild=yes` and without `factory-skip`, so the next pass starts a fresh job from "
            "base") in chat
    assert "`rebuild=yes` (only in the same call as `phase=abandoned`" in flat(sf)
    assert chat.index("Rebuild narrow") < chat.index("then **Reopen**")
    assert "`answers.md` as \"The owner's answer\" in reference.md says" in chat
    row = part(sf_file("job.md"), '| exit 1, `"action": "escalate"` |', "| exit 2 | escalate DEFECT with the message")
    assert row.startswith("escalate DEFECT with the open findings")
    assert row.endswith("When its `growth.rebuild` is true, escalate POLICY as in Rework above "
                        "(Rebuild narrow first) instead. |")


def test_owner_answers_that_ship_the_head_or_change_the_spec_are_not_reopened():
    """GOO-827, review of #99 (M2): an answer that ships the head over a
    CHANGES, or that changes the spec where that is a new job, is not
    reopened by A7, by the chat path or by the review loop. The label goes
    back on (F answers took it off), and the owner gets the command for
    the phase: F resolve for an escalated job, F set waivers for a
    [needs decision] PR, which F resolve refuses."""
    exit0 = part(sf_file("loop.md"), "- exit 0: it wrote `<folder>/answers.md`", "- exit 1 (no answer), KIND `DEFECT`")
    reopen = exit0.index("Otherwise reopen (below)")
    for s in ("changes the spec of a job with a PR or in its last round",
              "ships the head over a CHANGES (GOO-827)", "`F escalate <job> <KIND>` puts the label back"):
        assert exit0.index(s) < reopen, s
    chat = part(sf_file("job.md"), "3. Exit 0 with `chat.new` or `chat.accepted` at least 1", "4. Only rejected records, or exit 1")
    for s in ("or of a job in its last round before the cap (`round` equals `max_rounds`), PR or not",
              "an escalated job with `F escalate <job> <KIND>`, then tell the owner to run `F resolve <job> "
              "--waive <what> --to approve`",
              "a `[needs decision]` PR (`pr-open`, which `F resolve` refuses) by adding the label again",
              "`F set <job> pr_review=waived` or `F set <job> waive:<lens>=<head>`"):
        assert s in chat, s
    answer = part(sf_file("reference.md"), "## The owner's answer", "## Unattended differences")
    assert "nor in the last round before the cap (`F show` → `round` equals `max_rounds`), PR or not" in answer
    assert "put it back with `F escalate <job> <KIND>`" in answer
    # F escalate parks a pr-open job: a [needs decision] PR gets the label back by hand.
    assert ("a `[needs decision]` PR: add the label again, since `F escalate` would park a "
            "`pr-open` job") in answer
    assert "F set <job> pr_review=waived, or F set <job> waive:<lens>=<head>" in answer
    decided = part(skill("swe-review"), "**Answered decisions.**", "- exit 1 (no answer after the question)")
    assert "`F resolve` acts only on an escalated job, not on a `pr-open` one" in decided
    assert "F set <id> pr_review=waived (the review) or F set <id> waive:<lens>=<head> (a lens)" in decided
    assert "F resolve <id>" not in decided
    assert "in any round. Don't reopen; re-add the label, and report `#<pr>: the answer changes the spec" in decided
    # A lens waiver does not skip a Claude Code review's CHANGES (nit 1).
    step2 = part(skill("swe-review"), "2. **Findings not sent back yet.**", "Find the findings")
    assert "a job whose `pr_review` is not waived on the head is not skipped here" in step2
    for text in (TREE / "factory" / "policy.md", TREE / "agents" / "factory-approver.md"):
        assert "last round before the cap, PR or not" in flat(text.read_text()), text.name
