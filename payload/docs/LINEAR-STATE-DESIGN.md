# Linear as the factory's source of truth

> Historical: written when the factory served only NOUS. Where it names `develop`, `RAG_system` or the Goodwiinz team, read the job's repo profile instead (`F profile <id>`: `base`, `path`, `linear`). No skill runs commands from this file.

Status: LIVE 2026-11-24. Spike passed; 10 jobs migrated; `bin/factory` is the Linear-store
helper (old one: `bin/factory.pre-linear`, old job.json: `jobs/*/job.pre-linear.json`).

## Problem

`bin/factory` keeps all job state in `~/.claude/factory/jobs/<id>/job.json`.
The rsync to the MacBook Pro forked that store. Each Mac now answers
`F show`, `F list`, `F evidence` and `F claimable` from its own copy.

Example: PR 2359 (GOO-800). The MBP session reviewed it and recorded the
result on the MBP only. Then `3afb4fa78` was pushed on top of the approved
`8478ffb46`. The mini's `F evidence 2359` now fails. Refusing is correct,
because the head moved after approval. But neither Mac can tell what the
other one recorded.

The owner's ruling: Linear is the state.

## Decision summary

1. Each job's shared state is one JSON document. It lives in the `metadata` of
   one Linear **attachment** on the job's issue. The attachment URL is the
   job's public branch URL, so the helper can update it in place.
2. `bin/factory` reads and writes that document itself, with a Linear
   personal API key and GraphQL over `urllib`. It needs no new dependencies
   and no MCP.
3. Writes use emulated compare-and-set: a revision counter, a write token and
   a read-back after a settle delay. Leases expire. An active job is pinned
   to the Mac that holds its worktree.
4. `job.json` becomes a local cache plus the machine-local fields. Read
   commands always go to Linear. Gates fail closed when Linear is
   unreachable.
5. Every job needs a Linear issue. `init` without `--linear` creates one.

## 1. Field split

### Shared fields (in Linear)

| Field | Today | Notes |
|---|---|---|
| `id`, `request`, `linear`, `branch`, `base`, `base_sha`, `created` | job.json | set once at `init` |
| `phase`, `round`, `max_rounds` | job.json | |
| `pr`, `pr_title`, `pushed_head` | job.json | |
| `lenses_round` | job.json | |
| `verdicts.<round>.<lens>` = `{verdict, head, base}` | review-*.md headers, local only | **New.** `evidence` needs them on both Macs. Written by `verdicts` and `xreview`. |
| `decision` = `{verdict: APPROVE\|ESCALATE, kind, round, head}` | decision.md line 1, local only | **New.** Written by `escalate`, and by `push` / `set phase=pr-open` from decision.md. |
| `pr_review` (sha or `waived`), `screenshots` (count or `waived`), `hold` | job.json | |
| `kind`, `escalated_stage`, `escalated_at`, `reopens[]` | job.json | |
| `model_*`, `xmodel_skipped` | job.json | small; `stats` and provenance need them |
| `lease` = `{owner, host, token, since, expires}` | job.json | see section 3 |
| `home` = host that holds the worktree | none | **New.** For example `mini` or `mbp`. |
| `rev`, `updated_at`, `updated_by` (host) | none | **New.** CAS bookkeeping. |

### Machine-local fields (job.json and the job folder)

These stay on the Mac that created them:

- `worktree`, `folder`, `port`
- venvs, `scratch/`, `screenshots/` source images, canary files
- `spec.md`, `build.md`, `round-N/*.md`, `pr-body.md`, `rework-*.md`, `answers-*.md`

Those files are working artifacts. The decisions they carry are copied into
the shared document: verdict headers, decision line 1 and `pr_review`. Humans
already read the knowledge in them through the Linear comments the skills
post: questions, escalations, screenshots and review findings. That does not
change.

The shared document never holds an absolute path or a port, so it cannot leak
a home directory. A reader on the other Mac sees
`worktree: null (on mini)`.

## 2. Where it lives in Linear

### Rejected options

- **Issue state and labels only.** They are too coarse. Linear has 5 states,
  and the factory needs 11 phases plus verdicts and SHAs. They stay as the
  human-facing projection, as they are today.
- **A machine-readable comment with a marker.** It shows in the issue
  timeline. Every lease heartbeat would edit it, and a human edit could
  corrupt the JSON. Keep it only as the fallback if the attachment option
  fails the spike (section 7).
- **Issue description or custom fields.** The description is the human's.
  Linear has no custom fields on this plan.

### Chosen option: one attachment per job

- `url` is `https://github.com/Goodwiinz/NOUS-Research-Assistant/tree/factory/<job-id>`.
  It is unique per job, public and harmless, and it is useful to click.
  `Goodwiinz` is the owner's old login, which GitHub redirects. It stays in
  the url because the url is the key of every NOUS job (GOO-876).
- `title` is `Factory job <id>`.
- `subtitle` is a one-line human summary, rewritten on each write. Example:
  `pr-open · round 2 · PR #2359 · review ✔ 8478ffb4`.
- `metadata` holds the JSON document from section 1, with `"schema": 1`.

`attachmentCreate` with an existing `url` on the same issue updates that
attachment, so a write is a single upsert. Verify this in the spike. If it
does not hold, use `attachmentUpdate(id)`.

### How the helper finds jobs

- **One job:** `attachmentsForURL(url)` for the job's branch URL.
- **All jobs** (`list`, `active`, `claimable`, `evidence <pr>`, `gc`, `stats`):
  one paginated query for attachments whose URL starts with
  `…/tree/factory/`, including each attachment's issue identifier and state.
  At about 50 jobs that is one or two requests.

A job can also be resolved from `GOO-n` or `#PR` by scanning that list.

### Issue state and labels

Mapping from phase to Linear state and label:

| Phase | Linear state | Label |
|---|---|---|
| active phases | In Progress | — |
| `pr-open` | In Review | — |
| `escalated` | Todo | `factory-escalated` |
| `merged` | Done | set by the merge loop |

The skills set these today through MCP, and that is where state drifts.
**Phase 2, optional:** the helper sets state and label in the same call that
changes `phase`. The skills then stop doing it. I recommend phase 2, but it
can ship after the core.

## 3. Lease and write safety across two Macs

Linear has no conditional update and no ETag. The helper builds CAS on top of
it.

### Write protocol: `put(job, mutate)`

1. Read the document and note `rev`.
2. Apply `mutate` and check the preconditions: lease, phase rules. They are
   the same rules `take_lease` and `set` apply today.
3. Write it with `rev + 1`, `updated_by = host` and a fresh random
   `write_token`.
4. Sleep `SETTLE`, 2 seconds. Read it back.
5. If the read-back has the same `write_token`, the write won. If not, the
   write lost: re-read, re-check the preconditions, and retry up to 3 times.
   A lease conflict is not retried; it exits 3, as today.

### Why the settle delay closes the race

The helper's read and write are less than 1 second apart. Writer A reads,
then writes, then waits 2 seconds and reads back. Suppose writer B read
before A's write, so B believes the job is free. B's write then lands inside
A's 2 seconds, so A sees B's token and backs off. A later writer reads after
A's write and sees `rev` already bumped.

Contention is two Macs and a few sessions. The 2-second cost lands only on
writes, not on reads.

### Lease rules

These replace the activity-based lease.

- `lease = {owner: <session id>, host, token, since, expires}`.
- `expires = now + 2h`. Every mutating helper call by the holder renews it.
- On the holder's own host, `active` and `claim` also renew it when the local
  activity signal shows activity. That signal is the current
  `last_activity()`: job folder mtimes and worktree changes. Long builder runs
  therefore keep the lease alive on the host where they run. A file time in
  the future counts as now, and activity counts only up to
  `LEASE_ACTIVITY_MAX` (4 h) past the holder's last beat (GOO-867).
- Another host sees only `expires`. It never sees the other host's files.

### Active phases are pinned to their host

The active phases are spec, build, review, approve and pushed. In them the
worktree on `home` matters. A session on the other host gets:

| Lease | Result |
|---|---|
| free or expired, other host | exit 3, `stale on <home>; F adopt <id> to move it`. It does not take the job silently. |
| live | exit 3, as today |

`F adopt <id>` is new and is run deliberately, by a human or a skill step. It
works only when:

- the branch is pushed, and
- the remote head equals `pushed_head`, or the job is in `spec`.

It then creates a fresh worktree on this host from the remote branch, sets
`home` to this host and takes the lease.

Unpushed work on the other Mac is never lost by accident.

Parked phases are pr-open, escalated and blocked. Done phases are merged,
closed and abandoned. Neither kind holds a lease, as today. Any host may run
`pr-review`, `set screenshots=`, `set hold=`, `reopen`, `pr-comment` and
`evidence` on them. Those are CAS writes, so concurrent edits from both Macs
merge instead of clobbering.

`reopen` into an active phase sets `home` to the calling host. If that host
has no worktree, the reopen creates one from the pushed branch, so the
factory on either Mac can pick up the rework.

**Humans (no session id).** As today, a human is never refused by a lease.
Their writes still go through CAS.

### 3a. The lease store (GOO-883)

The settle delay narrows the race; it does not close it. Two writers can
still both pass the checks. With the lease store on (`F lease-store on`, the
owner, per Mac; off by default), leases and parallel claims also live where
a real conditional write exists:

- One git ref per repo profile, on the repo's `origin`:
  `refs/factory-state/store`. It points at a commit with no parent whose tree
  holds `store.json`: `{"v": 1, "leases": {job: lease}, "claims": {job:
  claim}, "at", "nonce"}`. A lease names its holder by an HMAC of host and
  session id under this Mac's secret key (`FACTORY/lease-store.key`, made on
  first use, mode 600, never copied): a public repo's refs are public, and a
  plain hash of `mini` or of a session id is reversed by guessing. No host
  name is stored. A hand-off carries a per-Mac token instead of a holder.
  Job ids, timestamps and the paths each claim lists are stored as they are.
  The nonce makes every write a new commit.
- With the store enabled, explicit and autonomous init reserve existing
  issues before creating a worktree. For new issues this happens as soon
  as Linear returns the identifier. All profiles use the default profile's
  origin for this optional `issues` map. Both Macs must use the same
  default origin and run a reservation-aware version with the store on.
  Older clients and clients with the store off can still race.
- The key is the SHA-256 digest of Linear's permanent issue ID. A conditional
  write records a random `init_id` and a 15-minute preparation deadline.
  Only the current token can remove that deadline before writing to Linear.
  A paused worker that lost its reservation must roll back. A contender
  exits 3 with `next=hold` and either the visible job and home or a pending
  token. Retry after the worker finishes or the preparation expires.
- The attachment records the same token alongside job ID and home.
  Once publication can begin, time alone never releases the reservation.
  A new init may replace it when it sees that token on a merged, closed
  or abandoned job. If publication stopped without a visible attachment,
  keep dispatch on hold. Check both workers, the Linear attachment and
  the job lease before manual reconciliation. An empty list alone cannot
  establish that a delayed write will never arrive.
- Every change reads the ref (`git ls-remote`, then `git fetch` of the
  commit when this Mac lacks it) and pushes the new commit with
  `--force-with-lease=refs/factory-state/store:<id read>`. The server
  compares the id under the ref lock. A push that does not report success
  is decided by reading the ref again, not by the wording of the refusal:
  moved, a lost race (read again and re-check, up to 3 times); unchanged,
  exit 5.
- take, renew, takeover, hand-off and release of a lease are such writes. A
  held lease is written to the store again only after 15 minutes; every call
  still renews it in Linear. A hand-off from this Mac is accepted by its
  retry, its release and its holder's renewal, so a hand-off whose Linear
  save failed locks nobody out.
- A decision across jobs (admission in parallel mode on, the claim of
  `F files` in mode on) reads the store with the jobs
  (`all_jobs(store=True)`), and its write expects the id it read. Another
  write in between is accepted only when it changed nothing the decision
  read (another job's renewal); otherwise exit 5, run again. Mode shadow
  writes its claim best effort, on no snapshot.
- What a decision reads: an active job with no live Linear lease takes
  another session's live store lease; another session's live store lease on
  a job Linear shows not active (`F wake` before its save), or on a job
  Linear does not know (`F init` before its save), counts as running. A
  newer store claim replaces the Linear one. Never saved.
- Linear keeps its copy of every lease and claim. A lease written with the
  store carries `store: {at, expires}`. A take checks Linear first, as
  before, and `save_shared` reads the job again right before the Linear
  write, so an older helper's take of the same job during the store round
  trip is still exit 5. An admission, though, does not see an older
  helper's take of another job made during that round trip (seconds): with
  one Mac on an older helper, that cross-job window is wider than before.
  It closes when both Macs run the store.
- A take whose Linear save never lands (exit 3, 4 or 5 after the store
  write, or a crash) is dropped from the store as the process ends, best
  effort.
- The store unreachable is exit 5 (no lease, no work). A malformed store
  (an entry this helper does not write: bad JSON, a non-numeric time, a
  claim that is not an object) is exit 5 too, never a crash or a takeable
  lease, until the owner runs `F lease-store reset` (a compare-and-swap of
  the malformed commit to an empty store). A failed release warns: the
  lease lapses. `F gc --apply` drops the entries no job needs: a lapsed
  lease; a lease of a job Linear shows not active or does not know, 10
  minutes after its last beat; a claim of a finished job; a claim of an
  unknown job older than 10 minutes.
- `gh-guard` denies a `git push` to any destination with a `factory-state`
  path component (`refs/factory-state/store`, `factory-state/store`, a
  deletion, `--delete`); the helper's own pushes run inside its process.

## 4. Reads, cache and offline behaviour

`job.json` keeps three things:

- the local fields
- `cache`: the last shared document read, plus when it was read
- a `log` of the writes this host made

How each kind of command behaves:

| Kind | Commands | Behaviour |
|---|---|---|
| Read | `show`, `list`, `active`, `claimable`, `evidence`, `stats` | Always query Linear, so both Macs give the same answer. |
| Gate | `evidence`, `claim`, `active`, `claimable`, `push`, `pr-create`, every write | Linear unreachable or key missing: refuse. Exit 2, `factory: Linear unreachable (<reason>); refusing`. |
| Display only | `show`, `list` | Linear unreachable: print the cache, marked `STALE (offline, read <age> ago)`, with exit code 4. |
| Local tools | `head`, `lenses`, `decisions`, `preflight`, `sheets`, `canary*`, `put-upload` | Unchanged, except `lenses`/`preflight` read `base_sha` from the shared document. |

`evidence <pr>` changes as follows:

1. Find the job by `pr` in the attachment list.
2. Check `phase` and `hold`.
3. Check `decision.verdict == APPROVE`, `round`, and `lenses_round[round]`.
4. Check that every `verdicts[round][lens]` is PASS on the live PR head.
5. Check `screenshots` and `pr_review`.

It no longer reads `decision.md` or the review files. The result is the same
on either Mac. The mini will then see the MBP's review of 2359, and both will
still refuse, correctly, because `3afb4fa78` is not the reviewed head.

## 5. Jobs without a Linear issue

Decision: **require one.** `init` without `--linear` creates the issue
through GraphQL:

- team Goodwiinz, project NOUS
- state In Progress
- title = request (first 80 characters)
- body = the request plus `Created by the factory for job <id>.`

It then proceeds as if `--linear` had been given. Linear is private, so the
request text is fine there. A falling-back local-only mode would bring back
exactly the split this design removes.

Existing job with `linear: null`: one, `run-local-ci-trigger-dev-gate`. It is
merged. The migration creates a Done issue for it, or skips it with
`--skip-done`. Your call; I lean to skipping done jobs entirely.

## 6. Credentials

- **Key:** a Linear personal API key, with write access restricted to team
  Goodwiinz if Linear offers that scope at creation.
- **Location:** `~/.config/nous-factory/linear.key` on each Mac, mode `0600`,
  outside any repo.
- **Why not the keychain:** today's MCP failures show the login keychain is
  locked to headless processes (`CREDENTIAL_STORE_UNAVAILABLE`). The
  launchd watchdog on the mini would fail the same way.
- **Override:** `FACTORY_LINEAR_KEY_FILE`, for tests only.
- **Handling:**
  - The helper reads the key once and sends it only as the `Authorization`
    header to `https://api.linear.app/graphql`.
  - It never prints, logs or writes the key into job.json.
  - Error messages carry the GraphQL error text, never the request headers.
  - `F doctor` reports `key: present (0600)` or `missing`. It never reports
    the value.
- **Setup:** you create the key in Linear (Settings → API) and paste it into
  the file on each Mac. I never see it.

Writes made with the key appear as you in Linear, as they do through MCP
today. The attachment needs no `Factory`/`Review loop` prefix, because the
loops never parse attachments as owner replies.

## 7. Implementation plan (after approval)

### Step 1: spike, read-only, no live change

Write a throwaway script against one test issue. It confirms three things:

- `attachmentCreate` upserts by URL
- the size limit on `metadata` (target under 16 KB per job)
- the URL-prefix filter query

### Step 2: helper, in a copy

Build at `bin/factory.next`. Do not touch the live `bin/factory`.

- a `Linear` class: `query`, `get_job`, `list_jobs`, `put_job`, with CAS
- `load` and `save` become `get_job` and `put_job`, with local fields merged
- `all_jobs()` becomes `list_jobs()`
- the lease is rewritten as in section 3
- new commands: `adopt`, `migrate [--skip-done] [--dry-run]`, `doctor`

### Step 3: tests

Tests go in `tests/test_factory.py`. A `FakeLinear` in-memory backend is
injected, and two hosts are simulated with two temp `FACTORY` dirs sharing one
fake. New cases:

- the CAS race: an interleaved write is detected and the loser retries
- the lease: expiry, renewal, a cross-host stale lease means exit 3 and not a
  takeover
- `adopt` refuses when the branch is unpushed or the head differs
- `evidence` gives the same answer from both hosts, and the PR 2359 scenario
  fails on the moved head
- offline: gates refuse and `show` prints a STALE cache
- the key is never in stdout or stderr, including on errors
- `init` without `--linear` creates an issue

The existing 49 tests keep passing.

### Step 4: migrate

I ask you first, then pick a quiet window: the merge loop and the watchdog
idle, no lease held.

1. `F migrate --dry-run`, then `F migrate` on the **mini**. The mini is the
   authority for jobs it built.
2. Merge the MBP's extra facts by hand: the PR 2359 `pr_review` result, read
   from the MBP's job.json over ssh. Record them with `F set` on the mini.
3. Swap `bin/factory.next` into `bin/factory` on both Macs.
4. On the MBP, move `jobs/` to `jobs.pre-linear/`. The MBP rebuilds its cache
   on demand.

### Step 5: skill text

- **swe-factory:** "State" now means Linear. Add the `adopt` rule. Drop the
  Linear state and label MCP calls if phase 2 ships.
- **swe-review:** `F show` and `F list` are authoritative on either Mac.
  `pr-review` works from the MBP; it creates the local job folder on demand
  for `pr-review.md`.

### Rollback

Keep `bin/factory.pre-linear` and `jobs/` untouched until a week of clean
running. Because `job.json` still holds a full cache, reverting means copying
the old binary back.

## Open questions for you

1. Approve the attachment-metadata store, with the marker comment as the
   fallback?
2. Should the helper own Linear state and label transitions (phase 2), or
   should that stay in the skills for now?
3. Do you approve the key in `~/.config/nous-factory/linear.key` (0600) on
   both Macs?
4. Should migration skip done jobs, or create Linear issues for jobs that
   have none?
5. Do you accept `F adopt` as the only way an active job moves between Macs?

## Addendum 2026-11-24: job files as Linear documents

On its home Mac, every `save` mirrors the job's working files into up to four
Linear documents attached to the issue: `Factory <id> · spec` (spec.md,
answers), `· build` (build.md, rework notes), `· reviews` (round-N reviews,
pr-review snapshots) and `· decision` (decision.md and earlier decisions).
Ids, URLs and a content hash sit in the shared state under `docs`; only a
changed group is sent. A failed publish warns and never blocks the state
write. `F publish <job>` refreshes them by hand. Linear is private; these
files never go to GitHub.
