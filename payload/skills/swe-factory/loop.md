# swe-factory: the autonomous pass

The loop part of the swe-factory skill: `SKILL.md` routes `/swe-factory
next` here, and defines `F`. This file is the whole pass. The loop never
drives a job, so it never reads `job.md`. Codex is the one exception: its
`next` drives the one job it dispatches in the same conversation, by
`job.md` (its own skill says so).

Read `~/.claude/skills/swe-factory/reference.md` whole, once in a pass,
before the first of these: a Linear write (its Ground rules say when one
counts), A7's step 1 or an owner's answer to act on (both are there), an
escalation (step 7 is there), an `F set`, a `next` or an exit code that
the step below does not name, or a tool call that a hook or the permission
classifier refused ("Unattended differences" there). Its Ground rules hold
in this pass too; these are the points where they apply. A pass that meets
none of them (idle, or waiting on another session) need not read it.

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
     pass. Its own session resumes it (Resuming a job, in job.md) until it
     reaches `pr-open`, `escalated` or `blocked`.
   - exit 3 → another session drives it: print
     `Factory waiting: job <id> is driven by another session` and wake in
     1800 seconds. Don't touch it. When `factory-job-session status <id>`
     lists the job (its own session drives it), wake in 600 seconds
     instead: the next job starts sooner once it parks.
   - exit 1 → nothing unfinished on this Mac; go on. Jobs under `elsewhere`
     live on the other Mac and are driven there. Jobs under `manual` belong
     to a manual-only profile: the owner drives them, never this loop. Jobs
     under `skipped` (each with its `why`, for example `repo folder not on
     this Mac: ~/development/<repo>`) cannot get a session on this Mac: the
     helper never hands them out and lets go of this session's lease on
     them (`F slot` and `F claimable` skip them the same way). Such a job
     does not hold this Mac: `F slot`, `F wake` and `F init` go past it.
     A job another session drives is never under `skipped`. Name the
     skipped jobs in the pass's report. In parallel mode `on`,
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
      - exit 3 with `pending_until` means Herdr may have accepted the prompt.
        Leave the handoff in place. Never reclaim or resend it. Print
        `Factory waiting: <why>` and wake in 1800 seconds for `F active`.
      - exit 3 without `pending_until` (nothing was sent): the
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
      - exit 1 or 2 (a step was refused, the id is not a job id, or the
        job's repo profile does not load or names no folder on this Mac, so
        no session opens; `why` names the job and the reason): print
        `Factory stopped: <why>` and wake in 1800 seconds; the next pass
        tries again. A missing repo folder is a backstop here: `F active`
        already skips such a job (its `skipped` list, above).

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
   - exit 0 with a `wake` id: first run A6's Linear-side checks on the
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
     - exit 4 (Linear down) or 6: as in A1.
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

   Keep single-scope CI timing and re-measurement issues in the list. A
   reproducible, dated audit is a repository change. Do not require a code fix.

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
   If `unchecked` lists ids, GitHub did not confirm their PRs. This includes
   incomplete rows, searches at the 200-result cap and the 60-second
   shared PR search deadline for a window. Keep those
   ids out of dispatch. Continue with confirmed candidates. If all windows
   are exhausted, report the incomplete check and retry next tick. Never
   call the backlog empty on a failed read. On lock denial (exit 5), stop
   the pass and report the host restriction. Never skip the lock.
   Follow `next`. With `continue`, check the free and resumable ids in A6.
   With `retry_next_tick`, report the incomplete check and keep those ids
   for a later pass. With `hold`, follow the host instructions for
   `needs_claude`. With `none`, move to the next window or A8. Handle
   `stop_tick` (exit 4) as in A1.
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

   For a free NOUS CI measurement (including the optional `ci_audits` hints
   in A5), check the current title and full request. Apply every normal
   exclusion, including labels, owner, project and dependencies. If the
   measurement window has elapsed and existing Actions records suffice,
   take it to A7 in its normal priority position. Its deliverable is a
   dated Markdown audit under `docs/audits/`. Use the same issue. Never
   trigger a run, spend credits, split a bundle or change production for
   this route. If the evidence is not available, name what is missing.
A7. **Resume or start one job**, the first id that passes:
   - **A `resume` id.** Run `F answers <job>`. It collects the owner's answers
     given after the question: Linear comments that start with `Owner:`, and
     PR comments that start with `Owner:` written by the repo owner's account
     (NOUS is public), after posting this Mac's accepted owner answers
     from chat to Linear (`chat` in its output). Never read comments for
     answers yourself.
     - exit 0: it wrote `<folder>/answers.md`. Read it and act on it as "The
       owner's answer" in reference.md says: a declining answer, or one that
       picks Rebuild narrow, is handled there and not reopened. Nor is one
       that changes the spec of a job with a PR or in its last round, or
       one that ships the head over a CHANGES (GOO-827): reference.md says
       how; for the head, `F escalate <job> <KIND>` puts the label back and
       a comment names the command the owner runs.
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
     spec when it stopped there (the answers become `answers-<k>.md`).
     If an approved push failed solely on a dirty worktree, a recorded
     `Retry` on the same clean head returns to `approve` in the same round.
     Follow the returned phase. The approver must decide again before push.
     Never clean a job worktree yourself. Other retries return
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
     Never retry it in the same pass. A refusal whose message names `F
     resolve` (GOO-827: the owner's steps ran in the wrong order, a waiver
     over a CHANGES on the head, a CHANGES that nothing waives, or an
     `F resolve` that stopped part way) is
     handled the same way: only the owner runs `F resolve`. Exit 2 (`usage: reopen ...` or `note
     file ... not found`): this pass built the command wrong. Check that
     `<folder>/answers.md` exists and that the command has no other flag,
     and run it once more, corrected. A second exit 2 is handled like exit
     1. Exit 4 or 6: as in A1. Exit 5 (a concurrent write, or GitHub
     unreachable): print `Factory paused: <message>` and wake in 1800
     seconds; the next pass finds the same `resume` id and runs it again.
   - **A `free` id.** Step 1 (reference.md: `F init` and the issue update),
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
     the next pass's `F active` hands it out, or answers exit 3 while
     another session drives it. A job `F active` lists under `skipped`
     never counts here.) Exit 3 (the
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
A8. **Nothing eligible** in any window. Before reporting idle, reconcile
   every `free` id with a concrete A3/A6 exclusion. For a missed eligible
   issue, run A7 now. Never re-scan a
   window or retry a refused claim in this pass. Never relax an exclusion.
   If none remain, print `Factory idle: <n> checked,
   <n> labelled, <reasons>.` and stop.

**Waiting on the human.** End every pass's output, whatever stopped it,
with the digest `~/.claude/factory/bin/factory --read-only waiting` prints:
its first line `WAITING ON HUMAN: <n>`, then one line per job that waits on
a human (escalated, or a `[needs decision]` draft PR), with its id, issue,
kind, where it waits and the question from decision.md. Print it verbatim
and add nothing; print every line, the `WAITING ON JOB` block included.
Exit 4 (Linear down) still prints this Mac's cached digest: print it with its
`STALE` note. The digest only reads; it never notifies, so the
notifications of "Unattended differences" (reference.md) still go out once, when a job parks.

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
