---
name: swe-factory
description: >
  Run one feature request through the SWE factory: spec, build, parallel review
  rounds, approve or escalate, ending at a draft pull request against develop on
  the NOUS RAG_system repo. Use when the user says "factory", "swe factory",
  "/swe-factory <request>", "run this through the factory", "factory job for
  GOO-nnn", "resume factory job <id>", "/swe-factory next", or "run the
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
  and `verify_shadow`, and gates nothing) or `gate`.
- The cross-model lens `xmodel`: a review by a different model family (Codex
  CLI), run by the helper, so builder and reviewers don't share every blind
  spot.
- `~/.claude/factory/policy.md`: the escalation rules (S1-S3, P1-P7). The spec
  writer uses them to ask the owner before building; the approver uses them to
  decide.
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
  `screenshots/`; after `F reopen --to spec`, `round-<N>.pre-respec-<k>/`
  holds the earlier spec's reviews, as history only); `F` publishes the
  verdicts and the decision from them, and mirrors spec, build notes,
  reviews, decisions and verifier results into up to five
  Linear documents on the issue (`Factory <id> ·
  spec|build|reviews|decision|verify`, links in `F show` under `docs`).
  Read them there from the other Mac.
  Nothing about a job is ever written into the repo. `F show` adds
  `"here": true|false`: true when the job's `home` is this Mac, where reopen,
  push and rework run.
- **`F` exit codes.** 0 ok. 1 a refusal, CHANGES, WAIT or "none" (each step
  says what to do). 2 usage, stale or malformed input. 3 another live session
  holds the job's lease (below). 4 Linear unreachable or failing: stop this
  pass and never work from a stale copy. 5 another Mac wrote the job first, or
  GitHub is unreachable (`git remote unreachable ...; run again later`): run
  the same `F` command again, later if it repeats; never escalate it and never
  read it as "branch gone" or "never pushed". 6 a helper bug (`factory:
  INTERNAL ERROR` and a traceback): stop the pass and report the traceback;
  never retry it, and never read it as a refusal, CHANGES, WAIT or "nothing to
  do".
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
  round up to `max_rounds`; at the cap, escalate), `lenses:<N>` (exactly what
  `F lenses` printed), `pr` (only while unset), `screenshots=<number of
  states>`, `verify_shots=<number of states>`, `hold` and `model_<role>`.
  Every other key, and every `waived` value, is the owner's (exit 1):
  `verify_ok` (the waiver of a by-design verify result or of a PASS
  flagged diff-finding),
  `verify_reproducible` and `verify_review` among them. A session may set a
  hold, and changes or clears only a hold a session set; the owner's holds
  are cleared only by the owner. The loops never clear a hold.

## Inputs

`/swe-factory <one-line request> [--linear GOO-nnn]`,
`/swe-factory resume <job-id>`, or `/swe-factory next` (autonomous mode, below).
With a Linear id and no request, use the issue title plus the first paragraph
of its description as the request.

State the job back in one line before starting:
`Factory job <id>: <request> → draft PR on develop. Cap: <max_rounds from F show> review rounds.`

## Ground rules

- You are the orchestrator. You never edit code and never write into the
  primary checkout (`~/development/RAG_system`) or any worktree. You run `F`,
  `gh` reads, Linear tools and agents, and in the job folder you write only
  `pr-body.md`, `decision.md` for your own escalations, `answers.md` (only
  the no-reply case of autonomous step 7; `F answers` writes it otherwise),
  `rework-note.md` and `upload.json`. Outside it you write only
  `~/.claude/factory/scan-cursor.txt` (autonomous step 4).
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
  it.
- **Public text goes only through `F`.** The repo is public. Open, edit and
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
  The repo is public, so on GitHub the author must also be the repo owner.
  Never read answers by hand: `F answers <id>` applies both rules to the
  comments made after the question. Never start a comment or note line with
  `Owner:`, not even to quote an answer (`F pr-comment` and a hook refuse it);
  paraphrase it instead.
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
- A step that fails twice is an escalation, not a retry loop.
- The PR is always a **draft** against `develop`. Never mark ready, never merge.

## Steps

Run every `F` call as its own Bash call. Read its output; don't guess fields.

### 1. Create the job

```bash
~/.claude/factory/bin/factory init "<request>" [--linear GOO-nnn]
```

Prints `job.json`: `id`, `branch`, `worktree`, `folder`, `base`
(`origin/develop`), `base_sha`, `port`. Ports: builder `port`, UI reviewer
`port+1`, UX reviewer `port+2`.

`init` refuses while another job is unfinished. In a manual run, tell the user
which job is unfinished and ask whether to resume it or run a second job; only
on "second job" add `--parallel`. Autonomous mode never passes `--parallel`.

If there is a Linear issue: set it to **In Progress** and comment
`Factory job <id> started on branch factory/<id>.`

### 2. Spec

Spawn `factory-spec-writer`:

```
Job folder: <folder>
Worktree: <worktree>
Base: origin/develop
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
| 0 | no decision needed | `F set <id> phase=build round=1`, step 3 |
| 1 | the spec needs owner decisions | ask (below); nothing is built |
| 2 | a section (`Decisions needed`, or `Verification` in gate mode) is missing or malformed | re-run the spec writer once, with the printed error, then escalate DEFECT |
| 3, 4, 5 | another session holds the lease; Linear unreachable; another Mac wrote first or GitHub unreachable (in shadow and gate mode `decisions` reads and writes the job) | as for every `F` command (top of this file): 3 stop touching the job, 4 stop the pass, 5 run `F decisions` again later |

Exit 2 also names an acceptance criterion that needs the PR, the merge or
CI on the PR: none of them exists before APPROVE. Re-run the spec writer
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
rule. With a Linear issue and kind POLICY: comment `Factory question (job
<id>): <the For the human section>` and end it with `Answer in a comment that
starts with "Owner:", then remove the factory-escalated label; the factory
resumes this job with your answer.` With kind SENSITIVE: step 7's comment
instead; the human does that work and the loop never resumes it. Either way
add the label `factory-escalated` and set the state to **Todo**. Without a
Linear issue, ask the user directly. Asking costs one spec; building first and
asking afterwards costs a whole build and review.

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
Conflict: merge origin/develop into the job branch first   ← only when the rework names a merge conflict with develop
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

  It runs the job's related tests (vitest related for changed frontend
  files, the mapped pytest files in the job venv, the tests that import a
  deleted backend module or a deleted frontend/src or frontend/app source,
  and tests/unit/scripts when scripts/ changed) and the lint backstop (the
  CI changed-file gate's pinned ruff/black/isort over every changed .py
  file, and eslint over changed frontend/app and frontend/src files). It
  writes `<folder>/related-tests.md`. The builder's hand-back can reach you
  before its SubagentStop hook ends, so --check first waits for a hook run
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

  It reads the message from build.md line 2 (`COMMIT: ...`), stages the
  worktree's changed paths by name, refuses secret-looking files, home paths,
  emails and model names, runs gitleaks on the staged change, commits, and
  prints the stat. Read the stat: a scratch file, log, coverage report,
  screenshot or venv in it is a builder bug; send it back once as a rework.
  - `COMMIT: REFUSED` → send the listed problems to the builder once as a
    rework (it fixes the working tree, never history). A second refusal
    escalates.
  - `nothing to commit` on round 1 → escalate. On later rounds it is fine only
    if build.md explains why each finding needed no change.
  - `already committed <sha>` (exit 0, round 1 after `F reopen --to spec`
    only): the branch holds the change from before the re-spec and the
    builder added nothing. Go to review; it is not an escalation.
  - A conflict rework: the builder merges origin/develop into the job
    branch (`git merge --no-commit`, never a rebase, never a push) and leaves
    the merge uncommitted; `F commit` records it as the round's merge commit.
    During the merge it stages the builder's conflict resolutions itself (a
    conflicted file left on disk is added, one the builder deleted is
    removed), and it checks file names, the privacy scan and gitleaks only
    for what the merge adds over develop. `F push` leaves out the commits
    and lines that are already on develop, so develop's own content never
    refuses the job. Never merge, rebase or push yourself.

  Then go to review.

### 4. Review round N

```bash
~/.claude/factory/bin/factory diffbase <id>    # Base SHA for this round (merge-base with fresh origin/develop)
~/.claude/factory/bin/factory lenses <id>      # {"lenses": [...], "ui_files": [...], "xmodel": ..., "verify": {...}}
~/.claude/factory/bin/factory head <id>        # HEAD sha for this round
~/.claude/factory/bin/factory set <id> phase=review round=<N> lenses:<N>=<lenses, comma-separated>
```

Run `diffbase` first: after develop is merged into the branch, the old base
would show develop's commits as part of the change, to `lenses` and to every
reviewer. It prints one 40-hex line and records it as `base_sha`; exit 5 means
the fetch failed: run it again later. Record exactly the lenses `F lenses`
printed: `set` refuses a list without `code,security`, without `ui,ux`
when rendered frontend source changed, and without `verify` when the job's
pinned plan needs it in gate mode.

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
Base ref: origin/develop
Head: <head sha>
Base SHA: <the line F diffbase printed>
Port: <port+1 for ui, port+2 for ux; omit for code and security>
```

`xreview` prints `XREVIEW: PASS`, `CHANGES` or `SKIPPED <why>`. A skip (Codex
missing, failing or too slow) removes `xmodel` from the round's lenses and
records why; the PR body says so (step 6.1).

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

**Rework.** If `N >= max_rounds` (the job's `max_rounds` from `F show`; a
reopened job may have more than 3) → escalate with the open findings. `F set
round=` refuses a round above it too. Otherwise resume the builder:

```
SendMessage to builder-<id>:
Round <N> review is in <folder>/round-<N>/. Address every finding in each
VERDICT: CHANGES file (review-xmodel.md included), re-run validation, and
rewrite build.md for round <N+1>. Answer each finding: fixed, or why not.
```

When the resumed builder returns, run the same gate as in step 3 before
`F commit`: `~/.claude/factory/bin/factory-related-tests --check <id>`, in
the background. Act on its exit code. 0 commits, and any SKIPPED line goes
into the PR validation notes. 1 goes back to the builder once with the
report's failure tail, and a second 1 escalates as DEFECT. 3 runs it once
more. exit 2 or 4: as in step 3. If the builder's result says no report was
delivered, still read build.md and run --check, as in step 3.
Before the SendMessage that resumes the builder, run
`~/.claude/factory/bin/factory set <id> round=<N+1>` (the same value step 4
sets again when review N+1 starts), so the resumed builder gets a fresh
per-round block budget: the hook's budget is per round, and a commit alone
does not reset it.

If the builder can't be resumed (new session, agent gone), write
`<folder>/rework-<N+1>.md` that names the round folder and lists each
CHANGES finding verbatim, `F set <id> phase=build round=<N+1>`, and spawn a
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
to step 5. Otherwise it planted one known bug in a throwaway copy of the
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
Base ref: origin/develop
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
Worktree: <worktree>
Branch: factory/<id>
Final round: <N>
Base ref: origin/develop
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
  Before pushing, verify the claim yourself: `F verdicts <id> <N>` exits 0.
  Otherwise treat it as DEFECT.
- `ESCALATE` with `KIND: DEFECT` or `KIND: SENSITIVE`, or no KIND line → step 7.
- Anything else → re-run once, then step 7.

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

   On `PREFLIGHT: FAIL`: a problem in `pr-body.md` you fix yourself and retry.
   Anything in the branch (a privacy hit, a secret, a leak, a conflict)
   escalates: the commit gate should have stopped it, and fixing it means
   rewriting history, which is the human's call. `gitleaks is not installed`
   or `gitleaks failed` also escalates. Never bypass the gate. `push` also
   refuses (`PUSH: REFUSED`) when `decision.md covers head ...` (run the
   approver on this head once, step 5), and without this round's APPROVE or
   ESCALATE / KIND: POLICY decision, without the required lenses (`round <N>
   lacks the required lens(es) ...`) or every lens PASS on the head, on a job
   on `hold`, and when the PR branch moved since the factory's last push:
   escalate DEFECT with its message. For the verify lens, "PASS on the
   head" means `verify_runs.<N>` is a PASS that flipped, or INCONCLUSIVE by
   design, on this head (`verify review is not PASS on head ...`).
   `pr-body.md lacks the line: <line>` is your own `pr-body.md`: add that
   line exactly, on a line of its own, and retry. Exit 4 or 5 from `push`: run `F push`
   again; when GitHub already holds the approved head it runs the preflight's
   content checks again (commits, messages, diff, gitleaks, `pr-body.md`;
   not the branch, uncommitted-changes or merge-tree checks) and, without a
   second `git push`, records it (`PUSHED <branch> <sha>`). A missing or
   failing `pr-body.md` there you fix and retry as above; any other
   `PREFLIGHT: FAIL` there escalates DEFECT: the head is public already, so
   the owner must see it.

3. Open or update the PR:
   - New PR: `F pr-create <id> --title "<type>: <spec title>"`. `<type>` is
     `feat`, `fix`, `refactor`, `docs` or `test`, matching the change. For a
     POLICY escalation, prefix the title with `[needs decision] `. It sets
     `phase=pr-open` and `pr`. Exit 4 or 5: run the same `F pr-create` again;
     it adopts a PR it opened but failed to record (`PR #<n> <url> (already
     open; recorded)`). Never set `pr=` by hand.
   - `job.json` already has a `pr` (a rework on an open PR): `F pr-edit <id>`,
     write `<folder>/rework-note.md` (`Rework round <N> pushed: <short head>.`
     and one line per finding, conflict or CI failure fixed), `F pr-comment
     <id> <folder>/rework-note.md`, then `F set <id> phase=pr-open`.

4. **Screenshots** (UI changes: the final round ran the `ui` lens):
   `F sheets <id>` prints `sheets` (paths), `sizes` and `states`. With a
   Linear issue, upload each sheet, one at a time:
   1. Linear `prepare_file_upload` with filename `<id>-<sheet file name>`,
      contentType `image/png` and the sheet's size.
   2. Write the tool's JSON result to `<folder>/upload.json` and at once run
      `F put-upload <sheet path> <folder>/upload.json` (the signed URL lives
      60 seconds).

   Then post one Linear comment: `Factory screenshots for #<pr> (before on the
   left, after on the right):`, each upload's `markdown`, and the state names.
   Then `F set <id> screenshots=<number of states>`. Without a Linear issue,
   give the user the sheet paths and set `screenshots` once they have seen
   them. The merge loop refuses a UI change without `screenshots`. No
   screenshot pairs in the job folder → that is a builder gap: say so in the
   report and leave `screenshots` unset.

   When `F sheets <id> --verify` prints sheets (the verifier's Playwright
   pairs), upload them the same way and post one more comment on the Linear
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
   factory-escalated label.` Leave Done to the merge loop. Every Linear
   comment the factory writes starts with `Factory`.

6. Report: `Factory job <id>: draft PR #<n> <url>. Rounds: <N>. Hand to
   /nous-merge-loop when ready.`

`F gc` (run by the watchdog) removes the worktree and venv after the PR
merges or closes.

### 7. Escalate

For DEFECT and SENSITIVE escalations, the orchestrator's own escalations, and
spec-stage questions (2b). POLICY escalations after a clean build go to step 6.

You escalate without the approver only for these reasons: the round cap, a
failed gate, repeated agent failure, or a BLOCKED build, or where a step above
sends the job here; never because the outcome looks certain. In every other
case run the approver (step 5) and let it decide. For one of these reasons,
write `decision.md` yourself: first line `ESCALATE`, line 2 `KIND: DEFECT`
(or `SENSITIVE`), line 3 `HEAD: <F head <id>>`, then `## Why` and
`## For the human` with the exact decision needed and the files to read. Then:

```bash
~/.claude/factory/bin/factory escalate <id> <KIND>
```

Post the `## For the human` section to the user verbatim, with the job folder
path. With a Linear issue, post it there too as a comment starting with
`Factory escalated (job <id>):`; for POLICY and DEFECT end it with `Answer in
a comment that starts with "Owner:" (or say nothing, for a plain retry of a
DEFECT), then remove the factory-escalated label.` Add the label
`factory-escalated`, set the state to **Todo**, and add no PR. Don't push the
branch.

Only the owner reopens a SENSITIVE escalation, from their own terminal, with
their decision in a file: `F reopen <id> --to approve --note <file>` after
reviewing it, or `--to build --note <file>`. With `--to build`, the decision
goes under a `## The owner answered` heading in that file: `F reopen` then
also saves it as `answers-<k>.md`, the only place the approver takes an owner
decision from. `F` refuses that to any Claude session; the loop resumes the
job once it is active again.

### Resuming a job

`F show <id>`, reread the job folder, and continue from `phase`:

| Phase | Continue at |
|---|---|
| `spec` | step 2; pass the newest `answers-*.md` as `Owner answers:` |
| `build` | step 3, round from job.json; pass `rework-<round>.md` when it exists (after an escalation it may end with `## After the escalation`, the owner's answer); add the `Conflict:` line when it names a merge conflict with develop |
| `review` | step 4, same round (after `reopen --to review`, `rework-<round>.md` says why: commits pushed to the PR outside the factory). `F verify-env` hands back an env with `"resumed": true`: follow its `run` value. |
| `approve` | step 5, with a fresh `F diffbase` and `F head` (the approver reads any `answers-*.md`) |
| `pushed` | step 6.3 |

Only resume a job with `"here": true` in `F show`; `F active` lists jobs homed
on the other Mac under `elsewhere`, and they are driven there.

After an approve that follows the owner's answer to a `[needs decision]` PR
(the review loop reopens those): on `APPROVE`, rewrite `pr-body.md` without
`## Needs your decision` and with `## Owner decisions`, run
`F pr-edit <id> --title "<title without [needs decision] >"`, then
`F set <id> phase=pr-open`. The head did not change, so nothing is pushed.

## Autonomous mode: `/swe-factory next`

One call does one unit of work and returns. Drive it with
`/loop /swe-factory next` in the herdr agent `factory` on the Mac mini; the
watchdog `~/.claude/factory/bin/factory-up` keeps it alive. No human watches,
so every judgment call goes the safe way: when unsure, skip or escalate,
never guess. Never stop to ask the user a question: every choice has a rule
here or is an escalation.

1. **Resume first.** `F active` (it hands you the job's lease):
   - exit 0 → resume the printed job (Resuming a job, above) until it reaches
     `pr-open`, `escalated` or `blocked`, then stop.
   - exit 3 → another session drives it: print
     `Factory waiting: job <id> is driven by another session` and wake in
     1800 seconds. Don't touch it.
   - exit 1 → nothing unfinished on this Mac; go on. Jobs under `elsewhere`
     live on the other Mac and are driven there.
   - exit 4 → Linear is down: print `Factory paused: Linear unreachable` and
     wake in 1800 seconds.
   - exit 6 → helper bug: print `Factory stopped: helper error` with the
     traceback and wake in 1800 seconds. Never retry the command in the same
     pass.
2. **Check the usage budget** before starting new work. Run `F budget` from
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
3. **Find candidates.** Linear `list_issues` with team `Goodwiinz`, state
   Backlog, then Todo (follow `cursor` until `hasNextPage` is false). The whole
   backlog is eligible except issues that:
   - carry the label `factory-skip` (the user's opt-out) or
     `factory-escalated` (waiting for the owner);
   - carry the label `Security`. The repo is public, so a PR for an unfixed
     vulnerability discloses it. Security fixes stay with the human;
   - have sub-issues, or bundle several findings in one issue ("Medium and low
     findings", "Remaining ... gaps"). They are too broad for one job;
   - start with `[Owner]`, or ask for a deploy or a production check.

   Order: priority Urgent, High, Medium, Low, then None; oldest first within
   a priority. Call it the list.
4. **Windows.** Check the list in windows of 15 ids, at most 4 windows (60
   ids) per call, so `F claimable` and `get_issue` stay bounded while blocked
   or taken issues at the top never hide the rest:
   - Window 1 is always the top 15 of the list.
   - Windows 2 to 4 rotate through the rest. Start after the id in
     `~/.claude/factory/scan-cursor.txt` (from the top when the file is
     missing or its id is no longer in the list), skip ids already checked
     this call, and wrap to the top at the end of the list. After each of
     these windows, write its last id to `scan-cursor.txt`.

   For each window in turn, run steps 5 to 7 on it. Step 7 takes the first
   id that passes step 6, and a job it starts or resumes ends the call. When
   no id of a window gets that far, take the next window; after the last
   window, step 8.
5. **Git-side check.** `F claimable <the window's ids>` prints `{"cap_left",
   "free", "resume", "elsewhere", "held", "taken"}`. `resume` maps an issue to
   its escalated POLICY or DEFECT job, homed here and not on hold: the owner
   removed `factory-escalated`, which means "answered, go on". `elsewhere`
   (homed on the other Mac: resumed there), `held` (on hold) and `taken` are
   skipped; name them in the idle line. Only `resume` ids go to `F reopen`.
6. **Linear-side check**, for each `resume` and `free` id in priority order:
   `get_issue` with `includeRelations: true`. Skip it when:
   - any `blockedBy` issue is not Done or Canceled;
   - the description says to wait for another PR or issue ("wait for",
     "after #", "blocked on") and that PR is not merged or that issue is not
     Done. Check with `gh pr view <n> --repo goodwiins/NOUS-Research-Assistant
     --json state`;
   - it is assigned to someone other than the user, or it is In Progress.

   Comment once on a skipped issue with the reason, unless an identical
   factory comment is already there.
7. **Resume or start one job**, the first id that passes:
   - **A `resume` id.** Run `F answers <job>`. It collects the owner's answers
     given after the question: Linear comments that start with `Owner:`, and
     PR comments that start with `Owner:` written by the repo owner's account
     (the repo is public). Never read comments for answers yourself.
     - exit 0: it wrote `<folder>/answers.md` (`## The factory asked`: the
       question, with decision.md's reasons under `### Why`; then `## The
       owner answered`: each answer verbatim, oldest first). Read it. An answer that declines the work
       ("no", "cancel", "won't do"): `F set <job> phase=abandoned`, add the
       label `factory-skip`, comment `Factory: job <id> closed on your
       answer.`, and try the next id. Otherwise reopen (below).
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
       no answer): re-add `factory-escalated`, comment `Factory: no reply
       starting with "Owner:" found after the question; still waiting.
       Answer in a comment that starts with "Owner:", then remove the
       label.`, and try the next id.
     - exit 2 (no question on record: no recorded ask, no PR and no job
       creation time): as a refused reopen, below.
     - exit 4 or 6: as in step 1.
     - `"asked_from": "fallback"` in the output (a job asked before the
       helper recorded the ask time; it counts from the PR's creation, else
       the job's): fine, go on as for that exit code.

     **Reopen**: `F reopen <job> --note <folder>/answers.md`, passing that
     file itself, never a copy or a summary. It sends the job back to the
     spec when it stopped there (the answers become `answers-<k>.md`), else
     to build with the answers as the rework (`rework-<round>.md`), and it
     also saves them as `answers-<k>.md`, which the approver reads. Set the
     issue In Progress,
     comment `Factory job <id> resumed with your answer.`, and continue at
     the new phase (Resuming a job). Exit 1 (refused): re-add
     `factory-escalated`, comment once `Factory: cannot resume job <id>:
     <message>` (unless that comment is already there), and try the next id.
     Never retry it in the same pass. Exit 2 (`usage: reopen ...` or `note
     file ... not found`): this pass built the command wrong. Check that
     `<folder>/answers.md` exists and that the command has no other flag,
     and run it once more, corrected. A second exit 2 is handled like exit
     1. Exit 4 or 6: as in step 1. Exit 5 (a concurrent write, or GitHub
     unreachable): print `Factory paused: <message>` and wake in 1800
     seconds; the next pass finds the same `resume` id and runs it again.
   - **A `free` id.** Steps 1 to 7 of `## Steps`, with the issue title plus the full
     description as the request. `F init ... --linear GOO-n` exit 3 (the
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

   Stop after the job reaches `pr-open`, `escalated` or `blocked`.
8. **Nothing eligible** in any window → print `Factory idle: <n> checked,
   <n> labelled, <reasons>.` and stop.

Unattended differences from the steps above:

- A spec-stage question (2b) parks the job in a minute or two; the next wakeup
  starts the next issue.
- A POLICY escalation after a clean build becomes a `[needs decision]` draft
  PR (step 6) and notifies: `Factory: <GOO-n> → draft PR #<n>, needs your
  decision`.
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

- A job just finished, parked or is still active → wake in 60 seconds.
- Waiting on another session's job → wake in 1800 seconds.
- Idle → wake in 1800 seconds.

## Job inventory and health

- `F list`: every job with phase, round, PR and lease.
- `F stats`: per lens, how many reviews passed or asked for changes, how many
  canaries each lens caught, and how often the cross-model lens was skipped.
  Use it to answer "are the reviewers any good".
- `F gc`: what cleanup would remove (dry run); the watchdog runs it with
  `--apply`.
