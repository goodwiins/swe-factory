---
name: swe-factory
description: >
  Run one feature request through the SWE factory: spec, build, parallel review
  rounds, approve or escalate, ending at a draft pull request against the base
  branch on a profiled repo (default NOUS RAG_system, base develop; also
  goodwiins/swe-factory, base main). Use when the user says "factory", "swe
  factory", "/swe-factory <request>", "run this through the factory", "factory
  job for GOO-nnn", "resume factory job <id>", "/swe-factory next", or "run the
  factory autonomously". Do NOT use for merging PRs (that is
  /nous-merge-loop) or for the self-improvement tick (that is /nous-loop).
---

# swe-factory — request to draft PR

One invocation drives one job: spec, owner decisions, build, review rounds,
then APPROVE (draft PR) or ESCALATE (hand to the human). It never merges. The
merge loop picks the PR up from there.

## Where the rules are

This file routes, and holds what every run needs: `F` and the inputs. The
rules are in three files beside it, in `~/.claude/skills/swe-factory/`.
Before you act, read the one your input names, whole; do it each time this
skill runs:

- `/swe-factory next [--slot K]`, or "run the factory autonomously": read
  `~/.claude/skills/swe-factory/loop.md`. It is the whole autonomous pass and
  says when to read `reference.md` too. The loop never drives a job, so it
  never reads `job.md`. Codex is the one exception: its `next` drives the
  job it dispatches in the same conversation, by `job.md` (its own skill
  says so).
- `/swe-factory answers` in attended Claude Code: first run
  `F --read-only chat-ready`, then `F --read-only waiting --answers` as
  separate Bash calls. Never loop over the full waiting report. If the
  queue is unavailable, report the error and stop. If `collect` is empty,
  report no local chat decisions and any terminal-only count, then stop.
  Otherwise read "Owner answers from chat" in
  `~/.claude/skills/swe-factory/job.md` with Read, then collect only those
  IDs. If readiness failed, use the verified Linear Reply handoff there.
  Before acting on a saved answer read the full job and reference rules.
- Every other input (a request, `--linear GOO-nnn`, "factory job for
  GOO-nnn", `resume <job-id>` with or without `--unattended`):
  read `~/.claude/skills/swe-factory/job.md`. It starts by reading
  `reference.md`.

What each file holds, so that a name in one file leads to the other:

- `reference.md`, shared: the helper's conventions (job state, repo
  profiles, the `next` table, `F` exit codes, a missing worktree, what a
  session may `F set`), the Ground rules, step 1 (Create the job), step 7
  (Escalate), "The owner's answer" (acting on `answers.md`), "Unattended
  differences" and the job inventory.
- `job.md`: the job's pieces (agents, lenses, policy), steps 2 to 6,
  "Owner answers from chat", Outside reviews and Resuming a job.
- `loop.md`: Autonomous mode (A1 to A8, with "Dispatch"), the waiting
  digest and `/loop` pacing.

If one of them is missing, stop and report it: the plugin install is
incomplete (`/swe-factory:factory-setup` checks it).

## The helper

- Helper `~/.claude/factory/bin/factory` (call it `F` below). It owns every
  deterministic step: job id, worktree, branch, port, the job lease, lens
  choice, the verdict gate, the commit and push gates, every write to a
  factory PR, the canary, cleanup. Never redo those by hand. `F` with no
  arguments lists its commands.

Run every `F` call as its own Bash call. A helper call may not write files
(`>`, `tee`, `cat >`, `mkdir`), pipe into an interpreter or editor
(`python3`, `node`, `sed`, `awk`) or set shell variables; piping into `jq`,
`grep`, `head` or `tail`, and `2>&1`, are fine (GOO-880). Read its output;
don't guess fields.

## Inputs

`/swe-factory <one-line request> [--linear GOO-nnn] [--repo NAME]`,
`/swe-factory resume <job-id>`, `/swe-factory next [--slot K]` (autonomous
mode, `loop.md`; `--slot K` names the loop's slot, 1 when it is left out), or
`/swe-factory answers` (the owner is here to answer: "Owner answers from
chat", in `job.md`).

`/swe-factory resume <job-id> --unattended` is the form the loop sends to a
job's own session (Autonomous mode, "Dispatch"): no human watches that
session, so it follows "A dispatched job session" under Resuming a job. A
manual `/swe-factory <request>` or `/swe-factory resume <job-id>` drives its
job in the session it was typed in, as before; only `/swe-factory next`
hands jobs to other sessions.

**Parallel jobs.** `F parallel` prints this Mac's parallel mode: `off`,
`shadow` or `on`. This skill's text is the same in every mode. With the mode
`off`, or no mode file, `F slot` and `F files` return at once with no
effect, the `F claim` after a reopen takes the lease as any helper call
does (exit 4 or 5 as usual; the job is reopened either way), and every
rule reads as the factory ran before parallel jobs: one job at a time
per Mac.
