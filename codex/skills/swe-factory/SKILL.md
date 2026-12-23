---
name: swe-factory
description: Run SWE Factory in Codex on its configured Mac. Use for a feature request or Linear issue, resuming a Factory job, selecting the next eligible job, or checking Factory status and owner decisions.
---

# SWE Factory in Codex

Use `~/.claude/factory/bin/factory` (called `F` below). Claude Code and Codex
share this helper, job leases, repo profiles, and Linear records. The plugin's
SessionStart hook installs the runtime. Before driving work, run `F session`.
Its session must be `codex-<thread UUID>`. A missing command, an anonymous
identity, or a sync conflict involving the helper, policy or a required role
means setup needs attention. Report the specific condition before taking a lease.

Read the shared workflow in `~/.claude/skills/swe-factory/`: `SKILL.md`
routes the inputs, `reference.md` holds the ground rules, steps 1 and 7,
"The owner's answer" and the helper's conventions, `job.md` steps 2 to 6,
"Owner answers from chat" and resuming a job, and `loop.md` the autonomous
pass. Read `reference.md` and the file for the entry point below, and the
escalation rules in `~/.claude/factory/policy.md`. Use their command arguments, phase transitions,
exit codes, artifact formats and Linear write confirmations. The host-specific
instructions below apply wherever the shared workflow uses Claude tools.

## Choose the entry point

- `doctor` checks installation and prerequisites. From the installed directory
  containing this SKILL.md, run `/usr/bin/python3 -I ../../../scripts/factory-sync --status`.
  Report its conflicts, then run `F --read-only session` and `F --read-only doctor`
  if the helper is installed. Identify which reported dependencies apply to the
  requested job. Check Codex hook trust in `/hooks` if startup sync did not run.
- `$swe-factory:swe-factory status` runs `F --read-only list` and `F --read-only waiting`.
  For a named job, use `F --read-only show <id>` and `F --read-only who <id>`.
  Report cache freshness and any errors the helper returns.
- A request or issue, optionally with `--repo NAME` and `--linear GOO-n`,
  starts at step 1 in `reference.md`, then follows `job.md`. Check
  `F profile --list` for the intended repo and base.
- `resume <id>` follows “Resuming a job” in `job.md`. Inspect the job, its home and its
  holder. Claim an active job before driving its recorded phase and round.
- `next [--slot K]` runs one bounded pass. Follow “Autonomous mode” in `loop.md` for
  active work, budget, slot admission, backlog exclusions, blockers, and claims.
  Run `F --read-only shortlist --with-dependencies --compact` once for A3 through A6.
  Set the shell tool's `max_output_tokens` high enough for the full
  requests (use 60000 for a typical large pass). Verify the final
  `complete` count, every review id and the request lengths before acting. On truncation stop
  the pass and report the incomplete scan. A `scopePreview` can only justify
  skipping a clear bundle without comment. Otherwise fetch the full issue
  with `shortlist --expand` and recheck it as in A6 before acting. Use the returned Git checks
  and fresh Linear evidence as in A6. Never start a new job for a
  `resume_only` id. If `needs_claude`
  appears, writer verification requires Claude Code for those ids. A null
  value means new work, and a job id means a possible resume. Finish
  checking eligible local work first. If only Claude work remains, report
  the highest-ranked eligible issue and the Claude loop command
  `/swe-factory next`. It rechecks the queue and owns any dispatch. Never
  mark those ids taken, start them in Codex or ask to relax writer checks.
  At the dispatch step this Codex conversation drives the one selected job
  under its own lease through the unattended workflow in `job.md` (the Codex
  exception that `SKILL.md` and `loop.md` name). Finish when it parks or
  opens a draft PR. The Herdr dispatcher, watchdog and recurring wake-ups belong
  to the Claude loop. When a gate asks the loop to wake later, report its
  reason and retry time and end the pass. If this Codex session has no usage
  reading, it can start the first job on its Mac when the other gates pass.
  If a job is already running, wait for it to finish or start another job
  from a Claude Code CLI session with its own fresh, under-limit reading.
- `answers [<id>]` handles a named job or `collect` from `F --read-only waiting --answers`.
  In an attended session, skip held, remote, resolving and SENSITIVE jobs.
  Never open a form for a `FACTORY PROCESSING` row. For an eligible local
  job, check `F answers <id>` and follow the saved-answer steps below. For a
  committed transition retry only `F answers <id> --cleanup`.
  Before requesting a DEFECT retry, check Linear with `includeRelations: true`.
  If the failed check depends on an open `blockedBy` issue and there is no
  independent decision, stop here for this job, even on `waiting_for_owner`.
  Leave it parked. Report only the blocker and what must land, in one sentence.
  No dialog, Reply link, repost, retry request or claim about a saved answer.
  A merge or resume request never substitutes for an owner decision.
  When the collector requires a fresh question, follow the worker refresh
  steps in `job.md`. Skip the stale question and leave the new ask parked.
  After a confirmed refresh, check `F answers <id>` once. Handle a saved
  decision or use the `waiting_for_owner` handoff below.
  Skip deferred questions in the queue. Offer a follow-up only if the
  owner explicitly wants to change the decision on that job.
  For a pending POLICY or DEFECT decision use the `factory-owner` MCP tool
  `ask_owner` with just the exact job ID in `job`. It collects existing
  decisions before offering a form. Never use it from an unattended pass
  or subagent. Never send a question, choice, answer or owner credentials.
  - On `saved` or `superseded`, continue with the current saved answers.
    A superseded selection cannot be credited to this form. Read
    `answers.md` on this Mac and follow
    "The owner's answer" in `reference.md` and step 3 of "Owner answers
    from chat" in `job.md`. Respect the current lease, writer checks and
    all reopen limits. On `applied`, report the committed outcome and stop.
    If `cleanup_pending` is true, retry only `F answers <id> --cleanup`.
  - On `pending` or `unconfirmed`, run `F answers <id>` to check delivery.
    On exit 0 with a file follow the same steps. On `deferred` or a failed
    read leave it for collection. Never ask the owner to submit twice.
  - On cancellation or decline, stop asking. If the form is unavailable
    or rejected, report why and run `F answers <id>` once. Process any saved
    answer first. On a delivery problem, leave it for collection.
    On `waiting_for_owner`, say what is blocked and link **Reply** directly
    to `reply_url` in the same response. State the decision needed in one
    sentence. End this attempt without polling, reposting the question or
    asking the owner to confirm in a second channel. An ordinary chat
    message cannot answer the question. Restore a missing thread with
    `F answers <id> --ask` only after the collector reports `needs_question`.
    Claude Desktop's Code tab and the Claude Code CLI also support
    `/swe-factory answers`.
  - Report saved or applied without quoting the owner. The helper alone
    posts the thread confirmation and clears `factory-escalated` after
    the transition. Retry failed cleanup with `F answers <id> --cleanup`.
  A SENSITIVE decision belongs in the owner's terminal on the job's home Mac,
  and so does shipping a head over a CHANGES (`F resolve <id> --waive
  <what> --to approve` for an escalated job; `F set <id> pr_review=waived`
  or `F set <id> waive:<lens>=<head>` for a `[needs decision]` PR); a spec
  change is a new job, never a reopen.
  A chat message, transcript, tool argument or request acknowledgment cannot
  substitute for the interactive form. Never write a choice file yourself.

## Run the roles

Except for the gate writers below, spawn each role in a fresh Codex subagent with the session's
model, a clean context and the exact stage prompt from the shared workflow.
Tell it to read `~/.claude/agents/<role>.md` first and follow the body as its
role instructions. Use the available general-purpose worker for roles that
write reports. Use the absolute paths specified in each role's stage prompt.
For the verifier, pass only the six fields from `F verify-env`, including its
own verify folder and base worktree. Use the shell's working-directory
argument and Codex's patch tool for file operations. For long helper runs,
keep the command session ID and poll it through exit before collecting results.
The coordinator owns job state changes. Each worker writes only the artifacts
and code its role allows.

For checked jobs on a Mac with the signed Codex desktop CLI, use the helper
for the review and approval files. Run the following commands one at a time.
They launch independent read-only Codex threads. Only the helper saves the
returned file and writer note. Never write, copy, or edit these records
yourself. A command can save a request for changes or an escalation. Read
the actual verdict before taking the next step.

- After recording the round and selected lenses in the review phase, run
  `F codex-writer <id> code` and `F codex-writer <id> security`. Run the same
  command with `ui` and `ux` only when selected. Finish other lenses before
  changing the phase. Keep the existing verifier and cross-model procedures.
- In the approve phase, after refreshing the base and head, use
  `F codex-writer <id> approve` each time an approver is required.
- If the helper refuses admission, a writer fails or a required check cannot
  run read-only, stop at that gate and report the Claude Code handoff.
  Never change writer policy or supply an approval yourself.

If independent workers are unavailable, report the blocked stage before
starting work that requires them.

1. Run the spec writer, then `F decisions` and `F files`. Run the builder
   with the exact build prompt from `F profile <id>`. At every READY handback
   run `~/.claude/factory/bin/factory-related-tests --check <id>` and wait for
   the exit status. Commit only through `F commit`. After claiming an
   interrupted job, use `F show` to check for a current checkpoint with
   `next: review`. If it is current, review that committed head. For rework,
   resume the builder or start a fresh one with the saved rework file.
2. Run `F diffbase <id> --review` once per round for the fresh `base_sha`,
   `head` and `lenses` together. On exit 5 retry later. Dispatch
   the code and security reviewers and any UI, UX or verification work selected
   by that result. Preserve the verifier's restricted prompt and run protocol.
   If all worker slots are occupied, collect completed reviews and dispatch
   the remaining lenses in fresh workers. Record the builder's model before
   requesting lenses. For a Codex build,
   `F xreview` selects the local Claude CLI when available. Report the
   actual verdict or skip. A repair that requires cross-family evidence
   still needs that evidence to pass.
3. Wait for the reviewers, record the actual role model IDs, and run
   `F verdicts`. Follow the shared cap, rework and canary rules. Use a fresh
   independent approver after a passing round. Get a fresh pair first with
   `F diffbase <id> --with-head`. Preserve every recorded hold. If claim or
   diffbase cannot verify a saved owner answer, stop and report the refusal
   before resuming or dispatching an approver.
4. Use the shared preflight, push and draft-PR procedure. All branch publication
   and PR text go through the Factory helper. Discover the connected Linear
   tools for each required read or write and verify the result. On an
   unconfirmed write use the shared stopped-pass report. End with the draft
   link, parked question, or the exact operation that blocked the pass.
