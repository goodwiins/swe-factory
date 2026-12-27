# swe-factory: one job

The job part of the swe-factory skill: `SKILL.md` routes every input but
`next` here, and defines `F`. Before you act on the input, read
`~/.claude/skills/swe-factory/reference.md` whole: its Ground rules bind
every step below, and it holds step 1, step 7, "The owner's answer" and
the helper's conventions (the `next` table, `F` exit codes, a missing
worktree, what a session may `F set`) that the steps use.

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

## Starting a job

With a Linear id and no request, use the issue title plus the first paragraph
of its description as the request.

State the job back in one line before starting:
`Factory job <id>: <request> → draft PR on <job's base branch, from job.json>. Cap: <max_rounds from F show> review rounds.`

## Steps

Step 1, "Create the job", and step 7, "Escalate", are in `reference.md`:
the loop runs them too. Steps 2 to 6 follow.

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
| 3, 4, 5 | another session holds the lease; Linear unreachable; another Mac wrote first or GitHub unreachable (in shadow and gate mode `decisions` reads and writes the job) | as for every `F` command (reference.md): 3 stop touching the job, 4 stop the pass, 5 run `F decisions` again later |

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
rule. With a Linear issue it sets `factory-escalated` and **Todo** before
parking. Never write the label or state yourself. For POLICY it then posts the question and returns `thread`.
Never post a second question. For SENSITIVE use step 7's comment
(`reference.md`). On exit 4 stop the pass with the stopped-pass report
including `## For the human`. Unconfirmed flags leave the job unchanged.
If the job is already parked, retry only `F answers <id> --ask` for the
unconfirmed POLICY question. In an attended session the owner started
directly, ask the owner here as "Owner answers from chat" says. On a
new accepted answer resume the job at once.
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

- `STATUS: BLOCKED` → write `decision.md` (`ESCALATE`, `KIND: DEFECT`) and go
  to step 7 (reference.md). Put the builder's diagnostic evidence under
  `## Why`. Under `## For the human`, explain the blocker and ask the
  specific decision in plain language. Keep material risks and alternatives.
  When a retry is an option, say which check will run again and that
  replying `retry` keeps all gates in place. Leave logs in the job folder.
- `STATUS: READY` → run the related-tests gate. Run it after every builder
  return (the first build and every send-back), before `F commit`:

  ```bash
  ~/.claude/factory/bin/factory-related-tests --check <id>
  ```

  The hook, handback and CLI serialize checks per job. Wait for the active
  check. A fresh matching report can serve the next caller, while the
  staged commit always tests again. If the host blocks the marker or
  Factory's sandbox, keep the job at this gate. Report the host error.
  Do not send it back for a code change or count it as a review round.
  This host error takes precedence over the exit-code retries below.
  Use only the gate's own pre-test diagnostic. A test that starts and
  fails, even with an I/O error, still follows the RED path.
  For NOUS shell regressions the gate sets `RUN_CI_BASH` from the
  job venv's regular executable at `bin/bash`. If that entry is absent,
  the gate picks up Homebrew Bash 5 automatically. A missing
  prerequisite cannot be fixed by adding an unrelated passing test.

  For a NOUS CI script with focused pytest regressions, the staged check
  also compares the staged tests against base and staged scripts in two
  disposable directories. Keep the `Shell replay` result from the commit
  output in the validation notes. An inconclusive comparison gives no
  evidence of a fix. It never replaces the code reviewer or a required lens.

  It runs the job's related tests and the lint backstop, as the profile's
  `related_tests` and `lint` say. NOUS repo (profile `nous`): vitest related
  for changed frontend files, the mapped pytest files in the job venv, the
  tests that import a deleted backend module or a deleted frontend/src or
  frontend/app source, tests/unit/scripts when scripts/ changed, and
  `scripts/docs/check_doc_snippets.py --strict` on the changed README.md and
  docs/guides, docs/api and docs/engineering Markdown files (the profile's
  `related_tests.doc_snippets`; a base without the script gives
  `RELATED: SKIPPED doc-snippets: <script> is not on the job's base`, a pass,
  and a change that deletes or moves it is RED;
  failures only in blocks the change did not touch, in docs that were already
  there, are not the job's: `doc-snippets: failed only in blocks this change
  did not touch: <path>:<line>, ...`, a pass (a block counts as untouched
  only when it is, fence to fence, also a block of the base doc: a fence the
  change adds, deletes or rewrites around or above an old block makes its
  failures the job's); a renamed doc counts as new (the diff runs with
  `--no-renames`), so renaming a doc that already fails is RED, as is an old
  failure in a doc whose path holds `; `; a docs-only change whose check
  passed reads `RELATED: SKIPPED no changed file maps to a test;
  doc-snippets passed on <n> file(s)`); and the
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
  limit. By default it waits up to 870 s for a hook, then allows 870 s for
  checks. The full NOUS backend lane alone gets 1800 s from the start of
  checks, including any earlier targeted attempt. `FACTORY_RELATED_BUDGET`
  overrides the wait and check limits. Run it in the background and act on
  its exit code when it finishes.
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
    under `## For the human`), then go to step 7 (reference.md).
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
  - `COMMIT: REFUSED` with `authorized repair stopped` or `automatic repair
    stopped` → escalate DEFECT with that reason (step 7, reference.md). The
    approved spec or file scope needs the owner.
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
~/.claude/factory/bin/factory diffbase <id> --review
~/.claude/factory/bin/factory set <id> phase=review round=<N> lenses:<N>=<lenses, comma-separated>
```

Wait for `diffbase` to succeed before `set`. It fetches the base, records the
merge-base and returns one JSON object with `base_sha`, `head` and all
`F lenses` fields for that pair. Use it for this round only. No separate
head or lens lookup is needed. On exit 5 (fetch failed or refs moved),
retry the whole lookup later. A parallel fetch can move the shared base
ref during the lookup. Never use partial or earlier output.
Record exactly the returned lenses (never `ui` and `ux` for a profile without `ui_path`, never `verify`
when its `features.verify` is off): `set` refuses a list without
`code,security`, without `ui,ux` when rendered frontend source changed, and
without `verify` when the job's pinned plan needs it in gate mode.
On a resumed round, `set` exits 2 when the list "drops <lens>", a lens
that already wrote its verdict (`F lenses` no longer lists `xmodel`, say):
run it again with that lens added, and never delete its review file.

Then decide the verify lens of the round, in every mode:

```bash
~/.claude/factory/bin/factory verify-env <id> <N>
```

It takes seconds and prints one JSON object.

For shell-only pytest changes, the restricted verifier cannot run the shell.
Shadow mode records the skip on an old positive pin. An explicit
`no-runner` plan records INCONCLUSIVE and keeps the gate's waiver requirement.
In both cases the code reviewer independently replays the base and head
regression. Report both outcomes separately. Never retry a skipped lens or
treat the replay as a verifier PASS.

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
Head: <head from this round's diffbase --review>
Base SHA: <base_sha from this round's diffbase --review>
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
| 1 | at least one CHANGES (a table of lenses); `worktree missing on this Mac` is not one | rework (below); for the missing worktree, see "A missing or foreign worktree" in reference.md |
| 2, a row that says `escalate` (`INCONCLUSIVE (<why>): escalate`, `verification plan disputed: escalate to the spec`) | the verifier could not decide, or the code reviewer disputes the spec's verification plan | escalate DEFECT now (step 7, reference.md) with the row; never re-run the verifier |
| 2, the `verify` row is `MISSING` or `not written by verify-collect` | no collected verify result for this head | run `F verify-collect <id> <N>` once; when it has nothing, `F verify-env <id> <N>` once and follow its answer; still so: escalate DEFECT |
| 2 | a review is missing, malformed, or stale (`HEAD` ≠ branch head) | re-run only those lenses once with the same prompt; still 2 → escalate |

**Rework.** Before any rework round, at the cap or not, run
`~/.claude/factory/bin/factory growth <id>` (read-only, one JSON object).
When its `rebuild` is true (the change grew 3x or more since round 1 to 300+
added lines, or 3+ latest rounds had only the cross-model lens asking for
changes), do not rework: escalate POLICY (step 7 in reference.md, with `KIND: POLICY` and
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
| exit 0, `"action": "auto-repair"` | the open code findings (alone, or with the cross-model lens's) name one defect with a fix, in `defect.file` (GOO-1047): `max_rounds` went up by one, the job's one automatic repair round. Keep the issue In Progress, skip step 7 (reference.md) and leave `factory-escalated` off. Rework as below, with the repair-round line in the message: `F commit` refuses a file outside the spec's `## Files` this round. The next cap escalates `the automatic repair round is used` unless only the cross-model lens dissents |
| exit 1, `"action": "escalate"` | escalate DEFECT with the open findings and its `why` (step 7, reference.md). A `why` of `not converging: ...` means every finding of this round is in a file no earlier round named: the fixes keep uncovering new defects, so another round would not settle it; say so in the escalation. Its `no_auto_repair` says why the automatic repair round did not apply; quote it under `## For the human`. When its `growth.rebuild` is true, escalate POLICY as in Rework above (Rebuild narrow first) instead. |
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

After `"action": "auto-repair"`, add this line to that message, and to
`rework-<N+1>.md` when you write one: `This is the automatic repair round
for <defect.file>. Stay inside the spec's ## Files: F commit refuses any
other file. If the fix needs another file or a spec change, write STATUS:
BLOCKED.` A BLOCKED build or a refused `F commit` escalates DEFECT (step 7,
reference.md).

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
`factory-approver` (step 4b uses this same prompt). Run
`F diffbase <id> --with-head` afresh before every approval, including a
canary or resumed `approve`. Retry exit 5 later. If the helper cannot verify
a saved owner answer, stop before dispatching the approver and report the
refusal. Use the returned pair for the approver only. Never substitute the
review or canary's pair.

```
Job folder: <folder>
Job id: <id>
Worktree: <worktree>
Branch: factory/<id>
Final round: <N>
Base ref: <base from job.json>
Head: <head from diffbase --with-head>
Base SHA: <base_sha from diffbase --with-head>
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
  decision.md as your own escalation (step 7, reference.md): line 2 `KIND: DEFECT`, keep
  `HEAD:` and the approver's `## For the human`, then go to step 7 (reference.md).
- `ESCALATE` with `KIND: DEFECT` and `REWORK: REVIEW` → check the repair
  allowance below. Any other DEFECT or SENSITIVE → step 7 (reference.md). A missing KIND:
  rewrite decision.md as above (line 2 `KIND: DEFECT`, keep `HEAD:` and the
  approver's `## For the human`), then go to step 7 (reference.md).
- Anything else → re-run once, then step 7 (reference.md).

**Owner-authorized review repair.** The owner can grant one allowance of
1–4 extra rounds from their own terminal on the job's home Mac after the
spec is agreed. An already parked DEFECT still resumes through step 7 (reference.md) or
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
  note. Keep the issue In Progress. Skip step 7 (reference.md) and leave `factory-escalated`
  off. Run the full review and approval on the new candidate head.
  If the cross-model lens is unavailable or fails its normal retry, escalate
  DEFECT with the reason. The repaired head needs that review to publish.
- Exit 1 with `"action": "escalate"` goes to step 7 (reference.md) with the approver's
  decision and the helper's `why`. If the helper reports a hold, stop and
  report the hold. Exit 2 goes to step 7 (reference.md) with the message. For exits 3–6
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
   <the agreed scope and applicable rule, without quoting the reply>

   ## Acceptance criteria
   <the spec's criteria with met/NOT RUN status from build.md>

   ## Screenshots                 ← only for UI changes
   Before/after for <n> states, on the Linear issue.

   ## Validation
   <commands from build.md and their results; NOT RUN stays NOT RUN>

   ## Review
   Rounds: <N>. Lenses: <list>. All PASS on <short head>.
   <with a recorded cross-model dissent instead: "All PASS on <short head> except the cross-model review (CHANGES, <n> findings): see 'Needs your decision'.">
   <with a lens the owner waived instead: "All PASS on <short head> except <lens>, which the owner waived: see 'Waived'.">
   <"Cross-model review skipped." when xmodel_skipped is set; no reason here>
   <the line `F show` gives as verify_runs.<N>.pr_line, verbatim, on a line of its own; only when round N recorded the verify lens>

   ## Waived                      ← only when `F show` has `waived.<lens>` for round N
   - <lens> review, round <N>, head <first 7 of waived.<lens>.head>: "<the finding it waives, quoted from round-N/review-<lens>.md>"
   <one line per waived lens; the approver's decision.md has the same section. Push, pr-create and pr-edit refuse a pr-body.md that lacks a waived lens or its head here>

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
   - `escalate`: escalate DEFECT with its message. If the sole failure is
     `worktree has uncommitted changes`, leave every file alone. Ask the
     owner to inspect the changes and choose `Retry` after settling them.
     Only the owner may decide to discard edits. On reopen, follow the
     returned phase. A return to `approve` needs a fresh approver decision
     and all push checks on the same head. Other failures include anything in the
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
      the JSON inline (the signed URL lives 60 seconds). Only if inline
      quoting is unsafe, Read an existing upload.json first, then write
      the fresh response to
      `<folder>/upload.json` with the Write tool, then run
      `F put-upload <sheet path> <folder>/upload.json` in a Bash call of its
      own: a call that writes the file and runs the helper is refused
      (GOO-880), and the retry can outlast the URL. Require a confirmed
      Write for this sheet before passing a path. On any refusal stop
      the pass. Never reuse an old file or signed URL. On the next pass
      reconcile Linear first and prepare a fresh upload if still needed.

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

5. Linear: set the issue to **In Review**. For a POLICY escalation,
   add `factory-escalated` and run `F answers <id> --ask`. It posts the
   PR question and returns its `thread` ID. Repeat only this command if the
   question is unconfirmed. Otherwise, for an approved PR comment
   `Factory: draft PR #<n> <url>`. Leave Done to the review loop
   (/swe-review section 2).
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

`F gc` (run by the watchdog) removes the venv after the PR merges or
closes, and the worktree once the job's session has closed too.

### Escalating: step 7 is in `reference.md`

Step 7, "Escalate", is in `reference.md`, because the loop escalates too:
follow it there. What follows is for a job session, once step 7 has asked:
the owner's answers in chat.

#### Owner answers from chat

The owner chose on 2026-11-26 to answer in chat too ("chat hook, no tap"):
a hook records the owner's own prompts and AskUserQuestion answers, and
`F answers` accepts a record only when this session's transcript holds it.
Ask chat questions for POLICY and DEFECT only in an attended Claude Code
session the owner started directly. The plugin checks process ancestry
before showing a marked AskUserQuestion dialog.

In Claude Desktop's **Code** tab or the interactive Claude Code CLI,
the owner can choose an option or type a custom answer in the dialog.
Never ask for a prefix, an issue key or a label change. In a session that
already has the owner present, show the dialog without asking them to
start a command. `/swe-factory answers` opens the waiting queue on demand.

In Codex, use the attended `ask_owner` form in the Codex skill instead of
the Claude hook steps. The helper supplies the complete question. Neither
an unattended loop nor a subagent asks the owner a question.

In Claude, first run `F answers <job id>`.

Before requesting a DEFECT retry, check Linear with `includeRelations: true`.
If the failed check depends on an open `blockedBy` issue and there is no
independent decision, stop here for this job, even on `waiting_for_owner`.
Leave it parked. Report only the blocker and what must land, in one sentence.
No dialog, Reply link, repost, retry request or claim about a saved answer.
A merge or resume request never substitutes for an owner decision.

On exit 0 with a file go straight to
step 3. On `deferred`, wait. For an explicit request to change that decision
on a named job, use a fresh dialog after the deferral. Never re-prompt on
a missing reply. Otherwise only exit 1 needs a new question.
If it includes `needs_question`, run `F answers <job id> --ask` once to
restore the Linear thread before the dialog. If `reply_problem` says the
question changed or predates its recorded hash, follow the refresh steps
below. Show other problems without asking for a second answer.
Skip holds, interrupted owner resolutions and jobs on
another Mac. Never repeat an answered question.

1. Run `F chat-ready` immediately before each batch. Save its `asked_since`
   value. On failure, follow the Linear handoff below.
   The owner can use **Reply** there. Ask with AskUserQuestion only after
   readiness succeeds.
   Use the issue key (such as `GOO-537`) as the dialog header. Put context
   and the reason for a recommendation in the option descriptions. Never
   prefix the question with an issue key, PR number, summary or advice.
   Use one complete question per job. Copy the output of
   `F ask-marker <job id> --question` into the question field. It includes
   the current marker on its own line, using the issue key when unambiguous.
   `F ask-marker <job id>` prints just the full job marker
   `[owner-answer <job id> q=<hash>]`. The hook needs that marker.
   If the question ends with `Options:`, use the given options in order,
   one complete line per label without the bullet. Use single selection.
   Offer the recommended option first, labelled `(Recommended)` when present.
   Never infer options from findings. Keep custom text available.
   For several related decisions, offer complete choices or let the owner
   type a custom answer covering all of them. Never split one job across
   dialogs. A background loop can collect the first answer immediately.
   Batch up to four different jobs. If preflight says “No dialog shown”,
   repair only the indicated entries. Never ask again for a recorded decision.
2. After the dialog, run `F answers <job id> --asked-since <value>` with the
   timestamp from step 1. It requires a verified dialog answer for this job
   from this session after preflight. Even without an `owner answer captured for <id>` line,
   run this check. The preflight receipt and the completed user-confirmed
   transcript can recover a missing delivery. Only `status: saved` confirms
   a saved decision. If collection fails, retry with the same timestamp
   before reporting the reason. Never ask for re-entry while delivery is
   uncertain. A cancelled dialog leaves the job waiting. Verified dialog
   answers stay on the job's home Mac. Collection leaves the label in place.
3. On exit 0 with a file, read
   `answers.md` as "The owner's answer" in reference.md says (a declining answer closes the job;
   an answer that picks Rebuild narrow abandons it with `F set <job>
   phase=abandoned rebuild=yes` and without `factory-skip`, so the next pass
   starts a fresh job from base), then **Reopen**
   (`F reopen <job>`) and set the issue In Progress. The helper
   replies in the thread. Do not add another confirmation.
   A `[needs decision]` PR (phase `pr-open`, decision `ESCALATE`) goes back
   to the approver instead: `F reopen <job> --to approve` (a pr-open job refuses a reopen without `--to`), then
   "After an approve that follows the owner's answer" under Resuming a job.
   One exception, for a PR from "Rules the owner delegated" (`F show` has
   `provisional`, or `xmodel_dissent` for the job's round): when the answer
   picks an option other than the one built, or asks to rework the
   cross-model findings, or you cannot tell, send it to build instead:
   `F reopen <job> --to build`, then continue at
   step 3 (step 6.3 updates the PR, and drops `[needs decision]` from its
   title on APPROVE). The helper checks the recorded answer. At the cap this gets one more round,
   once per job; a second such refusal is reported to the owner.
   A job homed on the other Mac (`"here": false`): stop after `F answers`;
   its home Mac collects the reply from Linear. Stop on `deferred` too.
   Two answers are not reworks (GOO-827); follow "The owner's answer" in
   reference.md for both, and do not reopen. An answer that changes the
   spec (a requirement or criterion added, dropped or changed) of a job
   with a PR, in any round, or of a job in its last round before the cap
   (`round` equals `max_rounds`), PR or not: a spec change is a new job
   (Rebuild narrow, or a new issue); never reopen it `--to spec`, and
   never send it `--to build` to build the new spec. An answer that ships
   the head as it is over a CHANGES (waive the review or a lens): a
   session never waives. Run `F answers <job> --defer` and give the
   owner the command from reference.md. Only the owner runs
   `F resolve <job> --waive <what> --to approve` on an escalated job.
   For a successful transition with failed label cleanup, retry only
   `F answers <job> --cleanup`.
4. Only rejected records, or exit 1: tell the owner, with the reasons in
   `chat.rejected`, and leave the job escalated. Never answer a question
   yourself, never retry by writing a record, and never quote the owner with
   a leading `Owner:`. Never write `answers.md` from a chat answer yourself:
   only `F answers` writes it.

If the dialog is unavailable, the hook denies it or `F answers` rejects
the session's ancestry, stop the chat answer queue for this session.
Explain why. Run `F answers <job id>` once and handle a saved answer first.
For `waiting_for_owner`, say what is blocked and link **Reply** directly to
`reply_url` in the same response. State the decision needed in one sentence.
End this attempt without polling or asking for a second confirmation.
The owner can click **Reply** and type their decision. Factory clears
`factory-escalated` after the job moves. They can also start Claude Code
directly and run `/swe-factory answers`. Normal loop passes collect replies.

Unattended loops (`/loop /swe-factory next`, `/loop /swe-review`) never call
AskUserQuestion: nobody is there to answer. The owner answers in chat only
in an attended session they started directly; `/swe-factory answers` walks the queue for them:
Use `collect` from `F --read-only waiting --answers`. It lists local POLICY
and DEFECT candidates oldest first. Run `F answers <id>` separately for
each candidate before asking. Only ask unanswered questions as in steps
1 to 4. If the initial readiness check failed, use the Linear handoff
above for current unanswered questions. Never ask the owner to approve a
bulk repost. Leave missing or changed questions to the worker refresh
path below. A SENSITIVE job is never asked
in chat: it needs the owner's own `F reopen` from their terminal.

Jobs under `FACTORY PROCESSING` need collection, cleanup or a worker check.
Never open a dialog for those rows. On an eligible local job,
use `F answers <id>` and follow step 3 on success. If the transition already
committed, run only `F answers <id> --cleanup`. Leave held, remote and
resolving jobs alone. A missing reply waits for collection.

When the collector requests a fresh question, the worker checks the current
job and decision on the home Mac. For a matching ordinary escalation within
your authority, run `F escalate <id> <kind>` once with its recorded POLICY or
DEFECT kind. The helper checks the decision against the published branch.
If the decision needs local rework verified, use this same command
once. It checks that the local commit builds on the unchanged PR. On
exit 5, retry the check later. On exit 1 leave the job parked and report
the reason. Never reset the checkout, repush the branch or edit a decision
to force a match. Report an unresolved revision once for review in the
owner's terminal. Wait for that review before trying again. If the helper
reports invalid shared data, check the shared job record and leave the
local decision file intact.
If local work changed, check whether the published PR advanced to that
exact commit. For an eligible ordinary escalation with a current saved
reply and no deferral, run `F reopen <id>` once on that match. Factory
rechecks the published revision and asks again for the new work. Wait
for that answer. For any other mismatch, keep the saved reply and report
the problem. Never use this step for a protected decision.
When only the checkout directory is missing, Factory checks the retained
job branch in the same repository. On a match, collect as usual and let
reopening reattach it. A first push retry also needs the exact reviewed
branch. If unavailable, wait for it to return before retrying.
If a different commit appears on the remote branch before the first push,
leave the reply and job parked. Report the mismatch once. Never delete or
overwrite the remote branch to retry.
Leave symlinks, unrelated folders, detached checkouts and checkouts on
another branch intact. Report the affected worktree on the home Mac.
If another checkout holds the job branch, keep the job parked. Never
detach or delete that checkout to resume an answer.
Check both the recorded and default paths. If the branch cannot be
verified, leave the job parked and report the missing branch. Retry when
the reviewed revision is available on the home Mac. Never request a
second answer to restore the same checkout.
Leave the new question parked. Retry a failed thread post with
`F answers <id> --ask`. In an attended session, after a confirmed refresh,
run `F answers <id>` once. Follow step 3 for a saved answer. For
`waiting_for_owner`, link **Reply** to the new `reply_url` immediately
and end the attempt. Never poll for a person to answer.
A replacement requires its own thread reply or a
verified dialog. A standalone PR or issue comment cannot answer it.
Never carry over an old reply or ask the owner to repair the record.
If the decision file needs restoration, report that
worker task without offering the obsolete question.

A verified chat answer keeps its `(from chat)` heading. It never decides
a SENSITIVE escalation and never opens the approver's flagged-PASS exit.
Never copy a dialog answer into Linear. An older explicit `owner:`
message or a cross-Mac handoff uses the existing one-time Linear transport.

**Handle a recorded answer immediately.** The hook only records. When
`owner answer captured for <id>` appears, run `F chat-pending`, then
`F answers <job id> --cleanup` for cleanup rows and `F answers <job id>`
for the other jobs. Follow step 3 or 4 for a local job you drive.
Both loops check for pending answers (autonomous
A3, swe-review section 6), so an answer survives a closed session.
The autonomous loop uses the `pending` array from `F slot` when available.
Otherwise it runs `F chat-pending`, as the review loop does.
The watchdog `factory-up` checks every 30 minutes.
Exit 1 means nothing waits. On exit 4 the next pass retries.

Only the owner reopens a SENSITIVE escalation, from their own terminal, with
their decision in a file: `F reopen <id> --to approve --note <file>` after
reviewing it, or `--to build --note <file>`. With `--to build`, the decision
goes under a `## The owner answered` heading in that file: `F reopen` then
also saves it as `answers-<k>.md`, the only place the approver takes an owner
decision from. A SENSITIVE job that escalated at the spec (or at round 0
with no stage recorded) goes back with `F reopen <id> --to spec --note
<file>`, which is also the default when `--to` is left out. That saves the
note as `answers-<k>.md`, sets the round back to 0, and
moves the earlier `round-<N>/` folders to `round-<N>.pre-respec-<k>/`. A job
that already has a PR refuses `--to spec`. For every target the note must
hold the owner's own decision: a note with only `(from chat)` answers is
refused. `F` refuses all of these to any Claude session; the loop resumes the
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
| `approve` | step 5, with a fresh `F diffbase <id> --with-head` (the approver reads any `answers-*.md`) |
| `pushed` | step 6.3 |
| `escalated` | Follow "Owner answers from chat" for an ordinary decision. Check the dependency before requesting a retry. Never treat a resume request as approval. SENSITIVE and interrupted resolutions stay with the owner in their terminal. |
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

`F claim` checks every numbered answer against its reopen record. A refusal
requires restoring the original files on the home Mac. Never edit a receipt
or recreate an answer from memory. If an older job lacks the digest, ask the
owner to review the work. If the owner decides to replace an unfinished job,
they must first run `F set <id> phase=abandoned` and confirm the change.
Only then can they start a fresh job for the same issue with a new decision.
Never abandon a job automatically to get past this check.

Only resume a job with `"here": true` in `F show`; `F active` lists jobs homed
on the other Mac under `elsewhere`, and they are driven there.

**A dispatched job session.** `/swe-factory resume <job-id> --unattended`
comes from the loop (Autonomous mode, "Dispatch"), through
`factory-job-session open`, into this job's own session. Resume the job as
above, starting with `F claim <id>`, with these differences:

- Follow "Unattended differences" (reference.md). Keep owner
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
  closed or abandoned, or a day after it parked. A job that comes back
  after that gets a new session, which resumes from the job's folder. The
  closed session's conversation stays in Claude Code's history
  (`claude --resume`), and the job's state stays in its folder.

After an approve that follows the owner's answer to a `[needs decision]` PR
(the review loop reopens those): on `APPROVE`, rewrite `pr-body.md` without
`## Needs your decision` and with `## Owner decisions`, run
`F pr-edit <id>` (it drops the `[needs decision]` prefix, since decision.md
is `APPROVE`), then `F set <id> phase=pr-open`. The head did not change, so nothing is pushed.
The same holds after the owner's `F resolve` (GOO-827): the job comes back
in `approve` on the same head with the waivers set. Run the approver; its
decision.md carries `## Waived`, and pr-body.md gets the same section
(step 6.1) before `F push` or `F pr-edit`.
