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

Pieces:

- Agents in `~/.claude/agents/factory-*.md`: spec-writer, builder, reviewer-code,
  reviewer-security, reviewer-ui, reviewer-ux, verifier, approver.
- The verify lens: `factory-verifier` writes a reproduction that is red on
  the base. The helper runs it on base and head and computes the verdict.
  Each Mac has a verify mode (`F verify-mode` prints it; only the owner sets
  it): `off` (nothing runs), `shadow` (it runs and records `shadow-verify.md`
  and `verify_shadow`, and gates nothing) or `gate`. It runs only for a profile
  with `features.verify` on (NOUS); `F lenses` lists it only then.
- The cross-model lens `xmodel`: a review by a different model family (Codex
  CLI), run by the helper, so builder and reviewers don't share every blind
  spot.
- `~/.claude/factory/policy.md`: the escalation rules (S1-S3, P1-P7). The spec
  writer uses them to ask the owner before building (P1 and P3: on the draft
  PR instead, see policy.md "Rules the owner delegated"); the approver uses
  them to decide.
- Helper `~/.claude/factory/bin/factory` (call it `F` below). It owns every
  deterministic step: job id, worktree, branch, port, the job lease, lens
  choice, the verdict gate, the commit and push gates, every write to a
  factory PR, the canary, cleanup. Never redo those by hand. `F` with no
  arguments lists its commands.
- State: **Linear is the job state.** `F` keeps each job's phase, round, PR,
  heads, verdicts, decision, `pr_review`, `screenshots`, hold and lease in one
  attachment on the job's Linear issue, so `F show/list/evidence/claimable`
  answer the same on the Mac mini and the MacBook Pro. Every job has a Linear
  issue; `F init` without `--linear` creates one. The local folder
  `~/.claude/factory/jobs/<id>/` holds this Mac's working files (`job.json`
  with worktree and port, `spec.md`, `build.md`, `rework-*.md`,
  `answers-*.md`, `round-<N>/review-*.md`, `decision.md`, `pr-body.md`,
  `screenshots/`, `external/`; after `F reopen --to spec`, `round-<N>.pre-respec-<k>/`
  holds the earlier spec's reviews, as history only); `F` publishes the
  verdicts and the decision from them, and mirrors spec, build notes,
  reviews, decisions and verifier results into up to five
  Linear documents on the issue (`Factory <id> ·
  spec|build|reviews|decision|verify`, links in `F show` under `docs`).
  Read them there from the other Mac.
  Nothing about a job is ever written into the repo. `F show` adds
  `"here": true|false`: true when the job's `home` is this Mac, where reopen,
  push and rework run.
- **Repo profiles.** The factory serves several repos. A profile is
  `~/.claude/factory/repos/<name>.json`: `path`, `gh_repo`, `base`,
  `linear.team` and `linear.project` (and `linear.project_id`, the project's
  Linear ID), `ci_workflow`, `ui_path` (null: no UI or
  UX lens), `features.verify` and `features.ci_stale` (NOUS-only machinery),
  `public`, `related_tests`, `lint`, `build_prompt`, `autonomous` (true when
  absent; `false`: manual-only, autonomous mode never picks, starts or resumes
  its jobs) and `sync_host` (the Mac, as `F host` names it, whose review loop
  syncs the repo's Linear issues). The default is `nous`
  (`~/development/RAG_system`, base `develop`, Linear team `Goodwiinz`, project
  `NOUS`); `swe-factory` is `goodwiins/swe-factory`, base `main`, Linear project
  `SWE Factory`, manual-only. A job names its profile in `repo` (absent on an old job:
  `nous`), and every `F` command that takes a job uses the job's own repo.
  `F profile <id>` prints it; `F profile --repo NAME` and `F profile --list`
  print others. A command that names no job (`claimable`, `ci-stale`,
  `evidence`, `ci-refresh`, `gc`, `stats`) takes a leading `F --repo NAME
  <command> ...`, default NOUS. Below, "the job's base" is `base` in job.json
  (`origin/develop` for NOUS, `origin/main` for swe-factory), "the repo path"
  and "the GitHub repo" are `path` and `gh_repo` of `F profile <id>`; text
  that names `develop`, `RAG_system` or NOUS tooling is NOUS's, and every
  other repo follows its profile.
- **`next`.** `evidence`, `ci-refresh`, `checks`, `claimable`, `init`,
  `active`, `who`, `push`, `reopen` and `gc` end their stdout with one JSON
  object holding the key `next`: their own JSON answer (its last key), else a
  last line `NEXT: {"next": "<action>"}`. Act on that action, not on the exit
  code; the lines before it are unchanged and give the reason. The actions,
  here only (`F --help` lists them too; each loop says what its flow does):

  | `next` | do |
  |---|---|
  | `continue` | done, or nothing here stops you: go on with the next step |
  | `none` | nothing to do: go on as the flow does when nothing waits |
  | `merge` | merge the PR at the head the output names, once the loop's own gates (green checks, ready, `mergeStateStatus` CLEAN) pass |
  | `hold` | leave the PR or job as it is and look again next tick; report a new reason once |
  | `refresh_ci` | run `F ci-refresh <pr>` for this PR, once |
  | `rework` | the factory PR needs a fix from the factory: the review loop sends it back (`F reopen <job> --to build`); every other loop holds it |
  | `escalate` | escalate the job DEFECT with the message (step 7) |
  | `fix_input` | the command line, or a file it reads (`pr-body.md`, `decision.md`, a note), is wrong: fix it as the message says and run the command again, once |
  | `retry_now` | run the same command again now, once; a second `retry_now` in a row is reported and the item waits for the next tick |
  | `retry_next_tick` | GitHub, Linear, git or a lock did not answer and nothing changed: hold this item and run the same command again next tick |
  | `stop_tick` | stop this pass now (the factory loop lost Linear, or no job may start now): nothing more on any item; the next pass starts over |
  | `report` | stop acting on this item and report the message: it does not clear by itself |
- **`F` exit codes**, for the other commands, and the fallback when a covered
  command prints no `next`. 0 ok. 1 a refusal, CHANGES, WAIT or "none" (each
  step says what to do). 2 usage, stale or malformed input. 3 another live
  session holds the job's lease (below). 4 Linear unreachable or failing: stop
  this pass and never work from a stale copy. 5 another Mac wrote the job
  first, or GitHub is unreachable (`git remote unreachable ...; run again
  later`): run the same `F` command again, later if it repeats; never escalate
  it and never read it as "branch gone" or "never pushed". 6 a helper bug
  (`factory: INTERNAL ERROR` and a traceback; it prints no `next`): stop the
  pass and report the traceback; never retry it, and never read it as a
  refusal, CHANGES, WAIT or "nothing to do".
- **A missing or foreign worktree.** `job <id>: worktree missing on this Mac:
  F reopen / F adopt (home <host>)` (exit 1, from `head`, `diffbase`,
  `lenses`, `verdicts`, `commit`, `preflight`, `push` or `canary`) and
  `... settle it by hand` (exit 1, from `reopen`): never create, move or
  adopt a worktree yourself. For an active job, escalate DEFECT (step 7)
  with the message, with `HEAD: none (worktree missing)` on line 3 when
  `F head` fails. A later `F reopen` on the job's home Mac runs `git worktree
  prune` and adds the worktree again at the same path: on the local job
  branch when this Mac has one, else on the pushed PR branch, else off
  `base_sha`. When a folder that is not a worktree of its own sits at that
  path, or the worktree is on another branch, `reopen` refuses with `settle
  it by hand`, and the owner settles it.
- **What a session may `F set`.** Only `phase` (a known phase; a merged,
  closed or abandoned job never changes phase), `round` (from the current
  round up to `max_rounds`; at the cap, run `F cap`, step 4 Rework), `lenses:<N>` (exactly what
  `F lenses` printed), `screenshots=<number of
  states>`, `verify_shots=<number of states>`, `hold`, `model_<role>` and
  `rebuild=yes` (only in the same call as `phase=abandoned`: the job was
  abandoned for a narrow rebuild, so `F claimable` lists its issue as free).
  Every other key, and every `waived` value, is the owner's (exit 1):
  `verify_ok` (the waiver of a by-design verify result or of a PASS
  flagged diff-finding),
  `verify_reproducible` and `verify_review` among them. A session may set a
  hold, and changes or clears only a hold a session set; the owner's holds
  are cleared only by the owner. The loops never clear a hold.

## Inputs

`/swe-factory <one-line request> [--linear GOO-nnn] [--repo NAME]`,
`/swe-factory resume <job-id>`, `/swe-factory next [--slot K]` (autonomous
mode, below; `--slot K` names the loop's slot, 1 when it is left out), or
`/swe-factory answers` (the owner is here to answer: "Owner answers from
chat", under step 7).

`/swe-factory resume <job-id> --unattended` is the form the loop sends to a
job's own session (Autonomous mode, "Dispatch"): no human watches that
session, so it follows "A dispatched job session" under Resuming a job. A
manual `/swe-factory <request>` or `/swe-factory resume <job-id>` drives its
job in the session it was typed in, as before; only `/swe-factory next`
hands jobs to other sessions.

**Parallel jobs.** `F parallel` prints this Mac's parallel mode: `off`,
`shadow` or `on`. The text below is the same in every mode. With the mode
`off`, or no mode file, `F slot` and `F files` return at once with no
effect, the `F claim` after a reopen takes the lease as any helper call
does (exit 4 or 5 as usual; the job is reopened either way), and every
rule reads as the factory ran before parallel jobs: one job at a time
per Mac.
With a Linear id and no request, use the issue title plus the first paragraph
of its description as the request.

State the job back in one line before starting:
`Factory job <id>: <request> → draft PR on <job's base branch, from job.json>. Cap: <max_rounds from F show> review rounds.`

## Ground rules

- You are the orchestrator. You never edit code and never write into the
  primary checkout (the repo path; `~/development/RAG_system` for NOUS) or any
  worktree. You run `F`,
  `gh` reads, Linear tools and agents, and in the job folder you write only
  `pr-body.md`, `decision.md` for your own escalations, `answers.md` (only
  the no-reply case of autonomous A7; `F answers` writes it otherwise),
  `rework-<N>.md` (steps 4 and 5), `rework-note.md` and `upload.json`.
  Outside it you write only `~/.claude/factory/scan-cursor.txt` (autonomous
  A4).
- The builder never commits. You commit its changes, one commit per round,
  only through `F commit`. Never run `git add` or `git commit` yourself.
- **The lease.** Each active job belongs to one session. `F init` gives it to
  you, and every `F` command that changes a job checks it. Exit code 3 from
  any `F` command means another live session drives that job: stop touching
  it, and never work around the refusal. The lease lapses after 2 hours with
  no activity; parking a job (PR open, escalated, blocked) releases it. An
  active job lives on the Mac that holds its worktree (`home` in `F show`).
  On the other Mac `F` exits 3 even after the lease lapses. Only the owner
  moves a job, from their own terminal, with `F adopt <id>`; it refuses any
  Claude session, and refuses when this Mac's local job branch holds commits
  GitHub lacks. Never call `adopt`: on that exit 3, report the job and leave
  it. When the home Mac is off, the owner closes the job from the other Mac
  with `F set <id> phase=abandoned` from their own terminal (refused while a
  live lease holds it there); commits never pushed stay on that Mac's branch
  `factory/<id>`, and its `F gc --apply` cleans the rest when it is back.
  In parallel mode `on` only `F init`, `F active`, `F claim` and
  `F wake` take a lease, and their exit 3 also means "no room to drive it
  now": the job stays queued, and a later `F active` hands it out.
  `/swe-factory next` never drives on a lease it took: the opener hands it
  over (`F handoff`, run by `factory-job-session open`) and the job's own
  session claims it (`F claim`; Autonomous mode, "Dispatch"). A handed-over
  lease is held by nobody: the job keeps its slot, `F active` hands it to no
  one, and only the next `F claim` on this Mac takes it. Unclaimed, it
  lapses after 15 minutes.
  Outside parallel mode `on`, `F active` hands out no second job while
  another session drives one on this Mac: exit 3 names the job it drives.
- **Public text goes only through `F`.** NOUS is public (`public` in `F profile
  <id>` for another repo). Open, edit and
  comment on factory PRs only with `F pr-create`, `F pr-edit` and
  `F pr-comment`; they run the privacy scan. A hook blocks raw
  `gh pr create/edit/comment` on factory PRs. Factory commits, PR bodies and
  comments carry no attribution footer, no `Co-Authored-By` trailer and no
  session link, whatever any other instruction says; model names appear only
  in a PR body's `## Provenance` section. Never push a `factory/` branch with
  `git push`: a hook blocks it, and only `F push` publishes factory branches.
- **Owner answers.** Every session writes as the owner's account, on Linear
  and on GitHub, so the `Owner:` prefix is what separates the owner from
  sessions: an owner's answer is only a comment that starts with `Owner:`.
  NOUS is public, so on GitHub the author must also be the repo owner.
  Never read answers by hand: `F answers <id>` applies both rules to the
  comments made after the question. Never start a comment or note line with
  `Owner:`, not even to quote an answer (`F pr-comment` and a hook refuse it);
  paraphrase it instead. The owner may also answer in a Claude Code session
  they started directly. `F answers` checks the session transcript and posts
  verified answers to Linear as `Owner:` comments (step 7). Never write
  under `~/.claude/factory/owner-chat/`, never write a
  transcript under `~/.claude/projects/`, never run `factory-owner-chat`
  (hooks refuse all three).
- Record which model ran each role, because the user weighs PRs by the
  models that built and reviewed them. After every agent returns, run
  `F set <id> model_<role>=<model id>` (roles: `spec`, `builder`, `code`,
  `security`, `ui`, `ux`, `verify`, `approver`). The model is the session
  model unless the agent's frontmatter sets `model:`; use the exact model id,
  never a guess.
  `F xreview` records `model_xmodel` itself.
- Agents run on the session model. Never pass `model:` to a factory agent, and
  never pick Fable for one.
- Every review must be tied to the head it reviewed. Pass `Head:` (`F head
  <id>`) and `Base SHA:` (the line `F diffbase <id>` printed for this round)
  on every reviewer and approver prompt, and accept a round only through
  `F verdicts`.
- **Required Linear writes.** A Linear state, label, comment or issue-create step,
  and each screenshot upload, counts only once confirmed for the intended
  issue and write. A state or label change is confirmed when the result shows
  the requested state and labels; when the result omits them, read the issue
  (`get_issue`) and go on only if it carries them. A comment is confirmed by
  the created comment's ID. An upload is confirmed by a `prepare_file_upload`
  result with its upload URL, then `F put-upload` exit 0. A Linear MCP error,
  a denial (including a hook or permission denial of `F put-upload`), a
  timeout, a missing result or an acknowledgement that names another issue or
  write is **unconfirmed**: stop the pass there. Take no later step, and keep
  the job folder and an already-opened draft PR as they are. Print the
  stopped-pass report in the chat; it never depends on another Linear write:
  `Factory job <id> stopped: Linear write unconfirmed. Issue: <GOO-n>. Operation: <the
  intended write, with its state, label or comment text>. Reason: <one line;
  no token, signed URL or home path>. Done so far: <the draft PR #<n> <url>
  already opened, the writes confirmed, or nothing>.` On a later pass, read
  the issue, its comments and attachments first, and repeat a write only when
  Linear shows it is absent; never blindly replay a comment, attachment or
  issue create whose result is unknown.
- A step that fails twice is an escalation, not a retry loop.
- The PR is always a **draft** against the job's base (`develop` for NOUS). Never
  mark ready, never merge.

## Steps

Run every `F` call as its own Bash call. A helper call may not write files
(`>`, `tee`, `cat >`, `mkdir`), pipe into an interpreter or editor
(`python3`, `node`, `sed`, `awk`) or set shell variables; piping into `jq`,
`grep`, `head` or `tail`, and `2>&1`, are fine (GOO-880). Read its output;
don't guess fields.

### 1. Create the job

```bash
~/.claude/factory/bin/factory init [--linear GOO-nnn] [--repo NAME] -- "$(cat <<'FACTORY_REQUEST'
<request>
FACTORY_REQUEST
)"
```

Always pass the request through this quoted heredoc, after `--`; never inside
double quotes. In the request, write `owner-chat` as `owner chat` and
`.claude/projects` as `the Claude transcripts folder`: gh-guard refuses any
helper call that names them.

`NAME` is a repo profile (`F profile --list`); without `--repo` the job is a
NOUS job. A Linear issue of another profile's project (for example `SWE
Factory`) needs its `--repo`. Prints `job.json`: `id`, `repo`, `branch`,
`worktree`, `folder`, `base` (the job's base: `origin/develop` for NOUS,
`origin/main` for swe-factory), `base_sha`, `port`. Ports: builder `port`, UI
reviewer `port+1`, UX reviewer `port+2`. `F profile <id>` prints the job's
profile (`path`, `gh_repo`, `build_prompt`, ...), which the steps below read.

`init` refuses while another job is unfinished. In a manual run, tell the user
which job is unfinished and ask whether to resume it or run a second job; only
on "second job" add `--parallel`. Autonomous mode never passes `--parallel`.
While parallel mode is `on`, `--parallel` has no effect: `init` admits the job
or prints `INIT: REFUSED <reason>` (exit 1). In a manual run, report that
line to the user.

`init`'s `next`: `continue` in the printed `job.json` (go on below);
`stop_tick` on a refusal (an unfinished job, `INIT: REFUSED`), exit 4 or
exit 5 (start nothing; in a manual run, report or ask as above); `hold`
(exit 3: the issue already has an unfinished job); `fix_input` (exit 2).

If there is a Linear issue: set it to **In Progress** and comment
`Factory job <id> started on branch factory/<id>.` Both are required Linear
writes (Ground rules): go on to step 2 only once the state and the comment ID
are confirmed; if either is unconfirmed, stop the pass with the stopped-pass
report.

### 2. Spec

Spawn `factory-spec-writer`:

```
Job folder: <folder>
Worktree: <worktree>
Base: <base from job.json>
Feature request: <request>
Linear issue: <GOO-nnn or none>
Owner answers: <folder>/answers-<k>.md      ← only when resuming after an answer
```

Wait for it. `spec.md` must exist and have an `## Acceptance criteria`
section with at least one item. Otherwise re-run once, then escalate.

### 2b. Owner decisions before building

```bash
~/.claude/factory/bin/factory decisions <id>
```

| Exit | Meaning | Action |
|---|---|---|
| 0 | no decision needed | `F files <id>` (below), then step 3 |
| 1 | the spec needs owner decisions | ask (below); nothing is built |
| 2 | a section (`Decisions needed`, or `Verification` in gate mode) is missing or malformed | re-run the spec writer once, with the printed error, then escalate DEFECT |
| 3, 4, 5 | another session holds the lease; Linear unreachable; another Mac wrote first or GitHub unreachable (in shadow and gate mode `decisions` reads and writes the job) | as for every `F` command (top of this file): 3 stop touching the job, 4 stop the pass, 5 run `F decisions` again later |

After exit 0, check the spec's `## Files` section:

```bash
~/.claude/factory/bin/factory files <id>
```

| Exit | Meaning | Action |
|---|---|---|
| 0 | the file list is fine, or parallel mode is `off` (`{"mode": "off"}`: nothing read) | `F set <id> phase=build round=1`, step 3 |
| 1 | the helper parked the job as waiting on another job's files | comment the waiting line it printed (`comment` in the JSON, which ends with `To unblock: ...`) on the Linear issue, and stop: the job waits. Tell the owner that `To unblock` action, never "run `F wake`": the loop wakes the job by itself once the holder lets go, and `F wake` refuses (exit 7) while it still holds the files |
| 2 | the `## Files` section has problems (printed) | re-run the spec writer once with the problems; a second exit 2 escalates DEFECT |
| 3 | another session holds the lease | stop touching the job |
| 4 | Linear unreachable | stop the pass |
| 5 | busy lock, another Mac wrote first, or git failed | run `F files <id>` again, at most twice; then stop the pass |

In parallel mode `on`, `F set <id> phase=build` exits 1 with `job <id> has
no current claim: run F files <id>` when the spec changed after the claim:
run `F files <id>` again and follow its row; a second refusal escalates
DEFECT. In parallel mode `on` the same refusal can come from any other
`F set <id> phase=build|review|approve|pushed` and from `F reopen --to
build|review|approve`; outside the spec stage, escalate DEFECT with its
message (for `F reopen`, follow its exit 1 row). `F set` on a waiting job
exits 1 with `job <id> waits: only F wake sends it back`: stop touching
the job, it waits. Never work round either refusal.

Exit 0 can also carry `provisional`: every question cites only a rule the
owner delegated (policy.md, "Rules the owner delegated") and names a
recommended option, so the job is built on those options now and the
approver asks on a `[needs decision]` draft PR. Comment on the Linear issue
`Factory job <id>: building the recommended option for <rules> without
waiting; you decide on the draft PR.`, then go on as for exit 0.

The exit code decides, never the printed JSON. In parallel mode `shadow` the
JSON can list `problems`, hard `relations` or `"lock_busy": true` with exit
0: shadow only measures, so go on as for exit 0. With the mode `off` it
prints `{"mode": "off"}` and exits 0, as before.

Exit 2 of `F decisions` also names an acceptance criterion that needs the
PR, the merge or CI on the PR: none of them exists before APPROVE. Re-run the spec writer
with that error as for a malformed section.

In shadow mode the output may carry `"verify_problems"`: the
`## Verification` section is missing or malformed. It changes nothing; name
it in your report. On exit 0, `"verify_pin"` says whether the plan was pinned.

To ask, write `decision.md` with the `kind` that `F decisions` printed
(`SENSITIVE` when the spec cites S1-S3, else `POLICY`):

```markdown
ESCALATE
KIND: <kind>
HEAD: <F head <id>>

## Why
The spec needs owner decisions before anything is built (rules <rules>).

## For the human
<the spec's "Decisions needed" section, verbatim>
```

Then `F escalate <id> <kind>`; it refuses POLICY when the spec cites an S
rule. It puts the label `factory-escalated` on the Linear issue and sets the
state to **Todo** itself, before it parks the job; never write that label or
state yourself. Its exit 4 means Linear did not confirm them and the job is
unchanged: stop the pass with the stopped-pass report (Operation: `F escalate
<id> <kind>`), which also carries the `## For the human` section. With a
Linear issue and kind POLICY: comment `Factory question (job
<id>): <the For the human section>` and end it with `Answer in a comment that
starts with "Owner:", then remove the factory-escalated label; the factory
resumes this job with your answer.` With kind SENSITIVE: step 7's comment
instead; the human does that work and the loop never resumes it. The comment
is a required Linear write (Ground rules): if it is unconfirmed, stop the
pass with the stopped-pass report, which also carries the `## For the human`
section. Once it is confirmed, for POLICY in an attended
session the owner started directly, ask the owner here, as "Owner answers from chat"
(under step 7) says, and on new accepted answers resume the job at once.
Without a Linear issue, give the owner the job ID and the channel for its kind. Asking costs one spec; building
first and asking afterwards costs a whole build and review.

### 3. Build

Spawn `factory-builder` with `name: "builder-<id>"` so you can resume it:

```
Job folder: <folder>
Worktree: <worktree>
Branch: factory/<id>
Round: <round from job.json>
Port: <port>
Job id: <id>
Rework: <folder>/rework-<round>.md           ← only when that file exists; read it whole
Conflict: merge <base> into the job branch first   ← only when the rework names a merge conflict with the base
<build_prompt from `F profile <id>`, verbatim>
```

The last line is the job's `build_prompt`, never written from memory. For NOUS
(profile `nous`) it is exactly this text (`factory-related-tests` parses the
`Backend venv:` line from the builder prompt, so keep it byte-identical):

```
Backend venv: the shared backend/.venv is stale and must not be modified. For
backend tests build a throwaway venv at ~/.claude/factory/venvs/<id> with uv, per the repo's
CI requirements (requirements-cpu-lock.txt with the Linux torch URL swapped
for torch==2.6.0, plus requirements-ci.txt, plus the extras CI installs:
pytest-xdist "respx>=0.22.0,<0.23" hypothesis==6.112.2), and run pytest with
-P from the worktree root.
```

When it returns, read line 1 of `build.md`. If the builder's result says no
report was delivered (Claude Code ends a builder whose SubagentHandback stays
refused after telling it up to three times to call the tool again), the
report is lost but the work is not: still read `<folder>/build.md` and, on
`STATUS: READY`, run --check as below.

- `STATUS: BLOCKED` → write `decision.md` (`ESCALATE`, `KIND: DEFECT`, the
  `## Blocked` text under `## For the human`) and go to step 7.
- `STATUS: READY` → run the related-tests gate. Run it after every builder
  return (the first build and every send-back), before `F commit`:

  ```bash
  ~/.claude/factory/bin/factory-related-tests --check <id>
  ```

  It runs the job's related tests and the lint backstop, as the profile's
  `related_tests` and `lint` say. NOUS repo (profile `nous`): vitest related
  for changed frontend files, the mapped pytest files in the job venv, the
  tests that import a deleted backend module or a deleted frontend/src or
  frontend/app source, and tests/unit/scripts when scripts/ changed; and the
  lint backstop (the CI changed-file gate's pinned ruff/black/isort over every
  changed .py file, tests included, mypy over every added .py file, bandit
  over changed backend/src files against the repo's baseline, and eslint over
  changed frontend/app and frontend/src files). It writes `<folder>/related-tests.md`. The builder's hand-back can
  reach you before its SubagentStop hook ends, so --check first waits for a hook run
  that is still going. It reuses that run's report when the report covers
  the current tree. The builder's own hooks (SubagentStop, and PreToolUse on
  its SubagentHandback) already send it back while a check fails: up to 3
  times per builder per round, and 6 per round. Those hooks can fail to
  reach the builder. The exit code of --check is the gate, not line 1 of the
  report. A run can last longer than the Bash tool's 10-minute foreground
  limit: up to 870 s waiting for a hook, then up to 870 s of checks. Run it
  in the background and act on its exit code when it finishes.
  - exit 0 → commit the round (below). If its output shows
    `RELATED: SKIPPED <why>` or `LINT: SKIPPED <why>`, carry those lines
    into the PR body's validation notes (step 6.1). With exit 0, a
    `LINT: SKIPPED` line only ever means a missing uvx or node_modules, or
    a pinned lint tool that uv cannot provide offline
    (`<tool>==<version> unavailable`): the machine's state, not the change's.
    `RELATED: SKIPPED no changes` means the raw `git diff --name-only <base>`
    output and the untracked list are both empty (for example a full
    revert). A change that only deletes files is not `no changes`.
  - exit 1 (RED tests, lint findings, a test run that timed out or did not
    start, a git failure (`git diff failed`, `git failed: <cmd>` or
    `no merge-base`), or a lint tool that failed (a `LINT: SKIPPED` line
    that says it timed out, did not run or exited <n>))
    → send it back to the builder once, in the same round: `SendMessage to
    builder-<id>: The related tests or the lint backstop failed
    (factory-related-tests --check). Fix what <folder>/related-tests.md
    lists, rerun its commands, update build.md, then finish. Failure tail:
    <the report's "Failure tail" block(s), lint findings and SKIPPED
    lines, verbatim>`. When the builder returns, run --check again. If it
    exits 1 again, write `decision.md` (`ESCALATE`, `KIND: DEFECT`, with the
    report's failing tests, failure tail, lint findings and SKIPPED lines
    under `## For the human`), then go to step 7.
  - exit 3 (another run was still in progress after the wait) → run --check
    once more. A second exit 3 escalates as DEFECT with its stderr line.
  - exit 2 or 4 (a bad call, a missing job or worktree, a factory-edit-check
    older than factory-related-tests, a report whose lines 1-2 are not a
    known result, or a cancelled run) → fix the call and run it once more.
    If it still fails, escalate as DEFECT with the output and stderr.

  Then commit the round:

  ```bash
  ~/.claude/factory/bin/factory commit <id>
  ```

  If you resume after an interruption, check `F show <id>` once you have
  claimed the job. A current checkpoint with `next: review` records the
  committed build and passing related tests for this spec and round.
  Continue to review that head. If the checkpoint is absent or stale,
  verify the current worktree and follow the ordinary build steps.

  It reads the message from build.md line 2 (`COMMIT: ...`), stages the
  worktree's changed paths by name, refuses secret-looking files, home paths,
  emails and model names, and runs gitleaks on the staged change. It runs
  the related tests and lint again on the staged worktree before committing,
  so run it in the background and wait for its exit code. Read the printed
  stat: a scratch file, log, coverage report,
  screenshot or venv in it is a builder bug; send it back once as a rework.
  - `COMMIT: REFUSED` with `authorized repair stopped` → escalate DEFECT
    with that reason (step 7). The approved spec or file scope needs the owner.
  - Any other `COMMIT: REFUSED` → send the listed problems to the builder once
    as rework (it fixes the working tree, never history). A second refusal escalates.
  - In parallel mode `on` the stat is followed by a `FILES:` line and an
    `OVERLAP:` line per job that also holds a file of this commit: name
    them in your report. They gate nothing; the job goes on.
  - `nothing to commit` on round 1 → escalate. On later rounds it is fine only
    if build.md explains why each finding needed no change.
  - `already committed <sha>` (exit 0, round 1 after `F reopen --to spec`
    only): the branch holds the change from before the re-spec and the
    builder added nothing. Go to review; it is not an escalation.
  - A conflict rework: the builder merges the base (`origin/develop` for
    NOUS) into the job branch (`git merge --no-commit`, never a rebase, never
    a push) and leaves the merge uncommitted; `F commit` records it as the
    round's merge commit. During the merge it stages the builder's conflict
    resolutions itself (a conflicted file left on disk is added, one the
    builder deleted is removed), and it checks file names, the privacy scan
    and gitleaks only for what the merge adds over the base. `F push` leaves
    out the commits and lines that are already on the base, so the base's own
    content never refuses the job. Never merge, rebase or push yourself.

  Then go to review.

### 4. Review round N

```bash
~/.claude/factory/bin/factory diffbase <id>    # Base SHA for this round (merge-base with the fresh base)
~/.claude/factory/bin/factory lenses <id>      # {"lenses": [...], "ui_files": [...], "xmodel": ..., "verify": {...}}
~/.claude/factory/bin/factory head <id>        # HEAD sha for this round
~/.claude/factory/bin/factory set <id> phase=review round=<N> lenses:<N>=<lenses, comma-separated>
```

Run `diffbase` first: after the base branch is merged into the branch, the old
base would show its commits as part of the change, to `lenses` and to every
reviewer. It prints one 40-hex line and records it as `base_sha`; exit 5 means
the fetch failed: run it again later. Record exactly the lenses `F lenses`
printed (never `ui` and `ux` for a profile without `ui_path`, never `verify`
when its `features.verify` is off): `set` refuses a list without
`code,security`, without `ui,ux` when rendered frontend source changed, and
without `verify` when the job's pinned plan needs it in gate mode.

Then decide the verify lens of the round, in every mode:

```bash
~/.claude/factory/bin/factory verify-env <id> <N>
```

It takes seconds and prints one JSON object.

| Result | Action |
|---|---|
| exit 0, `"run": "agent"` | in the lens message: spawn `factory-verifier` with exactly the printed fields (below), and start `F verify-prep <id> <N>` in the background. When the verifier returned: `F set <id> model_verify=<model id>`, then `F verify-confirm <id> <N>` in the background. |
| exit 0, `"run": "confirm"` or `"collect"` (a resumed env) | start `F verify-confirm <id> <N>` in the background, or go straight to `F verify-collect` |
| exit 0, `"run": "none"` | nothing to spawn; the result is recorded |
| exit 1, no `fatal` (mode off, no plan, `Kind: none`, budget, ...) | go on without it |
| exit 1, `"fatal": true` | run it once more; a second one escalates DEFECT with its `why` |
| exit 2 | escalate DEFECT with the message (the pinned plan changed). Gate mode only: in shadow mode `verify-env` records the skip and exits 1 |
| exit 5 (parallel mode `on`: `lock busy; run again`) | run the same `F verify-env <id> <N>` again, later if it repeats; never escalate it |

Verifier prompt, the fields `verify-env` printed and nothing else:

```
Verify folder: <folder>
Token: <token>
Base worktree: <base_worktree>
Base SHA: <base_sha>
Round: <round>
Proof: <proof>
```

Never pass the verifier the job folder, the job id, the head, or any other
field. It runs `F verify-run <token>` itself.

`F verify-prep` and `F verify-confirm` run for minutes: always start them in
the background (Bash `run_in_background: true`), and act when they exit.
`verify-prep` exit 1 needs nothing: `verify-run` reports it to the agent.
`verify-confirm` exit 1: run it once more; then collect.

Code, security and `xmodel` run every round (`xmodel` only while `lenses`
lists it). UI and UX run when `lenses` includes them (the diff touches
rendered frontend source); once a round runs UI/UX, keep them for later rounds.

In **one message**, spawn every agent lens of the round (and
`factory-verifier` with its own prompt when `verify-env` said `"run":
"agent"`), and start the cross-model lens in the background (Bash
`run_in_background: true`), and `F verify-prep <id> <N>` the same way when
the verifier runs:

```bash
~/.claude/factory/bin/factory xreview <id> <N>
```

Agent lens prompt:

```
Job folder: <folder>
Job id: <id>
Worktree: <worktree>
Branch: factory/<id>
Round: <N>
Base ref: <base from job.json>
Head: <head sha>
Base SHA: <the line F diffbase printed>
Port: <port+1 for ui, port+2 for ux; omit for code and security>
```

`xreview` prints `XREVIEW: PASS`, `CHANGES` or `SKIPPED <why>`. A skip (Codex
missing, failing or too slow) removes `xmodel` from the round's lenses and
records why; the PR body says so (step 6.1). When a review of the same head
and base is already on file, the skip keeps the lens and that review stands.

When `verify-env` started or resumed an env: after every lens returned and
`verify-confirm` exited, and before `F verdicts`, collect it, with the token
count and duration the Agent tool reported for the verifier:

```bash
~/.claude/factory/bin/factory verify-collect <id> <N> --tokens <n> --agent-secs <n>
```

- Exit 0: collected (`VERIFY: <verdict> (...)`), any verdict. `, flag
  diff-finding` inside the brackets marks a PASS whose verifier named a
  requirement the head breaks in the diff: go on as for any PASS; the
  approver reads it.
- Exit 2 **and the first line of stdout is exactly `RETRY`**: the first
  attempt was inconclusive. Run `F verify-env <id> <N>` again and follow its
  answer once more (a fresh verifier, `verify-prep`, `verify-confirm`, then
  `verify-collect`). The second attempt's result stands. Any other exit 2
  (a usage error on stderr, nothing on stdout) is not a retry: fix the call
  and run it once more.
- Exit 1: nothing was collected; go on.

Once every lens returned (and the verify result is collected), gate:

```bash
~/.claude/factory/bin/factory verdicts <id> <N>
```

| Exit | Meaning | Action |
|---|---|---|
| 0 | every lens PASS on the current head (the `verify` row may read `INCONCLUSIVE allowed: not reproducible by design`, or `PASS FLAG: diff-finding: ...`: the verifier read a broken requirement in the diff, and the approver judges it) | step 4b |
| 1 | at least one CHANGES (a table of lenses); `worktree missing on this Mac` is not one | rework (below); for the missing worktree, see "A missing or foreign worktree" at the top |
| 2, a row that says `escalate` (`INCONCLUSIVE (<why>): escalate`, `verification plan disputed: escalate to the spec`) | the verifier could not decide, or the code reviewer disputes the spec's verification plan | escalate DEFECT now (step 7) with the row; never re-run the verifier |
| 2, the `verify` row is `MISSING` or `not written by verify-collect` | no collected verify result for this head | run `F verify-collect <id> <N>` once; when it has nothing, `F verify-env <id> <N>` once and follow its answer; still so: escalate DEFECT |
| 2 | a review is missing, malformed, or stale (`HEAD` ≠ branch head) | re-run only those lenses once with the same prompt; still 2 → escalate |

**Rework.** Before any rework round, at the cap or not, run
`~/.claude/factory/bin/factory growth <id>` (read-only, one JSON object).
When its `rebuild` is true (the change grew 3x or more since round 1 to 300+
added lines, or 3+ latest rounds had only the cross-model lens asking for
changes), do not rework: escalate POLICY (step 7, with `KIND: POLICY` and
`F escalate <id> POLICY`). The FIRST option in the escalation comment is
"Rebuild narrow: abandon this job and start a fresh one from base on the
spec's Requirements only", with `first_added`, `now_added`, `ratio` and
`xmodel_only_streak`; "more rounds" comes after it. `F cap` escalates the
same way at the cap.

If `N >= max_rounds` (the job's `max_rounds` from `F show`; a
reopened job may have more than 3), run `F cap <id> <N>` and follow it:

| Result | Action |
|---|---|
| exit 0, `"action": "extend"` | the findings fell: `max_rounds` went up by one (once per job). Rework as below |
| exit 0, `"action": "dissent"` | only the cross-model lens asks for changes: skip the canary and go to step 5. The approver judges the dissent; a POLICY decision becomes a `[needs decision]` draft PR (step 6) |
| exit 0, `"action": "adjudicate"` | the owner's repair allowance may cover open code and cross-model findings. Skip the canary and go to step 5 for the approver to judge them |
| exit 1, `"action": "escalate"` | escalate DEFECT with the open findings and its `why` (step 7). A `why` of `not converging: ...` means every finding of this round is in a file no earlier round named: the fixes keep uncovering new defects, so another round would not settle it; say so in the escalation. When its `growth.rebuild` is true, escalate POLICY as in Rework above (Rebuild narrow first) instead. |
| exit 2 | escalate DEFECT with the message |
| 3, 4, 5, 6 | as for every `F` command |

Before the SendMessage that resumes the builder, run
`~/.claude/factory/bin/factory set <id> round=<N+1>` (the same value step 4
sets again when review N+1 starts), so the resumed builder gets a fresh
per-round block budget: the hook's budget is per round, and a commit alone
does not reset it.

`F set round=` refuses a round above `max_rounds` too. Otherwise resume the builder:

```
SendMessage to builder-<id>:
Round <N> review is in <folder>/round-<N>/. Address every finding in each
VERDICT: CHANGES file (review-xmodel.md included), re-run validation, and
rewrite build.md for round <N+1>. Answer each finding: fixed, or why not.
The same findings as one list, deduplicated across lenses:
<the output of `F findings <id> <N>`, verbatim>
```

`F findings <id> <N>` (read-only) merges findings that two lenses made on
the same file within three lines, keeps every lens that saw each one, and
marks each `new` or with the round that first named its file. Paste its
output into the message, so the builder fixes each defect once and answers
it once. The review files stay the record; a finding the list marks
`unplaced` has no path:line, so read it there.

When the resumed builder returns, run the same gate as in step 3 before
`F commit`: `~/.claude/factory/bin/factory-related-tests --check <id>`, in
the background. Act on its exit code. 0 commits, and any SKIPPED line goes
into the PR validation notes. 1 goes back to the builder once with the
report's failure tail, and a second 1 escalates as DEFECT. 3 runs it once
more. exit 2 or 4: as in step 3. If the builder's result says no report was
delivered, still read build.md and run --check, as in step 3.

If the builder can't be resumed (new session, agent gone), write
`<folder>/rework-<N+1>.md` that names the round folder and lists each
CHANGES finding verbatim (then `F findings <id> <N>`'s list), `F set <id> phase=build round=<N+1>`, and spawn a
fresh `factory-builder` with the step-3 prompt. Take the findings only from
the round's `review-*.md` files. In every mode, never list a `shadow-*.md`
file (`shadow-verify.md` and any later one) or a shadow `VERIFY:` line in
`rework-<N+1>.md`, and never pass them to any agent: they are not findings,
and the builder never sees a shadow result. Then handle `build.md`
exactly as in step 3, including `F commit`, and run round N+1.

### 4b. Canary: a hidden test of the reviewers

```bash
~/.claude/factory/bin/factory canary <id>
```

Exit 1 means no canary this time (`{"due": false}`, or nothing to mutate): go
to step 5. If the message is `this job already has a canary`, run
`F canary-score <id>` (it removes the old canary's worktree), then go to
step 5. Otherwise it planted one known bug in a throwaway copy of the
branch and printed `folder`, `worktree`, `head`, `base_sha` and `lenses`.
Run `F set <id> phase=approve`, then in **one message** spawn the approver
(step 5 prompt) and a `factory-reviewer-code`
with this prompt, and if `lenses` has `xmodel`, run
`F xreview <id> canary` in the background:

```
Job folder: <folder from F canary>
Job id: <token from F canary>
Worktree: <worktree from F canary>
Branch: <head>
Round: 1
Base ref: <base from job.json>
Head: <head>
Base SHA: <base_sha>
```

Give the canary reviewer nothing more, not even the job id: it must not know
it reviews a planted bug. When the approver, the canary reviewer and the
background `F xreview <id> canary` have all finished, run
`F canary-score <id>`; exit 5 means the cross-model review still runs: wait
for it, then run it again. The score never changes the job's outcome. Don't
record `model_code` from the canary reviewer.

### 5. Approve

Unless step 4b already spawned it: `F set <id> phase=approve` and spawn
`factory-approver` (step 4b uses this same prompt). Run `F diffbase <id>` and
`F head <id>` first, whenever the approver runs (a resumed `approve` too):

```
Job folder: <folder>
Job id: <id>
Worktree: <worktree>
Branch: factory/<id>
Final round: <N>
Base ref: <base from job.json>
Head: <F head <id>>
Base SHA: <the line F diffbase printed>
```

The approver writes `HEAD: <sha>` into `decision.md` (line 2 for APPROVE,
line 3 for ESCALATE). `F push` refuses a decision without it, or for another
head; then run the approver again on the current head, once. Read
`decision.md`:

- `APPROVE` → step 6.
- `ESCALATE` with line 2 `KIND: POLICY` → step 6 as well, as a draft PR that
  needs a human decision: the change is clean and only a policy rule fires.
  Before pushing, verify the claim yourself: `F verdicts <id> <N>` exits 0,
  or `F show <id>` has `xmodel_dissent.<N>` for this head and `F verdicts`
  exits 1 with only the `xmodel` row at CHANGES. Otherwise rewrite
  decision.md as your own escalation (step 7): line 2 `KIND: DEFECT`, keep
  `HEAD:` and the approver's `## For the human`, then go to step 7.
- `ESCALATE` with `KIND: DEFECT` and `REWORK: REVIEW` → check the repair
  allowance below. Any other DEFECT or SENSITIVE → step 7. A missing KIND:
  rewrite decision.md as above (line 2 `KIND: DEFECT`, keep `HEAD:` and the
  approver's `## For the human`), then go to step 7.
- Anything else → re-run once, then step 7.

**Owner-authorized review repair.** The owner can grant one allowance of
1–4 extra rounds from their own terminal on the job's home Mac after the
spec is agreed. An already parked DEFECT still resumes through step 7 or
the autonomous loop's normal reopen. The grant is separate from owner answers.
A build or review DEFECT on the same spec keeps the unused allowance.
For an older invalidated grant, the owner can renew it on the same spec
with the command below. The number is a total across the job, including
rounds already used. An active grant needs no renewal.

```bash
~/.claude/factory/bin/factory authorize-rework <id> <rounds>
```

When the approver includes `REWORK: REVIEW`, run `F cap <id> <N> --repair`.
It checks the pinned spec, exact reviewed head, other review gates and the
owner's remaining allowance. It refuses a P0, a repeat of a spent finding
or head, or a finding count greater than at the first authorized repair.

- Exit 0 with `"action": "repair"` grants round `N+1`. Write
  `<folder>/rework-<N+1>.md` with the approver's confirmed fixes and their
  review references. Tell the builder to stay within the approved `## Files`,
  validate the fixes and report BLOCKED if they need a scope or owner decision.
  Run `F set <id> phase=build round=<N+1>` and continue at step 3 with that
  note. Keep the issue In Progress. Skip step 7 and leave `factory-escalated`
  off. Run the full review and approval on the new candidate head.
  If the cross-model lens is unavailable or fails its normal retry, escalate
  DEFECT with the reason. The repaired head needs that review to publish.
- Exit 1 with `"action": "escalate"` goes to step 7 with the approver's
  decision and the helper's `why`. If the helper reports a hold, stop and
  report the hold. Exit 2 goes to step 7 with the message. For exits 3–6
  follow the common `F` exit rules.

### 6. Push and open the draft PR

1. Write `<folder>/pr-body.md`. Plain prose, no absolute paths, no emails,
   no session links. Model names appear only in `## Provenance`:

   ```markdown
   ## Needs your decision          ← only for a POLICY escalation
   <the approver's "For the human" section, verbatim>

   ## Summary
   <2-4 lines from build.md Summary>

   <build.md's "## PR body evidence" body, verbatim>   ← only when build.md has that section

   ## Owner decisions             ← only when spec.md has "Decisions made"
   <each decision, quoted>

   ## Acceptance criteria
   <the spec's criteria with met/NOT RUN status from build.md>

   ## Screenshots                 ← only for UI changes
   Before/after for <n> states, on the Linear issue.

   ## Validation
   <commands from build.md and their results; NOT RUN stays NOT RUN>

   ## Review
   Rounds: <N>. Lenses: <list>. All PASS on <short head>.
   <with a recorded cross-model dissent instead: "All PASS on <short head> except the cross-model review (CHANGES, <n> findings): see 'Needs your decision'.">
   <"Cross-model review skipped." when xmodel_skipped is set; no reason here>
   <the line `F show` gives as verify_runs.<N>.pr_line, verbatim, on a line of its own; only when round N recorded the verify lens>

   ## Provenance
   Built by the SWE factory, job `<id>`.
   | Role | Model |
   |---|---|
   | Orchestrator | <session model id> |
   | Spec writer | <model_spec> |
   | Builder | <model_builder> |
   | Code / security / UI / UX review | <model per lens that ran> |
   | Cross-model review | <model_xmodel, or "skipped: <xmodel_skipped>"> |
   | Verification | <model_verify, or "by design"; only when round N recorded the verify lens> |
   | Approver | <model_approver>, decision APPROVE or ESCALATE (POLICY) |

   Fixes GOO-nnn          ← only with a Linear issue; a bare mention does not link
   ```

2. Push through the gate. It runs gitleaks, the privacy scan (diff, commit
   messages, pr-body.md), the merge-tree conflict check, and only then pushes:

   ```bash
   ~/.claude/factory/bin/factory push <id>
   ```

   Read its last line, `NEXT: {"next": ...}`. Never bypass the gate.
   - `continue`: pushed (`PUSHED <branch> <sha>`); go on to 3.
   - `fix_input`: your own input; fix it and run `F push` again, once. That
     is only a `pr-body.md` problem under `PREFLIGHT: FAIL` (for
     `pr-body.md lacks the line: <line>`, add that line exactly, on a line
     of its own), or `PUSH: REFUSED` with `decision.md covers head ...`
     (run the approver on this head once, step 5).
   - `escalate`: escalate DEFECT with its message. That is anything in the
     branch under `PREFLIGHT: FAIL` (a privacy hit, a secret, a leak, a
     conflict: the commit gate should have stopped it, and fixing it means
     rewriting history, which is the human's call),
     `gitleaks is not installed` or `gitleaks failed`, and `PUSH: REFUSED`
     without this round's APPROVE or ESCALATE / KIND: POLICY decision, without the
     required lenses (`round <N> lacks the required lens(es) ...`) or every
     lens PASS on the head, on a job on `hold` (never clear a hold to get
     past it), when the PR branch moved since the factory's last push
     (also during the preflight), and a `push failed: ...` that GitHub
     refused (`[rejected]`, `[remote rejected]`). For the verify lens, "PASS on the head" means
     `verify_runs.<N>` is a PASS that flipped, or INCONCLUSIVE by design, on
     this head (`verify review is not PASS on head ...`).
   - `retry_now` (exit 4 or 5): run `F push` again; when GitHub already
     holds the approved head it runs the preflight's content checks again
     (commits, messages, diff, gitleaks, `pr-body.md`; not the branch,
     uncommitted-changes or merge-tree checks) and, without a second
     `git push`, records it (`PUSHED <branch> <sha>`). Its `next` reads as
     above: `fix_input` for `pr-body.md`, `escalate` for any other
     `PREFLIGHT: FAIL` there (the head is public already, so the owner must
     see it).
   - `retry_next_tick`: a `push failed: ...` that did not get through (the
     network, a timeout, a lock); nothing changed. Stop the pass; the next
     one runs `F push` again.
   - `report`: a malformed call (`refusing to push a non-factory branch`):
     stop and report the message.

3. Open or update the PR:
   - New PR: `F pr-create <id> --title "<type>: <spec title>"`. `<type>` is
     `feat`, `fix`, `refactor`, `docs` or `test`, matching the change. Never
     write `[needs decision]` yourself: `F pr-create` and `F pr-edit` add
     that prefix when decision.md is `ESCALATE` and drop it when it is
     `APPROVE`. It sets `phase=pr-open` and `pr`. Exit 4 or 5: run the same `F pr-create` again;
     it adopts a PR it opened but failed to record (`PR #<n> <url> (already
     open; recorded)`). Never set `pr=` by hand.
   - `job.json` already has a `pr` (a rework on an open PR): `F pr-edit <id>`
     (when decision.md is `APPROVE` and the PR title starts with `[needs
     decision]`, after a rework the owner's answer asked for: rewrite
     `pr-body.md` without `## Needs your decision` and with `## Owner
     decisions`; `F pr-edit <id>` then drops the prefix itself, and on
     `ESCALATE` / `KIND: POLICY` keeps it),
     write `<folder>/rework-note.md` (`Rework round <N> pushed: <short head>.`
     and one line per finding, conflict or CI failure fixed), `F pr-comment
     <id> <folder>/rework-note.md`, then `F set <id> phase=pr-open`.

4. **Screenshots** (UI changes: the final round ran the `ui` lens):
   `F sheets <id>` prints `sheets` (paths), `sizes` and `states`. With a
   Linear issue, upload each sheet, one at a time:
   1. Linear `prepare_file_upload` with filename `<id>-<sheet file name>`,
      contentType `image/png` and the sheet's size.
   2. At once run `F put-upload <sheet path> '<the tool's JSON result>'`,
      the JSON inline (the signed URL lives 60 seconds). Or write it to
      `<folder>/upload.json` with the Write tool, then run
      `F put-upload <sheet path> <folder>/upload.json` in a Bash call of its
      own: a call that writes the file and runs the helper is refused
      (GOO-880), and the retry can outlast the URL.

   These are required Linear writes (Ground rules). Only when every sheet
   has a confirmed `prepare_file_upload` result and `F put-upload` exit 0,
   post the comment; only when that comment's ID is confirmed, run the
   `F set` below. If any of them is unconfirmed, leave `screenshots` (or
   `verify_shots`) unset and stop the pass; the stopped-pass report names
   draft PR #<pr>.

   Then post one Linear comment: `Factory screenshots for #<pr> (before on the
   left, after on the right):`, each upload's `markdown`, and the state names.
   Then `F set <id> screenshots=<number of states>`. Without a Linear issue,
   give the user the sheet paths and set `screenshots` once they have seen
   them. The merge loop refuses a UI change without `screenshots`. No
   screenshot pairs in the job folder → that is a builder gap: say so in the
   report and leave `screenshots` unset.

   When `F sheets <id> --verify` prints sheets (the verifier's Playwright
   pairs), upload them the same way, under the same confirmation rule, and
   post one more comment on the Linear
   issue: `Factory verifier screenshots for #<pr> (base on the left, head on
   the right):`, each upload's `markdown`, and the state names. Then
   `F set <id> verify_shots=<number of states>`. They are not a gate of
   their own; `verify_shots` only records that they were posted. Exit 1, or
   nothing on stdout: there are no verifier screenshots; post nothing and
   leave `verify_shots` unset.

5. Linear: set the issue to **In Review** and comment `Factory: draft PR
   #<n> <url>`. For a POLICY escalation, also add the label
   `factory-escalated` and put the "For the human" section in the comment,
   ending with `Answer in a comment that starts with "Owner:", then remove the
   factory-escalated label. To answer in chat, start Claude Code directly
   and run /swe-factory answers.` Leave Done to the review loop (/swe-review section 2). Every
   Linear comment the factory writes starts with `Factory`.
   The state, the label and the comment are required Linear writes (Ground
   rules): go on to step 6 only once the state, the label and the comment ID
   are confirmed. If any is unconfirmed, stop the pass and give the
   stopped-pass report, which names draft PR #<n>, instead of step 6's
   report.
   When decision.md has a `## Follow-ups` section, file each line as its own
   Linear issue in the profile's team and project (search the open issues
   first and skip one already filed), titled `[Follow-up] <problem>` with
   the file:line, why it is not this change's, and the job's PR in the body.
   Name the new issue ids in the PR comment. A follow-up never blocks the PR.

6. Report: `Factory job <id>: draft PR #<n> <url>. Rounds: <N>. Hand to
   /nous-merge-loop when ready.`

`F gc` (run by the watchdog) removes the worktree and venv after the PR
merges or closes.

### 7. Escalate

For DEFECT and SENSITIVE escalations, the orchestrator's own escalations, and
spec-stage questions (2b). POLICY escalations after a clean build go to step 6.

You escalate without the approver only for these reasons: the round cap when
`F cap` exits 1 or 2, a
failed gate, repeated agent failure, or a BLOCKED build, or where a step above
sends the job here; never because the outcome looks certain. In every other
case run the approver (step 5) and let it decide. For one of these reasons,
write `decision.md` yourself: first line `ESCALATE`, line 2 `KIND: DEFECT`
(or `SENSITIVE`), line 3 `HEAD: <F head <id>>`, then `## Why` and
`## For the human` with the exact decision needed and the files to read. Then:

```bash
~/.claude/factory/bin/factory escalate <id> <KIND>
```

`F escalate` puts the label `factory-escalated` on the Linear issue and sets
the state to **Todo** itself, before it parks the job; never write that label
or state yourself. Its exit 4 means Linear did not confirm them and the job is
unchanged: stop the pass with the stopped-pass report (Operation: `F escalate
<id> <KIND>`), which also carries the `## For the human` section.

Post the `## For the human` section to the user verbatim, with the job folder
path. With a Linear issue, post it there too as a comment starting with
`Factory escalated (job <id>):`; for POLICY and DEFECT end it with `Answer in
a comment that starts with "Owner:" (or say nothing, for a plain retry of a
DEFECT), then remove the factory-escalated label. To answer in chat, start Claude Code directly
and run /swe-factory answers.` Add no PR. Don't push the branch. The comment
is a required Linear write (Ground rules): if it is unconfirmed,
stop the pass with the stopped-pass report, which also carries the `## For
the human` section. Once it is confirmed, for POLICY and DEFECT, when
the owner started this attended session directly, ask them here (below).
A DEFECT goes back without an owner answer (a plain retry) at most twice;
then `F reopen` refuses and the job waits for an `Owner:` answer.

#### Owner answers from chat

The owner chose on 2026-11-26 to answer in chat too ("chat hook, no tap"):
a hook records the owner's own prompts and AskUserQuestion answers, and
`F answers` accepts a record only when this session's transcript holds it.
Ask chat questions for POLICY and DEFECT only in an attended Claude Code
session the owner started directly. The plugin checks process ancestry
before showing a marked AskUserQuestion dialog.

1. Ask with AskUserQuestion: one question per decision from "For the human",
   each question's text that decision's words copied exactly from "For the
   human" (`F answers` rejects other wording: the whole section, or a part
   of at least 20 characters), ending with the marker `F ask-marker <job id>` prints,
   `[owner-answer <job id> q=<hash>]` (the marker is what the hook records;
   without it the answer is not recorded, and `F answers` rejects a marker
   without the current question's hash), the
   recommended option first, labelled `(Recommended)`. More than four
   decisions: ask the first four, then the rest. Or tell the owner they may
   type `owner: <job id> <answers>` as a message of its own (the first line
   starts with `owner:` and the job id; the answer may run over several
   lines).
2. Run `F answers <job id>`. Its output carries `chat`: `new` (posted to
   Linear this run), `accepted`, `rejected` (each with its reason) and
   `label_removed`. It posts each accepted answer once to Linear as an
   `Owner:` comment and removes `factory-escalated`; a rerun posts nothing
   twice.
3. Exit 0 with `chat.new` or `chat.accepted` at least 1: the owner answered.
   Continue with today's next step without waiting for "go": read
   `answers.md` as in autonomous A7 (a declining answer closes the job;
   an answer that picks Rebuild narrow abandons it with `F set <job>
   phase=abandoned rebuild=yes` and without `factory-skip`, so the next pass
   starts a fresh job from base), then **Reopen**
   (`F reopen <job> --note <folder>/answers.md`), set the issue In Progress
   and comment `Factory job <id> resumed with your answer.`
   A `[needs decision]` PR (phase `pr-open`, decision `ESCALATE`) goes back
   to the approver instead: `F reopen <job> --to approve --note
   <folder>/answers.md` (a pr-open job refuses a reopen without `--to`), then
   "After an approve that follows the owner's answer" under Resuming a job.
   One exception, for a PR from "Rules the owner delegated" (`F show` has
   `provisional`, or `xmodel_dissent` for the job's round): when the answer
   picks an option other than the one built, or asks to rework the
   cross-model findings, or you cannot tell, send it to build instead:
   `F reopen <job> --to build --note <folder>/answers.md`, then continue at
   step 3 (step 6.3 updates the PR, and drops `[needs decision]` from its
   title on APPROVE). Pass `answers.md` itself: past the cap, only that file
   (the one `F answers` recorded) opens the extra round. At the cap this gets one more round,
   once per job; a second such refusal is reported to the owner.
   A job homed on the other Mac (`"here": false`): stop after `F answers`;
   its home Mac's loops resume it, since the label is gone.
4. Only rejected records, or exit 1: tell the owner, with the reasons in
   `chat.rejected`, and leave the job escalated. Never answer a question
   yourself, never retry by writing a record, and never quote the owner with
   a leading `Owner:`. Never write `answers.md` from a chat answer yourself:
   only `F answers` writes it (the one hand-written `answers.md`, autonomous
   A7's no-reply note, holds no owner answer).

If the hook denies the dialog or `F answers` rejects the session's ancestry,
stop the chat answer queue for this session. Share the affected Linear issue
links. The owner can post a comment beginning with `Owner:` on each issue,
then remove `factory-escalated`. They can also start Claude Code directly and
run `/swe-factory answers`. Continue normal loop passes to pick up answers
from those channels.

No `owner answer recorded for <id>` line after the owner's answer means
nothing was recorded (no marker, a malformed prompt, or the hook is not
installed). Use the Linear path if the session cannot record answers. Never
assume an answer was recorded.

Unattended loops (`/loop /swe-factory next`, `/loop /swe-review`) never call
AskUserQuestion: nobody is there to answer. The owner answers in chat only
in an attended session they started directly; `/swe-factory answers` walks the queue for them:
`F --read-only waiting` (one line per job with its kind and where it waits),
then for each POLICY or DEFECT job waiting on the owner (escalated, or a
`[needs decision]` PR; `F show <id>` must have `"here": true`), oldest first,
ask its questions as in 1 above, then 2 to 4. A SENSITIVE job is never asked
in chat: it needs the owner's own `F reopen` from their terminal.

A chat answer is chat-tier: `F answers` posts it with the last line
`(from chat, ...)` and its answers.md heading says `(from chat)`. It never
decides a SENSITIVE escalation (`F reopen` refuses a note that holds only
chat answers) and never opens the approver's flagged-PASS exit.

The Linear `Owner:` comment path stays valid; the owner may use either.

**A recorded answer is always posted.** The hook only records; it adds the
line `owner answer recorded for <id>; post it now: ...` to the session that
received the answer. The owner may type `owner: <id> ...` into a Claude Code
session they started directly, including a different session from the one
that asked. The owner types the answer after the session opens. In every
mode, autonomous too, when that line appears: run `F chat-pending`,
then `F answers <job id>` for each job it lists (its `id`; a record filed
under a `GOO-n` id is listed under its job), then go on as in step 3 or 4
above for a job homed here that this session drives, else go back to what
you were doing. The loops also run `F chat-pending` every pass (autonomous
A3, swe-review section 6), so an answer whose session moved on is
posted on the next pass, and the watchdog `factory-up` runs both every 30
minutes too (its log names what it posted and why a record was rejected).
Keep the step even when an earlier pass's answers were rejected: a later
answer may pass. `F chat-pending` exit 1: nothing waits. Exit 4:
Linear is failing; the next pass retries.

Only the owner reopens a SENSITIVE escalation, from their own terminal, with
their decision in a file: `F reopen <id> --to approve --note <file>` after
reviewing it, or `--to build --note <file>`. With `--to build`, the decision
goes under a `## The owner answered` heading in that file: `F reopen` then
also saves it as `answers-<k>.md`, the only place the approver takes an owner
decision from. `F` refuses that to any Claude session; the loop resumes the
job once it is active again.

### Outside reviews

A review of a factory job made outside its rounds (an independent review
agent you or the owner started, `/code-review`, a Codex rescue pass, the
owner's notes) is saved in the job folder as soon as it exists, never only
in a session scratchpad, which a reboot clears:

```bash
~/.claude/factory/bin/factory external <id> <file> --source <name>
```

`<name>` says where it came from (`code-review`, `codex-rescue`,
`independent`, `owner`). It copies the file to
`<folder>/external/<UTC stamp>-<name>-<file name>`; a second save never
overwrites the first. Brief any agent you start for such a review to write
its report to a file and save it this way, then tell the user the saved
path. The approver reads `external/` with the rounds' reviews. An outside
review is not a lens: it changes no verdict, and a real defect it names
goes to the builder through the next round's rework, like any other
finding the approver holds real.

### Resuming a job

`F show <id>`, reread the job folder, and continue from `phase`:

| Phase | Continue at |
|---|---|
| `spec` | step 2; pass the newest `answers-*.md` as `Owner answers:` |
| `build` | step 3, round from job.json; pass `rework-<round>.md` when it exists (after an escalation it may end with `## After the escalation`, the owner's answer); add the `Conflict:` line when it names a merge conflict with the base |
| `review` | step 4, same round (after `reopen --to review`, `rework-<round>.md` says why: commits pushed to the PR outside the factory). `F verify-env` hands back an env with `"resumed": true`: follow its `run` value. When `round-<round>/` has no `review-*.md` and `round-<round-1>/` has a CHANGES review, the builder was mid-rework: follow step 4's 'If the builder can't be resumed' path for round <round>: write `rework-<round>.md` from `F findings <id> <round-1>`, run `F set <id> phase=build round=<round>`, and spawn a fresh builder. |
| `approve` | step 5, with a fresh `F diffbase` and `F head` (the approver reads any `answers-*.md`) |
| `pushed` | step 6.3 |
| `blocked` with `waits_on` in `F show` (parked as waiting on another job's files) | `F wake <id>`: exit 0 with `"respec": false` (spec.md's Files unchanged, the base move touched none of its paths): skip the spec writer, run `F decisions <id>` and follow its row (exit 0 goes to `F files <id>`); exit 0 with `"respec": true`: continue at `spec` (step 2); exit 7 (parallel mode `on`: a holder still blocks it): do not retry, do not re-run the spec, report the `unblock` line from stderr (for an escalated holder that means answering its question, see `F waiting`); exit 3 report "no room to drive it now"; exit 1 report the message |

Before you resume a job that is already active, run `F claim <id>`; after an
`F reopen` of a parked job, run `F claim <id>` too. Drive the job only on
exit 0; exit 3 means another session drives it, or (mode `on`) there is no
room now: report it and stop. `F --read-only who <id>` names the holder
(session, host, seconds since its last beat, seconds until the lease lapses)
without taking the lease; put it in that report. When you stop driving a job
that is still active (you hand it to another session, or end before it
parks), run `F release <id>` so the next driver need not wait for the lease
to lapse.

Only resume a job with `"here": true` in `F show`; `F active` lists jobs homed
on the other Mac under `elsewhere`, and they are driven there.

**A dispatched job session.** `/swe-factory resume <job-id> --unattended`
comes from the loop (Autonomous mode, "Dispatch"), through
`factory-job-session open`, into this job's own session. Resume the job as
above, starting with `F claim <id>`, with these differences:

- Follow "Unattended differences" (end of Autonomous mode). Keep owner
  decisions in the Linear escalation or an owner-started Claude Code
  session, even when the owner later types into this dispatched session.
- `F claim <id>` takes the lease the loop handed over (`F handoff`), with
  no admission. Exit 3 on the first try: another session got there first,
  or the hand-over lapsed and the loop took the job back. Wait 60 seconds and run `F claim <id>` once more; on a
  second exit 3 print `Factory waiting: job <id> is driven by another
  session, or there is no room now` and stop. The loop sends the job again
  when it is free. `F claim` exit 1 (the job is no longer active): print
  the message and stop.
- Drive this one job only. Stop when it reaches `pr-open`, `escalated` or
  `blocked`, or is merged, closed or abandoned. Never run `F active`, the
  backlog scan or `/loop` here, and never start another job. The session
  stays open afterwards: the owner reads it, the loop prompts it again when
  the job comes back, and the watchdog closes it once the job is merged,
  closed or abandoned.

After an approve that follows the owner's answer to a `[needs decision]` PR
(the review loop reopens those): on `APPROVE`, rewrite `pr-body.md` without
`## Needs your decision` and with `## Owner decisions`, run
`F pr-edit <id>` (it drops the `[needs decision]` prefix, since decision.md
is `APPROVE`), then `F set <id> phase=pr-open`. The head did not change, so nothing is pushed.

## Autonomous mode: `/swe-factory next`

One call does one unit of work and returns. Drive it with
`/loop /swe-factory next` in the herdr agent `factory` on the Mac mini; the
watchdog `~/.claude/factory/bin/factory-up` keeps it alive. The loop finds
and prepares jobs and never drives one: each job runs in its own Claude Code
session, one workspace per job ("Dispatch", under A1), and the loop
keeps the scans, the owner answers and its own bookkeeping. No human watches,
so every judgment call goes the safe way: when unsure, skip or escalate,
never guess. Never stop to ask the user a question: every choice has a rule
here or is an escalation.

A1. **Resume first.** `F active [--slot K]` (it hands you the job's lease;
   pass `--slot K` when this loop was started with it). Its JSON ends with
   `next`: act on it as on the exit code it stands for below (`continue`
   exit 0, `hold` exit 3, `none` exit 1, `stop_tick` exit 4); the exit code
   is the fallback.
   - exit 0 → dispatch the printed job (Dispatch, below), then stop the
     pass. Its own session resumes it (Resuming a job, above) until it
     reaches `pr-open`, `escalated` or `blocked`.
   - exit 3 → another session drives it: print
     `Factory waiting: job <id> is driven by another session` and wake in
     1800 seconds. Don't touch it. When `factory-job-session status <id>`
     lists the job (its own session drives it), wake in 600 seconds
     instead: the next job starts sooner once it parks.
   - exit 1 → nothing unfinished on this Mac; go on. Jobs under `elsewhere`
     live on the other Mac and are driven there. Jobs under `manual` belong
     to a manual-only profile: the owner drives them, never this loop. In parallel mode `on`,
     exit 1 also covers "other sessions drive jobs, and this Mac may run
     one more": the JSON lists those jobs under `running`. With `--slot 2`
     or more and parallel mode not `on`, exit 1 (`{"idle": ...}`) means this
     slot has nothing to do: print `Factory idle: <idle>` and wake in 1800
     seconds.
   - exit 3 in parallel mode `on` also prints the ids under `running`:
     this Mac runs its full number of jobs; wake in 1800 seconds.
   - exit 4 → Linear is down: print `Factory paused: Linear unreachable` and
     wake in 1800 seconds.
   - exit 6 (no `next`) → helper bug: print `Factory stopped: helper error` with the
     traceback and wake in 1800 seconds. Never retry the command in the same
     pass.

   **Dispatch: one session per job.** Whenever a pass holds a job to drive
   (A1 exit 0; `F wake` exit 0 in A2b; `F claim` exit 0 after a
   reopen, and `F init` exit 0, in A7), hand it to the job's own
   session. Never drive a job in the loop's own session, also not as a
   fallback when a step below fails. Parallel slots and the usage budget
   still decide how many jobs run: `F active`, `F slot`, `F claim` and
   `F budget` answer as before.
   1. `~/.claude/factory/bin/factory-job-session open <id>`, as its own Bash
      call, while this session holds the job's lease (never `F release` it
      first). It opens a workspace with a Claude agent for the job in the
      job's repo, or uses the job's agent when it still exists, hands the
      lease over (`F handoff <id>`) and sends the agent
      `/swe-factory resume <id> --unattended`. That session takes the lease
      with `F claim <id>` and drives the job. It prints one JSON line
      (`agent`, `action`, `why`):
      - exit 0 (`action` `started` or `prompted`): print `Factory
        dispatched: job <id> → agent <agent>`.
      - exit 3 (nothing was sent, and this session keeps the lease): the
        job's agent is busy, this session does not hold the lease, or
        parallel mode is not `on` and another session drives another job
        (one job at a time). Print `Factory waiting: <why>` and wake in
        1800 seconds; a later `F active` hands the job out again. With
        `"stuck": true` the agent waits for the owner (`blocked`) or stayed
        busy for 30 minutes while nobody drives the job: print
        `Factory stuck: <why>` instead, and when `"notify": true` (once
        per stuck spell) send a push notification with the same line.
      - exit 4 (the terminal host is not reachable, or the helper could not
        answer): print `Factory paused: <why>` and wake in 1800 seconds.
      - exit 1 or 2 (a step was refused, or the id is not a job id): print
        `Factory stopped: <why>` and wake in 1800 seconds; the next pass
        tries again.

   The opener is the only way to a job's session: never build a `herdr`
   command yourself, never launch Claude Code from a shell, and never type
   into another session by hand (gh-guard denies those). A dispatch ends the
   pass, whatever its exit.
A2. **Check the usage budget** before starting new work. Run `F budget` from
   this loop's own session: it reads only this session's status-line reading
   (`~/.claude/factory/usage/<session id>.json`). Exit 1 prints `{"go":
   false, "why", "wake_at", "stale", "reading"}`: print `Factory paused:
   <why>` and schedule the next wakeup for `wake_at - now` seconds, clamped to
   60..3600 (`wake_at` is always a real reset time). Exit 0 is GO; its
   `reading` is `own`, or says why no reading counted (`no session id`, `no
   reading from this session's status line yet`, `unparsable: ...`, `older
   than 6 h`, or a full window with no `resets_at`): go on, and name any value
   other than `own` in the pass's report. A job that hits the hard limit
   mid-run resumes on its own after the reset (`autoContinueAtUsageLimit`).

   **A2b. Room for a job.** `F slot [--slot K]` (the same K as A1). It
   takes no lease and no lock. With parallel mode `off` it prints `{"mode":
   "off", "go": true, "new": true, "resume": true}` (exit 0) and you go on.
   - exit 1: print `Factory paused: <why>` and wake after `retry_s` seconds
     (60 to 3600). When the same `why` paused the previous pass too, wake
     after twice the previous wait instead, up to 3600 seconds.
   - exit 2: stop the pass and report the message.
   - exit 4 or 6: as in A1.
   - exit 5: go on; the next pass asks again.
   - exit 0 with a `wake` id: first run step 6's Linear-side checks on the
     waiting job's issue, except "In Progress"; when it fails them, go on
     without waking it. Else run `F wake <first id>`:
     - exit 0: comment `Factory job <id> resumed: <holder> is no longer in
       the way.` on the Linear issue and dispatch the job (Dispatch, step 1);
       its session resumes it (it is in `spec`; with `"respec": false` it
       skips the spec writer and starts at `F decisions <id>`, as in
       "Resuming a job").
     - exit 7 with `"woke": false` on stdout (a holder still blocks it, so
       the slot's list was stale): go on without waking it; never set a hold
       for this.
     - exit 3 (no room after all: another loop was faster): stop the pass.
     - exit 1: run `F show <id>`. When the job is still `blocked`, the wake
       failed (a worktree to settle by hand, a git error): run
       `F set <id> hold="wake failed: <message>"`, send a push
       notification, and go on. When it is no longer `blocked`, another
       session woke it: go on.
     - exit 2: retry it once in the next pass; on a second exit 2 set the
       hold as for exit 1.
     - exit 5: go on; the next pass tries again.
     - exit 4 (Linear down) or 6: as in step 1.
   - exit 0 otherwise: go on. With `"new": false`, A7 takes `resume` ids
     only; name `why` in the idle line.
A3. **Find candidates.** First post owner answers from chat: run
   `F chat-pending`. Exit 0: for each job it lists, run `F answers <job id>`
   (whatever its home; it posts the chat answer to Linear as an `Owner:`
   comment and takes `factory-escalated` off), and do nothing more with its
   output here: an escalated job then comes back through `F claimable` →
   `resume` (A5) on its home Mac, and a `[needs decision]` PR through
   the review loop. Exit 1: none. Exit 4 or 6: as in A1. Then read the
   profiles with `F --read-only profile --list`, and run Linear
   `list_issues` with team `<linear.team>` (once per distinct team of the
   autonomous profiles; `GOO` in every shipped profile), state
   Backlog, then Todo (follow `cursor` until `hasNextPage` is false). Before
   ranking, exclude every issue in the Linear project of a manual-only
   profile (`"autonomous": false`; today `swe-factory`, project `SWE
   Factory`), even without a `factory-skip` label. Match the issue's
   `projectId` against the profile's `linear.project_id`. When either ID is
   unavailable, match the exact `project` name against its `linear.project`.

   Autonomous mode builds only the issues of profiles with `"autonomous":
   true` (the default). The owner starts a manual-only profile's jobs with
   `/swe-factory <request> --repo NAME` (or `--linear GOO-n --repo NAME`),
   and the helper refuses them to this loop: `F claimable` lists them as
   taken, and `F init --autonomous` refuses them. An issue whose project
   matches another autonomous profile (the same way) is that profile's:
   its `F claimable` and `F init` below take `--repo NAME`. Every other
   issue is the default profile's, `nous`, without `--repo`.
   Skip issues that:
   - carry the label `factory-skip` (the user's opt-out) or
     `factory-escalated` (waiting for the owner);
   - carry the label `Security`. NOUS is public, so a PR for an unfixed
     vulnerability discloses it. Security fixes stay with the human;
   - have sub-issues, or bundle several findings in one issue ("Medium and low
     findings", "Remaining ... gaps"). They are too broad for one job;
   - start with `[Owner]`, or ask for a deploy or a production check.

   Order: priority Urgent, High, Medium, Low, then None; oldest first within
   a priority. Call it the list.
A4. **Windows.** Check the list in windows of 15 ids, at most 4 windows (60
   ids) per call, so `F claimable` and `get_issue` stay bounded while blocked
   or taken issues at the top never hide the rest:
   - Window 1 is always the top 15 of the list.
   - Windows 2 to 4 rotate through the rest. Start after the id in
     `~/.claude/factory/scan-cursor.txt` (from the top when the file is
     missing or its id is no longer in the list), skip ids already checked
     this call, and wrap to the top at the end of the list. After each of
     these windows, write its last id to `scan-cursor.txt`.

   For each window in turn, run A5 to A7 on it. A7 takes the first
   id that passes A6, and a job it starts or resumes ends the call. When
   no id of a window gets that far, take the next window; after the last
   window, A8.
A5. **Git-side check.** `F claimable <the window's ids>` (one call per
   profile among them, as A3 says) prints `{"cap_left",
   "free", "resume", "elsewhere", "held", "taken"}`. `resume` maps an issue to
   its escalated POLICY or DEFECT job, homed here and not on hold, whose
   issue no longer carries `factory-escalated`: the owner removed it, which
   means "answered, go on". A job whose issue still carries the label is
   under `taken` (it waits on the owner), and so is an issue of a
   manual-only profile (its job's, or its Linear project's). `elsewhere`
   (homed on the other Mac: resumed there), `held` (on hold) and `taken` are
   skipped; name them in the idle line. Only `resume` ids go to `F reopen`.
   Its `next`: `continue` when `free` or `resume` lists an id, else `none`
   (the next window; after the last, A8); `stop_tick` (exit 4) as in A1.
A6. **Linear-side check**, for each `resume` and `free` id in priority order:
   `get_issue` with `includeRelations: true`. For candidates from A3's
   scan, reapply the project exclusion to the current issue and discard any
   match. Skip any remaining issue when:
   - any `blockedBy` issue is not Done or Canceled;
   - the description says to wait for another PR or issue ("wait for",
     "after #", "blocked on") and that PR is not merged or that issue is not
     Done. Check with `gh pr view <n> --repo <gh_repo from F profile>
     --json state` (`goodwiins/NOUS-Research-Assistant` for NOUS);
   - it is assigned to someone other than the user, or it is In Progress.

   For these checks, comment once on a skipped issue with the reason, unless
   an identical factory comment is already there.
A7. **Resume or start one job**, the first id that passes:
   - **A `resume` id.** Run `F answers <job>`. It collects the owner's answers
     given after the question: Linear comments that start with `Owner:`, and
     PR comments that start with `Owner:` written by the repo owner's account
     (NOUS is public), after posting this Mac's accepted owner answers
     from chat to Linear (`chat` in its output). Never read comments for
     answers yourself.
     - exit 0: it wrote `<folder>/answers.md` (`## The factory asked`: the
       question, with decision.md's reasons under `### Why`; then `## The
       owner answered`: each answer verbatim, oldest first). Read it. An answer that declines the work
       ("no", "cancel", "won't do"): `F set <job> phase=abandoned`, add the
       label `factory-skip`, comment `Factory: job <id> closed on your
       answer.`, and try the next id. An answer that picks Rebuild narrow:
       `F set <job> phase=abandoned rebuild=yes`, comment `Factory: job <id>
       abandoned for a narrow rebuild; the next pass starts a fresh job.`, and
       do not add `factory-skip`. `F claimable` then lists the issue as free,
       and A7 starts a new job from base on the spec's Requirements only.
       If the job has a PR, leave it; the owner closes it.
       Otherwise reopen (below).
     - exit 1 (no answer), KIND `DEFECT`, and no comment on the issue after
       the `asked_at` that `F answers` printed other than the factory's or
       the review loop's own (`Factory...`, `Review loop:`): a plain retry.
       KIND is `F show` → `kind`, else `F show` → `decision.kind`, else the
       `KIND:` line (line 2) of the current `<folder>/decision.md`. `asked_at`
       is UTC (`2026-11-24T10:00:00Z`), and Linear's comment `createdAt` is
       UTC too: compare them as UTC times, never against a local clock.
       Write `<folder>/answers.md`:

       ```markdown
       ## The factory asked
       <decision.md's "For the human" section, verbatim>

       ### Why
       <decision.md's "Why" section, verbatim; leave out this heading when there is none>

       ## The owner answered
       The owner removed the label without a reply: try again.
       ```

       Then reopen (below).
     - exit 1 otherwise (KIND `POLICY`, or a DEFECT with other comments but
       no answer): run `F escalate <job> <KIND>` again (on an escalated job
       it only puts `factory-escalated` back and sets **Todo**; exit 4: stop
       the pass, as in A1), comment `Factory: no reply
       starting with "Owner:" found after the question; still waiting.
       Answer in a comment that starts with "Owner:", then remove the
       label.`, and try the next id.
     - exit 2 (no question on record: no recorded ask, no PR and no job
       creation time): as a refused reopen, below.
     - exit 4 or 6: as in A1.
     - exit 5 (`answers.md` written, the `answered` record lost to a
       concurrent write): run `F answers <job>` again; no reopen before it
       exits 0.
     - `"asked_from": "fallback"` in the output (a job asked before the
       helper recorded the ask time; it counts from the PR's creation, else
       the job's): fine, go on as for that exit code.

     **Reopen**: `F reopen <job> --note <folder>/answers.md`, passing that
     file itself, never a copy or a summary. It sends the job back to the
     spec when it stopped there (the answers become `answers-<k>.md`), else
     to build with the answers as the rework (`rework-<round>.md`), and it
     also saves them as `answers-<k>.md`, which the approver reads. Set the
     issue In Progress,
     comment `Factory job <id> resumed with your answer.`, and dispatch the
     job (Dispatch, step 1); its session continues at
     the new phase (Resuming a job). `F reopen` ends with `next`: act on
     it as on the exit code it stands for below (`continue` exit 0, `report`
     exit 1, `fix_input` exit 2, `stop_tick` exit 4, `retry_next_tick` exit
     5); the exit code is the fallback.
     On `F reopen` exit 0, run
     `F claim <job>` at once, before the issue update and the comment, and
     do both whatever it answered: the job is reopened either way. `F claim`
     exit 0: dispatch as said above. `F claim` exit 1, 2, 3 (another
     session took the job, or in mode `on` there is no room to drive it
     now), 4, 5 or 6: stop the pass (4 and 6 are reported as in A1);
     the job is queued and a later `F active` hands it out. `F reopen`
     exit 1 (refused; also when the job already went back twice after an
     escalation with no owner answer, so only the owner can send it back):
     run `F escalate <job> <KIND>` again to put `factory-escalated` back,
     comment once `Factory: cannot resume job <id>:
     <message>` (unless that comment is already there), and try the next id.
     Never retry it in the same pass. Exit 2 (`usage: reopen ...` or `note
     file ... not found`): this pass built the command wrong. Check that
     `<folder>/answers.md` exists and that the command has no other flag,
     and run it once more, corrected. A second exit 2 is handled like exit
     1. Exit 4 or 6: as in A1. Exit 5 (a concurrent write, or GitHub
     unreachable): print `Factory paused: <message>` and wake in 1800
     seconds; the next pass finds the same `resume` id and runs it again.
   - **A `free` id.** Step 1 of `## Steps` (`F init` and the issue update),
     with the issue title plus the full
     description as the request; on `F init` exit 0, dispatch the new job
     (Dispatch, step 1): its session runs steps 2 to 7 of `## Steps`.
     `F init` ends with `next`: act on it as on the exit code it stands for
     below (`continue` exit 0, `stop_tick` exit 1, 4 or 5, `hold` exit 3).
     Use
     step 1's heredoc form, with `--autonomous --linear GOO-n` before the `--`
     (and `--repo NAME` only for an issue of another autonomous profile, A3).
     `F init ... --linear GOO-n` exit 1,
     whatever the text: start nothing, print `Factory paused: <message>` and
     stop the pass. Never add `--parallel`. (In parallel mode `on` the text
     is `INIT: REFUSED <reason>`; a manual-only profile or an issue in its
     Linear project is `init --autonomous: ... manual-only`; otherwise it is
     `unfinished job(s) ...`: a job became active on this Mac after A1, and
     the next pass's `F active` resumes it.) Exit 3 (the
     issue already has an unfinished job, or the other Mac registered one
     first): don't start it, don't retry with other wording; try the next id.
     Exit 4 or 5: stop this pass (`Factory paused: <message>`) and wake in
     1800 seconds. A failed init either rolls back (no branch, worktree or
     job folder left, and a job that reached Linear is saved `abandoned` by
     init, so `F claimable` lists the issue as `free` again), or, when it
     could not confirm the job's state in Linear, exits 4 with `init could
     not confirm in Linear that job <id> (<GOO-n>) is absent or abandoned:
     kept its branch, worktree and folder on this Mac`. Then the next pass's
     `F active` resumes that job when Linear has it. Never remove the kept
     branch, worktree or folder yourself.

   Stop the pass after the dispatch. The job's session stops after the job
   reaches `pr-open`, `escalated` or `blocked`.
A8. **Nothing eligible** in any window → print `Factory idle: <n> checked,
   <n> labelled, <reasons>.` and stop.

**Waiting on the human.** End every pass's output, whatever stopped it,
with the digest `~/.claude/factory/bin/factory --read-only waiting` prints:
its first line `WAITING ON HUMAN: <n>`, then one line per job that waits on
a human (escalated, or a `[needs decision]` draft PR), with its id, issue,
kind, where it waits and the question from decision.md. Print it verbatim
and add nothing; print every line, the `WAITING ON JOB` block included.
Exit 4 (Linear down) still prints this Mac's cached digest: print it with its
`STALE` note. The digest only reads; it never notifies, so the
notifications below still go out once, when a job parks.

Unattended differences from the steps above (they hold in the loop and in
a dispatched job session, which is where a job's steps now run):

- A spec-stage question (2b) parks the job in a minute or two; the next wakeup
  starts the next issue.
- A POLICY escalation after a clean build becomes a `[needs decision]` draft
  PR (step 6) and notifies: `Factory: <GOO-n> → draft PR #<n>, needs your
  decision`. That includes a job built on provisional decisions and a
  cross-model dissent at the cap ("Rules the owner delegated" in policy.md).
- Every other escalation and BLOCKED: step 7, then a push notification with
  `PushNotification` if it is available: `Factory: <GOO-n> escalated:
  <one-line reason>`. A spec-stage question notifies `Factory: <GOO-n> has a
  question for you`.
- Open PRs as usual and notify: `Factory: <GOO-n> → draft PR #<n>`.
- A draft PR whose verify result is INCONCLUSIVE by design notifies:
  `Factory: <GOO-n> → draft PR #<n>, needs your verification waiver`.
- A tool call refused by the permission classifier or a hook (gh-guard,
  linear-guard) is an escalation for that job, never a workaround.

`/loop` pacing (pass `/swe-factory next` back verbatim each wakeup):

- A job was dispatched → wake in 300 seconds. Its session takes the
  handed-over lease; until then `F active` hands the job to no one.
- A job just finished, parked or is still active → wake in 60 seconds. A job
  just parked as waiting counts as parked, and a pass that `F init` exit 1 or
  `F claim` exit 3 stopped counts as "still active", except an
  `INIT: REFUSED <reason>` (parallel mode `on` only): wake in 1800 seconds,
  and when the same reason refused the previous pass too, after twice the
  previous wait, up to 3600 seconds.
- Waiting on another session's job → wake in 1800 seconds.
- Idle → wake in 1800 seconds.

## Job inventory and health

- `F list`: every job, of every repo, with phase, round, PR and lease. Jobs
  parked as waiting show as `blocked`, and `F show <id>` has their `waits_on`.
- `F waiting`: one line per job that waits on a human, with its question
  (the digest every `/swe-factory next` pass ends with). Read-only.
- `F who <id>`: the job's lease holder and whether this session may drive
  it, with `next` `continue` (state `free`, `mine` or `stale`) or `hold`
  (`other` or `remote`). Read-only; never takes the lease.
- `F checks <pr> [--repo NAME] [--json]`: the PR's checks (`CHECKS: GREEN`,
  `PENDING`, `FAILED` or `NONE`, the counts and the failing and pending
  names), judged by `.status` (a status context by `.state`; a cancelled or
  stale run reads pending, its name marked so), skipping the run
  `F ci-refresh` cancelled. `next`: `continue` green, `hold` pending,
  `rework` failed on a `pr-open` job's PR, `report` failed on any other PR.
  Read-only.
- `~/.claude/factory/bin/factory-job-session status [<id>]`: each job's own
  session (agent name `fjob-...`, its state, whether its workspace is still
  there). Read-only. Run `factory-job-session status` to find the session
  of a job you want to read.
- `F external <id> <file> --source <name>`: keep an outside review in the
  job folder's `external/` (Outside reviews, above).
- `F parallel`: this Mac's parallel mode and slots (the owner sets it from
  their own terminal). `F slot` answers whether this session may wake,
  start or resume a job now; `F doctor` and `F stats` have a `parallel`
  block when the mode is not `off`.
- `F findings <id> <N>`: the round's CHANGES findings as one deduplicated
  list for the builder, each marked new or with the round that first named
  its file. Read-only.
- `F cap <id> <N>`: at the round cap, extend once, record a cross-model
  dissent, send code findings for adjudication, or escalate. `F cap <id> <N> --repair` spends
  one owner-authorized repair round after the approver confirms a defect (step 5).
- `F growth <id>`: added lines at the round-1 head and now, their ratio, the
  run of xmodel-only rounds, and `rebuild`. Run before every rework round
  (step 4); `rebuild: true` escalates POLICY with "Rebuild narrow" first. Read-only.
- `F authorize-rework <id> <rounds>`: the owner's terminal grants one bounded
  review repair allowance on this job's current spec (step 5).
- `F stats`: per lens, how many reviews passed or asked for changes, how many
  canaries each lens caught, and how often the cross-model lens was skipped.
  Use it to answer "are the reviewers any good". `F --repo NAME stats` for
  another repo.
- `F gc`: what cleanup would remove (dry run); the watchdog runs it with
  `--apply`. `F --repo NAME gc` for another repo. Its `next` is `continue`
  when it would act (or acted), `none` when there is nothing to clean.
