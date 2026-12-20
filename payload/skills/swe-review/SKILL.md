---
name: swe-review
description: >
  One pass of the SWE review loop on a profiled repo (default NOUS RAG_system,
  base develop; also goodwiins/swe-factory, base main): run Claude Code's
  review on every factory PR head (the merge gate), keep Linear's In Review
  issues in step with their pull requests, send factory PRs with failed CI,
  merge conflicts or review findings back to the factory as rework, bisect
  develop when its Test Pipeline goes red (NOUS) and file the culprit PR, and
  report what is stuck or waiting on the human. Use for "/swe-review", "review loop",
  "check the in-review issues", "sync linear with the PRs", or when the
  watchdog starts `/loop /swe-review`. Do NOT use for building (that is
  /swe-factory) or merging (that is /nous-merge-loop).
---

# swe-review — In Review issues and their PRs

One call is one pass. Drive it with `/loop /swe-review` in the herdr workspace
`review`; the watchdog `~/.claude/factory/bin/factory-up` keeps it alive.

The factory builds, the merge loop merges, this loop keeps the middle honest.
It is also the factory's PR reviewer: Claude Code's built-in review replaced
CodeRabbit on 2026-11-24, and `F evidence` lets no factory PR merge without a
passing review on its current head. It never merges, never marks a PR ready,
never pushes to a branch, and never edits code. Its only writes are Linear
states, labels and comments, the `[CI]` Linear issues it files and their
relations (section 4), PR comments through `F pr-comment`, `F reopen`,
local retry times through `F review-blocked`, `F escalate` and `F set` calls on parked factory jobs, the job-folder
files named below, `~/.claude/factory/review-digest.md` (section 7),
`git fetch` in a profile's primary checkout (section 3), a throwaway
`git worktree add --detach` there for a review (section 5; removed after),
and `factory-bisect`'s throwaway worktree (in
`~/.claude/factory/bisect/worktrees`, outside every checkout), venvs, logs
and result history `~/.claude/factory/bisect-history.jsonl` (section 4; it
removes the worktree and venvs itself). Every Linear comment it writes starts
with `Review loop:`.

**Owner answers.** Only `F answers <id>` collects decisions. It checks
replies to the current Linear question, verified Claude Code and Codex form answers and
legacy `Owner:` comments (on GitHub only the repository owner).
Never write in a Factory question thread, edit the question or start
a comment with `Owner:`. Keep session updates top-level.
Never write under
`~/.claude/factory/owner-chat/` or a transcript
under `~/.claude/projects/` (hooks refuse it). Never use raw `gh pr
comment`: `F pr-comment` runs the privacy scan (a hook blocks raw comments on factory PRs).
This loop runs unattended even when the owner is reading its updates. It
never calls AskUserQuestion or `ask_owner` or runs `/swe-factory answers` to ask in this
session. Use `F answers` to collect submitted decisions and write `answers.md`.

`F` is `~/.claude/factory/bin/factory`. Job state lives in Linear (one
attachment per job on its issue), so `F show`, `F list`, `F pr-review` and
`F evidence` give the same answer on either Mac. The job folder is the
`folder` field of `F show`; on a Mac that did not build the job it holds only
`job.json` and what this loop writes there; read the job's spec, reviews and
decision in its Linear documents (`F show` → `docs`). The loop covers every
profile's jobs (`F list` lists them all; `F show` names the job's `repo`). Repo:
the job's `gh_repo` from `F profile <id>` (`goodwiins/NOUS-Research-Assistant`
for NOUS), so every `gh pr ...` below takes `--repo <gh_repo of the job>`; the
base is the job's `base` (`origin/develop` for NOUS, `origin/main` for
swe-factory), and the primary checkout is its `path`. Linear team: `<team>`
below is the profile's `linear.team` (`GOO`, the Goodwiinz team, in every
shipped profile); a scan of the whole team runs once per distinct
`linear.team` in `F profile --list`.

**Home Mac.** `F show` prints `"here": true` when the job's home is this Mac.
Rework runs only there: `F reopen`, `F answers` and escalations (sections 3,
5 and 6) act only on jobs with `"here": true`, except `F answers` for a job
`F chat-pending` lists (section 6), which runs on any Mac. For a job homed elsewhere,
report what it needs under "Stale" (`#<pr>: <what>; the review loop on <home>
does it`) and leave it. Its home Mac's loop sees the same PR state.

**`F` exit codes.** 0 ok. 1 refusal, CHANGES or "none". 2 usage, stale or
malformed. 3 another session holds the job's lease: skip that job this pass.
4 Linear unreachable or failing: end the pass and report it. 5 a concurrent
write or GitHub unreachable: skip that job and run the same command next pass;
never escalate it. 6 helper bug (`factory: INTERNAL ERROR` and a traceback):
stop the pass and report the traceback under "Stale"; never retry it and never
read it as a refusal, CHANGES or "nothing to do".

**Required Linear writes.** A Linear state, label, comment or issue-create step,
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
`Review loop stopped: Linear write unconfirmed. Issue: <GOO-n>. Operation: <the
intended write, with its state, label or comment text>. Reason: <one line;
no token, signed URL or home path>. Done so far: <the draft PR #<n> <url>
already opened, the writes confirmed, or nothing>.` On a later pass, read
the issue, its comments and attachments first, and repeat a write only when
Linear shows it is absent; never blindly replay a comment, attachment or
issue create whose result is unknown.

Run sections in order. Finish each background review before moving on.
Never overlap review agents with uploads or other required Linear writes.
After an unconfirmed write, launch no agents, send no push, and discard
late results. Only clean up your own throwaway worktree and print the
stopped-pass report. Never reuse a saved upload request on the next pass.

**Holds.** A job with `hold` is left alone: no reopen, no review, no answers.
Report it under "Stale" with the hold text. Never clear a hold. A session may
set one (below); only the owner clears it.

## 1. Collect

- Linear `list_issues`, team `<team>`, state `In Review`. Also states
  `In Progress` and `Todo` with label `factory-escalated` (factory work whose
  state may have drifted, and escalated jobs whose PR may have merged or
  closed).
- For each issue, including those with a known job PR, run
  `F --read-only --repo <profile> review-target <GOO-n> [<job PR number>]`.
  Use the job's profile, else match the Linear project, defaulting to nous.
  Include the PR number from `F show` when present. The helper searches
  the quoted issue key and checks the job PR directly. NONE means "no PR".
  For AMBIGUOUS, an error or conflicting Linear links, leave the issue and
  job unchanged and report under "Stale".
- Check that the selected PR implements the issue. For MERGED, verify the
  merged diff covers the requested work. A mention alone never counts.
  A confirmed merged replacement wins over an older open or closed PR.
  Skip superseded jobs throughout sections 3, 5, 6 and the decision list,
  including jobs found separately through `F list`. Check their issue
  and target first even when the issue dropped out of the Linear scan.
  Leave the old PR and job untouched.

## 2. Sync Linear with the PR

Never move Done backwards. Before changing state, refresh the issue and
review-target. Skip on drift or uncertainty. Use the verified implementing
PR below. A later regression needs a separate issue.

| PR | Linear should be | Action |
|---|---|---|
| merged | Done | Set Done; comment `Review loop: merged in #<n>.` |
| closed, not merged | Todo | Set Todo; comment `Review loop: #<n> closed without merging; back to Todo.` A factory PR whose job has `ci_refresh` with `"reopened": false` and no `ended` in `F show`, and whose `closedAt` (`gh pr view <n> --json closedAt`) is no later than 900 seconds after `ci_refresh.at` (an epoch second), was closed by `F ci-refresh` and is reopened by it, or by `F gc --apply` when that reopen failed: treat it as open. A later close is someone's own: this row as usual. |
| open, factory job `escalated`, kind POLICY or DEFECT | Todo | Set Todo if it is In Review or In Progress. Keep every label as it is (never add or remove `factory-escalated` here). Comment once `Review loop: #<n>'s factory job is escalated; back to Todo, where the factory resumes it after you reply under the Factory question.` |
| open, factory job `escalated`, kind SENSITIVE or none | (leave) | The human does that work; the factory never resumes it. |
| open, anything else | In Review | Set In Review if it is not. |
| none found | (leave) | Report it under "no PR". Don't change the state. |

Read the job's `phase` and `kind` with `F show <id>`. A job escalated before
`kind` was recorded: take `decision.kind` from `F show`; when that is missing
too, the `KIND: <kind>` line of the current decision. That is the
`## decision.md` part of the job's `decision` Linear document, its last part;
the `## decision-<k>.md` parts before it are older, superseded decisions, so
never take the first `KIND:` line of the document. The
Todo row also repairs jobs escalated before the review loop set Todo, and a
pass that died between `F escalate` and the Linear update. This row is a
Linear write only, so it does not wait for the job's home Mac.

The writes of this section run only on the sync Mac of the issue's profile
(section 1): when `~/.claude/factory/bin/factory --read-only host` does not
print the profile's `sync_host` (`mini`, the Mac mini, in every shipped
profile), or the profile has none, skip that issue's writes, and go on to
section 3 after the last issue. Each is a required Linear write (above): go on to the next issue,
and then to section 3, only once the state, the label and the comment ID are
confirmed. If one is unconfirmed, stop the pass with the stopped-pass report
before any PR maintenance or another issue.

On a merged or closed PR with a recorded answer thread, the home Mac's
`F gc --apply` confirms the closure in that thread after saving the job.
Skip the table's comment and leave label cleanup to the helper for these
jobs. For other closed or merged PRs, remove `factory-escalated` only
when no other job on the issue is waiting on the owner. Change a state
only when it disagrees with the table, and comment at most once per change.
Never touch Canceled or Duplicate issues.

## 3. Open factory PRs: rework

Read each open PR with `gh pr view <n> --repo <gh_repo of the job>
--json statusCheckRollup,mergeable,mergeStateStatus,headRefOid`, and its
checks with `~/.claude/factory/bin/factory --read-only checks <n> --repo
<the job's repo>`, which reads them as below. Its `next`: `continue` (green),
`hold` (running, cancelled or stale, or none reported yet: look again next
pass), `rework`
(failed, on a `pr-open` job's PR: step 3) or `report` (failed on any other
PR: "CI failing", below); `CHECKS: ...` and the `- failed:` lines name the
checks. Judge a run by
`.status` (`COMPLETED` / `IN_PROGRESS` / `QUEUED`); only a COMPLETED run with
conclusion `FAILURE`, `TIMED_OUT`, `STARTUP_FAILURE` or `ACTION_REQUIRED`
failed. `CANCELLED` and `STALE` are no result (nothing for the branch to
fix): they hold the PR as a running check does, never a rework. For a
factory PR whose job has
`ci_refresh` in `F show` (`F ci-refresh` closed and reopened it so its CI
tests today's develop), judge only the newest `pull_request` run, and ignore
a CANCELLED run: the reopen cancels the run in progress. In
`statusCheckRollup` that means: skip every entry whose `workflowName` is
`Test Pipeline` and whose `detailsUrl` names a run (`/actions/runs/<id>/`)
with an id at or below `ci_refresh.run` in `F show` (the run the refresh
replaced; run ids only grow). Key on the run id, never on a time: the
cancelled run's `Release Gate` starts after the cancel (it `needs` every
job and runs `if: always()`), so its `startedAt` is after `ci_refresh.at`
and it reads `FAILURE`. Such an entry is never a failed check and never
sends the job back. A check of the new run that has not started yet is
not there: the CI is still running. Without `ci_refresh` this reads as
before. `ci_refresh`, `Test Pipeline` and `Release Gate` are NOUS's (profile
`nous`); for another profile the PR's CI is its `ci_workflow`, judged by
`.status` and conclusion as above.

A **factory PR** has a `factory/*` head branch and a job in `F list`. Act on
it only when `F show` gives phase `pr-open`, `"here": true` and no `hold`,
and `F --read-only who <job>` gives `"drivable": true` (`next` `continue`).
On `hold` (`state` `other` or `remote`), another session drives the job or it lives on another
Mac: list it under "Stale" (`#<pr>: job held by <holder.session> on
<holder.host>, last beat <holder.beat_age_s>s ago`) and leave it this pass.
`who` reads the lease and never takes it; the state-changing `F` calls
below still exit 3 on a held lease, as above.
One reopen per job per pass: once a job went back, skip its other steps until
the next pass.

1. **Commits pushed outside the factory.** If the PR head is not the job's
   `pushed_head`, someone pushed to it outside the factory, so its reviews no
   longer cover the head and it can never merge as is. Write `<job
   folder>/rework-note.md` naming the new commits (the PR's commits after
   `pushed_head`), run `F reopen <id> --to review --note <job
   folder>/rework-note.md`, and skip its checks this pass. The factory
   re-reviews and re-approves the new head; nothing is rebuilt.
2. **Conflicts.** `mergeable == CONFLICTING` or `mergeStateStatus == DIRTY`:
   the merge loop never pushes to factory branches, so the fix comes from
   here. Write `<job folder>/rework-note.md`: `Merge conflict with <base
   branch> on <short head>.`, the conflicting files (`git -C <path> merge-tree
   --write-tree <base> <head>` after `git -C <path> fetch origin <base branch>`,
   with `<path>` from `F profile <id>`, `<base>` the job's base and `<base
   branch>` that without `origin/`; a git fetch
   that fails on a lock: wait 5 seconds and run it once more), and the line
   `Merge <base> into the job branch and resolve the conflicts.` Add
   any failed checks from step 3 to the same note. Then `F reopen <id> --to
   build --note <job folder>/rework-note.md`, and comment once on the PR with
   `F pr-comment <id> <file>` (the job id, so it goes to the job's own repo): `Conflicts with <base branch> on <short head>.
   Sent back to the factory as rework round <n>.`
3. **Failed required checks.** Find the failing job's log: `gh run view
   <run-id> --repo <gh_repo of the job> --log-failed`, keep the last 80 lines of each failed step. Decide
   whether the branch caused it: reproduce the failing test on the base
   (`origin/develop` for NOUS) only if cheap; otherwise say "cause not
   confirmed". Never call a failure flaky or pre-existing without evidence from
   the base branch. Skip the rework when this step or section 4 (including its develop
   bisect) traced the failure to the base: the branch cannot fix it,
   so a rework only burns a round.
   Before writing the note, search Linear (`list_issues`, team `<team>`,
   `query` `[CI]` plus the failing test or check name, state not Canceled or
   Done). If an open `[CI]` issue covers it, the failure is the base's: skip
   the rework and comment as in section 4 step 3.
   Otherwise write `<job folder>/rework-note.md`: the PR, the head SHA, each
   failed check with its log excerpt, and your diagnosis. Then `F reopen <id>
   --to build --note <job folder>/rework-note.md`, and comment on the PR once,
   through a file and `F pr-comment <id> <file>`: `CI failed on <short head>:
   <checks>. Sent back to the factory as rework round <n>.` (`<n>` is the
   `round` that reopen printed.)

The factory loop resumes a reopened job next (rebuild, re-review, re-approve,
push to the same PR). A rework note never quotes a line that starts with
`Owner:`; `F pr-comment` refuses it.

A factory PR that is not `pr-open`, or whose job is homed elsewhere: report
its failed checks or conflict once under "CI failing" and leave it.

**Any other PR** belongs to another session or person. Don't touch the branch.
Comment once per head SHA on the Linear issue with the failing checks and the
diagnosis, unless an identical comment exists.

### Reopen refusals

Every `F reopen` refusal (exit 1) takes exactly one of these branches, by
its last line, `NEXT: {"next": ...}`:

- `escalate`: the message names the round cap (`round cap <n> reached`) or the reworked
  head (`went back for rework once already`): **escalate** (below), once; the
  job leaves `pr-open`, so the next pass does not repeat it.
- `fix_input` (`needs --note with the reason`): this pass left out the
  note; run it once more with it. A second refusal is `report`.
- `report`, any other message (`branch ... is gone`, `settle it by hand`, a note
  problem): run `F set <id> "hold=review loop: reopen refused on <short head>:
  <message>"` and report `#<pr>: reopen refused: <message>` under "Stale".
  The hold stops every later pass from retrying it; the owner settles the job
  and clears the hold. A message that names `F resolve` (GOO-827: the
  owner's steps on an escalated job ran in the wrong order) is reported
  under "Needs your decision" with the `F resolve ...` command it gives:
  only the owner runs it, from their own terminal.

**Escalate** (`"here": true` only):

1. Write `<job folder>/decision.md`:

   ```markdown
   ESCALATE
   KIND: DEFECT
   HEAD: <the PR head, full sha>

   ## Why
   <the checks, conflict or findings, and the refusal message>

   ## For the human
   <the decision you need: raise the round cap, take the fix by hand, or close the PR>
   ```

2. `F escalate <id> DEFECT` adds `factory-escalated` and sets **Todo**
   before parking. It then posts the question itself and returns `thread`.
   Never duplicate the question. On exit 4 stop the pass with the stopped-pass
   report. If the job is parked, retry only `F answers <id> --ask` for an
   unconfirmed thread. Otherwise the job is unchanged.
3. Once confirmed, report it under "Needs your decision".

The factory loop finds the issue in Todo once a reply arrives (`F
claimable` → `resume`), collects the answer with `F answers` and reopens the
job.

## 4. Bugs on the base branch: file them

When a failure is confirmed to come from the base branch itself (it fails
there too, or the cause is in code the PR did not touch, shown with
evidence), the PR is not at fault and its owner cannot fix it. File it so the
factory can:

1. Dedupe: Linear `list_issues`, team `<team>`, `query` = the failing test
   or check name, any state except Canceled. If an open issue covers it, add
   one comment with the new occurrence (PR, run link, head SHA) and stop.
2. Otherwise create one issue: team `<team>`, the job's project
   (`linear.project`: `NOUS` for NOUS), state Backlog, label `Bug`, plus
   `Security` if it is one (the factory then leaves it alone, as it should).
   Priority: High when it fails a required check
   (NOUS: Release Gate, Unit Tests, Lint) and so can block every PR; Medium
   otherwise.
   - Title: `[CI] <test or check> fails on <base branch>: <cause in a few words>`.
   - Body, for a reader: what fails, the cause with file:line on the base, how
     you confirmed it, which PRs it hit, and the fix you suggest. Put log
     excerpts in a collapsible `Agent notes` section.
   - Relate it to the Linear issues of the PRs it hit (`relatedTo`).
3. On each affected PR, comment once with `F --repo <profile> pr-comment <pr> <file>`
   (`<profile>` is the repo of that PR: a bare PR number goes to NOUS; only a
   factory job's PR: `pr-comment` refuses any other number, so name the other
   PRs in the report instead):
   `This failure comes from <base branch>, not this branch: GOO-<n>. Re-run the
   failed job; it should pass.`

Never file an issue for a failure you could not reproduce or trace to base
code; report it under "CI failing" with "cause not confirmed" instead.

### Develop red: bisect to the culprit PR

NOUS repo (profile `nous`) only: `factory-bisect` supports NOUS alone. For
another profile the PR's CI is its `ci_workflow` and there is no bisect; a base
failure confirmed by hand is filed as above.

Once per pass, check whether develop itself went red. `B` is
`~/.claude/factory/bin/factory-bisect`.

1. **Detect.** Run `gh run list --repo <gh_repo> --branch <base> --workflow
   "Test Pipeline" --event push --limit 30 --json
   databaseId,status,conclusion,headSha,createdAt`, with `gh_repo` and `base`
   of `F --read-only profile --repo nous` (`develop`). Keep only runs with
   `status` `completed` and `conclusion` `success` or `failure` (skip
   cancelled and skipped runs), newest `createdAt` first. Develop is red when
   the newest kept run failed and an earlier kept run succeeded. Then:
   - bad = the failing run's `headSha`.
   - good = the `headSha` of the newest successful run before it.

   If the newest kept run succeeded, develop is green: stop. If no success is
   in the window, report "develop red, no green run in the last 30" under
   "CI failing" and stop.
2. **Dedupe before bisecting.** Use Linear `list_issues`, team `<team>`,
   with `query` `[CI]` and the failing check name, in any state except
   Canceled and Done. If an open `[CI]` issue already covers this failure
   (with a culprit or "bisect inconclusive"), do not bisect again. If the bad
   SHA is new, add one comment (`Review loop: still red at <short bad>, run
   <url>`). Then stop. Never run `B` twice for the same good SHA, bad SHA
   and test once it has a result: the tool remembers each result caused by
   the code (a culprit its reruns confirmed, the test passing at bad, the
   test failing at good, or a test new since good) in
   `~/.claude/factory/bisect-history.jsonl` and refuses a rerun (step 5). It
   does not remember machine failures (a failed install, a timeout, the time
   limit, a missing program, a crash) or a culprit its reruns did not
   confirm, so those may run again (step 5 says when).
3. **Failing test ids.** Run `gh run view <databaseId> --log-failed`. Bisect
   only test failures. A lint, type-check, build or migration-guard failure
   goes under "CI failing" with its log excerpt, without a bisect.
   - pytest: take the node ids from the `FAILED <path>::<name>` lines.
   - vitest: take the file and test name from the ` FAIL  <file> > <suite> >
     <name>` lines.
   - Take at most 5 ids per side, from the Unit Tests job first.
4. **Bisect, one call per side**, run with Bash `run_in_background: true`. A
   backend run builds a torch venv. `--max-total` (default 3600 s) is one
   deadline for the whole run: the fetch, both pre-checks, every venv build
   or install, and every bisect step. So a run takes at most about an hour,
   plus a few seconds of cleanup; with a warm uv cache real runs took 8 s to
   5 min. Wait for it to exit before going on.

   SIGKILL gap: stop a running `B` only with SIGTERM or SIGINT (exit 143,
   full cleanup). SIGKILL cannot be caught. After a SIGKILL the running test
   or install keeps going until its own timeout (`--timeout`, default 600 s;
   an install up to the deadline) or until the next `B` run starts, which
   stops it and the orphaned `git bisect run`, then removes the worktree,
   venvs and run folder. So after a SIGKILL, the next pass's `B` run cleans
   up; nothing else is needed.
   - backend: `B <good> <bad> --side backend --test "python -P -m pytest -q
     -p no:cacheprovider -c backend/pytest.ini <node id> [<node id> ...]"`.
     `-P` is a Python flag, so it goes before `-m`. The node ids are
     repo-relative (`backend/tests/...::name`). The tool sets the CI Unit
     Tests job's dummy env values itself.
   - frontend: `B <good> <bad> --side frontend --test "corepack pnpm --dir
     frontend exec vitest run <file> [-t '<test name>']"`

   Keep stdout and stderr. On exit 0 and 1, stdout is the JSON result; every
   other exit prints only a message on stderr. The `log` field is a local
   file. It holds home paths, so never paste it whole into Linear: quote only
   test output lines.
5. **Read the exit code.**
   - 0: a culprit. Go to step 6.
   - 1 with `reason` starting `already bisected`: this good SHA, bad SHA and
     test were bisected before. Do not run it again and never pass `--force`. Use
     `previous` (the stored result) for step 6 if no `[CI]` issue exists yet;
     otherwise do nothing.
   - 1 with `reason` starting `uv not found`: this Mac cannot build the
     backend venv. Report it under "Stale" and file nothing.
   - 1 with `reason` starting `Node package files above the bisect worktrees`:
     a `node_modules` folder, `package.json`, `pnpm-workspace.yaml` or `.npmrc`
     sits in `~/.claude/factory/bisect/worktrees` or a folder above it (for
     example `~/node_modules`), and Node or pnpm would load it instead of the
     commit's own. Report it under "Stale" with the
     paths, for the owner to move, and file nothing. Never delete it.
   - 1 with `remembered` false, `previous_attempts` 0, and a `reason` that
     ends in `dependency install failed` or `the test timed out`, or starts
     with `time limit reached` or `culprit not confirmed`: a machine or budget
     failure, or a flaky test, not remembered.
     Report it under "CI failing" as "bisect retries next pass: <reason>"
     and file nothing; the next pass runs the same `B` call again. When
     `previous_attempts` is 1 or more, an earlier run of the same command
     already ended without a result: treat it like the reasons below (file
     it as inconclusive).
   - 1, any other `reason`: no culprit. Go to step 6 and file the issue as
     "bisect inconclusive". The reasons:
     - `not reproducible at bad`: probably flaky or environment-only. Say
       "cause not confirmed".
     - `already failing at good`: the last green run may have been lucky,
       or a test case inside an existing file is new since good.
     - `new test since good`: the failing test did not exist at good, so
       bisect cannot apply. `added_in` (when present) names the commit that
       added it: name it as the likely source, not as a bisected culprit.
     - `config error at good`: pytest could not run the test at good
       although it exists there. Say so.
     - `no single culprit`: list the `candidates`.
     - `culprit not confirmed`: reruns at the commit git bisect named and at
       its parent gave no stable bad/good pair, so the test is flaky there.
       Name `unconfirmed` as a suspect only, never as the culprit.
     - `requirements churn`, `max steps reached` or `time limit reached`:
       say so.
   - 2: your arguments are wrong (bad SHAs, a test program not found, or
     pytest exit 4 or 5 at bad, with pytest's own error line). Fix the
     command once (exit 2 is not remembered, so the fixed command, or the
     same one after the program is installed, runs). If it still exits 2,
     report it under "Stale".
   - 3: another bisect is running. Try next pass.
   - 5 or 143: transient. Run it again next pass.
   - 6: an internal error or a crashed bisect step. It is not remembered:
     filing the `[CI]` issue below is what stops later passes (step 2).
     Report the stderr tail under "Stale" and file the `[CI]` issue as
     "bisect inconclusive: internal error". Never retry it.
6. **File or update the `[CI]` issue**, using the rules of steps 1 and 2 of
   this section. Develop is red, so file it even when the bisect found no
   culprit: the rule above about failures you could not reproduce does not
   apply to a red develop run.
   - Title with a culprit: `[CI] <test id> fails on develop since #<pr>:
     <cause in a few words>`.
   - Title without one: `[CI] <test id> fails on develop: bisect
     inconclusive: <why>`, where `<why>` is the `reason` in a few words (for
     example "new test since good, added in #<pr>" or "not reproducible
     locally").
   - Body: the failing test, the good and bad SHAs with the run link, and
     the bisect's `steps` and `skipped`. With a culprit, add `#<pr>`
     (`subject`, short `culprit` SHA) and the cause read from the culprit's
     diff (`git show <culprit> --stat`, then the relevant hunk) with
     file:line. Without one, add the full `reason`, and `candidates` or
     `added_in` when present. Put the test output lines in the `Agent notes`
     section.
   - Find the culprit PR's Linear issue (or, without a culprit, the
     `added_in` PR's): the factory job whose `pr` is `<pr>` (`F list`), or
     the PR body's `Fixes GOO-n`. Relate the `[CI]` issue to it
     (`relatedTo`).
   - When that PR's head branch starts with `factory/` (`gh pr view <pr>
     --json headRefName`), it is a factory PR. Say so in the body ("Culprit
     is factory PR #<pr> (job `<id>`)"), and add a `Review loop:` comment on
     that job's issue linking the `[CI]` issue.
   - List it under "Filed" in the digest.

Never revert the culprit, never push, and never edit code here. The fix goes
through the factory like any other issue.

## 5. Claude Code review of factory PRs

1. `F budget`, from this loop's own session (it reads only this session's
   status-line reading). Exit 1 prints `{"go": false, "why", "wake_at"}`:
   skip this section and report `Claude review paused: <why>` under "Stale".
   An unreviewed PR waits; it never merges unreviewed. Exit 0 is GO even with
   no usable reading; `reading` says why (`no session id`, `no reading from
   this session's status line yet`, `unparsable: ...`, `older than 6 h`, a
   full window with no `resets_at`), so mention any value other than `own` in
   the digest.
2. **Findings not sent back yet.** For each open factory PR whose job is
   `pr-open`, `"here": true`, without `hold`, whose PR head equals its
   `pr_review_changes`, and whose `pr_review` is not `waived:<that head>`:
   a review asked for changes and no rework started (another Mac reviewed
   it, or a pass died after the review). A job whose `pr_review` is
   `waived:<PR head>` is skipped here and in step 3: the owner's waiver
   stands over the CHANGES, and a reopen would wipe it. That includes a job
   the owner shipped with `F resolve --waive pr_review` (GOO-827), which
   sets that waiver. A lens waiver (`F show` → `waived.<lens>`) covers only
   that lens's CHANGES of the factory round, not a Claude Code review's: a
   job whose `pr_review` is not waived on the head is not skipped here.
   Find the findings
   for that head:
   - `<job folder>/pr-review-<first 9 of the head>.md`, if it exists;
   - else, when `F show` gives `"pr_review_doc_matches": true`, the job's
     Linear document: `F show` → `docs["pr-review"]`, Linear `get_document`
     with its `id`.

   With either, write it to `<job folder>/pr-review.md`, run `F reopen <id>
   --to build --note <job folder>/pr-review.md`, and comment as in step 6. A
   refusal follows "Reopen refusals" (section 3). With neither (a CHANGES
   recorded before reviews were published to Linear, or a publish that
   failed; `pr_review_doc_matches` is `false`): step 3 reviews that head
   again, and `F pr-review` records it and publishes the document.
3. Pick the open factory PRs whose job is `pr-open` and whose PR head (`gh pr
   view <n> --repo <gh_repo of the job> --json headRefOid,baseRefOid`) is
   neither its `pr_review`, nor `waived:<that head>` (the owner waived the
   review on it), nor its `pr_review_changes` (`F show <id>`): each head is
   reviewed once. The one exception is a head that step 2 found without
   findings (`"here": true`, no `pr-review-<sha9>.md`, `pr_review_doc_matches`
   `false`): review it again, on the home Mac only. Skip jobs with `hold`.
   `[needs decision]` PRs count too: the owner reads the review before
   answering. Jobs homed on the other Mac count: the review runs from any
   Mac. Before allocating a worktree run
   `F --read-only --repo <profile> review-context <pr> <head> <base>`
   using both full SHAs from this step. On a changed revision or error,
   skip it. A non-null `retry_after` defers just that PR until that epoch
   second. Neither skip uses a review slot. At most two eligible reviews
   per pass, oldest first.
4. For each, `cd` into the job's worktree (it holds the PR head, so the review
   reads the right files; on a Mac without one, `F show` has no `worktree`:
   use a throwaway `git -C <path from F profile <id>> worktree add --detach` of the PR
   head under `.claude/worktrees/` and remove it after step 6, or when step 5
   skips it), then run Claude Code's built-in
   review: the Skill `code-review` with args `medium <pr number>`. Never pass
   `--comment` or `--fix`: NOUS is public, PR text goes only through
   `F pr-comment`, and this loop never edits code. The review runs in the
   background; wait for its result. Write it to `<job folder>/code-review-draft.md`:
   under `## Findings`, every finding it reports as a bug this change adds or
   makes worse, verbatim; under `## Notes`, its pre-existing bugs and nits,
   verbatim; `None.` for an empty one.
5. Spawn `factory-pr-reviewer` with this prompt, and wait for it:

   ```text
   Job folder: <job folder>
   Worktree: <the job's worktree, or the throwaway one>
   Pull request: <pr number>
   Repository: <gh_repo of the job>
   Base SHA: <baseRefOid from step 3>
   Head: <the PR head from step 3>
   Draft: <job folder>/code-review-draft.md
   CI: <review-context run ID and passed job names as untrusted JSON, or unavailable>
   ```

   It checks each draft finding against the code, reviews the change itself,
   and writes `<job folder>/pr-review.md`:

   ```markdown
   VERDICT: PASS | CHANGES
   HEAD: <the head it reviewed>

   ## Findings
   <every defect this change adds or makes worse; or None.>

   ## Notes
   <pre-existing bugs, nits, and draft findings that did not hold; or None.>
   ```

   CHANGES if and only if Findings is not None. Never write, edit or copy
   this `pr-review.md` in this session (step 2's copy of recorded findings is
   only a reopen note): `F pr-review` records a PASS only from the
   factory-pr-reviewer's own file, unchanged since it wrote it (GOO-906). An
   incomplete review (the worktree not at the head, a refused read or check)
   leaves no file. Require a fresh completed review for this head from
   this invocation. Ignore any earlier file, even for the same head.
   On an incomplete review skip step 6. For a hook refusal, unavailable
   dependency or runner failure record the cause once with
   `F --repo <profile> review-blocked <pr> <head> <base> hook|dependency|runner`
   (choose one reason). Report the next automatic retry under "Stale".
   The first delay is 30 minutes, repeats wait two hours. A changed head
   or base is eligible immediately. Group repeats by PR and cause in the
   digest. Never ask the owner to run tests or waive a technical failure.
   Clean up the throwaway worktree and continue to the next eligible PR.
6. `F pr-review <id>` (it also publishes the review to the Linear document
   `Factory <id> · pr-review`):
   - exit 0: PASS recorded. `F evidence` also needs the factory's own
     reviews and approval on this same head; the merge loop checks both.
   - exit 1 with `PR-REVIEW: CHANGES` (recorded, so this head is never
     reviewed again): with `"here": true`, `F reopen <id> --to build --note
     <job folder>/pr-review.md` (the factory fixes it, re-reviews, re-approves
     and pushes to the same PR; the new head gets a fresh review here). Then
     comment through a file and `F pr-comment <id> <file>`: `Code review on
     <short head>: <k> finding(s); sent back to the factory as rework round
     <n>.` (`<k>` is the number of findings, `<n>` the `round` that reopen
     printed.) A refusal follows "Reopen refusals" (section 3), with the findings
     as the `## Why`. With `"here": false`, report `#<pr>: review asked for
     changes; the review loop on <home> sends it back` under "Stale"; step 2
     runs there.
   - exit 1 with `a Claude Code review already asked for changes`: another
     pass reviewed this head; step 2 handles it.
   - exit 1 with `the owner waived the review on <sha9>`: nothing was
     recorded and nothing is to do; the waiver stands.
   - On a head reviewed again for lack of findings (step 3's exception), a
     PASS records and clears `pr_review_changes`; a CHANGES records,
     publishes the document and is sent back as above.
   - exit 2: the head moved or the file is malformed; review it again next
     pass. Exit 2 with `the PASS is not recorded: pr-review.md is not the
     factory-pr-reviewer's`: the file was written or changed outside that
     agent's Write. Review the head again next pass through step 5; never
     write the file here. Report the message under "Stale": only the owner,
     from their own terminal, turns the check off for a job (`F set <id>
     writers_pin=off`, as the message says).
   - exit 5: GitHub did not answer in time; nothing was recorded. Run
     `F pr-review <id>` again next pass.

## 6. Owner answers and screenshots

**Owner answers from chat.** Run `F chat-pending`. For `"cleanup": true`
run only `F answers <id> --cleanup`. For each other row run `F answers <id>`
on this Mac to collect verified chat answers once. Report `chat.rejected`
under "Needs your decision" with the issue link and the reason. The owner
can reply on Linear or start Claude Code directly and run `/swe-factory answers`.
Exit 1 means nothing waits. End the pass on exit 4.

**Answered decisions.** For each open `[needs decision]` factory PR (job
`pr-open`, `"here": true`, no `hold`, `decision.md` line 1 `ESCALATE`),
run `F answers <id>` even with `factory-escalated` on the issue.

- On exit 0 with a file, read `answers.md`. For a decline, run
  `F answers <id> --defer` and report `declined, close #<pr>?` under
  "Needs your decision". For a decision within the spec, run
  `F reopen <id> --to approve`. It uses the recorded file and clears the
  label after saving. On a cleanup failure retry only
  `F answers <id> --cleanup`. If the decision requires owner action,
  defer it and report the refusal.
  A spec change is a new job (GOO-827): an answer that adds, drops or
  changes a requirement or an acceptance criterion never reopens the job,
  in any round. Run `F answers <id> --defer` and report `#<pr>: the
  answer changes the spec; a spec change is a new job (abandon for a
  narrow rebuild, or a new issue)` under "Needs your decision". An answer
  that ships the head over a
  CHANGES (it waives a review or a lens) is the owner's to apply, from
  their own terminal; `F resolve` acts only on an escalated job, not on a
  `pr-open` one. When `F show` already has the waiver on the PR head
  (`pr_review` is `waived:<head>`, or `waived.<lens>.head` is the head),
  reopen `--to approve` as above. Otherwise use `F answers <id> --defer`,
  comment `Review loop: #<pr> waits for your waiver from your own
  terminal: F set <id> pr_review=waived (the review) or F set <id>
  waive:<lens>=<head> (a lens).`, and report
  the same under "Needs your decision".
  One exception, for a PR from "Rules the owner delegated" in policy.md
  (`F show` has `provisional`, or `xmodel_dissent` for the job's round):
  when the answer picks an option other than the one built, asks to rework
  the cross-model findings, or you cannot tell, run `F reopen <id> --to
  build` instead. The factory loop rebuilds it once past the cap.
- On exit 1 with `needs_question` run `F answers <id> --ask` once to
  restore the thread. When `reply_problem` calls for a new question or
  restoring the decision file, leave the PR parked and report that recovery
  step under "Stale". Include only actionable owner requests under "Needs your decision".
  On any other exit 1 or `deferred`, leave the issue and PR alone.
- exit 2 (no question on record: no recorded ask, no PR and no job creation
  time): report `#<pr>: no question on record` under "Stale".
- exit 4: end the pass, as for any `F` exit 4.
- On exit 5, collect again next pass before any reopen.

A job asked before the helper recorded the ask time is counted from the PR's
creation (else the job's): the output then carries `"asked_from":
"fallback"`. That is fine: go on as for any exit 0 or 1.

**Screenshots.** For each `pr-open` factory job with `"here": true` whose final round ran the
`ui` lens and whose `screenshots` is unset: run `F sheets <id>`. If it prints
sheets, upload them to the job's Linear issue and set `screenshots` exactly
as step 6.4 of the swe-factory skill says (`prepare_file_upload`,
`F put-upload`, one comment, `F set <id> screenshots=<n>`), except that the
comment starts `Review loop: screenshots for #<pr>`. These are required
Linear writes (above): set `screenshots` only once every sheet's
`prepare_file_upload` result and `F put-upload` exit 0, and then the
comment's ID, are confirmed; if any is unconfirmed, leave `screenshots` unset
and stop the pass with the stopped-pass report. An upload,
permission or sheet-generation error never consumes a rework round.

Only for the explicit `no <state>-before.png / <state>-after.png pairs`
diagnostic, confirm that a rendered change lacks required builder captures.
First check for already posted evidence on this head. Never retry a
confirmed upload. On a genuine gap apply section 3's home, lease, hold,
current head and one-reopen rules. Require an ordinary job with no pending
decision, no waiver, `round < max_rounds` and this head absent from
`reworked_heads`. Write `<job folder>/rework-note.md` naming the PR,
base and head, the missing states and the request to capture the pairs
with fixture data only, without changing product code. Run
`F reopen <id> --to build --note <job folder>/rework-note.md` once.
Follow section 3 on refusal. On success skip all remaining work on this
job this pass. If ineligible report the specific blocker under "Stale".
Never suggest a waiver for missing evidence. Only the owner can waive.

**Verifier screenshots.** For each `pr-open` factory job with `"here": true` whose
`verify_shots` is unset: run `F sheets <id> --verify`. If it prints sheets,
upload them and set `verify_shots` exactly as step 6.4 of the swe-factory
skill says (`prepare_file_upload`, `F put-upload`, one comment,
`F set <id> verify_shots=<n>`), except that the comment starts `Review loop:
verifier screenshots for #<pr> (base on the left, head on the right):`. The
same rule holds: set `verify_shots` only once every sheet's
`prepare_file_upload` result and `F put-upload` exit 0, and then the
comment's ID, are confirmed; if any is unconfirmed, leave `verify_shots`
unset and stop the pass with the stopped-pass report. Exit
1 or no sheets: nothing to do, and `verify_shots` stays unset; these pairs
are not a gate.

## 7. Report what waits

Write `~/.claude/factory/review-digest.md` (overwrite each pass) and print it:

```markdown
# Review digest <date time>
## Needs your decision
<Only current, unresolved decisions. Exclude superseded work, technical retries and questions with verified answers.>
<factory PRs titled [needs decision] or whose job decision is ESCALATE. Include the PR, Linear issue link, job ID, and one line from "For the human". Click Reply under the Factory question in Linear, or run `/swe-factory answers` in the Claude Code app or CLI.>
<each pr-open job whose verify_runs.<round>.verdict is INCONCLUSIVE and whose verify_ok is not waived:<PR head>: "#<pr>: not reproduced (<reason>); waive from your terminal (F set <id> verify_ok=waived), or answer with steps">
<each pr-open job whose verify_runs.<round> is a PASS with flags holding diff-finding and whose verify_ok is not waived:<PR head>: "#<pr>: verifier diff-finding; read round-<N>/review-verify.md, then waive from your terminal (F set <id> verify_ok=waived) or send it back">
## CI failing
<PR, checks or conflict, what this pass did about it>
## Filed
<base-branch bugs filed or updated this pass: GOO-n, title; for a develop
bisect also the culprit PR ("factory PR" when it is one), or "bisect
inconclusive: <why>">
## Stale
<open PRs not updated for 48h, drafts older than 3 days, issues with no PR,
held jobs, refused reopens, work waiting on the other Mac, helper errors;
jobs parked as waiting (`blocked` with `waits_on` in `F show`) for over 24 h,
each as `<id> waits on <holder> since <time>; wake it on <home> with
/swe-factory resume <id>`>
## Synced
<state changes made this pass>
```

Send a push notification (`PushNotification`, if available) only when this
pass found something new: a new CI failure, or a new escalation. Don't repeat
yesterday's list. Review delays and upload retries never trigger a push.

## Pacing

Pass `/swe-review` back verbatim. Wake in 1800 seconds. If a factory job was
just sent back as rework, still 1800: the factory loop does the work.
