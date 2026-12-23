# Wait and wake (parallel mode `on`), 2026-12-01

Why: job `2026-12-01-database-17-redundant-index-pairs-predate` (GOO-747)
parked behind GOO-439 on `backend/alembic/versions/`. GOO-439 was
escalated. The owner ran `F wake`, which passed. The session re-ran the
spec writer, `F files` parked the job again behind the same holder, and
the spec run was wasted. The skill had also told the owner to run
`F wake` while the holder still held the files.

## Behaviour

1. **`F wake` refuses while a holder still blocks.** In mode `on`, under
   `parallel.lock` and before admission, `wake_blockers` checks the
   job's parked spec list (`files.predicted` + `implied`) against every
   holder at the claim gate. This is the same check `F slot` already
   runs before it lists a wake. If any relation is hard, the command
   exits 4 and changes nothing. It prints `{"woke": false, "blocked_by":
   [...]}` with each holder's phase and its `unblock` action, and logs a
   `wake-refused` row. A job with no spec list is still left to
   `F files`. Modes `off` and `shadow` keep today's behaviour.
2. **No spec re-run when the spec still holds.** `F wake` now answers
   `respec`. It is false when spec.md's `## Files` section still hashes
   to the parked `files.spec_sha` and the base fast-forward
   (`old base_sha..new`) touched none of the listed or implied paths.
   In that case the skill skips the spec writer and goes to
   `F decisions`, then `F files`. Any doubt (no spec.md, a changed
   section, a git error) gives `respec: true`, with `respec_why`.
3. **Every park says what would unblock it.** `unblock_action(holder)`
   gives one line per holder phase:
   - escalated: answer its question
   - `pr-open`: merge or close the PR
   - active: let it reach a PR and merge it
   - waiting: free what it waits on first
   - other parked phases: reopen, merge or abandon it

   Each line also names the owner's override, `F set <waiter>
   overlap_ok=<holder>`. The line appears in the park comment
   (`To unblock: ...`), in `F wake`'s refusal and in a new
   `WAITING ON JOB` block of `F waiting`. The UI Jobs table shows
   `waits on <job> (<kind>)` under the phase.
4. **Triggers.** Auto-wake stays with `F slot`. It already skips a waiter
   that still relates hard, and it lists the waiter again once the
   holder merges, closes, is abandoned or drops the files. So the next
   `/swe-factory next` pass wakes the job with no owner step. The skill
   now tells the owner the unblock action instead of "run `F wake`".
   In the loop, an exit 7 from `F wake` is a stale slot list: go on,
   with no hold.

## Policy: an escalated holder keeps its migration lock

Options considered:

- **Release the lock on escalate.** Rejected. The holder's branch
  already has its Alembic revision. A second job cut from the same head
  creates a second Alembic head, and whichever merges second must
  re-point `down_revision` and re-test its migration. That is the
  conflict the lock exists to prevent. Releasing the lock only moves
  the cost to merge time, where it is harder to see.
- **Priority or age (for example, release after N days).** Rejected for
  now. It still yields two heads, only later. It also adds a timer that
  the owner cannot see.
- **Serialize Alembic by merge order only.** Rejected. Nothing in the
  pipeline rebases a revision chain today.

Chosen: keep the hard lock, but make the wait cheap and visible. The
wake no longer wastes a spec run. Every surface names the real unblock:
usually one owner answer on the escalated holder, which then builds and
merges. If the owner judges that the two migrations do not conflict,
`F set <waiter> overlap_ok=<holder>` remains the explicit way through,
and the owner then owns the revision fix-up.

## Not done here (follow-ups)

- **Push notification on park.** No push is sent when a job parks
  behind an escalated holder. Today the Linear comment carries the
  unblock line.
- **Linear comment on the waiter.** When the holder's question is
  answered (`factory-owner-chat`), the waiter's Linear issue is not
  told. The next slot pass wakes it anyway.
