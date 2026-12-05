"""Parallel jobs v1: the text the agents and skills read (PARALLEL-SPEC.md
3.1, 8.5; PARALLEL-PLAN.md steps 3, 5 and 7). Each build step adds the
contract of the text it changes. The files are the staged tree's, which
mirrors ~/.claude (BIN is <tree>/factory/bin).

Run: cd ~/.claude/factory/tests && uv run -q --no-project --with pytest python -m pytest -q
"""
from __future__ import annotations

import pytest

from test_factory import BIN, F, doc_path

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


def test_approved_review_repair_starts_build_before_the_escalation_path():
    sf = skill("swe-factory")
    repair = part(sf, "**Owner-authorized review repair.**", "### 6. Push")
    assert "`F cap <id> <N> --repair`" in repair
    success = repair.split('Exit 0 with `"action": "repair"`', 1)[1].split("Exit 1", 1)[0]
    assert "`<folder>/rework-<N+1>.md`" in success
    assert "`F set <id> phase=build round=<N+1>` and continue at step 3" in success
    assert "Keep the issue In Progress. Skip step 7 and leave `factory-escalated` off." in success
    assert "Run the full review and approval on the new candidate head." in success
    assert 'Exit 1 with `"action": "escalate"` goes to step 7' in repair
    approver = flat((TREE / "agents" / "factory-approver.md").read_text())
    assert "`REWORK: REVIEW` on line 4, just after `HEAD:`" in approver
    assert "findings are the sole blockers" in approver


def test_skill_text_contract():
    """Step 5 (plan step 5's table): the staged swe-factory skill names
    `F slot`, `F files <id>` with its exit rows, `F claim <job>` in the
    reopen step and before a manual resume, `F wake`, the init exit 1 rule
    and `Never add `--parallel``, and says that mode off reads as today;
    the review skill names waiting jobs under Stale."""
    sf = skill("swe-factory")
    inputs = part(sf, "## Inputs", "## Ground rules")
    assert "`/swe-factory next [--slot K]`" in inputs
    assert ("With the mode `off`, or no mode file, `F slot` and `F files` return at once with no effect, "
            "the `F claim` after a reopen takes the lease as any helper call does (exit 4 or 5 as usual; "
            "the job is reopened either way), and every rule reads as the factory ran before parallel "
            "jobs: one job at a time per Mac.") in inputs
    rules = part(sf, "## Ground rules", "## Steps")
    assert "In parallel mode `on` only `F init`, `F active`, `F claim` and `F wake` take a lease" in rules
    step1 = part(sf, "### 1. Create the job", "### 2. Spec")
    assert "While parallel mode is `on`, `--parallel` has no effect" in step1 and "`INIT: REFUSED <reason>`" in step1
    s2b = part(sf, "### 2b. Owner decisions before building", "Without a Linear issue, ask the user directly.")
    assert "| 0 | no decision needed | `F files <id>` (below), then step 3 |" in s2b
    assert "~/.claude/factory/bin/factory files <id>" in s2b
    for row in ("`F set <id> phase=build round=1`, step 3", "the helper parked the job as waiting",
                "a second exit 2 escalates DEFECT", "| 3 | another session holds the lease | stop touching the job |",
                "| 4 | Linear unreachable | stop the pass |", "run `F files <id>` again, at most twice"):
        assert row in s2b, row
    res = part(sf, "### Resuming a job", "## Autonomous mode")
    assert "`F wake <id>`: exit 0 with `\"respec\": false`" in res
    assert "exit 4 (parallel mode `on`: a holder still blocks it)" in res
    assert "Before you resume a job that is already active, run `F claim <id>`" in res
    auto = part(sf, "## Autonomous mode", "## Job inventory and health")
    assert "`F active [--slot K]`" in auto and "`F slot [--slot K]`" in auto
    assert "On `F reopen` exit 0, run `F claim <job>` at once" in auto
    assert "`F init ... --linear GOO-n` exit 1, whatever the text: start nothing, print `Factory paused: <message>`" in auto
    assert "Never add `--parallel`." in auto
    assert "run `F wake <first id>`" in auto and "except \"In Progress\"" in auto
    # Fix round 1: F slot's own exits 4, 5 and 6, and the back-off on a
    # repeated refusal (F slot and INIT: REFUSED).
    s2 = auto.split("**2b. Room for a job.**", 1)[1].split("3. **Find candidates.**", 1)[0]
    s2 = s2.split("exit 0 with a `wake` id", 1)[0]
    assert "exit 4 or 6: as in step 1." in s2 and "exit 5: go on; the next pass asks again." in s2
    assert "When the same `why` paused the previous pass too, wake after twice the previous wait" in s2
    assert ("except an `INIT: REFUSED <reason>` (parallel mode `on` only): wake in 1800 seconds, and when "
            "the same reason refused the previous pass too, after twice the previous wait, up to 3600 "
            "seconds.") in auto
    inv = part(sf, "## Job inventory and health", "\n## ") if "\n## " in sf.split("## Job inventory and health", 1)[1] \
        else flat(sf.split("## Job inventory and health", 1)[1])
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
    s2b = part(sf, "### 2b. Owner decisions before building", "Without a Linear issue, ask the user directly.")
    assert ("The exit code decides, never the printed JSON. In parallel mode `shadow` the JSON can list "
            "`problems`, hard `relations` or `\"lock_busy\": true` with exit 0") in s2b
    assert "With the mode `off` it prints `{\"mode\": \"off\"}` and exits 0, as before." in s2b


def test_step_6_text_contract():
    """Build step 6 and the third review of step 5 (minor 4): the reopen
    step's F claim stops the pass on exit 1 to 6 and F reopen owns its
    exit 1; the F set refusal of mode on; the FILES and OVERLAP lines; the
    merge loop's F ci-refresh is once per develop tip per PR with a literal
    number, never by hand; spec 9.4 starts with ci-stale off."""
    sf = skill("swe-factory")
    auto = part(sf, "## Autonomous mode", "## Job inventory and health")
    assert ("`F claim` exit 1, 2, 3 (another session took the job, or in mode `on` there is no room to "
            "drive it now), 4, 5 or 6: stop the pass") in auto
    assert "`F reopen` exit 1 (refused): re-add" in auto
    s2b = part(sf, "### 2b. Owner decisions before building", "Without a Linear issue, ask the user directly.")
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
    inputs = part(sf, "## Inputs", "## Ground rules")
    assert "every rule reads as the factory ran before parallel jobs: one job at a time per Mac." in inputs


def test_m56_text_contract():
    """Fix round m56: the skill handles the mode-on claim refusal outside the
    spec stage, the waiting job's F set refusal and verify-env's exit 5;
    the spec states the gate on every way into the gated phases, the
    reopen's port pick under parallel.lock and the shared GitHub budget."""
    sf = flat(skill("swe-factory"))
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
    sf, rv = skill("swe-factory"), skill("swe-review")
    assert "- **Required Linear writes.**" in sf, "swe-factory has no required-Linear-write rule"
    assert "**Required Linear writes.**" in rv, "swe-review has no required-Linear-write rule"
    rules = {"swe-factory": part(sf, "- **Required Linear writes.**", "- A step that fails twice"),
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
    step1 = part(sf, "### 1. Create the job", "### 2. Spec")
    assert ("set it to **In Progress** and comment `Factory job <id> started on branch factory/<id>.` Both "
            "are required Linear writes (Ground rules): go on to step 2 only once the state and the "
            "comment ID are confirmed; if either is unconfirmed, stop the pass with the stopped-pass "
            "report.") in step1
    shots = part(sf, "4. **Screenshots**", "5. Linear: set the issue")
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
    done = part(sf, "5. Linear: set the issue", "`F gc` (run by the watchdog)")
    stop = ("The state, the label and the comment are required Linear writes (Ground rules): go on to step "
            "6 only once the state, the label and the comment ID are confirmed. If any is unconfirmed, "
            "stop the pass and give the stopped-pass report, which names draft PR #<n>, instead of step "
            "6's report.")
    assert done.index(stop) < done.index("6. Report: `Factory job <id>: draft PR #<n> <url>.")
    spec_q = " ".join(part(sf, "### 2b. Owner decisions before building", "Without a Linear issue, ask the user directly.").split())
    assert ("The comment, the label and the state are required Linear writes (Ground rules): if any is "
            "unconfirmed, stop the pass with the stopped-pass report, which also carries the `## For the "
            "human` section. Once all three are confirmed, when the owner is in this chat, also ask them "
            "here") in spec_q
    esc = part(sf, "### 7. Escalate", "#### Owner answers from chat")
    assert ("The comment, the label and the state are required Linear writes (Ground rules): if any is "
            "unconfirmed, stop the pass with the stopped-pass report, which also carries the `## For the "
            "human` section. Once all three are confirmed, for POLICY and DEFECT, when the owner is in "
            "this chat, also ask them here (below).") in esc
    sync = part(rv, "## 2. Sync Linear with the PR", "## 3. Open factory PRs: rework")
    assert ("The writes of this section run only on the Mac mini: when `cat ~/.config/nous-factory/host` "
            "does not print `mini`, skip them and go on to section 3. Each is a required Linear write "
            "(above): go on to the next issue, and then to section 3, only once the state, the label and "
            "the comment ID are confirmed. If one is unconfirmed, stop the pass with the stopped-pass "
            "report before any PR maintenance or another issue.") in sync
    assert "runs on either Mac" not in sync
    rework = part(rv, "## 3. Open factory PRs: rework", "## 4. Bugs on the base branch")
    assert ("These are required Linear writes (above): if the label, the state or the comment ID is "
            "unconfirmed, stop the pass with the stopped-pass report. 4. Once all three are confirmed, "
            "report it under \"Needs your decision\".") in rework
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
    assert conflict.index("git fetch origin develop && git merge") < conflict.index(FETCH_RETRY)
    for lens in ("reviewer-ui", "reviewer-ux"):
        look = part(agent(lens), "## Look at it", "## Before/after screenshots")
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
    assert review.index("after `git fetch origin develop`") < review.index(FETCH_RETRY.lower().rstrip("."))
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
    rework = part(skill("swe-factory"), "**Rework.**", "If `N >= max_rounds`")
    assert "factory growth <id>" in rework and "escalate POLICY" in rework
    assert rework.index("Rebuild narrow: abandon this job") < rework.index('"more rounds"')
    approver = flat((TREE / "agents" / "factory-approver.md").read_text())
    assert "factory --read-only growth <job id>" in approver and "Rebuild narrow" in approver


def test_rebuild_narrow_answer_has_a_handler_and_the_cap_row_defers_to_it():
    """GOO-856: choosing Rebuild narrow abandons the job without `factory-skip`
    (autonomous step 7 and the chat path); the cap's escalate row sends a
    `growth.rebuild` job to POLICY instead of DEFECT."""
    sf = skill("swe-factory")
    exit0 = part(sf, "- exit 0: it wrote `<folder>/answers.md`", "- exit 1 (no answer), KIND `DEFECT`")
    handler = ("An answer that picks Rebuild narrow: `F set <job> phase=abandoned rebuild=yes`, "
               "comment `Factory: job <id> abandoned for a narrow rebuild; the next pass starts a "
               "fresh job.`, and do not add `factory-skip`. `F claimable` then lists the issue as "
               "free, and step 7 starts a new job from base on the spec's Requirements only.")
    assert handler in exit0
    assert exit0.index("declines the work") < exit0.index(handler) < exit0.index("Otherwise reopen (below)")
    chat = part(sf, "3. Exit 0 with `chat.new` or `chat.accepted` at least 1", "4. Only rejected records, or exit 1")
    assert ("an answer that picks Rebuild narrow abandons it with `F set <job> phase=abandoned "
            "rebuild=yes` and without `factory-skip`, so the next pass starts a fresh job from "
            "base") in chat
    assert "`rebuild=yes` (only in the same call as `phase=abandoned`" in flat(sf)
    assert chat.index("Rebuild narrow") < chat.index("then **Reopen**")
    row = part(sf, '| exit 1, `"action": "escalate"` |', "| exit 2 | escalate DEFECT with the message")
    assert row.startswith("escalate DEFECT with the open findings")
    assert row.endswith("When its `growth.rebuild` is true, escalate POLICY as in Rework above "
                        "(Rebuild narrow first) instead. |")
