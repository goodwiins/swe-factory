# swe-factory: shared reference

Shared by both parts of the swe-factory skill (`SKILL.md` routes, and
defines `F`): `job.md` reads this file whole before it acts, and `loop.md`
reads it when a pass needs it (it says when). `job.md` holds steps 2 to 6,
"Owner answers from chat", Outside reviews and Resuming a job, and
`loop.md` Autonomous mode (A1 to A8, "Dispatch").

## The helper's conventions

- State: **Linear is the job state.** `F` keeps each job's phase, round, PR,
  heads, verdicts, decision, `pr_review`, `screenshots`, hold and lease in one
  attachment on the job's Linear issue, so `F show/list/evidence/claimable`
  answer the same on the Mac mini and the MacBook Pro. `F` also records
  every change of a job's phase there, under `phase_history`: one row per
  change with its time (`at`, epoch seconds), `from` and `to`, the newest
  32 kept. Only the helper writes the rows; `F set` refuses the key. A
  change an older helper made leaves a join the rows do not cover. Every
  job has a Linear issue; `F init` without `--linear` creates one. The
  local folder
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
  `commit_email` (the GitHub no-reply address `F commit` commits as; absent:
  git's own config),
  `linear.team` and `linear.project` (and `linear.project_id`, the project's
  Linear ID), `ci_workflow`, `ui_path` (null: no UI or
  UX lens), `features.verify` and `features.ci_stale` (NOUS-only machinery),
  `public`, `related_tests`, `lint`, `build_prompt`, `autonomous` (true when
  absent; `false`: manual-only, autonomous mode never picks, starts or resumes
  its jobs) and `sync_host` (the Mac, as `F host` names it, whose review loop
  syncs the repo's Linear issues). `related_tests.doc_snippets` (only `nous`
  sets it) names a doc-snippet syntax check: `script` (its path in the repo,
  of letters, digits, `.`, `_`, `-` and `/`),
  `argv` (the command, `script` included), `paths` (path prefixes) and
  `timeout`. When a job changes a Markdown file under one of `paths`,
  factory-related-tests runs `argv` plus exactly those files in the worktree
  root; a failure fails the gate as a red test does. A `script` that neither
  the checkout nor the job's base has (a base older than the check) is a
  SKIPPED line that passes; one the base has but the checkout lacks (the
  change deleted or moved it) is RED. Two more line 1 reasons pass every
  gate: `doc-snippets: failed only in blocks this change did not touch:
  <path>:<line>, ...` (old failures, see job.md) and, on a docs-only change,
  `doc-snippets passed on <n> file(s)`. NOUS's `argv` runs `python3`, the first
  one on the builder sandbox's PATH: Homebrew's newest on a Mac with
  Homebrew, else `/usr/local/bin`'s, else the system's 3.9 (NOUS CI uses
  3.11). The default is `nous`
  (`~/development/RAG_system`, base `develop`, Linear team `Goodwiinz`, project
  `NOUS`); `swe-factory` is `goodwiins/swe-factory`, base `main`, Linear project
  `SWE Factory`, manual-only. A job names its profile in `repo` (absent on an old job:
  `nous`), and every `F` command that takes a job uses the job's own repo.
  `F profile <id>` prints it; `F profile --repo NAME` and `F profile --list`
  print others. A command that names no job (`claimable`, `ci-stale`,
  `evidence`, `ci-refresh`, `gc`, `stats`) takes a leading `F --repo NAME
  <command> ...`, default NOUS. In every file of this skill, "the job's base" is `base` in job.json
  (`origin/develop` for NOUS, `origin/main` for swe-factory), "the repo path"
  and "the GitHub repo" are `path` and `gh_repo` of `F profile <id>`; text
  that names `develop`, `RAG_system` or NOUS tooling is NOUS's, and every
  other repo follows its profile.
- **`next`.** `evidence`, `ci-refresh`, `checks`, `merge`, `ready`,
  `claimable`, `init`, `active`, `who`, `push`, `reopen` and `gc` end their
  stdout with one JSON object holding the key `next`: their own JSON answer
  (its last key), else a last line `NEXT: {"next": "<action>"}`. Act on that
  action, not on the exit code; the lines before it are unchanged and give
  the reason. The actions, here only (`F --help` lists them too; each loop
  says what its flow does):

  | `next` | do |
  |---|---|
  | `continue` | done, or nothing here stops you: go on with the next step |
  | `none` | nothing to do: go on as the flow does when nothing waits |
  | `merge` | merge the PR at the head the output names, once the loop's own gates (green checks, ready, `mergeStateStatus` CLEAN) pass |
  | `hold` | leave the PR or job as it is and look again next tick; report a new reason once |
  | `refresh_ci` | run `F ci-refresh <pr>` for this PR, once |
  | `rework` | the factory PR needs a fix from the factory: the review loop sends it back (`F reopen <job> --to build`); every other loop holds it |
  | `escalate` | escalate the job DEFECT with the message (step 7, below) |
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
  adopt a worktree yourself. For an active job, escalate DEFECT (step 7, below)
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
  `F diffbase <id> --review` returned under `lenses`), `screenshots=<number of
  states>`, `verify_shots=<number of states>`, `hold`, `model_<role>` and
  `rebuild=yes` (only in the same call as `phase=abandoned`: the job was
  abandoned for a narrow rebuild, so `F claimable` lists its issue as free).
  `lenses:<N>` never drops a lens that already wrote its verdict for round
  N (exit 2, "use the waiver"): a CHANGES stays on record.
  Every other key, and every `waived` value, is the owner's (exit 1):
  `verify_ok` (the waiver of a by-design verify result or of a PASS
  flagged diff-finding), the lens waiver `waive:<lens>=<head>` (GOO-827:
  that lens's CHANGES of the job's round, on that head only; `<head>` is
  the job's head, its first 7 or more hex; `waive:<lens>=null` clears it),
  `verify_reproducible` and `verify_review` among them. A session may set a
  hold, and changes or clears only a hold a session set; the owner's holds
  are cleared only by the owner. The loops never clear a hold.

## Ground rules

- You are the orchestrator. You never edit code and never write into the
  primary checkout (the repo path; `~/development/RAG_system` for NOUS) or any
  worktree. You run `F`,
  `gh` reads, Linear tools and agents, and in the job folder you write only
  `pr-body.md`, `decision.md` for your own escalations,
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
  (The Mastra app names its cards' branches `factory/linear-<issue>` and the
  like; they belong to no job, and the hook lets them be pushed.)
- **Owner answers.** Use `F answers <id>`. It checks the author and
  time of direct replies to Factory's current Linear question, verified
  Claude Code and Codex form answers and legacy `Owner:` comments (on GitHub only the
  repository OWNER). Never read a decision by hand, post under a Factory
  question, edit that question or write a line starting with `Owner:`.
  Sessions share the owner's account. Keep session updates top-level.
  The helper alone confirms a decision, without quoting it. Never write
  under `~/.claude/factory/owner-chat/` or `~/.claude/projects/` or
  run `factory-owner-chat`. Use only an attended host dialog for a new
  chat decision. Keep the confirmation brief and omit the answer text.
  For a choice among two to four complete decisions, end `## For the human`
  with `Options:` and a `- ` line for each, in order. Put the recommendation
  first with `(Recommended)`. Leave open questions as free text. Do not
  turn findings, waiver requests or elevated approvals into choices.
- Record which model ran each role, because the user weighs PRs by the
  models that built and reviewed them. After every agent returns, run
  `F set <id> model_<role>=<model id>` (roles: `spec`, `builder`, `code`,
  `security`, `ui`, `ux`, `verify`, `approver`). The model is the session
  model unless the agent's frontmatter sets `model:`; use the exact model id,
  never a guess.
  `F xreview` records `model_xmodel` itself.
- Agents run on the session model. Never pass `model:` to a factory agent, and
  never pick Fable for one.
- Pass `Head:` and `Base SHA:` from the same `F diffbase` result to the
  round's reviewers (`--review`). Fetch a fresh pair for the approver
  (`--with-head`). Keep the verifier and canary prompts exactly as specified
  in job.md. Accept a round only through `F verdicts`.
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

## Steps 1 and 7, shared with the loop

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
profile (`path`, `gh_repo`, `build_prompt`, ...), which the steps in job.md read.

`init` refuses while another job is unfinished. In a manual run, tell the user
which job is unfinished and ask whether to resume it or run a second job; only
on "second job" add `--parallel`. Autonomous mode never passes `--parallel`.
While parallel mode is `on`, `--parallel` has no effect: `init` admits the job
or prints `INIT: REFUSED <reason>` (exit 1). In a manual run, report that
line to the user.

To finish an open PR that the factory did not make, add `--adopt <PR#>` with
`--linear GOO-n`, only when the user asked for that PR. The job starts with the
PR's whole change staged on the current base and gets every step and review.
`init` refuses a fork's PR, one that conflicts with the base and one that adds
nothing (exit 1, nothing kept). The original PR stays open: never close it or
comment on it. `pr-body.md` needs the line `Supersedes #<PR>.`

`init`'s `next`: `continue` in the printed `job.json` (a manual run goes on to step 2, in job.md; the loop dispatches, A7);
`stop_tick` on a refusal (an unfinished job, `INIT: REFUSED`), exit 4 or
exit 5 (start nothing; in a manual run, report or ask as above); `hold`
(exit 3: the issue already has an unfinished job); `fix_input` (exit 2).

If there is a Linear issue: set it to **In Progress** and comment
`Factory job <id> started on branch factory/<id>.` Both are required Linear
writes (Ground rules): go on to step 2 only once the state and the comment ID
are confirmed; if either is unconfirmed, stop the pass with the stopped-pass
report.

### 7. Escalate

For DEFECT and SENSITIVE escalations, the orchestrator's own escalations, and
spec-stage questions (2b, job.md). POLICY escalations after a clean build go to step 6 (job.md).

You escalate without the approver only for these reasons: the round cap when
`F cap` exits 1 or 2, a
failed gate, repeated agent failure, or a BLOCKED build, or where a step in `job.md` or `loop.md`
sends the job here; never because the outcome looks certain. In every other
case run the approver (step 5, job.md) and let it decide. For one of these reasons,
write `decision.md` yourself: first line `ESCALATE`, line 2 `KIND: DEFECT`
(or `SENSITIVE`), line 3 `HEAD: <F head <id>>`, then `## Why` and
`## For the human` with the exact decision needed and the files to read. Then:

```bash
~/.claude/factory/bin/factory escalate <id> <KIND>
```

`F escalate` puts `factory-escalated` on the Linear issue and sets it
to **Todo** before parking the job. A failure here leaves the job unchanged.
For rework on a published PR, it checks the branch before asking. On exit 5
retry later. On exit 1 report the reason and stop. If the branch is missing
or inconsistent, active work parks without a question. Do not offer a dialog,
post a question or change the branch. Report the blocked revision once.
After an authorized review reconciles it, follow the refresh steps in job.md.
For POLICY or DEFECT, it posts the question and returns `thread` on success.
Never post it again by hand. On exit 4 stop the pass with the
stopped-pass report, including the `## For the human` section. If the job
is already parked, retry only `F answers <id> --ask` to confirm the thread.

Show the owner `## For the human` and the job folder. For POLICY or
DEFECT, they can use **Reply** under the question with plain text, such as
`retry`, or answer in Claude Code or Codex. In an attended session the owner
started directly, ask here as in "Owner answers from chat" in `job.md`.
For SENSITIVE, post `Factory escalated (job <id>):` and the question on
Linear with the owner-terminal instructions. Stop if this required write
is unconfirmed. Add no PR and do not push the branch.

## The owner's answer

Run `F answers <job>` before acting. On exit 1 or `deferred`, leave the job
alone. On exit 0 with a file, read `<folder>/answers.md`. It contains the
question, the reasons and every verified reply in order. A later correction
takes precedence. If two conflicting decisions have the same latest time,
run `F answers <job> --defer` and wait for clarification in the thread.
Never transcribe or repost an answer. Use `F reopen <job>` for an escalation or specify
`--to approve` or `--to build` on a PR. The helper uses the exact recorded
file, clears `factory-escalated` and replies in the question thread after
saving the transition, including abandonment. A sibling job still waiting
on the same issue keeps the label. Do not post a second confirmation.
If that last step fails after the job moved, run only
`F answers <job> --cleanup`. The next pending pass also retries it.

An answer that declines the work
("no", "cancel", "won't do"): `F set <job> phase=abandoned`, add the
label `factory-skip` and, in a loop pass, try the next id. An answer that
picks Rebuild narrow means `F set <job> phase=abandoned rebuild=yes`. In that case
do not add `factory-skip`. `F claimable` then lists the issue as free,
and A7 (`loop.md`) starts a new job from base on the spec's Requirements only.
If the job has a PR, leave it; the owner closes it.

A spec change is a new job (GOO-827, the owner's decision of 2026-12-10).
An answer that changes what the job must do (a requirement or an acceptance
criterion added, dropped or changed) is never a spec amendment on a job
that has a PR, in any round, nor in the last round before the cap (`F
show` → `round` equals `max_rounds`), PR or not: never reopen such a job
`--to spec`, and never send it `--to build` to build the new spec. Treat
the answer as Rebuild narrow (above), or, for work the old spec never
held, file a new issue, comment `Factory: job <id> keeps its spec; the
change you asked for is <new issue>.`, and run `F answers <job> --defer`
on the old job. It still needs a decision. An answer
that only settles a choice inside the spec reworks the job as before.

An answer that ships the head as it is (it waives a review's or a lens's
CHANGES on the head) is the owner's to apply, from their own terminal. A
session never waives, never runs `F resolve`, and never reopens such a
job itself. Run `F answers <job> --defer` to wait for the owner and
comment once with the appropriate instruction.

- For an escalation, ask the owner to run
  `F resolve <job> --waive <what> --to approve` from their terminal.
- For a `[needs decision]` PR, ask the owner to run
  `F set <job> pr_review=waived` or `F set <job> waive:<lens>=<head>`
  from their terminal. Check that `F show` has the waiver on the PR head
  before reopening to approve on the next pass.

If `F reopen` names `F resolve`, leave the label in place and show the
owner the command. Only the owner can finish an interrupted resolution.

## Unattended differences

Unattended differences from the steps (steps 1 and 7 above, the rest in job.md; they hold in the loop and in
a dispatched job session, which is where a job's steps now run):

- A spec-stage question (2b) parks the job in a minute or two; the next wakeup
  starts the next issue.
- A POLICY escalation after a clean build becomes a `[needs decision]` draft
  PR (step 6) and notifies: `Factory: <GOO-n> → draft PR #<n>, needs your
  decision`. That includes a job built on provisional decisions and a
  cross-model dissent at the cap ("Rules the owner delegated" in policy.md).
- Every other escalation and BLOCKED: step 7 (above), then a push notification with
  `PushNotification` if it is available: `Factory: <GOO-n> escalated:
  <one-line reason>`. A spec-stage question notifies `Factory: <GOO-n> has a
  question for you`.
- Open PRs as usual and notify: `Factory: <GOO-n> → draft PR #<n>`.
- A draft PR whose verify result is INCONCLUSIVE by design notifies:
  `Factory: <GOO-n> → draft PR #<n>, needs your verification waiver`.
- A tool call refused by the permission classifier or a hook (gh-guard,
  linear-guard) is an escalation for that job, never a workaround.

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
  of a job you want to read. A session closed after its job parked is not
  listed; the job gets a new one when it is dispatched again.
- `factory-job-session status --strays`: read-only; lists a label two
  workspaces carry, an `fjob-` workspace no record names, and a record
  whose workspace is gone or carries another label. The watchdog logs its
  lines in `~/.claude/factory/logs/up.log` as `job-sessions: ...`.
- `factory-job-session label`: the watchdog's; reports each session's
  `issue`, `phase` and `pr` to herdr's sidebar. Display only.
- `F external <id> <file> --source <name>`: keep an outside review in the
  job folder's `external/` (Outside reviews, in job.md).
- `F parallel`: this Mac's parallel mode and slots (the owner sets it from
  their own terminal). `F slot` answers whether this session may wake,
  start or resume a job now; `F doctor` and `F stats` have a `parallel`
  block when the mode is not `off`.
- `F findings <id> <N>`: the round's CHANGES findings as one deduplicated
  list for the builder, each marked new or with the round that first named
  its file. Read-only.
- `F cap <id> <N>`: at the round cap, extend once, record a cross-model
  dissent, send code findings for adjudication, grant the job's one
  automatic repair round when the open code findings name one defect with a
  fix (`auto-repair`, GOO-1047, job.md step 4), or escalate. `F cap <id> <N> --repair` spends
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
- `F flow [--days N]`: per repository, for the last N days (default 30):
  jobs merged per day, the time from created to merged (p50 and p90),
  review rounds, rework (merged jobs that were reopened to spec, build or
  review), the time jobs spent in each phase, the jobs abandoned, and the
  jobs in flight, parked and escalated now, by kind and stage. Use it to
  answer "how fast does work get through, and where does it wait". It
  covers every repo profile, reads the job documents only and changes no
  job. A merge counts when `F gc` recorded it, so its day and the lead
  time include the wait until gc ran. Rounds are those on the job's last
  spec. `needs_decision` counts the open PRs that ask the owner a
  question; each is also a parked job. Under `escalated` and under
  `needs_decision`, `oldest_seconds` runs from the time the oldest open
  question was last asked. `phase_time` reads each job's `phase_history`:
  a stay in a phase counts in the window it ended in, with the number of
  stays, p50, p90 and the total per phase. Its `escalated` row is how long jobs stayed
  escalated before a reopen, a finished pull request or an abandon ended
  the stay. A stay that is still open is not counted, and `gaps`
  counts joins the history does not cover. `abandoned` counts the jobs
  abandoned in the window; one with no recorded time is under
  `unknown_time`, and none counts as finished. `undated` counts the jobs
  a number left out for a missing or unreadable timestamp, each job once,
  and pairs of history rows left out for a time that cannot be read. The
  attempt timing pilot stays in `F stats` under `attempt_metrics`.
- `F gc`: what cleanup would remove (dry run); the watchdog runs it with
  `--apply`. `F --repo NAME gc` for another repo. Its `next` is `continue`
  when it would act (or acted), `none` when there is nothing to clean.
