# Factory parallel jobs: design spec (blueprint Layer 5)

Version 0.4 (draft for the owner, revised after three reviews), 2026-11-25.
Nothing is implemented yet. The last section, "Revision log", lists the
changes of each round. Round 4 made v1 smaller: a job waits only before
its build, and the rest of the wait and wake machinery moved to v2.

The layer is "Parallel jobs gated on non-overlapping files". The verifier
spec lists it last in its roadmap (verifier:2648-2657) and says when it may
come: "only when one job at a time is trustworthy and a bad merge can be
found" (verifier:2665-2666). Section 10.0 turns that into preconditions.

How to read the citations:

| Short form | File |
|---|---|
| `factory:N` | `~/.claude/factory/bin/factory`, line N |
| `SKILL:N` | `~/.claude/skills/swe-factory/SKILL.md` |
| `review:N` | `~/.claude/skills/swe-review/SKILL.md` |
| `merge:N` | `~/.claude/skills/nous-merge-loop/SKILL.md` |
| `spec-writer:N`, `builder:N`, `reviewer-ui:N`, `reviewer-ux:N` | `~/.claude/agents/factory-<name>.md` |
| `state-design:N` | `~/.claude/factory/LINEAR-STATE-DESIGN.md` |
| `verifier:N` | `~/.claude/factory/VERIFIER-SPEC.md` (version 1.1) |
| `edit-check:N`, `related-tests:N`, `bisect:N`, `up:N`, `tap:N` | `~/.claude/factory/bin/factory-edit-check`, `factory-related-tests`, `factory-bisect`, `factory-up`, `statusline-tap` |
| `tests:N` | `~/.claude/factory/tests/test_factory.py` |
| `repo:<path>:N` | the target repo at `origin/develop` `470030e93` |
| `P1` to `P20` | a fact measured on the Mac mini for this spec (table below; ids that nothing cites any more were dropped) |

`F` is the helper, as in the skills (SKILL:29).

### Measured facts

All rows were measured on the Mac mini on 2026-11-25, read-only. The probe
scripts are in `parallel-probe/` beside this spec. That folder is scratch
space; everything the build needs from it is written into this spec. Job
phases come from this Mac's `job.json` caches, so rows about jobs homed on
the MacBook Pro may be out of date.

| Id | What was measured | Result |
|---|---|---|
| P1 | `df -g /System/Volumes/Data` | 460 GiB, 44 free, 90 % used. |
| P2 | `sysctl hw.ncpu hw.memsize` | 15 cores, 24 GiB RAM. |
| P4 | Job folders and their cached phase | 34 jobs: 7 merged, 7 `pr-open`, 17 `escalated`, 3 in an active phase. All 3 active ones are homed on the MacBook Pro and were created on 2026-11-24. |
| P6 | The changed-file set of each job (`git diff --name-only <merge-base>...<job branch>`, or the PR's file list) | 21 of 34 jobs have a set. Sizes: 1 to 32 files, median 7. |
| P7 | All 210 pairs of those 21 jobs | 16 pairs (7.6 %) share a file. 54 pairs (25.7 %) share a directory. |
| P8 | The files those 16 pairs share | `backend/openapi.json` and `frontend/src/types/generated/api.d.ts` (3 jobs each, always together), `.github/workflows/test-pipeline.yml` (3), two docs files (3 each), `backend/src/main.py` (2), three Helm chart files (2). In 3 pairs the only shared files are docs. |
| P9 | The rule of section 4 on the same 210 pairs (`rule2.py`, patterns of section 8.1) | 35 pairs (16.7 %) may not run at the same time: 16 share a file, 23 share a wide class, 6 are two UI jobs. Only one past job adds an Alembic revision. 16 pairs (7.6 %) share a file with an open PR and would be logged as soft. |
| P10 | How well today's specs predict the set: backticked paths in `spec.md` against the real set, 20 jobs | Share of real files the spec named: median 0.92, mean 0.83. The specs name 2.4 times as many paths as the job changes (median), because they also cite files to read. Missed: new test files, `pnpm-lock.yaml`, a new Alembic revision, Helm templates, one doc. |
| P11 | `git log origin/develop --first-parent --since "14 days ago"` | 243 commits (about 17 a day). Most-changed: `values-aws.yaml` 25, `test-pipeline.yml` 14, `backend/requirements.txt` 9, `backend/openapi.json` 9, `pnpm-lock.yaml` 8, `api.d.ts` 8. 5 commits touched `backend/alembic/versions/`. |
| P12 | CI's migration check | CI fails when Alembic has more than one head (repo:.github/workflows/test-pipeline.yml:345-347, repo:scripts/ci/check_alembic.py:7, :101). Two PRs that each add a revision touch different files, so git sees no conflict. |
| P14 | `~/.claude/factory/usage/` | The last reading held only `seven_day` at 64 %; no `five_hour` window. 17 per-session files. |
| P16 | The hook scripts | Both hooks find the job from the worktree path (edit-check:59, :96-111; related-tests:139, :1029, :1086) and keep their state in the job folder. |
| P18 | How the review loop treats jobs | It acts only on jobs in phase `pr-open` (review:113-114). Any `F reopen` exit 1 it does not know puts a `hold` on the job (review:161-170). |
| P19 | The repo's Playwright configs | `frontend/playwright.config.ts` falls back to `http://localhost:3000` and reuses a running server outside CI (repo:frontend/playwright.config.ts:25, :92-93). `tests/e2e/playwright.config.ts` always uses `localhost:3000` (repo:tests/e2e/playwright.config.ts:38, :179-181). `tools/nous-playwright/playwright.config.ts` reads `NOUS_BASE_URL`, not `BASE_URL`, and falls back to the production site (repo:tools/nous-playwright/playwright.config.ts:14). |
| P20 | Helper git calls that write refs or `.git/config` | `fetch` (factory:841, :1132, :1483, :1504, :2038, :2473, :2881-2894, :2941), `worktree add` (:844, :2276, :2901-2907), `branch --unset-upstream` (:847, :2908), `worktree remove` and `branch -D` (:957-958, :2280, :2355, :2444, :2454), `worktree prune` (:2899), `push -u` (:1740). Outside the helper: the builder's `git fetch origin develop` (builder:149), the review loop's fetch (review:127-128), `factory-bisect`. |

Not measured yet: the usage one job burns; whether two `uv` builds or two
`pnpm install` runs at once are safe; how often two git calls collide; the
load of two builds at once; whether a session's usage reading stays fresh
during long agent runs; Linear's rate limit with two loops. Stage 0
measures them (section 10.1).

---

## 1. Goal and non-goals

**Goal.** Let the factory drive two jobs at the same time on the Mac mini,
and only when the two jobs do not change the same files. Three things must
hold:

1. No job starts its build while a job that runs, or is queued on the same
   Mac, holds one of its files or resources (section 4.2). The check is
   made on the spec's file list, before the build (`F files`), and again
   whenever a session takes a lease it does not hold (admission). A file
   that the builder changes outside that list (a late overlap) is recorded
   and counted, not gated: the commit exists already, and today's conflict
   rework handles it (section 4.5).
2. At most one unmerged job holds a database migration. A second migration
   job waits before its build and builds on top of the merged one, and a
   commit that adds an unlisted migration beside an unmerged one is
   refused. Every other overlap with an open pull request stays what it is
   today: the second PR to merge gets a conflict rework (review:125-134).
3. With the mode `off`, or with no mode file, a job is started, resumed,
   driven, built, reviewed and pushed exactly as today, by hand and in the
   autonomous loop. Every existing helper command gives the same output,
   exit code and Linear writes as today, takes no lock, and both hooks are
   unchanged. The new commands `F files` and `F slot` return at once, make
   no Linear call and write nothing.

   The table below is the complete list of what differs with the mode
   `off`. Nothing else may differ. None of these changes what a job
   builds, reviews or pushes.

| # | What differs with the mode `off` | Why it cannot be avoided | Test (section 11.1) |
|---|---|---|---|
| a | The spec writer adds a `## Files` section to `spec.md`. Nothing reads it. | The agent text is one file for every mode. | 1 (`files` reads no file) |
| b | The builder and the UI and UX reviewers get the advice of section 8.5. | The same. | the mode-off pass by hand |
| c | The skill makes one more helper call per pass (`F slot`) and one more per job (`F files`). Both answer at once, with no Linear call. | The skill text is one file for every mode. | 1; the mode-off pass by hand |
| d | The skill runs `F claim <id>` (an existing command, factory:716-722) after every `F reopen` it issues, and before a manual resume of an active job. The session takes the lease one call earlier: today its next mutating command takes it (factory:1964-1965). That is one more Linear save. If another session took the job in between, `F claim` exits 3 and this session stops; today both would drive the job. | The same. Mode `on` needs one driver per job with two loops. | 4 |
| e | Autonomous step 7 has a rule for `F init` exit 1: stop the pass. Today's skill has none. Today's loop can meet that exit only when a job became active between its step 1 and its step 7 (the review loop's reopen), and the new loop meets it in the same case only. | Mode `on` needs the rule, and the skill text is one file. | 4 (the helper's refusal is today's); the mode-off pass by hand |
| f | The helper writes its two cache files through temp names that carry the process id. No output or behaviour changes. | A fixed temp name is unsafe with two sessions, and the name must not depend on the mode. | 39 |
| g | Leftovers of mode `on` only. A job that was parked as waiting is named by `F slot` for a wake when no job is active, and `F wake` sends it back to the spec. The second loop, if the watchdog started it, idles. On a Mac where the mode was never `on`, none of this exists. | A switch back to `off` must strand no job. | 4, 43 |
| h | `F doctor` prints one more key, `parallel` (mode, slots, date, `PAR_VERSION`, free disk, waiting jobs, migration holders), and the command list that `F` with no argument and a usage error print names the new commands. Nothing else in either output changes. | The install check (sections 6 and 10.0) reads `PAR_VERSION` in `F doctor` with the mode `off`. | 1 (the differential exempts exactly that key) |
| i | `F set <id> files=...` (also `waits_on`, `waiting_since` and `overlaps`) exits 2 with `files is kept by the helper`, for a session and for the owner. Today a session gets exit 1, `files is the owner's to set, from their own terminal`, and the owner can store the key. No skill or agent sets these keys. The owner's `F set <id> overlap_ok=<v>` changes too: today any value is stored as written (`123` as the number 123, an empty value as `""`); now it is a list of job ids (`["123"]`), and an empty or invalid value exits 2 with `overlap_ok takes job ids ...` and stores nothing. `overlap_ok=null` clears the key, as today. | Section 8.3: the helper keeps these keys in every mode, so no hand-written value can fake a claim. Section 4.3 reads `overlap_ok` as a list of holder ids. | 16; 1 (the differential's last three steps, the owner's `overlap_ok` with `123`, an empty value and `null`) |

Today one job runs at a time. `F init` refuses while another job is
unfinished (factory:814-819), and the autonomous loop never passes
`--parallel` (SKILL:157-159). The flag itself has no rule behind it: no
cap, no disk check, no file check. P4 shows it was used by hand on the
MacBook Pro.

**Non-goals.** This spec does not make one session drive several jobs. It
does not stack one job's branch on another's. It does not merge, rebase or
push anything in a new way: `F push` stays the only publisher
(SKILL:112-119), and a conflict is still fixed by merging `origin/develop`
into the job branch in a rework (builder:143-164). It does not change what
CI runs. It adds no text to GitHub: the repo is public, and every new field
stays in Linear or on this Mac. It does not gate against pull requests that
are not factory jobs. It does not go past two jobs.

---

## v1 scope

**In v1.**

- A `## Files` section in `spec.md`, and the helper command `F files` that
  checks it and records the job's claim (section 3).
- The real file set, recorded at every `F commit` (section 3.3).
- The overlap rule: same file, plus a fixed list of resource classes. Hard
  against running and queued jobs; migrations hard against every unmerged
  job (section 4).
- One way to wait: a job whose spec overlaps is parked **before its
  build**, as `blocked` with `waits_on`, and `F wake` sends it back to the
  spec when the overlap is gone (section 4.6). A job that has built never
  waits in a new way: when it comes back it is queued, as today, until
  admission lets a session drive it.
- Admission where a lease is taken: at most 2 running jobs on the Mac
  mini, a disk floor, a stricter usage limit for the second job
  (section 5).
- One loop session per slot: a second herdr agent `factory-2`
  (section 5.6).
- The modes `off`, `shadow` and `on`, and the kill switch `F parallel off`
  (sections 8 and 9).
- The MacBook Pro starts no new job while the Mac mini runs two
  (section 6).

Everything else is v2 (section 13), with the reason it can wait.

**Build order.** One staged pass in `bin/factory.next`, on top of the
verifier's helper. Each step lands with its tests (section 11) before the
next one starts.

| Step | What | Sections |
|---|---|---|
| 0 | Stage 0 spikes | 10.1 |
| 1 | Temp names with the process id; the two locks and the git timeout (modes `shadow` and `on`) | 5.5 |
| 2 | `F parallel`, the mode file, `F doctor` | 8.2, 8.3 |
| 3 | The `## Files` parser, `F files`, the classes, the relation function; the spec-writer text | 3.1, 3.2, 4.1-4.3 |
| 4 | The real set in `F commit`; `parallel-log.jsonl`; `F stats` | 3.3, 4.5, 10.2 |
| 5 | Shadow wiring: `F slot` and `F files` compute and log, gate nothing; the skill calls them, and `F claim` after a reopen | 5.7, 10.2 |
| 6 | Mode `on`: `admit` in `F init`, `F active`, `F claim`; parking in `F files`; `F wake`; the migration refusal in `F commit` | 4.4-4.6, 5.1 |
| 7 | `factory-up` and the second loop; the builder and reviewer text | 5.6, 8.5 |
| 8 | Install on both Macs with the mode `off`, and run the mode-off pass by hand (section 11.1); then `shadow`; `F parallel on --slots 2` on the Mac mini after the go decision | 10.0-10.3 |

---

## 2. How it fits the pipeline

### 2.1 Words

- **Running job**: a job in an active phase (`spec`, `build`, `review`,
  `approve`, `pushed`; factory:140) whose lease is live (factory:679-690).
- **Queued job**: a job in an active phase with no live lease. `F reopen`
  makes one (factory:2144), and so does a lapsed lease.
- **Waiting job**: a job parked in phase `blocked` with a `waits_on` list.
  `blocked` already exists as a parked phase (factory:141) and nothing sets
  it today. A waiting job was parked before its build: it has no commit
  and no PR, and it holds no claim.
- **Slot**: the right to drive one running job on this Mac. One loop
  session uses one slot. Section 5.1 defines the cap.
- **Claim**: the files and classes a job holds (section 4.1).
- **Holder**: any unfinished job that holds a claim.
- **Second job**: a job that would run on this Mac while another job runs
  on it. Every new capacity rule applies to the second job only.

### 2.2 The model

Each slot is one Claude session in its own herdr pane. Each session runs
`/loop /swe-factory next` and drives one job at a time, as today
(SKILL:15-17). What is new:

```
/swe-factory next [--slot K]
  1.  F active [--slot K]      my job, or a queued job that passes admission
  2.  F budget                 unchanged
  2b. F slot [--slot K]        NEW, read-only: may a job wake, start or resume here now?
        wake id -> F wake <id>, then resume it at the spec
  3-6. candidates              unchanged
  7.  a resume id: F reopen    unchanged; then NEW: F claim <id> takes the lease
      a free id:   F init      mode on: admission replaces the one-job refusal
      spec, F decisions        unchanged
      F files <id>             NEW: check ## Files, then claim, or park the job as waiting
      F set phase=build        mode on: refuses without a current claim
      build, --check
      F commit                 NEW: records the real set; mode on: refuses an unlisted migration beside an unmerged one
      review, approve, F push  unchanged
```

The checks sit in the helper because the helper owns every deterministic
step (SKILL:29-33). Three helper paths enforce them:

| Check | Enforced in | Covers | On a hard overlap |
|---|---|---|---|
| Claim | `F files`; `F set phase=build` refuses without it, and so does every other move into `build`, `review`, `approve` or `pushed` by `F set` or `F reopen` (section 3.2) | a new job and a woken job, before the build | the job is parked as waiting |
| Admission (cap, disk, usage, overlap with running jobs) | the lease, when a session acquires one: `F init`, `F active`, `F claim`, `F wake` | every job that enters the running state | the job is not driven now; it stays queued |
| Commit | `F commit` | a migration that the claim does not hold | `COMMIT: REFUSED` |

`F slot` is advice. It tells the loop early what admission will say, so
the loop does not scan the backlog and write a spec for nothing.

### 2.3 What the gate buys in v1, and what it does not

v1 keeps two jobs from building on the same listed files and resources at
the same time, and it keeps two migrations apart until the first is
merged, because that case has no git conflict and breaks `develop` (P12).

v1 does **not** make a job wait for an open PR that changes the same plain
file, and it does not stop a late overlap. A git conflict depends on
whether the other change is in `develop`, not on whether the other job
still runs, so such a job gets a conflict rework when it merges second.
That is today's behaviour (review:125-134). v1 logs these overlaps, shadow
mode counts the reworks they cause, and D3 and D14 decide in v2.

Principle for every new rule: **the first job on a Mac is admitted as
today.** New capacity rules stop only the second job. Overlap rules stop
only a job that overlaps, and only while the holder runs or is queued
(for migrations, until it merges). Section 4.7 lists the bounds.

---

## 3. File sets: the prediction and the real set

### 3.1 New section in `spec.md`

The spec writer adds one section, after `## Acceptance criteria`
(spec-writer:38-73):

```markdown
## Files
Every file this job will change, create or delete. One per line, in
backticks, relative to the repo root. A folder (ending in `/`, at least
three segments deep) only for new files whose names are not known yet.
- `backend/src/api/threads/threads.py`
- `backend/tests/api/threads/` new test file
- `backend/openapi.json` generated
- `frontend/src/types/generated/api.d.ts` generated
```

New rules in the spec writer's `## Rules` (spec-writer:75-99):

- List what the job changes, not what it reads. Files to read stay in
  `## Context`.
- Include tests, docs, and the files a tool rewrites: `backend/openapi.json`
  and `frontend/src/types/generated/api.d.ts` when an endpoint, a parameter
  or a schema changes; `pnpm-lock.yaml` with any `package.json`; one path
  under `backend/alembic/versions/` when a model changes; the
  requirements files it changes, each by its full name
  (`backend/requirements.txt`), with a Python dependency; never a pattern;
  `frontend/quality-baseline.json` when lint warnings will change.
- No wildcards, and one path per line. A folder claim ends in `/` and is
  for new files only.
- When the job cannot be scoped to a list (a repo-wide rename), write the
  top folders. The job then runs alone.

The helper parses every line of the form ``- `<path>` <free text>``, at
the start of the line. Other lines are prose and are ignored, an indented
line too, also on the first line of the section. A list item at the line
start (`-`, `*`, `+`, `1.`) that is not of that form is a problem (GOO-867):
prose goes without a list marker.

Why a list in the spec and not a guess from the diff: the claim is needed
before the build, and the diff does not exist then. Today's specs already
name 92 % of the real files (median, P10); the section makes that explicit
and separates files to change from files to read.

### 3.2 The helper's static checks: `F files <job>`

`F files` runs right after `F decisions` exits 0 (SKILL:182-190) and before
`F set phase=build`. It never trusts the list as written.

**Mode `off`:** print `{"mode": "off"}`, exit 0. No file is read, no Linear
call is made, nothing is written.

**Mode `shadow`:** steps 1 to 6 run and store the claim; their problems and
what step 7 would do go to the log; the exit code is 0, except 3 when
another session holds the lease (appendix 3) and the store's 4 and 5 (a
busy lock exits 0 and skips the claim). Build step 5
fix round 1 (an owner point): a spec with a problem (a missing `## Files`
section among them) or a git error stores no claim, so the job is read by
its real set (rule U when it has none), as mode `on` would after parking
it; the `claim` row says `written: false`. Fix round 2: mode `off` never
exits here, so a busy `parallel.lock` in shadow skips the claim (exit 0,
the lease saved, a `lock-busy` row with `where: files-shadow` and a
`claim` row with `lock_busy`); it never exits 5.

**Mode `on`:**

1. **Parse.** No entry: exit 2.
2. **Normalize each entry.** Refuse (exit 2, with the list) an absolute
   path, a backslash or a drive letter (`C:`), a control character, `..`,
   a wildcard (`*`, `?`, `[`), white space, more than 200 characters, `:`,
   `#` or `,` in the file name (a line number, an anchor or a list), a
   byte that is not UTF-8 (`spec.md` is read with each such byte as
   U+FFFD), an invisible format character (Unicode `Cf`, such as U+200B
   or U+202E), or a home path. A home path is the privacy pattern
   `HOME_PATH` (factory:1346) anchored at the path's start
   (`REPO_HOME_PATH`): `Users/<x>` or `home/<x>/` at the repo root, or a
   dash-encoded `-Users-<x>-` anywhere. A repo folder such as
   `frontend/src/app/home/` or `backend/app/api/Users/` is not a home. An
   absolute or home path, a backslash or drive path, a control character,
   a bad byte and a format character are named by the entry's number
   only. A bad byte in prose outside an entry changes nothing, as for the
   other readers of `spec.md`: the prose is not read as paths. Compare paths without regard to case: the Mac's file
   system does not tell `A.py` from `a.py`.
3. **Check against the base.** A file entry must exist at `base_sha`
   (`git cat-file -e <base_sha>:<path>`), or its first two path segments
   must, as a folder (a two-segment entry: its first segment; a repo-root
   entry has no parent test). A folder entry passes by the same rule: it
   exists, or its first two segments do (appendix 6). Otherwise exit 2,
   `unknown path`. The base's object type decides what an entry is: an
   entry that names a folder there without the trailing `/` is read as
   that folder entry, and a folder entry that names a file as that file.
   A second path in backticks on an entry line is a problem (exit 2): only
   the first is read. A line suffix (`:NN`, `:NN-MM`, `:NN:CC` or `#LNN`)
   is dropped first. Then, in this order: a home path is a second path; a
   path the section lists anyway and an entry's own file name are free
   text; a token with `{`, `}`, `:`, `=`, `<` or `>` is free text; a token
   that starts with `/` or `@` (an API route, an absolute path, an import
   alias) is a second path only when it has a file extension of the
   helper's list; otherwise a token with such an extension or a name such
   as `Dockerfile`, `Makefile` or `CODEOWNERS`, or a relative token with
   a `/` that ends in `/` or whose first segment is a folder on the base,
   is a second path. So `/api/v1/threads/{id}`, `/api/{id}.json`,
   `application/json`, `@/store/chat-store` and `policy/v1` are free
   text, and `@/components/ui/button.tsx` and
   `backend/src/core/database.py:188:5` are second paths. When git itself cannot check the paths (no repo, an
   error, a base not on this Mac), `check_error` says so and the exit is
   5: that is not a problem of the spec.
4. **Too broad.** A folder entry with fewer than `PAR_PREFIX_MIN_DEPTH` (3)
   segments, or more than `PAR_MAX_PATHS` (40) entries: the claim is marked
   `exclusive`. The job is valid and runs alone.
5. **Expand.** Any `package.json` adds `pnpm-lock.yaml`, `pnpm-workspace.yaml`
   and `.npmrc`, the root files of `node-deps` (GOO-900).
   `backend/openapi.json` and `frontend/src/types/generated/api.d.ts` add
   each other (P8). Expansions are stored apart, as `implied`.
6. **Classify.** Compute the classes of section 4.2 and the UI flag
   (`ui_changed`, factory:1062-1064, also for folder entries; a folder
   entry's name-only classes are read from disk, see section 4.2).
7. **Relate, then claim or park.** Under `parallel.lock`, read every job
   from Linear once and compute the relation to every holder
   (section 4.3).
   - No hard relation: write the claim with `claimed_at` (one `save`),
     print it with the soft overlaps, exit 0.
   - A hard relation: park the job as waiting (section 4.6), print
     `{"wait": {"on": [...], "why": [...]}}`, exit 1. Build step 6: the
     JSON also carries `comment`, the waiting line of section 4.6 for the
     first hard relation, which the loop comments on the issue.

   Build step 6 (plan Q2): outside phase `spec`, `F files` never parks. A
   current claim (`claimed_at`, and `spec_sha` the hash of the section as
   it is now) prints `{"claim": "kept"}`, exit 0; without one it exits 2,
   `job is <phase>: F files runs in the spec stage`. In every phase the
   job's lease must be the caller's: a free, stale or other lease exits 3
   before anything is read (appendix 3).

   The lock is held for one Linear list and one save, about 5 seconds.
   On one Mac the lock puts two claims in order. Two Macs that claim in
   the same seconds are not put in order in v1 (section 6).

Exit 2 is handled like `F decisions` exit 2: run the spec writer once
more, then escalate DEFECT (SKILL:190).

`F set <id> phase=build` from `spec` refuses (exit 1, `job <id> has no
current claim: run F files <id>`) in mode `on` unless the job has a claim
with `claimed_at` whose `spec_sha` is the hash of the current `## Files`
section (appendix 8: a parked job keeps `files` without `claimed_at`). So a build cannot start without the check, and a `spec.md` edited
after the claim needs `F files` again.

The same claim gate holds on every way into `build`, `review`, `approve`
and `pushed` in mode `on` (fix round m56): `F set` from any phase and
`F reopen --to build|review|approve` refuse with the same message
without a current claim. A move out of `spec` and the reopen of an
escalation that stopped in `spec` pass only with a current claim, for
every caller, the owner included. Past the spec, two more pass without
a claim: the owner, whatever the job's round, and a job created before
the mode-on date that has built (round 1 or more; section 10.3: such a
job needs no claim). The owner is trusted: the owner may reopen a
parked job past the spec without a claim, also a job parked from
`spec` at round 0 (close-out round). For a session, the reopen of a job
parked from `spec` at round 0 passes only with a current claim. In mode
`on` a session changes `round` only in those four phases or with the
move into one (a `round=` that keeps the stored value passes), so a
parked job cannot be made to read as built. So for a session `spec` ->
`review` -> `build`, or a parked job sent on by `F set` and then
reopened, cannot reach the build without the check (final minors
round). A job created before the mode-on date that has built and is
moved back to `spec` by hand keeps its round: its direct move out of
`spec` needs a claim, but its park and reopen pass on the date, as
section 10.3 allows.

### 3.3 The real set

The real set is what the job branch changes against `develop`:

```
git diff --name-only --no-renames <merge-base of origin/develop and HEAD> HEAD
```

run in the job worktree, minus `PAR_IGNORE` (`frontend/next-env.d.ts`,
which `next dev` rewrites in every worktree, verifier:71). `--no-renames`
makes a rename count on both paths. The merge-base is taken fresh, not
from `base_sha` alone: after a conflict rework merged `develop` into the branch,
`F commit` runs before `F diffbase` (SKILL:297-321, :327-336), and the old
base would count every file of `develop` as the job's.

The merge-base is taken without a fetch, so this Mac's `origin/develop`
can be older than a `develop` commit that the branch merged elsewhere: a
conflict rework on the other Mac, or GitHub's Update branch, brought in
by `F reopen` or the worktree setup, which fetch only the job branch.
The same holds for a job adopted on this Mac (`F adopt`, the worktree
setup) that the other Mac made from a newer `develop`: it holds no
merge. So the job's `base_sha` (a `develop` commit: `F new` and
`F diffbase` write it after a `develop` fetch) stands in for
`origin/develop` when `origin/develop` is its ancestor, it is not
`origin/develop` itself, and it is an ancestor of `HEAD`; below,
`origin/develop` and the merge-base then mean `base_sha`. A `base_sha`
older than `origin/develop`, or not in the branch, changes nothing.
Then the base is the newest such `develop` commit: a non-first parent of
a merge in `merge-base..HEAD` that `origin/develop` is an ancestor of and
that is not `origin/develop` itself (`develop` only moves forward). A
merged commit that does not descend from `origin/develop` changes
nothing here. A merged commit that holds a commit of the job is the
job's own branch, not `develop`: the owner settled a diverged job branch
by hand with a merge of `origin/factory/<id>` (`git pull --no-rebase`),
after another Mac or Update branch moved it. The job's commits are the
first-parent line of `merge-base..HEAD`, when this Mac has
`origin/factory/<id>` also of `merge-base..origin/factory/<id>`, and
when this Mac has the commit `files.actual_head` (the head that the
job's last `F commit` recorded) also of `merge-base..files.actual_head`.
The last covers a merge with `develop` as its first parent: the job
branch merged into a `develop` checkout and pushed as the job branch.
Its first-parent line runs through `develop`, and the merged parent,
the job's head, holds the job's commits. Such a
commit is skipped, so its files stay the job's; a `develop` merge inside
it is still found. When two candidate commits are not in one line, the
base is not known before a fetch: `F commit` skips the record and logs
`record-error`, and the next `F commit` after a fetch records it. A
holder's branch set (appendix 7, source 2) reads the same base, and
keeps the merge-base when the base is not known (the safe side).

A job branch rebased onto a newer `develop` (GitHub's "Update with
rebase", or a rebase by hand that `F reopen` then takes with
`reset --keep`, factory `sync_worktree`) has no merge to read: until
this Mac fetches `develop`, the real set also counts `develop`'s commits
between `base_sha` (or `origin/develop`, whichever is newer) and the new
base, so the claim can grow (the safe side).

One shape is known to drop the job's files (the unsafe side): a merge
with `develop` as its first parent (above) when no `F commit` recorded a
head of the job before it, for example when every earlier commit was
made with plain `git commit`. The two parents are then alike in the
graph. The factory and GitHub's Update branch never make this merge.

In modes `shadow` and `on`, `F commit` records it after `git commit`
succeeded (factory:1658): `files.actual`, `files.actual_head` and
`files.drift` (real files that the claim did not cover), in one `save`.
The claim grows to cover the drift. **This step is best effort.** The
commit exists by then, so a failure here (Linear down, a concurrent
write) prints a warning to stderr and never changes the exit code: a
second `F commit` would answer `nothing to commit` (factory:1621-1622),
which the skill escalates in round 1 (SKILL:311-312). The next `F commit`
records the set; it is always computed fresh from git.

`F push`, `F reopen` and the edit hook are unchanged.

---

## 4. The overlap rule

### 4.1 A job's claim

| Job state | Its claim |
|---|---|
| Active with a held claim (`claimed_at`: after `F files`, also while still in `spec`) | the listed entries, the implied files and the real set so far, with their classes |
| In `spec` without a held claim (no `claimed_at`), or waiting | nothing. It is checked against the others when it claims. |
| Active, past `spec`, no claim (made before the mode was `on`, or by an older helper) | its real set: `files.actual` from Linear when it is there, else from git when the branch has commits on this Mac; otherwise unknown (rule U) |
| Parked with commits (`pr-open`, or `escalated` after a build) | its real set, with the classes of those files. A cut real set (40 stored paths or more: the stored list keeps 40) holds the classes `F commit` stored for the whole set, `files.actual_classes`, not those of its spec list. |
| Parked without commits; `merged`, `closed`, `abandoned` | nothing |

**Rule U (unknown).** An active job past the spec has an unknown set when
the checking Mac has none of these: a claim, `files.actual` in the job's
Linear document, or commits on a branch that this Mac holds. A job that
only the old helper drove, on the other Mac, is the usual case.

An unknown set is soft for claims (logged as `unknown`). While such a job
runs or is queued, no second job is admitted on any Mac (section 5.1). For
a job homed on another Mac, rule U ends `PAR_STALE_HOLDER_H` (6 h) after
its lease lapsed or its last write, whichever is later. A job homed on the
checking Mac needs no timer: `F active` hands it out before anything new,
and its first `F commit` records its set. Rule U never stops a first job.

### 4.2 What counts as overlap

Two jobs overlap when one of these holds:

1. **Same file.** The same path is in both claims, or a folder entry of one
   covers a path of the other.
2. **Same single-writer class.** Both claims hold a file of the same class
   in the first table below, even when the files differ.
3. **Same wide class.** Both claims hold a file of the same class in the
   second table.
4. **Two UI jobs.** Both change rendered frontend source (`UI_PATH`,
   factory:152-156), on the same Mac.
5. **Exclusive.** One of the claims is `exclusive`.

The same directory is **not** an overlap. On past jobs a directory rule
blocks 26 % of the pairs and a file rule 7.6 % (P7); the extra pairs touch
different files and merge cleanly.

**Single-writer classes.** Two correct branches merge into a broken or
unmergeable `develop`, and the fix is to regenerate, not to merge text.

| Class | Paths | Why |
|---|---|---|
| `alembic` | `backend/alembic/versions/**`, `backend/alembic/env.py`, `backend/alembic/script.py.mako`, `backend/alembic.ini` | Two new revisions are two heads. Git sees no conflict; CI's single-head check fails after the second merge (P12). |
| `supabase-migrations` | `supabase/migrations/**` | Ordered by file name; the same hazard. |
| `node-deps` | any `package.json`, `pnpm-lock.yaml`, `pnpm-workspace.yaml`, `.npmrc` | The lockfile is regenerated whole. |
| `py-deps` | `backend/requirements*.txt`, `pyproject.toml`, `tests/integration/requirements.txt` | Lock and CI recipe move together. |
| `api-contract` | `backend/openapi.json`, `frontend/src/types/generated/**` | Generated; 9 commits in 14 days (P11). |
| `ratchets` | `frontend/quality-baseline.json`, `backend/.bandit-baseline.json`, `backend/.coveragerc`, `backend/scripts/check_coverage_ratchet.py` | Counts and coverage floors that CI enforces; two edits that are each right give a wrong sum. |
| `visual-snapshots` | `frontend/e2e/visual/__snapshots__/**` | Binary files, regenerated whole. |

`alembic` and `supabase-migrations` are the **migration classes**.

**Wide classes.** A change here reaches far beyond its file.

| Class | Paths |
|---|---|
| `ci` | `.github/workflows/*.yml`, `.github/actions/**`, `.github/dependabot.yml`, `.github/CODEOWNERS`, `scripts/ci/**`, `frontend/.github/workflows/**` |
| `test-infra` | any `conftest.py`, any `pytest.ini`, `frontend/vitest.config.mts`, `frontend/vitest.workspace.mts`, `frontend/src/test/setup.ts`, `docs/engineering/feature-map.yaml`, `tests/e2e/qa/feature-map.mjs` |
| `entrypoints` | `backend/src/core/config.py`, `backend/src/main.py`, `frontend/next.config.js`, any `tsconfig*.json`, `frontend/eslint.config.mjs`, any `Makefile` |
| `deploy` | `deployment/**`, `infrastructure/**`, `backend/docker/Dockerfile*`, `frontend/Dockerfile*`, the `docker-compose*.yml` files at the root and under `config/docker-compose/` |

The exact patterns are helper constants (section 8.1). The owner changes
them by editing the helper; a session cannot.

**Folder entries.** A folder entry holds new files at any depth. It is in
every class whose path lies under it (`frontend/src/types/` holds
`frontend/src/types/generated/`). It is also a writer of each class that
names a file by its name alone, in any folder: `package.json`
(`node-deps`), `conftest.py` and `pytest.ini` (`test-infra`),
`tsconfig*.json` and `Makefile` (`entrypoints`). This holds when such a
file is inside the folder on disk: in the job's worktree, else in the repo
checkout, whichever has the folder first. `.git` and `node_modules` folders
are not looked into. A folder that is on neither disk (a new folder), is a
symlink, has a part that cannot be read, or holds more than
`PAR_FOLDER_SCAN_MAX` (5000) entries may hold each such file, so it is a
writer of all of these classes (GOO-878).

### 4.3 Against which jobs, and how strong

A relation is **hard** (the checking job may not go on) or **soft**
(recorded under `overlaps`, shown in `F show`, gates nothing). The job
that makes a claim, or that enters the running state, is the one that is
checked. The other job is never stopped.

| The holder is | Same file, same class, two UI jobs, exclusive | Both hold a migration class |
|---|---|---|
| running | hard | hard |
| queued, homed on the checking Mac | hard at the claim. Not checked at admission. | the same |
| queued, homed on another Mac | hard at the claim for `PAR_STALE_HOLDER_H` (6 h) after its lease lapsed or its last write; then soft | hard at the claim |
| parked with commits, with or without a PR | soft for a file or a single-writer class; no relation for a wide class, UI or exclusive | hard at the claim |
| unknown set (rule U) | soft, logged; nothing once rule U ends (homed on another Mac: `PAR_STALE_HOLDER_H` after its lease lapsed or its last write) | the same |

Reasons:

- **Queued jobs on this Mac are hard at the claim** because the dispatcher
  drives them before anything new (`F active` is step 1 of every pass), and
  a new job must not take their files in the minutes between. The rule is
  not applied at admission: there a job is checked against **running**
  holders only. Otherwise two queued jobs whose sets overlap would each be
  deferred because of the other, and neither would ever run. With the rule
  as it is, the first is handed out and the second is deferred until the
  first leaves the running state.
- A queued job on another Mac may never be driven again (that Mac may be
  asleep), so its claim lapses after 6 hours. This timer, which rule U and
  the count of running jobs use too, is the only one in v1.
- **Parked jobs are soft for plain files** (section 2.3). 17 of 34 jobs are
  escalated (P4), some for days; a hard rule would freeze their files.
- **A migration is hard against every unmerged job that holds one, in any
  state and with no time limit.** Starting the second one can never end
  well: it needs the first one's revision id, and a PR that is behind
  `develop` merges without a new CI run (merge:68-71). 5 commits in 14
  days touch migrations (P11), so the rule is rarely used. The owner
  releases a stuck wait from their terminal:
  `F set <waiting job> overlap_ok=<holder id>`. `F slot` and `F doctor`
  print a warning when two unmerged jobs both hold a migration (jobs made
  before the mode was `on`, or after a release).
- The other single-writer classes are soft against parked jobs. CI's drift
  checks and the conflict rework catch them, as today.

### 4.4 At which gates

| Gate | Command | Checked against | On a hard relation |
|---|---|---|---|
| Claim, before the build | `F files`, enforced by `F set phase=build` | the full table of 4.3 | the job is parked as waiting; exit 1 (section 4.6) |
| Admission | a lease acquisition: `F active`, `F claim` (`F init` and `F wake` acquire for a job that has no claim yet) | the job's claim against **running** holders only | the job is not handed out; it stays queued (section 5.1) |
| Commit | `F commit` | a migration path that the claim does not hold, against every other unmerged job that holds that class | `COMMIT: REFUSED` (section 4.5) |

`F reopen` has no check of its own. A parked job that comes back (the
owner's answer, a CI or review rework) is reopened as today and is queued.
Admission then decides when a session may drive it. So an escalated job A
that holds file X, reopened while job B builds on X, stays queued until B
leaves the running state. Nothing new is written, and the review loop
sees a normal reopen (exit 0).

`F push` gates nothing new; it keeps its merge-tree check against
`develop` (factory:1492-1495).

### 4.5 A late overlap

A late overlap is a file that the builder changed outside the spec's list
and that another running or queued job holds. `F commit` finds it when it
records the real set (section 3.3).

**It is not gated.** The commit exists, and holding the job would not
remove the conflict: the two changes meet when the second PR merges, and
the review loop sends that PR back as a conflict rework, as today
(review:125-134). In mode `on`, `F commit` prints two lines after the stat
(factory:1661-1662), for the reader of the log:

```
FILES: 9 changed, 2 outside the spec's Files
OVERLAP: <job id> (review) also holds backend/src/main.py
```

It records the overlap under `overlaps` and appends a `late` row to the
log, one per holder, with the commit's head. The exit code and the flow
are unchanged. A file outside the list that nobody holds is drift only.
Shadow mode counts late overlaps (section 10.2), and D14 decides in v2
whether they need a gate.

A class or the UI flag is late only when the claim did not hold it
before this commit (its stored classes, with those of the spec's list),
so a second drift file in the same class is not a new late overlap. A
commit whose real set makes the claim exclusive (over 40 paths, or a
home path) still records its drift and late overlaps first, against the
claim as it stood before the commit. Once the claim is exclusive it
covers everything: later commits record no drift.

**The one exception is a migration.** Two unmerged migrations break
`develop` with no git conflict (P12), so in mode `on` `F commit` refuses
to add one that the claim does not hold while another unmerged job holds
the same migration class (and the owner set no `overlap_ok`):

```
COMMIT: REFUSED
- <path> adds a migration that the spec's Files did not list, while <job id> (<phase or #pr>) holds an unmerged one. Remove it, or write STATUS: BLOCKED. After that job is merged: merge origin/develop and set down_revision to its head.
```

The check runs with the other refusals, before anything is committed, on
the paths this commit changes (for a merge of `develop`, only what the
merge adds over `develop`, as the other gates do, factory:1638-1641), and
it unstages on a refusal as they do. It reads the job list from Linear
only when such a path is present. The skill's existing rule applies: the
problems go to the builder once, and a second refusal, or a `BLOCKED`
build, escalates DEFECT (SKILL:308-310, :243-244). A migration that the
spec listed was checked at the claim and is never refused here.

### 4.6 Waiting and waking

**Parking.** Only `F files` parks a job as waiting (step 7 of
section 3.2), so a waiting job has a spec and nothing else: no build, no
commit, no PR. Parking is one `save`, under `parallel.lock`:

- phase `blocked` (`save` drops the lease of a parked job,
  factory:513-514);
- `waits_on`: one entry per hard relation, `{job, kind, paths}`, where
  `kind` is `file`, a class name, `ui` or `exclusive`;
- `waiting_since`;
- `files`: the checked lists, with no `claimed_at`. A waiting job holds
  nothing.

The loop comments on the Linear issue: `Factory: job <id> waits for
<GOO-n> (<phase or #pr>): both change <paths or class>.` The issue stays In
Progress, so the candidate scan skips it (SKILL:706), and `F claimable`
lists it as taken (factory:2510-2512). The review loop acts only on
`pr-open` jobs (P18) and leaves it alone.

Two jobs can never wait on each other. A waiting job holds nothing, so
nothing waits on it. A queued job that admission defers waits only for
running jobs. Every chain of waits therefore ends at a job that is driven,
or at an unmerged migration job that the owner or the merge loop settles.

**Waking.** `F slot` lists a waiting job homed on this Mac under `wake`
when it is not on hold, the relation check of section 4.3, run again on
its stored lists, finds no hard relation, and there is room to drive it
(section 5.1, steps 1 and 2). The holder then no longer runs or is queued,
or, for a migration, it is merged, closed or abandoned (for a holder with
a PR, `F slot` asks GitHub for the PR state, as `F gc` does,
factory:2419-2422). The oldest `waiting_since` comes first. The loop wakes
before it starts anything new.

**`F wake <job>`** sends a waiting job back to the spec and gives the
caller its lease:

1. Load the job. It must be `blocked` with `waits_on`, not on hold, and
   homed here. Otherwise exit 1, `job <id> is <phase>, not waiting`.
2. `git fetch origin develop`. A failure or a timeout exits 5.
3. In modes `shadow` and `on`: take `parallel.lock` and load the job
   again, with the check of step 1. `F slot` takes no lock, so two
   sessions can get the same `wake` id; the second one stops here with
   exit 1 and has changed nothing.
4. **Room.** Mode `on`: steps 1 and 2 of `admit`. Modes `off` and
   `shadow`: no other job homed here is active (today's one-job rule). No
   room: exit 3, `no room to drive <job> now: <reason>`; nothing changed.
5. **The worktree.** `ensure_worktree` (factory:2858-2910). When the
   branch has no commit of its own and `git status --porcelain` is empty,
   which is the normal case, `git merge --ff-only origin/develop` in the
   worktree, and `base_sha` becomes the new head. Otherwise the branch
   stays where it is and a `wake-no-ff` row goes to the log.
6. **One save:** phase `spec`, round 0, `waits_on` and `waiting_since`
   removed, the lease for this session, and the port repair that `reopen`
   does (factory:2138-2140). Print `{"id", "phase": "spec", "base_sha",
   "ff", "lease": "mine"}`, exit 0.

A save that fails (exit 4 or 5) leaves the job `blocked`. A fast-forward
that step 5 already made is harmless: the branch has no commit of its
own, and the next wake sets `base_sha`.

The skill then resumes the job at phase `spec` by its existing rule
(SKILL:618): the spec writer runs again, now on the new base, then
`F decisions`, then `F files`. `F files` is the gate; `F wake` makes no
relation check of its own. So there is no wake note and no new resume
rule. A migration job that waited builds on a tree that holds the merged
revision. The cost is one more spec run per wake.

In mode `on`, `F reopen` refuses a waiting job (exit 1, `job <id> waits:
only F wake sends it back`), and so does `F set` for any change of a
waiting job's phase by a session (the owner excepted; other keys still
set), so no session can move it past the claim. Without the fast-forward
of step 5, `base_sha` stays the develop commit it was.
The old helper can still reopen it with `--to spec` (section 9.4).

**The waiting cap.** Each waiting job cost a spec run. To bound this cost,
Factory pauses additional new starts when this Mac has four waiting jobs
at the default two slots, five at three slots or six at four slots. A first
job and eligible resumes can still run. Migration locks continue to apply.

### 4.7 Liveness: what can make the factory wait, and for how long

| What waits | On what | Bound |
|---|---|---|
| A first job on a Mac that overlaps nothing | nothing new | as today, plus the 10 GB disk floor (D10) |
| A job whose spec overlaps a running job | that job leaving the running state | that job's run |
| A job whose spec overlaps a queued job on this Mac | that job being driven and leaving the running state | `F active` hands it out before anything new, or as soon as admission lets it; then its run |
| A job whose spec overlaps a queued job on another Mac | that job being driven, or its claim lapsing | 6 h after the lease lapsed |
| A migration job | the other unmerged migration job: its merge or close | none; rare (P11); the owner releases it (`overlap_ok`); the review loop lists it as stale after 24 h |
| A reopened job whose claim overlaps a running job | that job leaving the running state | that job's run; it stays queued, and the slot is free for other work |
| A second job | the cap, the disk, the stricter usage limit, the waiting cap, rule U | until the first job ends; then it is a first job |
| A woken job that meets a new overlap at `F files` | the new holder | each wake is tried before any new job; stage 2 backs out when a job waits more than 3 times (section 10.3) |

Nothing in v1 waits for an owner decision except a migration, and a wait
never holds a slot: a waiting job is parked, and a deferred job is queued.

---

## 5. Admission and concurrency

### 5.1 The cap, and where it is enforced

| Constant | Value | Meaning |
|---|---|---|
| `PAR_SLOTS_MAX` | 4 | the largest value `F parallel on --slots` accepts |
| `PAR_GLOBAL_MAX` | 2 | default global limit for additional jobs, raised to the local slot count when larger |
| `PAR_MAX_WAITING` | 4 | base local waiting limit, plus one for each slot above two |

`--slots N` means: this Mac starts a **new** job only while fewer than N
jobs run on it. N defaults to 2. Use 0 on a Mac that should start
nothing new. A Mac may always drive one job it already has, so the cap on
running jobs is `max(slots, 1)`.

**Admission is checked only when a lease is acquired**, and in mode `on`
only four commands acquire one: `F init`, `F active`, `F claim` and
`F wake`. Each takes `parallel.lock`, loads its data inside the lock, runs
`admit`, writes the lease and saves, in that order, and then releases the
lock. So two acquisitions are admitted one after the other. Any other
mutating command that finds a `free` or `stale` lease (factory:679-690)
exits 3: `job <id> has no live lease: F claim <id> takes it when there is
room`. That is why the skill runs `F claim` after a reopen (section 5.7).

`admit` never runs when the lease state is `mine`: a session that
refreshes a lease it holds is never refused. So lowering the slots while
jobs run stops new acquisitions only, and nothing is stranded. The owner
at their own terminal holds no lease and is never refused by one
(factory:622-632), as today.

`admit(job)` reads every job once (one Linear list). A job homed on
another Mac counts as running while its lease is live or lapsed for less
than 6 hours: this Mac cannot see file activity there (factory:671-676).

1. **Slot.** `max(slots, 1)` other jobs already run on this Mac: no. For a
   new job (`F init`) also: `slots` is 0, or less than
   `PAR_MIN_FREE_GB[1]` is free: no.
2. **Second job.** When one other job runs on this Mac, all of these must
   hold:
   - with this job, at most `max(PAR_GLOBAL_MAX, slots)` jobs run on all Macs;
   - no active job, this one included, has an unknown set (rule U);
   - the disk floor for a second job (section 5.2);
   - the stricter usage rule (section 5.3);
   - for a new job, the local waiting count is below the limit in section 4.6.
3. **Overlap.** The job's claim, when it has one, has no hard relation to
   a **running** holder (section 4.3).

What a refusal looks like:

| Caller | On a refusal |
|---|---|
| `F init` | exit 1, `INIT: REFUSED <reason>`. Nothing is created. |
| `F active` | the job is not handed out. It is listed under `deferred` with the reason. `F active` tries the queued jobs in today's order, by lease rank and then by job id (factory:752-753). |
| `F claim`, `F wake` | exit 3, `no room to drive <job> now: <reason>`. Nothing changed. The skill's rule for exit 3 already fits: stop touching it (SKILL:101-104). |

`F init --parallel`: in modes `off` and `shadow` it works as today. In
mode `on` it has no effect and prints `--parallel has no effect while
parallel mode is on` to stderr: the cap applies to every Claude session,
also in a manual run. The owner's controls are `F parallel on --slots N`
and `F parallel off` (D21).

### 5.2 Disk

`admit` and `F slot` read the free space of the volume that holds
`~/.claude/factory` (`shutil.disk_usage`).

| Constant | Value | Applies to |
|---|---|---|
| `PAR_MIN_FREE_GB[1]` | 10 | a new first job (`F init`, mode `on` only). Not a resume or a wake: a job that exists has its folders already. |
| `PAR_MIN_FREE_GB[2]` | 20 | every second job: new, woken, resumed or dispatched |

One job needs, at worst, about 7 GB of real disk: a tree 0.3 GB,
`node_modules` 1 GB, `.next` 0.4 GB, a venv 1.6 GB with a cold uv cache,
and the verifier's two trees, about 3.5 GB (verifier:60-63, :81,
:815-819). Two jobs need 14 GB, and the verifier's own floor is 8 GB per
run (verifier:797). Today 44 GiB are free (P1). Parked jobs keep their
worktree and venv until the PR merges or closes (factory:2440-2449), so
two workers fill the disk twice as fast. v1 only reports it: `F slot` and
`F doctor` print the free space.

### 5.3 Usage budget

`F budget` stays as it is and gates every start (SKILL:655-665). `admit`
adds a stricter rule for a second job. It is inside the lease, so a
session cannot skip it by not calling `F slot`.

- The calling session's own reading must exist and be at most
  `USAGE_MAX_AGE` (30 min, factory:2551) old. For a first job, no reading
  means GO (factory:2563-2565). For a second job, no reading means no.
- Each window of `PAR_LIMITS_EXTRA` that is in the reading with a reset
  time in the future must be under its limit: `five_hour` 50 %,
  `seven_day` 70 % (the normal limits are 75 and 85, factory:2550). A
  reading with no such window means no. Build step 5 applied D9 as spike
  S3 found it: 0 of 96 samples had `five_hour`, so "both windows" was
  dropped (`PAR_USAGE_BOTH = False`; True restores the rule). The owner
  confirms this. Q5: the limit per window is the lower of
  `PAR_LIMITS_EXTRA` and the first-job limit in force, so
  `FACTORY_BUDGET_LIMITS` can lower the second-job limit but never raise
  it.

The numbers are a first guess. Shadow mode measures the burn per job
(section 10.2), and D9 sets them. `F budget` reads only the calling
session's reading (factory:2543-2546), so each loop session has its own
file (tap:4-5, :14).

### 5.3a Stale CI (design review D-d, build step 5)

This is separate from parallel mode. `ci-stale.mode` (`F ci-stale`, set by
the owner only) is `off`, `shadow` or `on`. Absent or malformed is `off`:
today's `F evidence` byte for byte, with no extra GitHub call.

- **The check.** It runs after every other check of `F evidence` passed.
  It takes the newest run of `.github/workflows/test-pipeline.yml` for the
  PR head whose event is `pull_request` and that was not cancelled. The run
  must identify this PR by its merge ref or by a single associated PR on
  the configured base branch. Conflicting PR metadata disqualifies the run.
  Without an identifiable run the verdict is `unknown`. GitHub
  built that run's merge ref at its `createdAt`, so the anchor is
  `createdAt` minus 120 s, not Release Gate's start. Each develop commit
  since the anchor counts, unless every file it changes is
  `infrastructure/helm/knowledge-graph-analytics/values-aws.yaml` (the
  gitops bump: a path-based exemption instead of `[skip ci]`). A commit
  that changes that file and any other file counts, as does one with no
  file list. The reads use the REST API, with no fetch. Each has a 20 s
  timeout, and the whole check has 60 s; past that the verdict is
  `unknown`.
- **A known limit.** The develop commits are listed with `since`, which
  GitHub applies to the committer date. A commit pushed with an older
  committer date than the anchor (a rebase, or a bot that keeps the
  dates) is not seen, and the PR can read fresh. A squash merge made on
  GitHub, which is how develop moves, has the merge time as its committer
  date.
- **Verdicts.** `fresh`: nothing counted and the run completed. `stale`:
  a commit counted, or more than 30 commits to read. `running`: nothing
  counted and the run is not completed. `unknown`: any GitHub failure, or
  no such run. Only `fresh` passes.
- **Shadow** logs one `would` row (`reason: stale-ci`) to
  `ci-stale-log.jsonl` and prints today's answer.
- **On** prints `EVIDENCE: NONE stale CI: ...; F ci-refresh <pr> re-tests
  it`, `EVIDENCE: NONE CI running: ...` or `EVIDENCE: NONE CI freshness
  unknown: ...`, exit 1.
- **`F ci-refresh <pr>`** (mode `on` only). For a `pr-open` job that is not
  on hold and has stale CI, it writes `ci_refresh = {tip, head, at, n,
  reopened: false, run}` first. Then it closes and reopens the PR in one
  process, so GitHub builds a new merge ref and the head (and its
  evidence) stays. It runs once per develop tip and for one PR at a time
  (another refresh under 1 h old refuses). The oldest approved PR goes
  first: a PR with a lower number whose newest check of the last hour
  held it for stale CI refuses a younger one. The state is read back
  after the write, and two sessions that refreshed at the same moment
  both back off. After 3 refreshes on one head it puts the job on hold.
  A close that did not take restores the state (exit 2). A close seen to
  take is saved (`closed: true`). A close whose result cannot be read
  (twice) exits 2 with the state kept and never reopens: the PR may be
  open. A failed reopen is retried 3 times, then exits 2 with the state
  kept; the next call, in any mode, reopens the PR.
- **Only a refresh that closed the PR counts** (fix round 2). "This tip
  was refreshed already", the cap of 3 and the hour of one-at-a-time count
  a refresh only when its close was seen (`closed`, or `reopened`). One
  that died before its close (a Linear failure after the write) or whose
  close was never read back blocks other PRs for 15 min only, and the
  next call on its own PR refreshes it again without raising `n`. Only
  stale CI is refreshed: running and unknown are refused, and an older
  PR held for running or unknown CI does not go first.
- **Wait for the margin.** While the newest counted develop commit is
  under 120 s + 60 s old, `F ci-refresh` prints `CI-REFRESH: WAIT ...`
  (exit 1) and writes nothing. A run created then could still count that
  commit, read stale when green, and the develop tip would be refreshed
  already: the PR would be held until develop moved again.
- **A closed PR with `reopened` false**, at any age: `unmerged()` reads it
  as open. When the PR's `closedAt` is no later than 15 min after
  `ci_refresh.at`, `F ci-refresh` closed it: `F gc --apply` reopens it and
  never closes the job (a dry run says it would). When the reopen fails,
  gc keeps the job and names the owner's reopen command. A later close
  was someone's own, and `F gc` closes the job as today. An unreadable
  `closedAt` keeps the job. When gc moves a job with a pending refresh to
  merged or closed, it marks the refresh `ended`, so no reader takes the
  PR as open any more.
- **The cancelled run in the loops.** The reopen cancels the run in
  progress; its Release Gate (`needs` every job, `if: always()`) then
  starts after the cancel and reads FAILURE. The review loop and the
  merge loop skip every `Test Pipeline` entry of `statusCheckRollup`
  whose `detailsUrl` names a run id at or below `ci_refresh.run`: by run
  id, never by time.
- **CI-skip tokens** (D-d, changes in order, bullet 3). `[skip ci]`, `[ci
  skip]`, `[no ci]`, `[skip actions]`, `[actions skip]` (any case) and a
  `skip-checks: true` line, in an `F commit` message or in `pr-body.md`
  (`scan_pr_body`): mode `on` refuses them (a head commit with one gets no
  `pull_request` run, so the PR reads `unknown` on every tick); shadow
  logs one `skip-token` row and passes; `off` reads nothing but the mode
  file. The merge loop reports a PR that reads unknown on 3 ticks in a
  row.
- `F stats` has a `ci_stale` block when the mode is not `off`.

### 5.4 Ports

Job ports are 4100 to 4699, three per job (factory:138). `allocate_port`
is unchanged. In mode `on` `F init` calls it under `parallel.lock`, so two
new jobs never pick at the same moment, and `F wake` repairs a clash as
`reopen` does (factory:2138-2140). `F reopen` in mode `on` makes that
repair and its save inside the same lock (fix round m56); a busy lock
exits 5 before anything is written. The verifier's port pick
(verifier:1074-1075) takes the same lock; when it stays busy past
`PAR_LOCK_WAIT`, `F verify-env` exits 5 (`lock busy; run again`) and
records nothing, never a fatal skip.

**Default ports of the repo's tools.** The repo's Playwright configs fall
back to port 3000 and reuse a server that already listens there (P19), so
two jobs that run Playwright without a base URL would test one server.
`BASE_URL` alone does not prevent it: the server that Playwright starts is
`next dev` on its default port 3000 (repo:frontend/playwright.config.ts:90-93,
repo:frontend/package.json:126). Three measures:

- the builder and the UI and UX reviewers run Playwright only as
  `PORT=<their port> BASE_URL=http://localhost:<their port>`, both
  variables together, and only after their own dev server answers on that
  port. They never start or use a server on 3000 or 8000 (section 8.5);
- the `tests/e2e` project, which is fixed to port 3000, is not run from a
  factory job, nor `tools/nous-playwright/playwright.config.ts`, which
  ignores `BASE_URL` and falls back to the production site
  (repo:tools/nous-playwright/playwright.config.ts:14);
- only one UI job runs per Mac (section 4.2).

Spike S5 and the soak run check that no job process listens on 3000 or
8000.

Nothing else is shared between jobs. Each job keeps its own venv at
`~/.claude/factory/venvs/<id>` (SKILL:230-234) and its own install in its
worktree. Stage 0 checks that two uv builds and two pnpm installs at the
same time are safe (S1).

### 5.5 Locks and shared files

Job state is per job and already safe: the Linear document has
compare-and-set (factory:509-535), and the hooks keep their state in the
job folder (P16). These files are shared between jobs:

| File | Hazard with two sessions | v1 change |
|---|---|---|
| `jobs/<id>/job.json`, written through the fixed temp name `job.tmp` (factory:408) | two helper calls for one job at once can mix the temp file. It exists today. | temp name with the process id, in every mode |
| `factory-targets.json`, written by every `all_jobs()` call through a fixed temp name (factory:554) | two sessions write it at once; `gh-guard` reads it | the same |
| the repo's `.git` (refs, `config`, the worktree list), written by the git calls of P20 | two writers at once can fail on a ref lock or a `config.lock`; a failed fetch exits 5 (factory:171-173), a failed `worktree add` exits 2 | `git.lock`, modes `shadow` and `on` |
| the count of running jobs, the claims, the ports | two sessions decide at the same moment | `parallel.lock`, modes `shadow` and `on` |
| `scan-cursor.txt`, `usage/<session>.json`, `canaries.jsonl`, `parallel-log.jsonl` (new, append only) | none, or harmless (last writer wins) | none |

Two new lock files under `~/.claude/factory/`, both `fcntl.flock` as
`factory-bisect` uses it (bisect:1229-1231). **Neither is taken in mode
`off`.** With the mode `off` one job runs at a time by today's refusal, so
the locks would guard nothing, and goal 3 allows no new exit. A call that
straddles a switch is safe: each mode's rules are complete without the
other's, and the rules of `off` are today's.

- **`parallel.lock`**: around each lease acquisition (section 5.1), the
  claim or the parking in `F files` (step 7), and `F wake` (steps 3 to 6).
  In `F init` it is held from the job list read to the rival read-back
  (factory:813-875); `F init` fetches before it takes the lock. It is
  re-entrant within one helper process (one module-level file descriptor
  and a depth counter). No v1 path takes it twice, but a `flock` taken
  twice by one process would block against itself for 120 s, and the
  counter rules that out.
- **`git.lock`**: taken around each single helper git call that writes
  refs or config: `fetch`, `push`, `worktree add`, `worktree remove`,
  `worktree prune`, `branch -D` and `branch --unset-upstream`, in the
  `git()` wrapper (factory:164-176) and around the two direct
  `subprocess` calls (factory:1740, :2444). Every helper process on the
  Mac shares it: the factory sessions, the review loop's `F reopen` and
  the watchdog's `F gc --apply`.

Both locks wait at most `PAR_LOCK_WAIT` (120 s) and then exit 5, `lock
busy; run again`, which every skill already handles as "run the same
command again" (SKILL:52-54). The order is always `parallel.lock`, then
`git.lock`.

**The holds are bounded.** In modes `shadow` and `on`, every helper git
call that talks to GitHub (`fetch`, `ls-remote`, `push`) gets a timeout of
`PAR_GIT_TIMEOUT` (60 s). On a timeout the helper kills the git process
and exits 5 with today's text, `git remote unreachable ...; run again
later`. A push that landed before its timeout is recorded by the next
`F push`, as today (factory:1734-1738). The network git runs in its own
process group, so the helper kills that group when it is interrupted
(Ctrl-C, or a SIGTERM it handles) before the exception goes on. A SIGKILL
of the helper, or a SIGTERM with the default action, still leaves the git
running with no timeout and no lock. That is safe: git fails on a ref lock
rather than corrupt a ref. Every Linear call has a timeout
already (20 s, factory:246). `F init` and `F wake` fetch before they take
`parallel.lock`, so the usual hold is local git work, one or two Linear
lists and one save: about 5 to 15 seconds.

Git writes outside the helper are not under `git.lock`: the builder's
fetch in a conflict rework, the review loop's fetch, the bisect (P20). Git
never corrupts a ref on such a collision; one of the two calls fails.
Spike S2 counts those failures. If there are any, the builder and
review-loop text gain one line: `A git fetch that fails on a lock: wait 5
seconds and run it once more.`

### 5.6 The orchestrator: one session per slot

One loop session per slot is today's model twice. The skill stays "one
invocation drives one job" (SKILL:15-17); leases, builder names
(`builder-<id>`, SKILL:219) and hook state are per job already; a crash
stops one job. One loop that drives several jobs would put two jobs in one
context and give both the fate of one session (v2).

- The watchdog `factory-up` gets a fourth loop, `{"name": "factory-2",
  "label": "factory-2", "prompt": "/loop /swe-factory next --slot 2"}`
  (up:31-35), started only while `parallel.mode` is `on` with 2 slots. The
  watchdog never kills anything (up:6-7). When the mode is switched off the
  second loop stays and idles: `F active --slot 2` and `F slot --slot 2`
  both answer "nothing for an extra slot", and it wakes every 1800 s.
- The watchdog reads the mode by running `F parallel` (20 s timeout), never
  the mode file itself, and only after herdr answers. A failed read (an exit
  other than 0, bad JSON, the timeout) counts as `off`. Outside `on` with 2
  or more slots it neither starts nor re-prompts `factory-2` and keeps no
  idle clock for it (a later switch to `on` starts the clock afresh); when
  the agent exists it logs `factory-2: parallel is <mode>; left alone`.
  With the mode absent or `off` and no `factory-2` agent, a run starts,
  prompts, writes and logs exactly what it did before this layer (build
  step 7; `--dry-run` adds one line with the decision).
- The MacBook Pro has no second loop in v1.

### 5.7 What `/swe-factory next` does

The autonomous steps keep the numbers they have in the skill
(SKILL:642-787). New text is in bold. The skill text is the same in every
mode. In mode `off` the new calls return at once, and every rule below
then gives today's behaviour ("A pass with the mode off", below).

- **Step 1.** `F active` **`[--slot K]`**. Exit 0: resume the printed job.
  Exit 3: this Mac runs its full number of jobs, each driven by another
  session; wake in 1800 s. Exit 1: nothing for this session to resume; go
  on. **In mode `on`, exit 1 also covers "other sessions drive jobs, and
  this Mac may run one more". The JSON lists those jobs under `running`,
  and queued jobs that did not pass admission under `deferred`, each with
  its reason.**
- **Step 2.** `F budget`, as today.
- **Step 2b (new). `F slot [--slot K]`.**
  - exit 1: print `Factory paused: <why>` and wake after `retry_s` (60 to
    3600 s).
  - exit 0 with a `wake` id: run `F wake <first id>`.
    - exit 0: comment `Factory job <id> resumed: <holder> is no longer in
      the way.` on the Linear issue and resume the job (it is in `spec`).
    - exit 3 (no room after all: the other loop was faster): stop the
      pass.
    - exit 1 or 2: run `F show <id>`. When the job is still `blocked`,
      the wake itself failed (a worktree to settle by hand, a git
      error): run `F set <id> hold="wake failed: <message>"`, send a
      push notification, and go on. `F slot` skips a job on hold, so
      the next pass does not meet the same failure first. When the job
      is no longer `blocked`, another session woke it: go on.
    - exit 5: go on; the next pass tries again.
    - exit 4 or 6: as in step 1.
  - exit 0 otherwise: go on. With `"new": false`, step 7 takes `resume`
    ids only; name `why` in the idle line.
- **Steps 3 to 6.** Candidates, windows, `F claimable`, the Linear-side
  check: unchanged.
- **Step 7, a `resume` id.** `F reopen <job> --note <folder>/answers.md`,
  unchanged, with today's exit rules (SKILL:754-770). **On exit 0, run
  `F claim <job>` at once. Then set the issue In Progress and comment, as
  today, whatever `F claim` answered: the job is reopened either way.**
  - **exit 0: continue at the new phase, as today.**
  - **exit 3: another session took the job, or (mode `on`) there is no
    room to drive it now. Stop the pass.**
  - **exit 4, 5 or 6: stop the pass (4 and 6 are reported as in
    step 1).**

  **After any exit but 0 the job is queued, and a later `F active` hands
  it out.**
- **Step 7, a `free` id.** `F init ... --linear GOO-n`. **Exit 1,
  whatever the text: start nothing, print `Factory paused: <message>`
  and stop the pass. Never add `--parallel`.** In mode `on` the text is
  `INIT: REFUSED <reason>`. In modes `off` and `shadow` it is today's
  `unfinished job(s) ...` (factory:816-819): a job became active on this
  Mac after step 1, and the next pass's `F active` resumes it. Exit 3, 4
  and 5: as today. Then the steps of `## Steps`, with one addition:
  - **After `F decisions` exits 0 (step 2b of `## Steps`): `F files <id>`.**
    - exit 0: `F set <id> phase=build round=1`, and build.
    - exit 1: the helper parked the job as waiting. Comment the waiting
      line (section 4.6) and stop the pass. The next wake-up starts
      another issue, as after a spec-stage question (SKILL:791-792).
    - exit 2: run the spec writer once more with the problems; a second
      exit 2 escalates DEFECT.
    - exit 5: run it again, at most twice; then stop the pass.

  `F commit` needs no new rule: its new lines are information, and the
  migration refusal is a `COMMIT: REFUSED` (SKILL:308-310).

Pacing is unchanged (SKILL:804-808). A job that was just parked as waiting
counts as "parked": wake in 60 s. A pass that `F init` exit 1 or `F claim`
exit 3 stopped also wakes in 60 s: a job is still active.

**A manual `/swe-factory resume <id>`** follows the same rule: after an
`F reopen` of a parked job, and before resuming a job that is already
active, the skill runs `F claim <id>` and drives the job only on exit 0.
The review loop's reopen is followed by no claim; its job is queued for
the dispatcher, as today.

**A pass with the mode off.** This is the check for goal 3. Each row is
one call the skill makes with the mode `off` or with no mode file.

| Where | Call | The helper answers | The skill then | Against today |
|---|---|---|---|---|
| step 1 | `F active` (the first loop passes no `--slot`) | as today | as today | the same |
| step 2b | `F slot` | `{"mode": "off", "go": true, "new": true, "resume": true}`, exit 0; no Linear call, no log line | goes on | a new call, with no effect (row c) |
| step 7, a `resume` id | `F reopen <job> --note <file>` | as today | runs `F claim` | the same |
| the same | `F claim <job>` | `{"id", "lease": "mine"}`, exit 0, as today's `F claim` | sets the issue In Progress, comments, and continues at the new phase; the pass ends with that job | the lease is taken one call earlier (row d) |
| step 7, a `free` id | `F init ... --linear GOO-n` | as today. Exit 1, `unfinished job(s) ...`, only when a job became active after step 1 | on exit 1 stops the pass; otherwise goes on | the same, plus the rule for exit 1 (row e) |
| `## Steps` 2b | `F files <id>` | `{"mode": "off"}`, exit 0; reads and writes nothing | `F set <id> phase=build round=1` | a new call, with no effect (row c) |
| `## Steps` 3 to 7 | `F commit`, `F set`, `F push`, ... | as today; `F commit` prints no `FILES:` or `OVERLAP:` line | as today | the same |
| a manual resume | `F reopen` when the job is parked, then `F claim` | as for a `resume` id | drives the job | row d |
| a manual `/swe-factory <request>` | `F init` | as today, with today's refusal | asks the user, and passes `--parallel` only on "second job" (SKILL:157-159) | the same |

With a leftover waiting job (goal 3, row g), `F slot` names it under
`wake` when no job is active, and `F wake <id>` sends it to `spec` with
the caller's lease, with no lock and no `admit`.

---

## 6. Two Macs

**What both Macs see.** Each job's claim is in its Linear document, so
both Macs compute the same relations (SKILL:34-37). A branch that was
never pushed exists only on its home Mac, which is why `F commit` writes
the real set into Linear. A claim holds repo-relative paths only, never a
home path or a port (state-design:69-71).

**v1: the MacBook Pro starts nothing new.** While the Mac mini runs with
two slots, the MacBook Pro is set to `F parallel on --slots 0`. With zero
slots a Mac starts no new job, also not by hand with `--parallel`; it
still resumes and reworks the jobs homed there, one at a time, through
the same gates. Lowering the slots strands none of its three active jobs
(P4): each session keeps its lease, and jobs with no live lease are
driven one after the other, also when two of them changed the same files
(section 4.3). Reasons for zero: the usage budget is one account, so the
global cap of 2 is already used by the Mac mini, and the cross-Mac paths
are the least tested (D11).

**What v1 does not do across Macs** (v2, with a slot on the MacBook Pro):

- **A Mac's mode is not visible to the other Mac.** The mode file is
  local. What protects the Mac mini is rule U and the count of running
  jobs: a job that the other Mac drives with the mode `off`, or with the
  old helper, writes no claim and no `files.actual`, so its set is
  unknown, and no second job runs beside it (for at most 6 hours after
  its last write). That is safe and loud. Install the same helper on both
  Macs before `shadow`; `F doctor` prints `PAR_VERSION`, and the owner
  compares the two.
- **Two claims in the same seconds on two Macs are not put in order.**
  `parallel.lock` is per Mac, and Linear has no conditional write
  (state-design:128-129). With zero slots the MacBook Pro claims only for
  the jobs it already has, so both Macs must run `F files` on overlapping
  lists within the same few seconds. The invariant check (section 9.2)
  reports such a pair, and the cost is today's conflict rework.
- **The kill switch does not reach the other Mac.** It is run on the Mac
  that has the two slots (section 9.1).

---

## 7. Interaction with the other layers

**Verifier (Layer 4, v1 in shadow).** Its worktrees, env folders, records
and process groups are per job and round (verifier:771-779, :928-929,
:1070-1081), its ports are disjoint from job ports (verifier:938), and its
sandbox blocks the other job's ports (verifier:984-989). Two notes for its
builders: the port pick takes `parallel.lock` (section 5.4), and the
one-time seeding of the tiktoken cache (verifier:933) must be an atomic
rename, because two `verify-prep` calls can now run at once. In shadow
mode the verifier skips when the budget says WAIT or the disk is under
8 GB (verifier:826-831, :1068-1069), and its time targets were set for one
job at a time (verifier:2087-2118). So the second slot opens only after
the verifier's shadow window is read (D15), and `F stats` splits every
verifier number into "alone" and "beside another job", from the log.

**Hooks (Layers 1 and 2).** Both hooks find the job from the worktree
path and keep state in the job folder (P16), so two builders do not mix.
Neither hook changes. The related-tests gate has one time budget of 870 s
(related-tests:66, :166); under the load of two jobs a run may time out,
which reads as exit 1 and can end in a DEFECT (SKILL:277-289). Stage 0
measures it (S5), and it is a stage 2 metric.

**Bisect.** `factory-bisect` runs one at a time on a Mac (bisect:70-71),
in its own worktree and venvs, and writes neither Linear nor GitHub. It
needs no change. A red run caused by two PRs that are each green is
blamed on the second one; the `overlaps` field of that job (`F show`)
names its partner.

**Review loop.** No rule changes. It still sends a conflicting factory PR
back with `F reopen --to build` (review:125-134), and that reopen is
today's: exit 0, the job queued. In mode `on` the dispatcher hands the
job to a session when admission passes. With two workers the loop sees
about twice the PRs; it reviews at most two per pass (review:398), which
is enough.

**Merge loop.** No rule changes, and no new merge order. Two PRs that
share a plain file behave as today: the merge loop holds a conflicting
factory PR (merge:63-68), the review loop sends it back, and the builder
merges `origin/develop` into the branch. A PR that is behind `develop`
still merges without a new CI run (merge:68-71), which is why migrations
are hard against every unmerged job.

---

## 8. Helper changes (exact)

Build in a copy, `bin/factory.next`, as the Linear migration and the
verifier do (state-design:281-283, verifier:922-923). The verifier changes
some of the same functions (`cmd_set`, `cmd_stats`, `cmd_doctor`, and it
splits `budget_state()` out of `cmd_budget`, verifier:1670-1707). Build
this layer on top of the verifier's helper, not beside it.

### 8.1 New constants and files

```python
PAR_VERSION    = 1                               # printed by `F doctor`; both Macs must show the same
PAR_MODE_FILE  = FACTORY / "parallel.mode"       # "off" | "shadow" | "on <slots> <YYYY-MM-DD>"; absent = off. Per Mac.
PAR_LOG        = FACTORY / "parallel-log.jsonl"  # one line per decision: slot, claim, drift, late, wait, wake, invariant
PAR_LOCK       = FACTORY / "parallel.lock"       # modes shadow and on
PAR_GIT_LOCK   = FACTORY / "git.lock"            # modes shadow and on
PAR_LOCK_WAIT  = 120                             # seconds; then exit 5
PAR_GIT_TIMEOUT = 60                             # seconds for fetch, ls-remote and push, modes shadow and on; then exit 5
PAR_SLOTS_MAX, PAR_GLOBAL_MAX, PAR_MAX_WAITING = 4, 2, 4
PAR_MAX_PATHS, PAR_PREFIX_MIN_DEPTH = 40, 3
PAR_MIN_FREE_GB = {1: 10, 2: 20}
PAR_LIMITS_EXTRA = {"five_hour": 50, "seven_day": 70}
PAR_STALE_HOLDER_H = 6                           # the only timer: a job homed on another Mac
PAR_IGNORE = ("frontend/next-env.d.ts",)
PAR_MIGRATIONS = ("alembic", "supabase-migrations")
PAR_SINGLE_WRITER = {
    "alembic": r"^backend/alembic/(versions/|env\.py$|script\.py\.mako$)|^backend/alembic\.ini$",
    "supabase-migrations": r"^supabase/migrations/",
    "node-deps": r"(^|/)package\.json$|^pnpm-lock\.yaml$|^pnpm-workspace\.yaml$|^\.npmrc$",
    "py-deps": r"^backend/requirements[^/]*\.txt$|^pyproject\.toml$|^tests/integration/requirements\.txt$",
    "api-contract": r"^backend/openapi\.json$|^frontend/src/types/generated/",
    "ratchets": r"^frontend/quality-baseline\.json$|^backend/\.bandit-baseline\.json$|^backend/\.coveragerc$"
                r"|^backend/scripts/check_coverage_ratchet\.py$",
    "visual-snapshots": r"^frontend/e2e/visual/__snapshots__/",
}
PAR_WIDE = {
    "ci": r"^\.github/workflows/[^/]+\.ya?ml$|^\.github/actions/|^\.github/dependabot\.yml$|^\.github/CODEOWNERS$"
          r"|^scripts/ci/|^frontend/\.github/workflows/",
    "test-infra": r"(^|/)conftest\.py$|(^|/)pytest\.ini$|^frontend/vitest\.(config|workspace)\.mts$"
                  r"|^frontend/src/test/setup\.ts$|^docs/engineering/feature-map\.yaml$|^tests/e2e/qa/feature-map\.mjs$",
    "entrypoints": r"^backend/src/core/config\.py$|^backend/src/main\.py$|^frontend/next\.config\.js$"
                   r"|(^|/)tsconfig[^/]*\.json$|^frontend/eslint\.config\.mjs$|(^|/)Makefile$",
    "deploy": r"^deployment/|^infrastructure/|^(backend/docker|frontend)/Dockerfile[^/]*$"
              r"|^(config/docker-compose/)?docker-compose[^/]*\.ya?ml$",
}
```

Paths are matched ignoring case (three patterns name `Makefile`,
`CODEOWNERS` and `Dockerfile`) and after `PAR_IGNORE` is removed. The
UI flag uses the existing `UI_PATH` and `UI_EXCLUDE` (factory:152-156).
These are the patterns `rule2.py` ran on the past jobs (P9), plus the two
`ci` patterns for `.github/actions/` and `.github/dependabot.yml`, which
do not change P9's numbers.

### 8.2 New commands

**`F parallel [off | shadow | on [--slots N]]`.** Without an argument it
prints `{"mode", "slots", "since", "host", "version"}`. With one it writes
`parallel.mode`, only for the owner at their terminal (`is_owner`,
factory:635-643), like `verify-mode` (verifier:1710-1722). `on` stores
today's date. `--slots` takes 0, 1 or 2; the default is 2. It makes no
Linear call. Until build step 6 (`PAR_ON_READY` false, design review D-c
R1) `on` is refused with exit 2 (`not in this build`), and a mode file
that says `on` (written by hand, or left by a later build after a
rollback) reads as `shadow`; `F doctor` warns about it.

**`F slot [--slot K]`.** Read-only advice: may this session wake, start or
resume a job now? It takes no lease and no lock. In modes `shadow` and
`on` it writes no job: its writes are rows of `parallel-log.jsonl` (one
`slot` row, an `invariant` row per overlapping running pair, and in
shadow an `error` row when the measurement fails), and the read of all
jobs refreshes `factory-targets.json` as every such read does. K defaults
to 1.

1. Mode `off`, K is 1: print `{"mode": "off", "go": true, "new": true,
   "resume": true}`, exit 0, with no Linear call and no log line. The one
   addition: when this Mac's job caches (`cached_jobs`, factory:561-568)
   show a waiting job homed here that is not on hold, and no active job
   homed here, the oldest is named under `wake`. K is 2 or more:
   `{"mode": "off", "go": false, "why": "parallel is off", "retry_s":
   1800}`, exit 1.
2. Mode `shadow`: answer as for `off`, then run steps 3 to 6 and append
   the result to the log as `would`.
3. Mode `on`: K above `max(slots, 1)`: exit 1, `no such slot`, `retry_s`
   1800. Read all jobs once.
4. `wake`: the waiting jobs homed here that are not on hold, have no hard
   relation left (section 4.6) and pass steps 1 and 2 of `admit` now,
   oldest first. A failed GitHub read of a holder's PR means "not merged
   yet".
5. `new`: true when `admit` would pass now for a new job. `resume`: true
   when steps 1 and 2 of `admit` would pass now for a job that exists.
   The two differ by the rules that only a new job meets: `slots` above
   0, the first-job disk floor and the waiting cap. `why` names the first
   rule that says no to `new`.
6. The invariant check (section 9.2). A violation sets `new` to false for
   a second job.
7. Print `{"mode", "slots", "go", "new", "resume", "why", "running",
   "waiting", "wake", "free_gb", "usage", "warnings", "retry_s",
   "wake_at"}`. `go` is true, and the exit code 0, when `wake` is not
   empty or `new` or `resume` is true. Otherwise exit 1. `retry_s` is the
   time to `wake_at` for a usage reason (clamped to 60..3600) and 1800 for
   every other reason.

**`F files <job>`.** Section 3.2.

**`F wake <job>`.** Section 4.6.

### 8.3 Changed functions and state

New shared fields, in the job's Linear document (state-design:36-53):

| Field | Written by | Meaning |
|---|---|---|
| `files` | `F files`, `F commit` | `{spec_sha, predicted, implied, actual, actual_head, single, wide, ui, exclusive, claimed_at, drift, actual_classes}`; at most 40 paths per list; `actual_classes` (`{single, wide, ui}` of the whole real set) on every `F commit` |
| `waits_on`, `waiting_since` | `F files`; removed by `F wake` | section 4.6 |
| `overlaps` | `F files`, `F commit` | soft relations and late overlaps, for people |
| `overlap_ok` | the owner | holder ids whose relation to this job is soft from now on |

Size: 40 paths of about 60 characters are 2.4 KB per list, about 6 KB for
a full `files` object. The target for a whole document is 16 KB
(state-design:278), and the verifier adds about 2 KB. `F files` and
`F commit` mark a claim `exclusive` and drop its lists when the document
would pass 14 KB. Stage 0 checks the real limit (S6).

| Function / constant | Today | Change |
|---|---|---|
| `HELPER_KEYS` | factory:1857-1858 | add `files`, `waits_on`, `waiting_since`, `overlaps` |
| `OWNER_KEYS` | factory:1861-1862 | add `overlap_ok` |
| `write_local`, `write_targets` | fixed temp names (factory:408, :554) | temp name with the process id, in every mode |
| the lock helper (new) | none | `parallel.lock` as a re-entrant context manager, and `git.lock`; both are no-ops in mode `off` (section 5.5) |
| `git` | runs git directly, with no timeout (factory:164-176) | modes `shadow` and `on`: `git.lock` for the writing calls, `PAR_GIT_TIMEOUT` for the network calls; a timeout of either exits 5. The direct calls at factory:1740 and :2444 get the same lock and timeout; nothing else in `cmd_push` and `cmd_gc` changes |
| `take_lease` | factory:693-713 | gains `acquire=False`. Mode `on` and lease state `free` or `stale`: with `acquire` false, exit 3 (`no live lease`); with `acquire` true (the caller ran `admit` under the lock it still holds), write the lease. State `mine`, and modes `off` and `shadow`: unchanged |
| `cmd_claim` | factory:716-722 | mode `on`, lease state `free` or `stale`: under the lock: load, `admit`, `take_lease(acquire=True)`, save; exit 3 on a refusal. Otherwise unchanged |
| `cmd_active` | hands out the first job by lease rank (factory:734-761) | accepts `--slot K`. Mode `off` or `shadow`: unchanged for K = 1; exit 1 with `{"idle": "parallel off"}` for K of 2 or more. Mode `on`: K above `max(slots, 1)`: exit 1, idle. Otherwise, under the lock: a job with lease `mine` first; else the first `free` or `stale` job that passes `admit`, with `take_lease(acquire=True)` and the save; else exit 3 when `max(slots, 1)` jobs run here, exit 1 otherwise, with `running` and `deferred` |
| `cmd_init` | refuses while another job is unfinished unless `--parallel` (factory:814-819) | mode `on`: the fetch moves before the lock; under the lock, that refusal is replaced by one `admit` for a new job, and the lease is written with `take_lease(data, acquire=True)`; `--parallel` has no effect. Mode `off` or `shadow`: unchanged |
| `cmd_set` | phase moves (factory:1949-1956) | mode `on`: `spec` to `build` needs a current claim |
| `cmd_commit` | factory:1572-1662 | mode `on`: the migration refusal, with the other refusals; the `FILES:` and `OVERLAP:` lines. Modes `shadow` and `on`: after the commit, the real set and the drift, best effort (section 3.3). Mode `shadow` prints nothing new. Mode `off`: unchanged |
| `cmd_reopen` | parked jobs only (factory:2071-2072) | mode `on` only: refuses a waiting job (section 4.6). Otherwise unchanged in every mode |
| `cmd_stats` | factory:2373-2396 | a `parallel` block: section 10.2's metrics, the invariant check |
| `cmd_doctor` | factory:2998-3010 | mode, slots, `PAR_VERSION`, free disk, waiting jobs, unmerged jobs that both hold a migration |
| `main`, the module docstring | factory:3013-3054, :11-88 | add `parallel`, `slot`, `files`, `wake`, and `active --slot` |

Unchanged: `save`, `allocate_port`, `cmd_claimable` (a waiting job shows
as taken), `sync_worktree`, `ensure_worktree`, both hooks.

Four new commands and fifteen touched functions. Nine of those change by
a line or two (the two temp names, the lock and timeout in `git` and
around the direct calls in `cmd_push` and `cmd_gc`, the guards in `set`
and `reopen`, `doctor`, the command table). The real changes are in
`take_lease`, `cmd_claim`, `cmd_active`, `cmd_init`, `cmd_commit` and
`cmd_stats`, and the new logic is in four new functions: the lock helper,
the `## Files` parser, `relation` and `admit`.

### 8.4 Exit codes, and why nothing loops

No new exit code (SKILL:49-58).

| Command | 0 | 1 | 2 | 3 | 5 |
|---|---|---|---|---|---|
| `parallel` | printed or set | not the owner | usage | | |
| `slot` | go; `wake`, `new` and `resume` say for what | no-go; `why`, `retry_s` or `wake_at` | usage | | |
| `files` | claimed, or (outside `spec`) the claim kept (mode `off`: always 0; `shadow`: 0 except 3, 4 and 5, a busy lock included in 0) | parked as waiting; `wait` says on what | the section is missing or malformed, or a path is unknown; outside `spec` without a current claim | the lease is not the caller's (mode `on` and `shadow`) | a lock was busy, a concurrent write, or git could not check the paths: run again |
| `wake` | woken: phase `spec`, lease `mine` | not waiting (another session woke it), on hold, or a worktree to settle by hand | usage, or a git failure | no room | the fetch failed, a lock was busy, or a concurrent write |
| `init` | job made | mode `on`: `INIT: REFUSED <reason>`. Modes `off` and `shadow`: today's `unfinished job(s) ...` | usage | one issue, one job, as today | as today, or a lock was busy |
| `active` (mode `on`) | a job, with its lease | nothing to resume here; `running` and `deferred` say why | | this Mac runs its full number of jobs | a lock was busy |
| `claim` (mode `on`) | the lease is taken | the job is not active, as today | | another session holds it, as today, or there is no room | as today, or a lock was busy |
| `set`, `reopen` (mode `on`) | as today | as today, or `job <id> has no current claim: run F files <id>` (a move into `build`, `review`, `approve` or `pushed`), or `job <id> waits: only F wake sends it back`, or (`set`, a session) a `round=` outside those four phases | as today | as today | as today, or (`reopen`) a lock was busy |
| `verify-env` (mode `on`) | as today | as today | as today | as today | as today, or `parallel.lock` was busy for the verifier's port pick |
| `commit` | committed; the `FILES:` and `OVERLAP:` lines are information | `COMMIT: REFUSED` (also for the migration), nothing to commit | usage | | as today |
| any other mutating command on a job with no live lease (mode `on`) | | | | `no live lease` | |

4 and 6 keep their meaning. `slot` never returns 3 or 5: it takes no lease
and no lock.

Section 5.7 gives the loop a rule for every exit in this table, and none
of them runs a command more than twice in a pass. Section 4.7 gives the
bound of every wait.

### 8.5 Text changes outside the helper

- **`factory-spec-writer.md`**: the `## Files` section and its rules
  (section 3.1).
- **`factory-builder.md`**: after "Make the simplest change"
  (builder:51-52): "When the spec has a `## Files` section, stay inside
  it. Change another file only when the spec cannot be met without it, and
  say why in build.md's Log. Never add a database migration that the
  section does not list: write STATUS: BLOCKED instead." And at the
  dev-server text (builder:176-179): "Run Playwright only as
  `PORT=<your port> BASE_URL=http://localhost:<your port>`, with both
  variables set, and only after your dev server answers on that port.
  Never start or use a server on port 3000 or 8000, and never run the
  `tests/e2e` Playwright project: it is fixed to port 3000. Never run
  `tools/nous-playwright/playwright.config.ts` either: it ignores
  `BASE_URL` and defaults to the production site." (The last sentence:
  final minors round, review par-s7-1 nit 5.)
- **`factory-reviewer-ui.md`, `factory-reviewer-ux.md`**: the same
  Playwright line, at their dev-server text (reviewer-ui:50-55,
  reviewer-ux:47-52).
- **`swe-factory/SKILL.md`** (section 5.7): the `--slot` input; step 1's
  mode-on reading of exit 1; the new step 2b; in step 7, `F claim` after
  the reopen and the rule for `F init` exit 1; in `## Steps` 2b,
  `F files`; in "Resuming a job", `F claim <id>` first in a manual
  resume, and one line in the table: "`blocked` with `waits_on`: only
  `F slot` names it, and `F wake` sends it back to `spec`"; step 1's note
  on `--parallel` gains "it has no effect while parallel mode is on".
  "What a session may `F set`" is unchanged.
- **`swe-review/SKILL.md`**: under "Stale", list waiting jobs older than
  24 h with their holder. Nothing else: `F reopen` behaves as today.
- **`factory-up`**: the fourth loop, conditional on the mode
  (section 5.6).
- **`nous-merge-loop/SKILL.md`, `factory-edit-check`,
  `factory-related-tests`, `gh-guard`, `linear-guard`**: no change.

---

## 9. Failure modes, the kill switch and rollback

### 9.1 The kill switch

`F parallel off`, from the owner's terminal, **on the Mac that has the
two slots** (the Mac mini in v1). It writes one local file and needs
nothing from Linear or from the other Mac. From the next helper call on:

- no second job starts: `F init` is back to its old refusal
  (factory:814-819), and `F active --slot 2` and `F slot --slot 2` say no;
- jobs that already run are not touched. Their leases stand and they
  finish. Admission was only ever checked when a lease was acquired, so
  there is nothing to undo;
- a queued job is handed out by today's `F active`, with no admission.
  That can be while the other session's job still runs; the pair is not
  checked, which is today's rule for two active jobs;
- waiting jobs are woken one at a time, whenever no job is active
  (`F slot`, then `F wake`), so the switch strands no job;
- `F files` answers `{"mode": "off"}`; `F commit` records, prints and
  refuses nothing new; `F set` and `F reopen` drop their guards; every
  command acquires a lease as today; no lock is taken;
- the second loop idles. Nobody has to kill a process.

The other Mac has its own mode file. With zero slots it starts nothing
new in any case.

### 9.2 The invariant check

At every `F slot` and `F stats` in mode `on`, the helper checks: no two
jobs that run right now have spec lists (`predicted` and `implied`, with
their classes, the UI flag and `exclusive`) that overlap by section 4.2,
unless the owner released the pair. The claim gate and admission make
such a pair impossible on one Mac, so a hit is a helper bug, a claim race
between two Macs, or a Mac that runs with the mode `off`. Drift is left
out on purpose: a late overlap is allowed (section 4.5) and has its own
log row.

On a violation the helper appends an `invariant` row to the log, and
`F slot` answers `"new": false` for a second job, with the two ids and
the path in `why`. The loop sends a push notification (`Factory: two
running jobs overlap: <reason>`). Running jobs go on. The check has no
state: when one of the two jobs leaves the running state, the next
`F slot` is clear again. Stage 2 requires zero such rows (section 10.3).

### 9.3 Failure modes

| Failure | What happens |
|---|---|
| A loop session dies in the middle of a job | Its lease lapses after 2 h without activity (factory:144-146). The job is then queued; `F active` in either session hands it out through `admit`. Until then its claim stays hard, so nothing takes its files. |
| Two sessions reopen or pick up the same job | A reopened job is queued. Exactly one `F claim` or `F active` gets its lease: in mode `on` the lock puts them in order, and in every mode the save has compare-and-set (factory:509-535). The loser gets exit 3 or 5 and stops. |
| Two sessions wake the same waiting job | `F slot` takes no lock, so both can get the id. `F wake` loads the job again under `parallel.lock`: the second session gets exit 1 and has changed nothing. |
| A wake fails every time (a worktree to settle by hand) | The loop sets a hold on the job and notifies. `F slot` skips it, so it is not tried first in every pass. The owner settles it and clears the hold. |
| Two queued jobs on one Mac overlap each other | Admission checks running holders only. `F active` hands out the first; the second is `deferred` until the first parks. |
| The owner lowers `--slots` while two jobs run | Both go on. No new lease is given until fewer than `max(slots, 1)` jobs run. |
| A helper bug in new code (exit 6) | The pass stops and reports it (SKILL:55-58). The owner runs `F parallel off`. |
| Linear is down | Exit 4; both loops pause, as today. No gate works from a stale copy. After a commit, the record of the real set is skipped with a warning (section 3.3). |
| GitHub is down or slow | `F slot` treats holders as not merged; waits go on. A fetch exits 5 after at most 60 s. |
| A lock is held too long | Every call inside has a timeout (section 5.5). Other calls exit 5 after 120 s and are run again. `flock` is released when the process dies. |
| The disk falls under the floor, or the usage limit is hit, while two jobs run | They go on, as today (SKILL:664-665). No second job is admitted, and no new first job under 10 GB. |
| The spec lists too little | The builder drifts. `F commit` records it; a held file is a late overlap (section 4.5), and an unlisted migration beside an unmerged one is refused. |
| The spec lists too much | The job waits more often, or runs alone. `F stats` reports the share of listed files never changed. |
| A waiting job's spec went stale | It cannot: the spec is written again at the wake, on the new base. |
| Two sessions scan the backlog at once | Both may pick the same issue. `F init` refuses the second one with exit 3 (factory:820-824), and that session takes the next id. Stage 2 counts it (D22). |
| A job process uses port 3000 | Section 5.4. Spike S5 and the soak run look for it. |

### 9.4 Rollback

Keep `bin/factory.pre-parallel`. The new state fields are additive, and
the old helper keeps keys it does not know when it saves a document. A
waiting job is in the phase `blocked`, which the old helper reopens with
`--to spec` (factory:2071-2072). Order: `F ci-stale off` on both Macs,
then check that no job has a `ci_refresh` with `reopened` false and no
`ended` (`F stats` `ci_stale`, or `F show` of each `pr-open` job): the old
helper's gc closes a job whose PR is CLOSED, and the old review skill reads
a cancelled run's Release Gate as a failure, so a pending refresh is
finished (`F gc --apply` reopens it) before the swap. Then `F parallel off`
on both Macs; let the loop wake every waiting job; remove the `factory-2`
loop from `factory-up`; swap the old helper and the old skill and agent
files back. Before `F ci-stale on` on one Mac, the other Mac runs a helper
that knows `ci_refresh` (its gc reopens a PR that F ci-refresh closed,
instead of closing the job).
The `## Files` section in a spec does no harm to the old flow.

---

## 10. Rollout

### Local attempt timing pilot

Enable the pilot on the job's home Mac after opting the repository into draft
recovery. The recovery code supplies persisted writer generations. On that Mac,
create the local key once using a private shell.

```sh
(umask 077; set -C; openssl rand 32 > "$HOME/.claude/factory/attempt-metrics.key")
```

`F --read-only stats` reports `attempt_metrics` by repository and local clock.
It pairs the first observed eligibility with a confirmed claim, the claim
with the first completed build for that writer, and each completed build
revision with the first confirmed CI observation for that revision. Eligibility
starts when a Factory command first observes it, and CI time includes the delay
until observation. Missing or out-of-order events count as incomplete.
CI on a revised head without a matching local build counts as unattributed.
For CircleCI, use `F --repo swe-factory ci-report PR --record-timing` from the
home Mac with artifact read access. GitHub Actions observations come from the
existing CI freshness check when enabled. Both record completed, fresh CI.

Keep the key and `attempt-metrics.jsonl` on that Mac. The log contains timestamps,
event names, repository profile keys and keyed identifiers. Export the aggregate
only. Keep the same key, hosts, repository selection and slot counts for the
baseline and the follow-up window. Stop collecting by moving the key out of the
Factory directory. The existing local report remains readable.

### 10.0 Preconditions and install

Preconditions, from verifier:2665-2666:

- The related-tests and edit hooks are live (Layers 1 and 2).
- `factory-bisect` is live and the review loop uses it (review:229-358),
  so a bad merge can be found.
- The verifier is installed and its shadow window has been read
  (verifier:2087-2118). Before that, this layer may run in `shadow`, which
  gates nothing, but not `on` (D15).

Install: build `bin/factory.next` in the order of "v1 scope"; run all
tests; install the helper, the watchdog and the text on both Macs in a
quiet window, with the mode `off`. `F doctor` on both must show the same
`PAR_VERSION`. The mode-off pass by hand (section 11.1) is run in this
window, before `shadow`.

### 10.1 Stage 0: spikes

Each one is small and read-only for the repo.

| Spike | Question | Pass |
|---|---|---|
| S1 | Two `uv` venv builds at once (warm and cold cache), and two `pnpm install --frozen-lockfile --prefer-offline` runs at once in two worktrees | both exit 0, three times; each venv imports pytest; each tree passes `pnpm exec tsc --version` |
| S2 | 20 rounds of two git writers at the same moment, in mixes: fetch with fetch, fetch with `push -u` to a scratch branch, fetch with `worktree add`, and a plain `git fetch origin develop` (as the builder runs it) beside each | count the failures without `git.lock`; zero between helper calls with it; the failure count of the plain fetch decides the retry line of section 5.5 |
| S3 | Does a loop session's `usage/<session>.json` stay under 30 min old while the session waits on long agent runs? How often does it lack `five_hour` (P14)? | at least 90 % of samples fresh and with both windows over one day; otherwise the rule "no fresh reading with both windows, no second job" must change (D9) |
| S4 | `factory-up` starts and re-prompts a second herdr agent; `F active` from two sessions; `F reopen` then `F claim` in one session while the other runs `F active` | both loops alive after a watchdog run; each gets its own job; exactly one session gets the reopened job |
| S5 | Two `factory-related-tests --check` runs at once on two existing job worktrees; one UI job with `next dev` and a browser beside one backend job; one Playwright call as `PORT=<port> BASE_URL=http://localhost:<port>` with **no** dev server up | wall time against the same runs alone; no timeout; RAM stays under 20 of 24 GiB (P2); `lsof -iTCP:3000 -iTCP:8000 -sTCP:LISTEN` shows no job process in any of the three runs |
| S6 | The helper calls of one real job, replayed twice at once against a test issue; a job document with two lists of 40 paths | no Linear rate-limit answer; the request count per hour; Linear stores and returns the document; its size |

### 10.2 Stage 1: shadow

`F parallel shadow` on both Macs. One job runs at a time, exactly as
today. Nothing is gated: no job waits, no command refuses, and a
malformed section does not stop the spec stage. In addition:

- the spec writer writes `## Files`; `F files` parses, checks and stores
  the claim, and logs what it would have decided against every unfinished
  holder, and against the job that ran just before on this Mac **as if
  that job were still running**;
- `F commit` records the real set and the drift, and logs every late
  overlap and every migration refusal it would have made;
- the helper logs a slot sample at every `F files` and `F commit`: would
  a second job have been admitted beside this one (step 2 of `admit`,
  with the calling session's usage reading)?
- `F stats` builds the ground truth for every two unfinished jobs whose
  branches are on this Mac. Their heads were cut from different `develop`
  commits, so the measure is taken against the current `develop` tip:
  1. `git merge-tree --write-tree origin/develop <head A>` and the same
     for `<head B>` must **both** be clean. Otherwise the pair is
     skipped: one member conflicts with `develop` on its own.
  2. `git commit-tree` A's merged tree with parent `origin/develop`,
     giving commit M.
  3. `git merge-tree --write-tree M <head B>`. A conflict here comes from
     A's change, and only it counts as a conflict of the pair. The pair
     is measured in both orders, and counts once.

  A pair is **allowed** when the two spec lists have no hard relation as
  two running jobs. A **missed conflict** is an allowed pair that
  conflicts: the prediction missed a file that both changed, which is
  the case that v1 does not gate. No Alembic run is needed: two jobs
  that both hold a migration class are never an allowed pair. At most
  200 pairs are measured: the pairs of two jobs with a spec list first
  (only they can be allowed), newest first, then the rest, newest first.
  The pairs past the cap are counted as skipped.

Run it until **15 jobs** have a claim, or for **14 days**, whichever comes
first.

| Metric | Source | Go for N = 2 |
|---|---|---|
| The section parses | `F stats`: problems per spec | at least 90 % clean on the first spec |
| Recall of the prediction | share of the final real set that the spec lists covered (implied files included); final: a job whose PR opened, or that is merged or closed | median at least 0.9; at most 2 of 15 jobs under 0.6 (today's specs: median 0.92, P10) |
| Over-claim | listed files never changed, per job | reported; median at most 50 % (today 2.4 times, P10) |
| Missed conflicts | allowed pairs that conflict by the measure above | at most 2, each read by hand; the class lists or the spec-writer rules are fixed for each |
| Late overlaps | commits whose drift hit a file that a running or queued job would hold (`late.commits`: one commit that hits two holders counts once) | at most 2 in 15 jobs |
| Would-wait rate | jobs with a hard relation at `F files`, against the job before as if it ran | at most 25 % (history: 17 % of pairs, P9) |
| Conflicts with open PRs | pairs with a soft file overlap against an open PR, and how many ended in a conflict rework (review:127-130) | reported; it decides D3 for v2, not the go |
| Slot-2 yield | share of slot samples in which a second job would have been admitted | at least 50 %; under that, a second worker buys little |
| Usage per job | the readings in the log, last minus first per job, median and p90 | reported; the owner sets `PAR_LIMITS_EXTRA` from it (D9) |
| Reading freshness | share of slot samples with a fresh own reading that has both windows | at least 90 % |
| Disk | lowest free space in the slot samples of the last 7 days | at least 20 GB |
| Hygiene | exit 6 from new code; exit 5 from a lock; existing tests | zero; reported; all pass |

### 10.3 Stage 2: two slots on the Mac mini

When the targets hold and the owner decides: `F parallel on --slots 2` on
the Mac mini, `F parallel on --slots 0` on the MacBook Pro. `factory-up`
starts the second loop at its next run.

- Jobs created before that date that have built (round 1 or more) need
  no claim; one that never left the spec claims as a new job does
  (section 3.2). A job that is active at the switch falls under rule U
  until its set is known (section 4.1).
- **Hard stops, from the first day:** an `invariant` row; two unmerged
  jobs that both hold a migration without an owner release; free disk
  under 10 GB. Any one: `F parallel shadow` and read it.
- **Verdict** after at least **10 jobs that ran beside another job and 10
  that ran alone**, in the same window, and not before 14 days. Before
  that only the hard stops apply; a single event must not decide.
- **The window.** `F stats` gives the stage-2 values under `since_on`:
  the log rows with mode `on` at or after the `on` date, and from them
  the jobs beside and alone, their DEFECTs and cross-model skips, and
  the conflict reworks of the jobs in the window (reopens at or after
  the date, per job of the window with a PR). The groups beside and
  alone have the same number of jobs, the newest of each by their last
  log row; `pool` gives each group's full size. A cross-model skip of a
  round that a re-spec archived counts too.

| Metric | Source | Keep N = 2 when |
|---|---|---|
| Invariant rows | the log | 0 |
| Conflict reworks | reopens whose note starts `Merge conflict with develop` (review:127-130), per opened PR | at most the shadow value plus 10 points |
| Late overlaps | `late` rows per job | reported; with the conflict reworks it decides D14 |
| DEFECT escalations; related-tests timeouts; cross-model skips (factory:1280-1289); exit 5 from helper calls | `F stats`, counts for jobs beside another against the same number of jobs alone | each count at most `max(1.5 x the alone count, the alone count + 2)` |
| Verifier shadow numbers, alone against beside | `F stats` | p90 times inside the verifier's limits (verifier:780-798) |
| Throughput | draft PRs opened per hour in which the loop had budget and at least one eligible issue | at least 1.3 times the shadow value |
| Usage | hours per day in `Factory paused` for the budget; the owner's own sessions | at most the shadow value plus 25 %; the owner agrees |
| Disk | lowest free space in the window (`since_on.slot.min_free_gb`) | at least 12 GB |
| Jobs that waited | share of jobs parked as waiting at least once; and wait time per job (every wait of the job summed, a wait with no wake yet up to now), migration waits apart | at most 25 %; p90 at most 8 h |
| Repeated waits | jobs parked as waiting more than 3 times | 0 |
| Passes idled by waits | share of passes that ended with `files` exit 1, or with `"new": false` because of the waiting cap | at most 15 % of passes |
| Duplicate picks | `init` exit 3 for an issue the other loop took | reported; above 1 in 10 new jobs, add the admission turn (D22) |

Back out with `F parallel shadow` or `off` (section 9.1).

---

## 11. Tests and acceptance criteria

### 11.1 Helper tests

Add to `tests/test_factory.py`, with the existing helpers: `FakeLinear`
(tests:30), the `jobs` fixture (tests:95), `make_job` (tests:116),
`as_owner` (tests:134), `sh` (tests:527), `git_repo` (tests:1469), and the
two-host pattern with `FACTORY_HOST` (tests:723). Unless a row names a
mode, the test runs in mode `on`.

| # | Test | It checks |
|---|---|---|
| 1 | `test_parallel_mode_absent_is_off_and_every_command_is_unchanged` | With the file absent and with `off`: the output, exit code and Linear writes of `init`, `active`, `claim`, `set`, `commit`, `push`, `reopen` and `claimable` equal the recorded output of today's helper; no lock file is opened and git runs with no timeout. `files` exits 0 with `{"mode": "off"}` on a spec with no `## Files`, a malformed one and a good one, reads no file and writes nothing. `slot` exits 0 with `{"mode": "off", "go": true, "new": true, "resume": true}`, makes no Linear call and appends no log line; `slot --slot 2` exits 1 with `retry_s` 1800. |
| 2 | `test_parallel_mode_is_set_only_by_the_owner` | A session is refused; the command makes no Linear call. |
| 3 | `test_shadow_gates_nothing` | `files` exits 0 on a malformed section and on a hard relation; `set phase=build` needs no claim; `commit` refuses and prints nothing new; `init` keeps today's refusal; `set` on a job with a free lease takes it, as today; the log has the `would` rows. |
| 4 | `test_mode_off_resume_and_start_flow_is_todays` | With the file absent, with `off` and with `shadow`, the helper calls of a pass in the skill's order. `slot` answers go; `reopen <escalated job> --note f` gives today's output and an empty lease; `claim` exits 0 with `"lease": "mine"`, and a second session's `claim` or `active` exits 3. `init` for another issue while that job is active exits 1 with today's `unfinished job(s)` text and creates nothing; with `--parallel` it works as today. A leftover waiting job: `slot` names it under `wake` only when no job is active; `wake` sends it to `spec` with the caller's lease, and exits 3 while another job is active. |
| 5 | `test_files_section_parses_entries_and_ignores_prose` | |
| 6 | `test_files_problems` | Parametrized: empty, absolute path, `..`, wildcard, home path, unknown path. Exit 2. |
| 7 | `test_broad_folder_or_too_many_entries_is_exclusive` | |
| 8 | `test_expansion_adds_the_lockfile_and_the_contract_pair` | |
| 9 | `test_classes_match_the_tables` | One path per class of section 8.1, and near misses: an `evals/` Dockerfile, a `docs/` YAML file, `.github/ISSUE_TEMPLATE/bug_report.md`. |
| 10 | `test_set_phase_build_needs_a_current_claim` | Also: a changed section needs `files` again. |
| 11 | `test_relation_table` | Parametrized over every cell of section 4.3. |
| 12 | `test_same_directory_is_not_an_overlap` | |
| 13 | `test_folder_entry_covers_a_file_and_case_is_ignored` | |
| 14 | `test_migration_is_hard_against_every_unmerged_holder` | Running, queued, `pr-open`, escalated with commits. `api-contract` against a parked job is soft. |
| 15 | `test_plain_file_against_an_open_pr_is_soft_and_recorded` | |
| 16 | `test_overlap_ok_from_the_owner_makes_it_soft` | A session is refused. |
| 17 | `test_queued_job_here_is_hard_at_the_claim_and_one_on_another_host_goes_soft_after_6h` | |
| 18 | `test_unknown_set_is_soft_for_claims_and_stops_a_second_job` | For a job homed on another host the stop ends 6 h after its lease lapsed or its last write; `files.actual` in its document makes its set known. |
| 19 | `test_commit_records_the_real_set_without_renames_and_without_ignored` | Modes `shadow` and `on`. |
| 20 | `test_real_set_after_a_develop_merge_holds_only_the_jobs_files` | |
| 21 | `test_late_overlap_is_recorded_printed_and_not_gated` | Exit 0, the job stays active, `set phase=review` works, the log has a `late` row. |
| 22 | `test_commit_refuses_an_unlisted_migration_beside_an_unmerged_one` | Nothing is committed and nothing stays staged. It passes with `overlap_ok`, when the claim lists the migration, and when the only migration paths come from a merge of `develop`. |
| 23 | `test_drift_onto_a_free_file_extends_the_claim` | |
| 24 | `test_a_failed_record_after_the_commit_keeps_exit_0` | Linear down after `git commit`: a warning, exit 0, and the next commit records the set. |
| 25 | `test_files_with_a_hard_relation_parks_as_blocked_and_frees_the_lease` | The waiting job is no holder for a third job. |
| 26 | `test_slot_lists_wake_when_the_holder_stopped_running_or_merged` | Oldest first; a failed GitHub read keeps a migration wait; a job on hold is skipped. |
| 27 | `test_wake_fast_forwards_and_returns_to_spec` | Phase `spec`, round 0, `base_sha` at `origin/develop`, lease `mine`, no `waits_on`. |
| 28 | `test_wake_with_a_dirty_worktree_skips_the_fast_forward` | The job still wakes; the log has `wake-no-ff`. |
| 29 | `test_two_sessions_wake_one_job` | The second exits 1 and changed nothing. |
| 30 | `test_wake_without_room_exits_3_and_changes_nothing` | |
| 31 | `test_reopen_refuses_a_waiting_job_in_mode_on` | The old helper reopens it with `--to spec`. |
| 32 | `test_admit_runs_only_when_a_lease_is_acquired` | With 2 running jobs, lower the slots to 0: `commit`, `set`, `xreview` and `push` of both still exit 0; a third session's `claim` exits 3. |
| 33 | `test_only_four_commands_acquire_a_lease_in_mode_on` | `set` on a job with a free lease exits 3. After `reopen` and `claim` by session A, session B's `active` never prints that job. Of two `claim` calls exactly one exits 0. |
| 34 | `test_reopened_job_that_overlaps_a_running_job_stays_queued` | Escalated A holds X; B claims X and runs; `reopen A` exits 0 as today; `claim A` exits 3; `active` lists A under `deferred`; after B parks, `active` hands A out. The same for a `pr-open` job reopened `--to build`. |
| 35 | `test_active_hands_a_queued_job_only_when_admit_passes` | It exits 1 when a slot is free and 3 when none is. |
| 36 | `test_second_job_needs_disk_fresh_usage_both_windows_and_strict_limits` | In `init`, `wake`, `claim` and `active`; a first job needs none of them. |
| 37 | `test_global_cap_and_waiting_cap_stop_only_a_second_job` | |
| 38 | `test_slots_0_starts_nothing_new_and_still_resumes_one_job` | |
| 39 | `test_temp_files_carry_the_process_id` | `job.json` and `factory-targets.json`, in every mode. |
| 40 | `test_init_parallel_flag` | It bypasses the refusal in mode `off` and has no effect in mode `on`. |
| 41 | `test_two_overlapping_queued_jobs_are_driven_in_turn` | `active` hands out the first and lists the second under `deferred`; after the first is parked it hands out the second. No `invariant` row. |
| 42 | `test_locks_and_git_timeout` | `PAR_LOCK_WAIT` set to 2 s. `init` (which takes the lock and calls `allocate_port` inside it) exits 0 and ran `admit` once. While another process holds `parallel.lock`, `init`, `claim`, `files` and `wake` exit 5. The writing git calls take `git.lock`. A fetch that hangs exits 5 after `PAR_GIT_TIMEOUT`. |
| 43 | `test_parallel_off_wakes_waiting_jobs_and_drops_every_gate` | |
| 44 | `test_slot_reports_wake_new_and_resume` | `resume` is true and `new` false with `--slots 0`, under the first-job disk floor and at the waiting cap; exit 1 only when there is no `wake`, no `new` and no `resume`. |
| 45 | `test_invariant_violation_is_logged_and_stops_a_second_job` | It clears when one job parks; a late overlap makes no row. |
| 46 | `test_stats_reports_recall_drift_waits_and_the_pair_truth` | A pair is skipped when A conflicts with `develop` alone, and when only B does. |
| 47 | `test_no_absolute_path_reaches_the_shared_document` | |

One mode-off pass by hand, at the install and before `shadow` (goal 3,
rows b to e, which are skill and agent text): with the mode file absent,
on test issues, a manual `/swe-factory resume` of an escalated job, one
autonomous pass that picks a `resume` id, and one that picks a `free` id
through to a draft PR. Each must match the table "A pass with the mode
off" (section 5.7): one job is active at any time, and the only helper
calls today's flow lacks are `F slot`, `F files` and `F claim`.

One soak run by hand before stage 2: two real loop sessions on two test
issues that do not overlap, and on two that do; the port check of S5 runs
during both.

### 11.2 Acceptance criteria

1. With the mode `off` or absent, a job is started, resumed, driven,
   built, reviewed and pushed exactly as today, in a manual run and in
   the autonomous loop. Every existing test passes, no lock is taken, and
   nothing differs but the rows of goal 3's table (tests 1, 4, 39, 43 and
   the mode-off pass by hand).
2. In `shadow`, no job waits and no command refuses for a parallel reason.
   Each job ends with a claim, a real set and log rows.
3. In mode `on` with 2 slots, two issues with no common file run at the
   same time in two sessions and both reach a draft PR.
4. In mode `on`, two jobs whose specs name the same file never build at
   the same time: the second one is parked at `F files`, and when the
   first one left the running state it is woken, its spec is written
   again on the new base, and it claims.
5. A second migration job is parked while any unmerged job holds a
   migration, with no time limit, and builds on a base that holds the
   first revision. A commit that adds an unlisted migration beside an
   unmerged one is refused.
6. A late overlap is recorded, printed and logged, and the job goes on.
7. A parked job that comes back is not driven while a running job holds
   its files: `F reopen` exits 0 as today, the job stays queued, and it
   is driven when the other job left the running state.
8. One job has one driver: in mode `on` only `F init`, `F active`,
   `F claim` and `F wake` acquire a lease, one at a time, and of two
   sessions that wake the same waiting job the second changes nothing.
9. A third session gets exit 3. A second job is refused under 20 GB free,
   without a fresh usage reading with both windows, or above the strict
   limits, at `F init`, `F wake`, `F claim` and `F active`. A first job
   is never refused for those reasons.
10. Lowering the slots, and `F parallel off`, strand nothing: running jobs
    finish, waiting jobs wake, queued jobs are driven, and no process is
    killed.
11. Two running jobs whose spec lists overlap are logged as an invariant
    row, and no second job starts while they both run.
12. No home path, port or new text reaches GitHub or the shared document.
13. An unattended loop meets every new exit with a rule from section 5.7.
14. The cost is visible: `F stats` reports the usage per job, the waits,
    the recall, the late overlaps and the conflict reworks, alone and
    beside another job.

---

## 12. Risks and decisions

### Risks

| # | Risk | Mitigation |
|---|---|---|
| R1 | The prediction misses a file. Today's specs miss 8 % of the real files in the median job (P10), and v1 does not gate a late overlap. | The cost is a conflict rework, as today. Shadow mode measures recall, late overlaps and missed conflicts before anything is switched on. |
| R2 | A conflict with no common file. | The classes cover the known cases (P12). The rest is found after the merge by CI and the bisect, as today. |
| R3 | The usage budget: two workers halve the time to the limit, and the owner's own sessions share it. | The strict limit and the fresh-reading rule for the second job, inside the lease; the global cap. Spike S3 checks that the fresh-reading rule does not keep the second slot shut. |
| R4 | Disk: it has been full before, and parked jobs keep their folders. | The two floors; `F slot` and `F doctor` print the free space. Trimming is D18. |
| R5 | The gate is too strict and the factory idles. | The first job on a Mac is admitted as today; a wait never holds a slot; the waiting cap stops only a second job; the stage 2 limits on waits. |
| R6 | Helper complexity, next to a verifier that is still being built: four commands, fifteen touched functions, 47 tests. | Build on the verifier's helper; every gate is behind the mode, and mode `off` takes no lock; one way to wait. |
| R7 | Races between two sessions on shared files and on `.git`. | Section 5.5; spikes S1 and S2. |
| R8 | Two Macs: v1 does not see the other Mac's mode and does not put cross-Mac claims in order. | Zero slots on the MacBook Pro, rule U, the global cap, the invariant check (section 6). |
| R9 | A waiting job costs two spec runs, and it can be overtaken again while it waits, because it holds nothing. | The waiting cap; each wake is tried before anything new; the "repeated waits" stop of stage 2. A pre-check at `F init` and a drain rule are v2. |
| R10 | Linear's metadata limit. | 40 paths per list, the 14 KB guard, spike S6. |
| R11 | Load: two builds, dev servers and browsers on 15 cores and 24 GiB (P2) can turn a test timeout into a false DEFECT. | One UI job at a time; spike S5; the timeout count is a stage 2 metric. |
| R12 | The second loop costs tokens while it idles, and both loops scan the same backlog. | Reported in stage 2 (D22). |
| R13 | The spec writer lists whole folders to be safe; the job then runs alone. | The over-claim metric. |
| R14 | Work outside the factory (the owner's sessions, other PRs) is not in the rule. | Not in v1 (D17). |
| R15 | v1 does not reduce conflict reworks, and two workers open more PRs at once. | The conflict-rework limit of stage 2, and the shadow counts that decide D3 and D14. |
| R16 | A tool that falls back to port 3000 tests the wrong job's server (P19). | Section 5.4. |
| R17 | An escalated job that holds a migration blocks every other migration job until the owner acts. | Rare (P11) and visible in `F doctor`; the owner releases with `overlap_ok` or closes the job. |

### Decisions for the owner

Each decision names the recommended option first. "Changed in round 4"
marks a recommendation that differs from version 0.3.

| # | Decision | Recommended, and why | Other options |
|---|---|---|---|
| D1 | How is the file set predicted? | A `## Files` list in `spec.md`, checked by the helper. The helper derives the classes from the paths. | A `## Scope` field with named contracts (verifier:2650-2655); no prediction. |
| D2 | What counts as overlap? | The same file, plus the classes. A directory rule blocks 26 % of past pairs against 7.6 % (P7). | The same directory; the same lines. |
| D3, D4 | Is a plain file overlap with an open PR hard? | No in v1: logged. A hard rule makes jobs wait on PRs that sit for days. Decide for v2 from the shadow count. | Hard, with a 24 h or 48 h limit. |
| D5 | Migrations (changed in round 4) | Hard against every unmerged job that holds one, in any state, with no time limit; the owner releases with `overlap_ok`. Two Alembic heads reach `develop` with no conflict and no CI run (P12). | Hard against open PRs only (version 0.3); every single-writer class. |
| D6 | Are docs and `AGENTS.md` files ordinary files? | Yes in v1. Only 3 of 210 past pairs overlap on docs alone (P8). | A soft list. |
| D7 | At most one UI job running per Mac? | Yes: dev servers, a browser and the default-port risk (P19). 6 of 210 past pairs (P9). | No limit. |
| D8 | How many slots? | 2 on the Mac mini; the constant caps at 2. | 3. |
| D9 | Usage limits for the second job | `five_hour` 50 %, `seven_day` 70 %, and no start without a fresh own reading that has both windows; then set from the measured burn. If S3 shows `five_hour` is often missing, drop "both windows" before the build. | The first job's limits. |
| D10 | Disk floors | 10 GB for a new first job, 20 GB for any second job (section 5.2). The first-job floor is the one new rule that can stop slot 1. | Higher; no floor for a first job. |
| D11 | The MacBook Pro in v1 | `on --slots 0`: it starts nothing new, also not by hand; it finishes what it has. | One slot with the gate (v2); left `off`: the Mac mini then runs one job while a job runs there (rule U). |
| D12 | Global cap of running jobs on all Macs | 2, applied to a second job only. The budget is one account. | Per Mac only. |
| D13 | How does a job wait? (changed in round 4) | Only before its build: `F files` parks it as `blocked`, and `F wake` sends it back to the spec. A job that has built is never parked in a new way; when it comes back it is queued until admission passes. Each review round found a new fault in parking and waking jobs that have commits. | Park at `F commit` and `F reopen` too, with wake notes (version 0.3, now v2). |
| D14 | A late overlap (changed in round 4) | Recorded, printed and counted, not gated; an unlisted migration is refused at the commit. Holding the job does not remove the conflict, and today's rework handles it. | Park the job (version 0.3); the builder first tries once without the file; escalate. Decide for v2 from the shadow and stage 2 counts. |
| D15 | When may the mode go `on`, given the verifier? | After the verifier's shadow window is read. Its targets assume one job at a time. | Together, with every number split. |
| D16 | Length of this layer's shadow | 15 jobs with a claim, or 14 days: about 100 pairs. | Longer. |
| D17 | Pull requests that are not factory jobs | Not in v1; log overlaps with them in v2. | Gate the migration classes against them. |
| D18 | Free the disk of parked jobs (`node_modules`, `.next`) | Not in v1. It is a new destructive cleanup; decide with stage 2's disk numbers. | `F gc` removes them after 3 days. |
| D19 | Two running jobs whose spec lists overlap after all | Checked at every `F slot`, logged, and no second job while it lasts; no state. | A sticky trip file that only the owner clears (v2). |
| D20 | An active job with no `## Files` after the mode is `on` | Rule U: no second job runs beside it; it never stops a first job. | Treat it as free. |
| D21 | `F init --parallel` in mode `on` | No effect; the cap applies to every session. `is_owner` is not proof against a session, and `F parallel on --slots` is the owner's control. | The owner's bypass of the cap. |
| D22 | Two loops scanning the same backlog | Accept it; `F init` refuses the second pick with exit 3. Count it in stage 2. | An admission turn file (v2). |
| D23 | The waiting cap | At the local waiting limit, pause additional new starts. Allow first jobs. | It stops every new job; none. |
| D24 | One driver after a reopen (changed in round 4) | The skill runs `F claim` after every reopen, in every mode; in mode `on` only four commands acquire a lease. `F reopen` itself is unchanged. With the mode `off` the lease is taken one call earlier than today (goal 3, row d). | A `--drive` flag on `F reopen` that takes the lease in the same save (version 0.3): it changed `F reopen` and needed a rule for outputs without a `lease` field. |
| D25 | The other Mac's mode (new in round 4) | Not tracked. Rule U and the global cap keep the second slot shut beside a job that the other Mac drives without the gate, and the kill switch is run on the Mac with the two slots. | A mode stamp in every job document (version 0.3, now v2). |
| D26 | Locks with the mode `off` (new in round 4) | None. One job runs at a time, so they would guard nothing, and goal 3 allows no new exit. | Locks in every mode (version 0.3): one new exit 5 with the mode `off`. |

Review points: D3, D6, D7, D9 and D14 after the shadow data; D11, D18,
D22 and D25 after 10 jobs at two slots.

---

## 13. v2

**Left out of v1.** Each item was in an earlier version or was
considered. Nothing measured so far shows a need.

| Left out | Why it can wait |
|---|---|
| Parking a job at `F commit` (a late overlap) and at `F reopen` (a parked job that comes back), with `wait_to`, wake notes for the builder and a wake into `build` or `review` (version 0.3) | Three review rounds each found a new fault in it: a woken job that had nothing to commit was escalated, and a wake note contradicted the rework it was added to. v1 covers the two cases with what exists: a late overlap ends in today's conflict rework, and a reopened job stays queued until admission passes. Add it only if the late-overlap and conflict-rework counts of stage 2 ask for it (D14). |
| `F reopen --drive` | `F claim` after the reopen gives one driver with no change to `F reopen` (D24). |
| A mode stamp in every job document, "which Macs count", and the kill switch reaching the other Mac | The MacBook Pro has zero slots in v1, and rule U covers a Mac that runs without the gate (D25). Needed for a slot on the MacBook Pro. |
| The claim read-back that puts two Macs' claims in order | The same. The invariant check reports the case. |
| The real set recorded at `F push` | `F commit` is the only committer of a job branch. A head that someone pushed outside the factory is recorded at the next `F commit`. |
| The policy cross-check (`policy-class-missing` rows), and as a refusal | It can refuse correct specs, and v1 does not need the log row. |
| The single-head Alembic run in the pair measure | Two jobs that both hold a migration are never an allowed pair (section 10.2). |
| `allocate_port` skipping the ports of waiting jobs; the subtitle `waits on <id>`; the size of parked jobs' folders in `F doctor` | Small and not needed: `F wake` repairs a port clash, and the loop comments on the issue. |
| File overlaps with open PRs as a hard rule, with a 24 h limit | It makes jobs wait for days on PRs that need an owner decision. Today's flow already handles the conflict. Shadow mode counts how often it happens (D3). |
| A pre-check of the issue text at `F init`, and a preference for free candidates | It saves one spec run per waiting job. The would-wait rate says whether that is worth a parser for free text. |
| A note from the edit hook, and the builder trying once to avoid a late overlap | Late overlaps in shadow say how often they happen (D14). |
| An admission turn so that only one loop scans the backlog | `F init` already refuses a second job for one issue (factory:820-824). Stage 2 counts those refusals (D22). |
| A drain rule and a time limit for waits | v1 waits are short (the holder leaves the running state) or rare (migrations). Stage 2 measures them. |
| A sticky trip file that the owner must clear | v1 checks the invariant at every `F slot`, without state (D19). |

**Further out.** Stacked jobs (a job that overlaps an open PR is built on
that PR's branch); a merge order from the helper; a soft list for docs
(D6); hunk-level overlap from the real diffs; non-factory PRs in the rule
(D17); one slot on the MacBook Pro, then three slots; one loop that
drives several jobs; trimming parked worktrees (D18).

---

## Revision log

Section and test numbers in the entries of an earlier round are those of
that round's version. "Round 4" says what of it is still in v1.

Version 0.2 answers the review of version 0.1 (0 blockers, 5 majors,
9 minors). Every issue is listed with the change.

| # | Severity | Issue | Change |
|---|---|---|---|
| 1 | major | Two sessions on one Mac could drive the same job: `F reopen` left the lease empty, and the other session's `F active` could take the job while the reopening session spawned its builder. | New flag `F reopen --drive`: the caller takes the lease in the same save as the phase change (sections 4.6, 5.8, 8.3). Every reopen the factory skill issues carries it, and the skill drives the job only when the output shows `"lease": "mine"`. The review loop's reopen stays lease-free and is handed out by `F active`. Test 34; spike S4; acceptance 8. |
| 2 | major | A resumed escalated job skipped the overlap gate, and a reworked job parked as `blocked` kept an open PR but counted as soft. | Every `F reopen` into an active phase, from any caller, runs the relation check on the job's whole claim under `parallel.lock`; a hard relation parks the job as waiting, with exit 0 so the review loop sets no hold (sections 4.4, 4.6; P18). Admission also checks the claim whenever a lease is acquired (section 5.1). A parked job with `pr` set counts as a holder with a PR (section 4.1). Tests 29 and 30; acceptance 7. |
| 3 | major | Mode `off` did not leave today's flow unchanged: `F files` had no mode-off behaviour, and the agent text changed in every mode. | `F files` in mode `off` prints `{"mode": "off"}`, exits 0, reads and writes nothing; `F slot` answers go with no Linear call; `--drive` is ignored (sections 3.2, 8.2, 8.3). Goal 3 now lists exactly what differs in every mode (the `## Files` section, the advice text, two helper calls, locks). The builder line is advice and applies only when the spec has the section (section 8.5). Test 1 covers `files`, `slot` and `reopen --drive`; acceptance 1. |
| 4 | major | The cap inside `take_lease` applied to every lease refresh, so lowering the slots stranded running jobs (also with the recommended `--slots 0` on the MacBook Pro); it cost a Linear list per helper call; `--parallel` was unclear. | `admit` runs only when a lease is acquired (state `free` or `stale`), never on a refresh (`mine`), once, under `parallel.lock`, from one `all_jobs()` (section 5.1). Lowering the slots stops new acquisitions only (sections 6, 9.1, 9.3). `--parallel` has no effect in mode `on` and works as today in `off` (section 5.1, D21). Tests 33 and 40; acceptance 10. |
| 5a | major | Liveness: hard waits with no time limit, also on `[needs decision]` PRs, and a waiting cap that blocked every new job could stop slot 1. | Against open PRs only the two migration classes are hard; plain files and the other classes are soft and logged (sections 2.3, 4.3, D3, D5). The waiting cap, the global cap, the usage rule, the second-job disk floor and rule U stop only a second job; the first job on a Mac is admitted as today (sections 2.3, 5.1). New section 4.7 lists every wait with its bound. Stage 2 gains limits on jobs that waited, wait time, repeated waits and passes idled by waits (section 10.3). |
| 5b | major | Scope: v1 carried far more machinery than a small v1. | Cut from v1 and moved to v2, each with the reason (table in "v1 scope"): the `F init` pre-check on issue text, the edit-hook note with `claims.json`, the admission turn, the drain rule, the 24 h timer and hard file overlaps with open PRs, the policy cross-check as a refusal, the sticky trip file, the builder's retry on a late overlap. Also removed: the `F wait` command (the helper parks the job itself), the fields `pending_wait`, `late_overlap`, `wait_stage`, `ran_with`, `usage_start` and `usage_end` (the log carries that data), the `F push` gate, the edit-hook change. v1 is now 3 commands, 16 touched functions (10 of them by a line or two, section 8.3), 8 build steps, 49 tests, 6 spikes, 1 timer. Kept and justified: waiting as `blocked` (D13: two of three ways into a wait have commits), the claim read-back for two Macs (it is `init`'s existing rule). |
| 6 | minor | The go/no-go measure `merge-tree <head A> <head B>` counted each job's own conflict with `develop` and missed two Alembic heads. | The pair is measured against the current `develop` tip in three steps, in both orders, and pairs that both hold `alembic` run the single-head check on the merged tree (section 10.2). Test 48. |
| 7 | minor | `fetch.lock` covered only fetches; other git writes to the shared `.git` collide too; the lock timeout was not defined. | One `git.lock` inside the helper's `git()` wrapper for fetch, push, worktree add, remove and prune, `branch -D` and `--unset-upstream`; a timeout of 120 s exits 5; lock order stated (section 5.6, P20). Git writes outside the helper are named as uncovered; spike S2 mixes them and decides a retry line. Test 45. |
| 8 | minor | The repo's Playwright configs fall back to port 3000 and reuse a running server, so two jobs could test one server. | Section 5.4 and P19: the builder and the UI and UX reviewers must set `BASE_URL` to their own port and never use 3000 or 8000; the `tests/e2e` project is not run from a job; one UI job per Mac; S5 and the soak run check the ports. The claim about isolation is now limited to the verifier's sandbox. R18. |
| 9 | minor | The stricter usage rule lived only in `F slot`, which a session can skip; wakes and resumes passed no disk or usage check; a missing `five_hour` window was undefined. | The disk and usage rules for a second job are inside `admit`, so `F init`, a wake, a resume and a dispatch all pass them (sections 5.1-5.3). A missing window, or one with no future reset time, means no for a second job. `F slot` is described as advice (sections 2.2, 8.2). Test 37; acceptance 9. |
| 10 | minor | A build-stage wake on `alembic` merged `develop` and left two heads with no git conflict. | The wake note for kind `alembic` tells the builder to re-point `down_revision` and to run `check_alembic.py` from `backend/` (section 4.6). Test 27; acceptance 5 now covers both stages. |
| 11 | minor | The policy cross-check could refuse correct specs. | It is a log row, `policy-class-missing`, and refuses nothing; shadow counts it (sections 3.2, 10.2). Test 6. |
| 12 | minor | The claim's race-loss path did not clear the claim; exit 5 was missing from the exit table; the lock hold time was understated. | The loser clears its claim before exit 5; exit 5 is in the table of 8.4; the hold is stated as two Linear lists and one or two saves, about 5 to 10 s, with `PAR_LOCK_WAIT` for the others (sections 3.2, 5.6, 8.4). Test 41. |
| 13 | minor | The exact patterns lived only in a scratch file; some conflict sources had no class. | The patterns are written into section 8.1. Added: `check_coverage_ratchet.py` to `ratchets`, a `visual-snapshots` single-writer class, a `deploy` wide class (Helm, infrastructure, Dockerfiles, compose files), `script.py.mako` to `alembic`. P9 was measured again with them (`rule2.py`). Test 9. |
| 14 | minor | The mode and the kill switch were local files; one Mac could not see the other's mode; a remote job with a lapsed lease was not counted. | `save` and `F parallel` stamp job documents with the home Mac's mode, slots and version; a second job needs every other recently seen Mac to show `on` with the same version, so `off` (or no stamp) on either Mac closes the second slot on both; `F parallel`, `F slot` and `F doctor` print all Macs (section 6). A job on another Mac counts as running for 6 h after its lease lapsed (section 5.1). The trip is now a stateless check any Mac computes the same way (section 9.2). Test 42; acceptance 12. |
| 15 | minor | Stage 2 used ratios to shadow values that can be zero, and a throughput measure confounded by backlog and budget. | Counts are compared with the floor `max(1.5 x, + 2 events)` between jobs beside another and the same number alone; throughput is per hour with budget and an eligible issue; no verdict before 10 jobs beside and 10 alone, and 14 days; three hard stops apply from day one (section 10.3). |

### Round 3

Version 0.3 answers the review of version 0.2 (0 blockers, 1 major,
10 minors). Every issue is listed with the change. v1 did not grow: no
new command, no new state field, no new timer and no new mode. It gained
one flag argument (`admitted` on `take_lease`), one small lock helper,
one constant (`ALEMBIC_PIN`) and four tests (53 in all).

1. **Major. With the mode `off`, the `--drive` rule broke resuming.** The
   skill drove a reopened job only on `"lease": "mine"`, but with the
   mode `off` the flag is ignored and `F reopen` prints no `lease`
   (factory:2152-2153). A manual resume never drove the job; the loop
   went on to the next id and could reopen several jobs, or run into
   `F init`'s refusal, for which the skill had no matching rule. What
   `--drive` does in `shadow` was undefined.
   **Change.** The helper keeps today's behaviour outside mode `on`:
   `--drive` is accepted and ignored in `off` and `shadow`, the output
   has no `lease` field and the lease stays empty (sections 5.1, 8.3;
   D24). The skill's drive rule is turned round: continue at the new
   phase, as today, unless the output shows phase `blocked` or a `lease`
   that is not `mine`; no `lease` field means drive (section 5.8, 8.5).
   Autonomous step 7 gets a rule for every `F init` exit 1, whatever the
   text: stop the pass. In mode `on`, a reopen that leaves the job queued
   now also stops the pass, so one pass cannot reopen several jobs.
   Section 5.8 gains the table "A pass with the mode off", which walks
   through the manual resume, the autonomous loop and the init refusal
   call by call against today. Goal 3 now holds the complete list of
   what differs with the mode `off` (rows a to g), each row with its
   reason and its test; the new rows are the drive rule (d), the init
   rule (e), the lock timeout (f) and the leftovers of mode `on` (g).
   Tests 1 and 3 are stricter, test 50 replays the mode-off resume and
   start calls, and one mode-off pass by hand runs at the install
   (sections 10.0, 11.1). Acceptance 1 and 8; sections 8.4, 9.1, 9.3.
2. **Minor. `parallel.lock` was taken again by code that already held
   it** (`F init` calls `allocate_port` and `take_lease`; `F reopen
   --drive` runs `admit` in its locked check), so every mode-on `F init`
   would have waited 120 s and exited 5, and init ran `admit` twice.
   **Change.** The lock is re-entrant within a process: one module-level
   file descriptor with a depth counter. `take_lease` gains
   `admitted=False`; `F init` and `F reopen --drive` run `admit` once
   and pass `admitted=True` (sections 5.1, 5.6, 8.3). Test 51.
3. **Minor. The missed-conflicts measure counted B's own conflict with
   `develop` as a conflict of the pair, and step 4 named no
   interpreter.** **Change.** The pair is skipped unless both
   `merge-tree origin/develop A` and `merge-tree origin/develop B` are
   clean. Step 4 runs `uv run --no-project --with alembic==1.18.4`, the
   version CI pins (section 10.2; `ALEMBIC_PIN` in 8.1). Test 48.
4. **Minor. The claim read-back could be read as "every older
   overlapping claim wins"**, so a job with a soft overlap against a
   parked holder would exit 5 for ever. **Change.** A job loses only to
   a claim that was absent from, or different in, the first read, that
   is hard by the table of 4.3, and that has the earlier `claimed_at`
   (section 3.2, step 8). Test 41 gains the two cases that must not
   lose.
5. **Minor. `BASE_URL` alone does not keep Playwright off port 3000**:
   the config waits at `BASE_URL` but starts `next dev` on its default
   port. **Change.** The builder and reviewer line requires
   `PORT=<port> BASE_URL=http://localhost:<port>` together, and only
   after the job's dev server answers (sections 5.4, 8.5). S5 adds a
   Playwright call with no server up and checks that nothing listens on
   3000 (section 10.1).
6. **Minor. Two queued jobs on one Mac whose sets overlap blocked each
   other for ever**, with no invariant row; the MacBook Pro's jobs from
   before the switch are the named case. **Change.** Admission checks a
   job against running holders only. Queued holders stay hard at the
   claim, late and reopen gates, which is where that rule was needed
   (sections 4.3, 4.4, 4.7, 5.1, 6, 9.3). `F active` hands out the first
   and defers the second until the first parks. Test 52; acceptance 10.
7. **Minor. Rule U had no time limit**, so a job on the other Mac that
   nobody drives kept slot 2 shut for good, and it was unclear whether
   `files.actual` in Linear makes a set known. **Change.** For a job
   homed on another Mac, rule U ends `PAR_STALE_HOLDER_H` (6 h) after
   its lease lapsed or its last write. `files.actual` in Linear makes a
   set known on every Mac (sections 4.1, 4.7, 5.1, 6, 10.3). Test 18.
8. **Minor. Waking: two sessions could wake the same job, and the order
   inside a wake was unclear.** The losing session ran worktree work
   before it lost, and a wake that found a hard relation could already
   have fast-forwarded the branch. **Change.** `F reopen` of a waiting
   job takes `parallel.lock` first, loads the job again, checks the
   phase and the relations, and only then does the worktree work and the
   save, all under the lock (sections 4.6, 5.6). The second session gets
   exit 1 and has touched nothing. Step 2b and the table of 8.4 gain
   "reopen exit 1 or 5 on a wake id: go on to the candidates"
   (sections 5.8, 8.4, 9.3). Tests 28 and 53; acceptance 8.
9. **Minor. The kill switch could fail to reach the other Mac, and the
   stamp rewrite in mode `off` was missing from goal 3.** **Change.** A
   Mac counts when it created a job or wrote a stamp in the last 7 days,
   both of which only the home Mac writes; `F parallel off` on a Mac
   with a job homed there is therefore seen at once. A Mac with no job
   has nothing to stamp, so the kill switch is defined as run on the Mac
   that has the two slots, where it needs no stamp, and `F parallel`
   warns when it could write none (sections 6, 8.2, 9.1; R8). The stamp
   rewrite is row g of goal 3. Test 42.
10. **Minor. The `ci` class missed the composite actions and
    `dependabot.yml`.** **Change.** `^\.github/actions/` and
    `^\.github/dependabot\.yml$` are in `PAR_WIDE["ci"]` (sections 4.2,
    8.1). The past-jobs run gives the same numbers as P9 with them.
    Test 9.
11. **Minor. Three statements contradicted other parts of the spec.**
    **Change.** The waiting cap reads "with 4 or more jobs waiting, no
    second job starts", and says that more than 4 can wait (sections
    4.6, 5.1; D23). The no-cycle reason reads "a waiting job never runs,
    and every wait is on a running job, a queued job or a holder with a
    PR", with the migration case spelled out (section 4.6; R16; test
    31). `F slot` writes no log line in mode `off` (section 8.2; test
    1).

### Round 4

Version 0.4 answers the review of version 0.3 (0 blockers, 1 major,
6 minors) and the owner's direction for v1: small and conservative, and
cut the park and wake machinery where a patch would do, because each
review round found a new major in it.

**What was cut** (all in section 13, with the reason):

- Parking at `F commit` and at `F reopen`, `wait_to`, the wake notes, the
  wake into `build`, and the reopen check. A job now waits in one place
  only: at `F files`, before its build. A late overlap is recorded and
  ends in today's conflict rework. A reopened job is queued, as today,
  and admission decides when it is driven.
- `F reopen --drive`, the `lease` field in its output, and the skill's
  drive rule. The skill runs the existing `F claim` after a reopen.
  `F reopen` is unchanged but for one mode-on guard.
- The `par` mode stamp, "which Macs count", the claim read-back between
  two Macs, and the kill switch through a stamp.
- The real set at `F push`, the policy warning, the Alembic run in the
  pair measure, the port filter for waiting jobs, the attachment
  subtitle.
- The two locks with the mode `off`.

**What was added:** `F wake` (a waiting job goes back to the spec, with
the caller's lease), the `resume` field of `F slot`, the migration
refusal in `F commit`, a timeout for git network calls, and the rule
that in mode `on` only four commands acquire a lease.

The spec went from about 2050 lines to about 1600 before this log. v1
has 4 new commands (was 3), 15 touched functions, 9 of them by a line or
two (was 16 and 10), 5 new state fields (was 7), 47 tests (was 53) and
still 1 timer.

Every issue of the review, with the change:

1. **Major. Two of the three parking paths broke at the wake.** A job
   parked by `F commit` woke into `build` with the note "Change
   nothing", so `F commit` answered `nothing to commit`, which the skill
   escalates in round 1. A job parked by `F reopen` got the same note
   appended to its own rework instructions.
   **Change.** Both parking paths are gone, and so are `wait_to` and the
   wake notes. A waiting job has no commit and no rework: only `F files`
   parks, and `F wake` sends the job back to phase `spec`, where the
   skill's existing resume rule runs the spec writer again on the new
   base (sections 4.5, 4.6; D13, D14). A late overlap is recorded,
   printed and logged, and the job goes on (test 21). A reopened job
   that overlaps a running job stays queued until admission passes
   (section 4.4; test 34). An unlisted migration beside an unmerged one
   is refused at the commit, through the existing `COMMIT: REFUSED` rule
   (test 22), and a migration is now hard against every unmerged job
   that holds one, so a reopened job needs no check against open PRs
   (section 4.3; D5).
2. **Minor. In mode `on`, a reopen without `--drive` read as "drive".**
   **Change.** There is no `--drive` and no rule about a missing `lease`
   field. The skill runs `F claim` after every reopen, and in mode `on`
   a command other than `F init`, `F active`, `F claim` and `F wake`
   exits 3 on a job with no live lease, so a session that skips the
   claim cannot drive the job (sections 5.1, 5.7; D24; test 33). The
   sentence at SKILL:764-767 needs no change.
3. **Minor. `F push` recorded the real set in mode `off`, and
   `--to spec` cleared `files` in every mode.** **Change.** `F push` is
   unchanged, and `F reopen` clears nothing: a job in `spec` holds no
   claim whatever its `files` field says (sections 3.3, 4.1). `F commit`
   records only in modes `shadow` and `on`, and that step can no longer
   change its exit code (test 24).
4. **Minor. Three gaps in the wake path.** **Change.** `F wake`
   fast-forwards only when the worktree is clean and the branch has no
   commit of its own; otherwise it skips the fast-forward (test 28).
   Step 2b has a rule for every exit of `F wake`: on exit 1 or 2 with
   the job still `blocked`, the loop sets a hold, and `F slot` skips a
   job on hold (sections 5.7, 8.4). A waiting job has no PR, so there is
   no PR branch to re-read.
5. **Minor. `F slot` and the skill disagreed in four places.**
   **Change.** `F slot` prints `resume` beside `new`; with `new` false
   and `resume` true the pass goes on for `resume` ids only, so zero
   slots, the first-job disk floor and the waiting cap no longer stop
   resumes. A wake (step 2b) and a claim (step 7) that find no room both
   stop the pass. The mode-off answer for `--slot 2` carries `retry_s`.
   The branch that could not fire is gone (sections 5.7, 8.2; test 44).
6. **Minor. The lock holds were not bounded, and row f understated who
   shares `git.lock`.** **Change.** Neither lock is taken in mode `off`,
   so row f is now only the temp names (D26). In modes `shadow` and `on`
   every git network call has a 60 s timeout and exits 5; `F init` and
   `F wake` fetch before they take `parallel.lock`; section 5.5 names
   every process that shares `git.lock` (test 42).
7. **Minor. Citations and the pair measure.** **Change.** The phase
   refusal of `F reopen` is cited as factory:2071-2072, and the lease
   order of `F active` as factory:752-753. Step 4 of the pair measure is
   gone, with its two faults: two jobs that both hold a migration are
   never an allowed pair (section 10.2). The callers that run `admit`
   themselves are `F init`, `F active`, `F claim` and `F wake`
   (section 5.1).

Goal 3's table changed with these: row d is now the `F claim` call, row
f the temp names only, and row g no longer has a stamp.

## Appendix: review minors open at sign-off (fix during the staged build)

1. **4.6 waking / 3.2 step 7 / 4.5 (merged state of a migration holder)**: `F slot` and the gate behind it read "merged" from two different places.
- `F slot` names a waiting job for a wake when the migration holder's PR is merged on GitHub.
- `F files` is the gate after the wake ("`F wake` makes no relation check of its own"). It reads every job from Linear once and asks GitHub nothing.
- The phase `merged` is written only by `F gc`, which the watchdog runs every 30 min. Until then the holder is still `pr-open` in Linear.

So every migration wait whose holder has a PR loops: wake, spec writer, `F files`, hard relation, park, 60 s, wake again, until gc runs. Each round costs one spec run and posts a "resumed" and a "waits for" comment. It also resets `waiting_since`. With 3 or more rounds, the stage 2 metric "repeated waits = 0" fails for no real reason. `F commit`'s migration refusal uses the same stale phase, so it refuses for up to 30 min after the holder merged.
   Fix: Write one `unmerged(holder)` function and use it in `F slot`, `F files`, `F commit` and `F doctor`. It takes the phase from Linear. For a parked holder with a PR, it adds the same GitHub read (`gh pr view --json state`, once per command; a failed read means unmerged). The simpler alternative: `F slot` uses only the Linear phase, and the wake waits for gc (at most about 30 min). Add a test: the holder's PR is merged on GitHub while Linear still shows `pr-open`; the job wakes, and `F files` then claims instead of parking.

2. **8.3 cmd_active / 5.6 / 9.1 / 9.3 (kill switch and lowering the slots)**: `F active --slot K` exits 1 'idle' too early:
- in modes off and shadow, for K of 2 or more;
- in mode on, for K above `max(slots, 1)`.

It does this before it looks for a job whose lease is `mine`. A slot-2 pass can end with its job still active: it stops on exit 4 or 5, or the loop wakes 60 s later. After the switch, the second loop never takes that job back. In off or shadow, slot 1's `F active` (today's code) sees the job as `other` and exits 3, so slot 1 sleeps 1800 s per pass. The job sits until its lease lapses (2 h with no activity). This contradicts 'their leases stand and they finish' and acceptance 10. No work is lost; it is a delay of up to 2 h on the back-out path.
   Fix: In every mode and for every K, `F active --slot K` first hands back the caller's job whose lease is `mine`, with no `admit`. It answers idle only when the caller holds no job. With the mode off this is a new input (K >= 2), so goal 3 is untouched. Add this case to tests 32 and 43.

3. **3.2 step 7 / 8.4 (`F files` and the lease)**: `F files` writes the claim, or parks the job, through `save`. The spec never says that it calls `take_lease`, and the table of 8.4 has no exit 3 for `files`. Suppose a session's job was taken over as stale by another session's `F active`. The first session can still claim or park that job, and the new driver then finds it `blocked`. The window is rare, because the spec writer keeps the folder active. It is still the one write in the new flow that has no lease check.
   Fix: In modes shadow and on, `F files` runs `take_lease(acquire=False)` before its read and its write: exit 3 when another session holds the lease, and in mode on also on a free or stale lease. Add exit 3 to the `files` row of 8.4.

4. **4.6 / 6 / 8.5 (waking a job on a Mac with no loop)**: Only the loop's `F slot` names a waiting job, and only on the job's home Mac. In mode on, `F reopen` refuses a waiting job. But the MacBook Pro set to `--slots 0` 'resumes and reworks the jobs homed there ... through the same gates'. So `F files` can park one of its jobs, for example after an answered spec-stage question. The watchdog's loops run only on the Mac mini, so nothing wakes that job. The review loop lists it as stale after 24 h, but no action is defined. The new line in the resume table ('only `F slot` names it') leaves a manual resume without a rule.
   Fix: Define the manual path. `/swe-factory resume <id>` on a waiting job runs `F wake <id>`: exit 0 continues at `spec`; exit 3 reports 'no room'; exit 1 reports the message. The review loop's stale line should name that command and the home Mac.

5. **4.6 / 5.7 step 2b (a wake skips the Linear-side checks)**: A migration wait has no time limit. A wake then runs the spec again and builds without checking the issue again. The owner may have cancelled it, added `factory-skip`, or given it a new `blockedBy` while it waited. Today, a resume goes through step 6's Linear-side checks first. A wake does not.
   Fix: Before `F wake`, step 2b runs step 6's checks on the waiting job's issue, except the In Progress check (the factory set that state itself):
- issue Canceled or Done, or labelled `factory-skip`: `F set <id> phase=abandoned` and comment;
- an open `blockedBy`: leave the job waiting and skip it this pass.

6. **3.2 step 3 (existence check of a folder entry)**: A file entry passes when its first two path segments exist at `base_sha`. A folder entry passes only when the folder or its parent exists. A new feature folder two levels deep, such as `frontend/src/features/<new>/hooks/`, therefore exits 2. The spec writer runs once more and likely writes the same entry, and the second exit 2 escalates DEFECT, in mode on only.
   Fix: Apply the same rule to folder entries: the first two segments must exist. Add to test 6 a new folder two levels deep that is accepted.

7. **4.1 / 4.3 (real set of parked holders made before the mode was on)**: Table 4.1 gives a parked job with commits 'its real set', but names no source when there is no `files.actual` and no local branch. Examples: `pr-open` jobs homed on the MacBook Pro, and any job parked before shadow. Rule U covers only active jobs. So an open PR from before the switch that adds a migration is invisible to 'migrations are hard against every unmerged job' (acceptance 5). The warning in `F doctor` and `F slot` cannot see it either.
   Fix: Define the sources in this order:
1. `files.actual`;
2. else the local branch;
3. else, for a job with a PR, the PR's file list (`gh pr view --json files`, once per command; a failed read means unknown, and so does a list of 100 or more files: gh lists at most 100, so such a list may be cut). The holder reads of one command share `PAR_GH_BUDGET` (40 s), each read within `PAR_GH_TIMEOUT` and what is left; after the first failed read (no answer, or a non-zero exit) GitHub counts as down for the rest of the command, and every later holder reads as unmerged with an unknown set;
4. else unknown: log it, and let `F doctor` warn.

8. **3.2 build guard / 4.5 migration refusal (helper contract nits)**: Two small gaps in the helper contract.
- **The build guard.** After a park, a waiting job keeps `files` with `spec_sha` and no `claimed_at`. The guard reads 'a claim whose `spec_sha` is the hash of the current section'. If the spec writer keeps the section unchanged and a session skips `F files`, that stale object matches, and the build starts with no relation check.
- **The migration refusal.** It reads 'a migration path that the claim does not hold'. Alembic generates revision file names, so a listed file path never equals the real one. With a path compare, a listed migration is refused whenever another unmerged holder exists (rare: rule U jobs, or a race between two Macs). The spec writer's rule ('one path under `backend/alembic/versions/`') invites a guessed file name.
   Fix: `F set phase=build` requires a claim with `claimed_at`. The migration refusal applies only when the claim (predicted and implied) holds no path of that migration class. The spec writer's rule asks for the folder entry `backend/alembic/versions/`.

9. **5.7 / 8.4 / 5.5 (exit coverage and wording)**: Small gaps between the exit table and the loop's rules.
- **Exits without a rule.** Section 8.4 says that 5.7 has a rule for every exit, but step 7 has none for `F claim` exit 1 or 2, and step 2b none for `F slot` exit 2. `files` exit 3 is missing from the table.
- **Shadow `F files`.** Its 'exit code is always 0' conflicts with the exits 4 and 5 its `save` can raise. The spec does not say whether shadow takes `parallel.lock` there.
- **What runs under the lock.** In step 5, `F wake` runs `ensure_worktree`. That calls `ls-remote` (factory:1665-1669), a network call, and may call `allocate_port`, a Linear list (factory:2910), both under `parallel.lock`. The text 'the usual hold is local git work' understates this; the hold is still bounded.
- **The git timeout.** The 60 s timeout covers every network call, also outside a lock. A slow cold fetch could exit 5 on every try.
- **Wake failures.** A transient exit 2 from `F wake` becomes an owner-only hold at once.
- **The waiting cap.** The spec does not say whether `PAR_MAX_WAITING` counts this Mac's waiting jobs or all of them.
   Fix: - Add the missing rows: `claim` exit 1 or 2 means stop the pass; `slot` exit 2 means stop the pass and report.
- Write 'always 0 except 4 and 5', and say which lock shadow takes.
- Restate the hold text, and apply the timeout only while a lock is held, or give fetch a longer timeout. S2 records fetch durations.
- Retry a wake that exits 2 once in the next pass, and set the hold only on exit 1 or on a second exit 2.
- State the scope of the waiting cap.
