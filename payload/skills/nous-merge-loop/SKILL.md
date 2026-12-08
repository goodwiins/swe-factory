---
name: nous-merge-loop
description: >
  Babysit a named set of goodwiins/NOUS-Research-Assistant PRs until every one is merged into develop:
  poll checks, mark ready, squash-merge when green, resolve conflicts against
  origin/develop via throwaway worktrees, stop hard on real check failures.
  Use when the user says "merge loop", "merge it when green", "merge them once green",
  "merge once green", "babysit the PRs", "continue the merge loop", "merge loop for
  PRs #X #Y", or after an audit/fix session produces several open PRs that should
  land unattended. Do NOT use for finding or fixing bugs (that is /nous-loop) or for
  one-off immediate merges of an already-green PR (just merge it).
---

# nous-merge-loop — babysit PRs to merge on goodwiins/NOUS-Research-Assistant

One invocation = drive a fixed, named set of PRs to squash-merge into `develop`,
polling until done. This replaces the hand-written "Merge loop, final PR…" prompts.

## Inputs

Resolve the PR set in this order:
1. PR numbers given in the invocation (e.g. `/nous-merge-loop 1056 1058`).
2. PRs opened in this session (check conversation context / `gh pr list --repo <gh_repo> --author @me --state open` filtered to branches this session pushed).
3. If still ambiguous, ask ONCE: "Which PRs?" — then never re-ask.

State the resolved set back in one line before starting:
`Merge loop: #1056, #1058 → develop. Stop condition: all merged or a required check fails.`

## Factory mode: `/nous-merge-loop factory`

Used by the autonomous merge loop. The PR set is every open PR whose head
branch starts with `factory/`, re-listed at every tick for each profile in
`F profile --list` (`gh pr list --repo <gh_repo> --state open --json
number,headRefName,title`). A PR whose job waits on the owner
(`F evidence` prints `EVIDENCE: NONE decision is ESCALATE, needs the
human`; the helper keeps its `[needs decision]` title prefix in step with
that decision) is held, always: never mark it ready and never merge it. Key
on `F evidence`, never on the title.

**Job ownership.** Before acting on a factory PR at a tick, ask who drives
its job: `~/.claude/factory/bin/factory --read-only who <job>` (the job id is
the head branch without `factory/`). When its `next` is `hold` (`state`
`other` or `remote`), another session holds the job (a rework, a reopen) or it lives on another
Mac: hold the PR this tick, report `#<n>: job <job> held by <holder.session>
on <holder.host>` once, and look again next tick. A head that moves while a
rework is on it would merge the wrong code. `continue` (`free`, `stale` and
`mine`) goes on as below; `who` never takes the lease.

Review evidence for these PRs is the factory's own review, checked per PR at
every tick, never remembered from an earlier tick:

```bash
~/.claude/factory/bin/factory --repo <profile> evidence <pr-number>
```

`<profile>` is the PR's profile: the `F profile --list` entry whose
`gh_repo` you listed it from (`nous` for goodwiins/NOUS-Research-Assistant).

Its last line, `NEXT: {"next": ...}`, names the action (the actions: the
`next` table in the swe-factory skill's
`~/.claude/skills/swe-factory/reference.md`, or `F --help`); act on it as
below, with the exit code as the fallback. `merge` is `EVIDENCE: OK`. `hold` is
`EVIDENCE: NONE`, except `refresh_ci` for stale CI: run `F ci-refresh` as
below. `retry_next_tick` (exit 2, 4 or 5: GitHub or Linear did not answer)
holds the PR this tick. `F ci-refresh` ends with one too: `hold` (exit 0 or
1), `retry_now` (exit 2: run it again now, once), `fix_input` (exit 2 with
`usage: ci-refresh ...`: fix the call) or `retry_next_tick` (exit 4 or 5).

- `EVIDENCE: OK` (exit 0): the factory approver APPROVED, every review lens
  passed on the PR's current head, and Claude Code's review (run by the
  review loop, `/swe-review`) passed on that same head. This counts as the
  positive review evidence the review-gate rule requires. CodeRabbit is not
  part of the gate: the owner dropped it on 2026-11-24. Mark a draft ready
  with `~/.claude/factory/bin/factory --repo <profile> ready <pr-number>`
  and merge with
  `~/.claude/factory/bin/factory --repo <profile> merge <pr-number>`,
  with the number written out literally (see Ground rules). Both run `F evidence` again on the PR's current head and refuse unless it
  is OK; `F merge` squash-merges with `--match-head-commit` that head and
  refuses a draft. They are the only way: gh-guard denies `gh pr ready`,
  `gh pr merge` (plain, `--auto`, `--admin`) and the API merge of a factory
  PR. `F ready` exit 0: read the state again next tick. `F merge` exit 0
  (`MERGED: #<n> ...`): the PR is merged. Exit 1 (`EVIDENCE: NONE ...`, or
  `MERGE: REFUSED` / `READY: REFUSED <why>`: the head moved, the PR is a
  draft or closed, or GitHub refused): hold the PR and report the reason
  once. Exit 2, 4 or 5 (for exit 5, gh did not answer: the next tick reads
  the PR's state first): hold it and try next tick. Exit 6: as for `F
  evidence` exit 6. Both end with a `next` as well: `continue` (merged, or
  `F ready` found no draft: go on to the merge), `hold` (marked ready: read
  the state again next tick; or a refusal), `refresh_ci` (stale CI, as for
  `F evidence`), `fix_input` (exit 2 with `usage: ...`: fix the call) or
  `retry_next_tick` (exit 2, 4 or 5: GitHub or Linear did not answer).
- `EVIDENCE: NONE <reason>` (exit 1): hold the PR. Don't merge it; report the
  reason once. Three reasons appear only when `F ci-stale` prints mode `on`
  (with mode `off` or `shadow`, F evidence never prints them):
  - `EVIDENCE: NONE stale CI: ...; F ci-refresh <n> re-tests it`: run
    `~/.claude/factory/bin/factory ci-refresh <n>` once, with the PR number
    written out literally (see Ground rules). It closes and reopens the PR
    itself, at most once per develop tip per PR, so GitHub starts a new
    `pull_request` run on the same head; never close or reopen a factory
    PR by hand. Exit 0: hold the PR
    until its new run finishes. Exit 1 (refused, for example another PR is
    being re-tested, or this develop tip was refreshed already): hold it and
    report the reason once. `CI-REFRESH: WAIT ...` (exit 1; develop moved
    a moment ago): hold it and run `F evidence` again next tick, which
    calls `F ci-refresh` again when the CI is still stale. Exit 2: run it
    again now, once; a second exit 2 is reported (`F gc --apply` reopens a
    PR that `F ci-refresh` closed). Exit 4: hold it and try next tick. Exit 5:
    hold it and try next tick. Exit 6: as for `F evidence` exit 6.
  - `EVIDENCE: NONE CI running: ...`: hold it; ask again next tick.
  - `EVIDENCE: NONE CI freshness unknown: ...`: hold it; ask again next tick.
    When the same PR reads unknown on 3 ticks in a row, report it once with
    the reason: it does not clear by itself (for example a head commit that
    GitHub ran no `pull_request` run for).

  After `F ci-refresh` exit 0, the PR's `statusCheckRollup` can show a
  `Release Gate` FAILURE from the run the refresh cancelled: an entry whose
  `workflowName` is `Test Pipeline` and whose `detailsUrl` names a run
  (`/actions/runs/<id>/`) with an id at or below `ci_refresh.run` in
  `F show <job>`. Skip such entries: they are not a failed check, never
  stop the loop and never hold more than this PR. `F evidence` decides.
  `F --repo <profile> checks <n>` skips them itself: read a factory PR's
  checks there (step 1). Its `next`: `continue` (green), `hold` (running,
  cancelled or stale, or none reported yet), `rework` (failed: hold the PR and report the
  failing names once; the review loop sends it back), `report` (failed,
  and the job is not `pr-open`: hold it and report once).

  Never answer stale CI with `update-branch`, a push or a re-run: they move
  the head or test the old merge, and `F ci-refresh` keeps the head.
- Exit 2 (gh failed), 4 (Linear unreachable) or 5: hold the PR this tick and
  ask again next tick.
- Exit 6 (`factory: INTERNAL ERROR` and a traceback; no `next`): a helper bug. Stop the
  tick, report the traceback, and never read it as "hold" or retry it in the
  same tick.

**Never push to a `factory/` branch, and never run step 3 or
`update-branch` on a factory PR.** Only `~/.claude/factory/bin/factory push`
publishes factory branches (privacy scan, gitleaks, approval gate); a hook
blocks `git push` to them. A factory PR that is CONFLICTING or DIRTY: hold it
and report once `#<n> conflicts with <base>; the review loop sends it back`.
The review loop (`/swe-review` section 3) sends it back with `F reopen <id>
--to build --note <file>` describing the conflict; the factory merges
`origin/<base>` into the job branch in that rework, re-reviews and re-approves
it, and `F push` publishes it to the same PR. A BEHIND factory PR: `F merge`
it as usual when the checks are green (NOUS's develop does not require
up-to-date branches); if GitHub refuses the merge because the branch is behind
(`MERGE: REFUSED`), hold it and report it once: updating it would void the
evidence.

A factory PR's profile is its job's (`repo` in `F show`, `F profile <job>`):
every command in this skill takes that profile's `<gh_repo>`, `<base>` and
`<path>` (Ground rules), and `F evidence` runs as `F --repo <profile> evidence
<pr-number>`.

All other rules below still apply: green required checks, no admin merges,
stop on a failed required check. In factory mode a failed check holds only
that PR, not the whole loop. Never stop the loop because the set is empty:
report `Merge loop idle: no factory PRs ready` and wake again in 30 minutes.

**Pacing (factory mode).** Pass `/nous-merge-loop factory` back verbatim, never
a carried-state prompt. Wake in 300 seconds while a factory PR waits on running
checks, else 1800. Step 4 and Termination do not apply: factory mode never
cancels its loop.

## Ground rules (non-negotiable)

- `<gh_repo>`, `<base>` and `<path>` below are the profile's `gh_repo`, `base`
  and `path`: `~/.claude/factory/bin/factory --read-only profile --repo <profile>`.
  Outside factory mode the profile is `nous`, the helper's default
  (`goodwiins/NOUS-Research-Assistant`, base `develop`, `~/development/RAG_system`);
  in factory mode it is the PR's own. **Never** rebase or merge against a local
  `<base>` (NOUS's local `develop` is a diverged secret-scrub fork, ~2400 commits
  behind); always `git fetch origin` and use `origin/<base>`.
- Safe-ops: no `git checkout`/`reset`/`pull` in the main working tree. All conflict
  work happens in a throwaway worktree under `<path>/.claude/worktrees/`.
- **Squash-merge only** (`gh pr merge N --squash`; a factory PR only through
  `F merge`, which squashes). Never merge-commit or rebase-merge.
- A FAILED required check is a stop, not a retry. No retry storms.
- Gitops bot commits (`chore(gitops): update dev/staging images … [skip ci]`) land on
  develop after each merge — expect them; they are not conflicts you caused.
- Write PR numbers, shas and branch names into `gh` and `git` commands
  literally: no variables (`$SHA`, `$BRANCH`) and no substitutions (`$(...)`,
  backticks). The gh-guard hook reads only the command line. It denies
  `gh pr merge` and `gh pr ready` of a factory PR (`F merge` and `F ready`
  do them), a `gh pr edit`/`review`/`close`/`reopen` on a factory PR with an
  argument it cannot read, and any `git push` whose refspec it cannot read.
  Read the value in one call, then write it out in the next.

## The loop (one tick)

For each unmerged PR in the set, in order:

### 1. Read state — one call

```bash
gh pr view N --repo <gh_repo> \
  --json state,isDraft,mergeable,mergeStateStatus,statusCheckRollup,headRefName,title
```

Classify:

| Condition | Action |
|---|---|
| `state == MERGED` | Mark done, next PR. |
| Checks still running | Wait (step 4). E2E is the slow gate — often 15–25 min. |
| `isDraft == true`, all checks green, `mergeable == MERGEABLE` (factory PR: also `F evidence` OK) | `gh pr ready N --repo <gh_repo>` (factory PR: `F --repo <profile> ready N`), then read the state again next tick (a draft reads `mergeStateStatus` DRAFT until then). |
| `isDraft == false` + all checks green + `mergeStateStatus == CLEAN` + `mergeable == MERGEABLE` | Merge (step 2; factory PR: `F --repo <profile> merge N`). |
| `mergeable == CONFLICTING` or `mergeStateStatus == DIRTY` | Resolve conflicts (step 3). Factory PR: hold and report; never step 3. |
| A **required** check concluded FAILURE / TIMED_OUT / STARTUP_FAILURE / ACTION_REQUIRED | **STOP the whole loop.** Report which check, link the run (`gh pr checks N --repo <gh_repo>`), do not merge anything further, do not auto-fix unless the user asks. |
| `mergeStateStatus == BEHIND` | `gh api repos/<gh_repo>/pulls/N/update-branch -X PUT` (or merge `origin/<base>` in via worktree if that 422s), then wait for re-run. Factory PR: never; see Factory mode. |

**Check-run quirk:** in `statusCheckRollup`, judge run state by `.status`
(`COMPLETED`/`IN_PROGRESS`/`QUEUED`), not `.conclusion` — conclusion is an **empty
string** while a check is running and naively reads as "not success". Only a
COMPLETED check with conclusion FAILURE/TIMED_OUT/STARTUP_FAILURE/ACTION_REQUIRED
counts as failed; SKIPPED and NEUTRAL are fine; CANCELLED and STALE are no
result: wait for a new run. `~/.claude/factory/bin/factory checks N --repo <profile>`
reads them this way (a status context by `.state`) and prints `CHECKS:
GREEN|PENDING|FAILED|NONE`, the failing and pending names and `next`; it
does not know which checks are required.

### 2. Merge

```bash
# if draft:
gh pr ready N --repo <gh_repo>
gh pr merge N --repo <gh_repo> --squash
```

A factory PR: never these. Run `~/.claude/factory/bin/factory --repo <profile> ready N`,
then, next tick, `~/.claude/factory/bin/factory --repo <profile> merge N` (see
Factory mode).

After merging, re-check the remaining PRs immediately — a merge often flips
siblings to BEHIND or CONFLICTING (chat PRs frequently overlap on
`frontend/src/hooks/chat/useChatSession.ts` / `useChatStreaming.ts` and
`backend/src/api/agent/streaming.py`).

### 3. Conflicts — throwaway worktree, never the main tree

Never for a `factory/` branch (see Factory mode).

```bash
cd <path>
git fetch origin
git worktree add .claude/worktrees/mergefix-N origin/<headRefName> -b tmp/mergefix-N
cd .claude/worktrees/mergefix-N
git merge origin/<base>        # resolve, preferring to keep BOTH sides' tests
# run the touched-area check before pushing (NOUS's):
#   frontend touched → cd frontend && npx vitest run <affected test files>
#   backend touched  → cd backend && .venv/bin/pytest <affected tests> -q
```

Then push in a **separate Bash call**, after the call that created the
worktree. The guard reads the current branch when the command starts; in the
call that creates the worktree, that folder does not exist yet, so the guard
denies the push of `HEAD`. Write the branch name literally:

```bash
cd <path>/.claude/worktrees/mergefix-N && git push origin HEAD:<headRefName>
```

Then clean up, in another call:

```bash
cd <path>
git worktree remove --force .claude/worktrees/mergefix-N && git branch -D tmp/mergefix-N
```

If the conflict resolution is not mechanical (semantic overlap, both sides changed
the same logic), stop and report instead of guessing.

### 4. Waiting between ticks (not factory mode)

Do not busy-poll. Schedule the next tick with the `/loop` skill:
interval `5m` while only fast checks remain, `10m` while E2E is pending.
Each scheduled prompt must carry full state so any session can pick it up, e.g.:

> Merge loop (goodwiins/NOUS-Research-Assistant): #1054 #1056 MERGED. Remaining: #1058
> (fix/chat-thread-switch-transcript-bleed), waiting on E2E. Once
> mergeStateStatus CLEAN + mergeable + all checks green (use .status for
> check-run state), mark ready if draft and squash-merge. If CONFLICTING,
> merge origin/develop in via throwaway worktree, resolve, push. If a required
> check FAILS, stop and report. (Factory mode: never push to factory/
> branches; hold conflicting factory PRs for the review loop.)

Updating the carried state each tick (which PRs merged, which remain) is what
prevents the stale-prompt drift seen in past loops.

## Termination (not factory mode)

- **Success:** every PR in the set is MERGED. Cancel any scheduled /loop tick.
  Report one line per PR: number, title, merge commit.
- **Failure stop:** a required check failed or conflicts were non-mechanical.
  Cancel the /loop tick, report exactly what blocked and the one command to
  inspect it (`gh pr checks N --repo <gh_repo>`).
- Never leave a /loop schedule running after termination.

## What this skill does NOT do

- It does not pick which bugs to fix (`/nous-loop`) and does not review code
  (`/code-review`, `pr-review-toolkit`). If a PR in the set has no review yet and
  the user asked "review then merge", run the review first, once, then enter the loop.
- It does not push new feature commits to a PR branch — only conflict-resolution
  merges of `origin/<base>`, and never to a `factory/` branch.
