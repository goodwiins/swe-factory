# Parallel jobs v1: implementation plan

Plan for `~/.claude/factory/PARALLEL-SPEC.md` v0.4 (owner approved 2026-11-25, recommended option on D1 to D26). Planning only; nothing here is built.

Read for this plan: the spec (sections 1 to 13, build steps, appendix), the live helper `~/.claude/factory/bin/factory` (9857 lines), `bin/factory-up`, both skills, the spec-writer and builder agents, `tests/conftest.py` and `tests/test_factory.py`, `GAPS-2026-11-25.md`, and the two staged trees `stage-budget` and `stage-gaps` in the scratchpad.

## 0. Ground facts that shape the plan

1. **The spec's `factory:N` citations are stale.** They point into a helper of about 3050 lines. The live helper has 9857. Every anchor below is a line in the live helper of 2026-11-25. The two staged changes move them again. `stage-budget` rewrites the budget block (hunks at live lines 9208-9252: new `budget_limits()` and `_budget_state(caps)`). `stage-gaps` has hunks in `cmd_decisions` (1602-1617), the xreview prompt and parser (1959-2119, new `drop_no_pr_findings()`), `MODEL_ID` (7647), `cmd_commit` at the `nothing to commit` exit (7921) and the end of `cmd_reopen` (8499-8501); it also stages agent files and both skills. **The function name is the anchor; the line number is a hint.**
2. **The helper has no `FACTORY_HOME`.** Only the two hooks read it (`factory-edit-check:80`, `factory-related-tests:161`). The helper derives everything from `Path.home()` (lines 161 to 178). See question Q1.
3. **Module constants are computed at import.** The `jobs` fixture patches `F.FACTORY` and then each derived path by name (test_factory.py:95-120), and `conftest.py` guards only `VERIFY_DIR`, `VERIFY_PRIV` and `JOBS`. New `PAR_*` paths need both, or a test that skips the fixture writes the live `parallel-log.jsonl`.
4. **`verify.mode` is `off` on this Mac today.** D15 allows mode `on` only after the verifier's shadow window is read. This build can end at "installed off, shadow ready, `on` proven in a sandbox". Stage 2 is a later owner decision.
5. **`take_lease` has 20 call sites** (list in step 6). The rule "in mode `on` only four commands acquire a lease" is one change inside `take_lease`, but every call site must be audited.
6. **Git writers the spec's P20 does not list** exist in the live helper: the verifier's worktree add and remove (5204-5243, one a direct `Popen` with a 300 s timeout), the canary worktrees (8634, 8638, 8713) and `fetch_pr_head` (6267). See Q4.

### Touch map (current anchors)

| Area | Function | Lines | Step |
|---|---|---|---|
| Temp names | `write_local` | 721-731 (tmp at 729) | 1 |
| Temp names | `write_targets` | 883-894 (tmp at 890) | 1 |
| Git wrapper | `git` | 473-485 | 1 |
| Direct git push | `cmd_push` | 8050-8053 | 1 |
| Direct worktree remove | `cmd_gc` | 9102-9105 | 1 |
| Verifier worktrees | `verify_worktree_add`, `verify_worktree_remove` | 5204-5243 | 1 (Q4) |
| Single-job guard | `cmd_init` | 1130-1230 (guard 1150-1155, fetch 1177, port 1196, lease 1206, rival 1211) | 6 |
| `--parallel` | `cmd_init` | 1132, 1140-1141, 1151 | 6 |
| Leases | `lease_state`, `take_lease`, `cmd_claim`, `cmd_release` | 1015-1067 | 6 |
| Dispatcher | `cmd_active` | 1070-1097 | 5 (`--slot`), 6 |
| Ports | `port_free`, `allocate_port` | 1107-1127 | 6 (lock only) |
| Verifier ports | `free_verify_ports`, `make_agent_env` | 6022-6037, 6184-6196 | 6 |
| Tiktoken seed | `seed_tiktoken` | 5075-5090 | 6 |
| Phases | `ACTIVE`, `PARKED`, `DONE` | 183-185 | none (no new phase) |
| Phase moves | `cmd_set` | 8222-8317 (lease at 8307) | 6 |
| Key lists | `HELPER_KEYS`, `OWNER_KEYS` | 8167-8175 | 3 |
| Reopen | `cmd_reopen` | 8398-8501 (phase check 8413, port repair 8480-8482) | 6 |
| Commit | `cmd_commit` | 7872-7962 (`mine` 7938-7945, commit 7958, prints 7961-7962) | 4, 6 |
| Stats | `cmd_stats` | 8731-8755 | 4 |
| `F list` | `cmd_list` | 9492-9506 | none (asserted unchanged) |
| `F gc` | `cmd_gc` | 9064-9116 | 1 (lock), 6 (tests only) |
| Budget gate | `cmd_budget`, `budget_state` | 9214-9267 | 5 (read only, own reader) |
| Disk | `shutil.disk_usage` pattern | 6191 | 5 |
| Worktree | `ensure_worktree` | 9534-9586 | 6 (called by `F wake`) |
| Doctor | `cmd_doctor` | 9772-9785 | 2 |
| Dispatch | `main`, docstring | 9788-9835, 11-128 | 2, 3, 5, 6 |
| Watchdog | `factory-up` `LOOPS`, `main` | 31-35, 100-136 | 7 |

`F list` gets no change: a waiting job already shows as `blocked`, and goal 3 allows no new output. A test asserts its output is the same in all three modes.

## 1. Build layout

- Stage in `<scratchpad>/stage-parallel/`, mirroring `~/.claude` (`factory/bin`, `factory/tests`, `agents`, `skills`), as `stage-gaps` does, with a `BASE.md5` of every live file copied.
- **Start only after `stage-budget` and `stage-gaps` are installed.** Copy the live files then. Before the install, compare the live md5s with `BASE.md5`; a drifted file is merged by hand, never overwritten.
- The helper under work is `stage-parallel/factory/bin/factory` (the spec's `factory.next`). The untouched copy sits beside it as `factory.pre-parallel`. Tests load either through the existing `FACTORY_BIN` switch (test_factory.py:27).
- New tests go in `tests/test_parallel.py` (helper), `tests/test_parallel_text.py` (skill and agent text) and `tests/test_up.py` (watchdog). The spec says "add to `test_factory.py`"; the suite's own convention is one file per layer (`test_verify_s1.py` imports `F, FakeLinear, as_owner, call, jobs, make_job` from `test_factory`). Test numbers below are the spec's (section 11.1).
- `conftest.py`: add `PAR_MODE_FILE`, `PAR_LOG`, `PAR_LOCK`, `PAR_GIT_LOCK` to `DEFAULTS` and to `GUARDED`. The `jobs` fixture gets the same four names in its loop.
- One new test helper, `tests/par_driver.py`: loads the helper module, points every path at a folder from the environment, installs a file-backed store (`FileLinear`: one JSON file, its own `flock`), then calls `F.run()`. It gives real processes for the race tests and is the launcher for the live tester (Q1).
- Each step: write the tests first, land the code, run the full suite (`cd tests && uv run -q --no-project --with pytest python -m pytest -q`), then one review pass (opus xhigh per the model policy) before the next step.

## 2. Data formats

### 2.1 `## Files` in `spec.md`

Placed after `## Acceptance criteria`, before `## Verification`. The helper reads it with the existing `section(text, "Files")` (907-910), so position does not matter to the parser.

```markdown
## Files
Every file this job will change, create or delete. One per line, in
backticks, relative to the repo root. A folder (ending in `/`, at least
three segments deep) only for new files whose names are not known yet.
- `backend/src/api/threads/threads.py`
- `backend/tests/api/threads/` new test file
- `backend/alembic/versions/` new revision
- `backend/openapi.json` generated
```

Entry pattern: `(?m)^[-*][ \t]+`([^`\n]+)`(.*)$`. Every other line is prose. `spec_sha` is the sha1 of the section body with trailing white space stripped per line.

### 2.2 The claims store

There is no separate store. A claim is the `files` object in the job's Linear attachment metadata, so both Macs read the same thing.

```json
"files": {
  "spec_sha": "<sha1>",
  "predicted": ["backend/src/api/threads/threads.py", "backend/tests/api/threads/"],
  "implied": ["frontend/src/types/generated/api.d.ts"],
  "actual": ["..."], "actual_head": "<sha>", "drift": ["..."],
  "single": ["api-contract"], "wide": [], "ui": false, "exclusive": false,
  "claimed_at": 1764100000
}
```

- Paths keep the spec's case; comparison is on the lower-cased path. At most 40 per list.
- `single`, `wide` and `ui` are computed over `predicted + implied + actual`.
- `claimed_at` (epoch seconds) is present only on a held claim. A waiting job keeps `files` without it.
- Past 14 KB for the whole document: `exclusive` true, the four lists dropped, the rest kept.
- `overlaps`: `[{"job", "kind", "paths" (at most 5), "strength": "soft" | "late" | "unknown", "at"}]`, at most 20 rows, newest kept.
- `overlap_ok`: a list of holder ids. `F set <id> overlap_ok=<id>[,<id>]` from the owner's terminal; `null` clears it.

### 2.3 Park state

```json
"phase": "blocked",
"lease": null,
"waits_on": [{"job": "<id>", "kind": "file" | "<class>" | "ui" | "exclusive", "paths": ["..."]}],
"waiting_since": 1764100000
```

A job is **waiting** exactly when `phase == "blocked"` and `waits_on` is a non-empty list. Today nothing sets `blocked`, so older `blocked` jobs have no `waits_on` and keep today's behaviour.

### 2.4 Resource classes

`PAR_SINGLE_WRITER` and `PAR_WIDE` are copied verbatim from spec 8.1. `PAR_MIGRATIONS = ("alembic", "supabase-migrations")`. A folder entry is classified by matching the entry itself and the probe `<entry>x`, and (GOO-867) by every class whose `^`-anchored pattern starts with a literal path under the entry (`frontend/src/types/` holds `frontend/src/types/generated/`). GOO-878: it is also in each class that names a file by its name alone (`(^|/)package\.json$`, `conftest.py`, `pytest.ini`, `tsconfig*.json`, `Makefile`) when such a file is inside the folder on disk (`_folder_files`: the job's worktree, else REPO; `.git` and `node_modules` not walked), and in all of them when the folder is on neither, is a symlink, cannot be read whole, or holds more than `PAR_FOLDER_SCAN_MAX` entries. Anything it misses is caught as drift at the commit.

### 2.5 Local files (per Mac, under `~/.claude/factory/`)

| File | Format |
|---|---|
| `parallel.mode` | `off`, `shadow`, or `on <slots> <YYYY-MM-DD>`. Absent, unreadable or malformed means `off`. Written through `parallel.mode.<pid>.tmp` and a rename. |
| `parallel-log.jsonl` | One JSON object per line: `{"at", "host", "mode", "kind", "job", "sid": <sha1 of the session id, 8 chars>, ...}`. `kind` is one of `slot`, `claim`, `would`, `drift`, `late`, `wait`, `wake`, `wake-no-ff`, `invariant`, `refuse-migration`, `record-error`. One `write()` per row, at most 4000 bytes, repo-relative paths only. |
| `parallel.lock`, `git.lock` | Empty files, `fcntl.flock`. Never opened in mode `off`. |

## 3. Steps

### Step 0: Stage 0 spikes (no helper code)

Folder: `~/.claude/factory/parallel-stage0/` (scripts, raw output) and `parallel-stage0/result.json` (one object per spike: `criterion_met`, numbers, the decision it feeds). The scratchpad's `stage0/` belongs to the verifier; do not reuse it.

| Spike | Script and method | Feeds |
|---|---|---|
| S1 | `s1.sh`: two `git worktree add --detach` trees under the scratchpad; two `uv venv` plus installs at once (cold: `UV_CACHE_DIR` set to an empty folder; warm: default), three times; two `pnpm install --frozen-lockfile --prefer-offline` at once, three times. | pass or stop |
| S2 | `s2.py`: a bare scratch remote plus a clone with worktrees (never the real `.git`), 20 rounds per mix, with and without a `flock`. Also record the wall time of 20 real `git fetch origin develop` runs and of a detached `worktree add` in the real repo. | the retry line for the builder and the review loop; whether 60 s fits; Q4 |
| S3 | `s3.py`: sample `usage/<session>.json` of the live loop session every 5 min for 24 h: age, both windows present. | D9: keep or drop "both windows" **before step 5 is built** |
| S4 | By hand in the sandbox, after step 6: two herdr agents, `factory-up --dry-run` then a real run; `F active` from both; `F reopen` then `F claim` against `F active`. | step 7 done-check |
| S5 | `s5.sh`: two `factory-related-tests --check` runs at once on two existing job worktrees; one `next dev` plus browser beside one backend run; one Playwright call with `PORT` and `BASE_URL` and no server. `lsof -iTCP:3000 -iTCP:8000 -sTCP:LISTEN` during each. | R11; the related-tests timeout metric |
| S6 | `s6.py`: against one test issue in Linear, write a document with two lists of 40 paths, read it back, measure its size; replay one job's helper calls twice at once; count requests per hour. | the 14 KB guard |

Done-check: `result.json` holds S1, S2, S3, S5 and S6 with `criterion_met`; the owner has answered D9 from S3; the constants `PAR_GIT_TIMEOUT` and the 14 KB guard are confirmed or changed in writing. S4 is filled in after step 7.

### Step 1: temp names, the two locks, the git timeout

Helper changes:

- New constants block after line 199 (before the verifier block): everything in spec 8.1.
- `par_mode() -> tuple[str, int, str | None]`: reads `PAR_MODE_FILE`; returns `("off", 1, None)`, `("shadow", 1, None)` or `("on", slots, date)`. Modelled on `verify_mode` (1310-1321). Anything else is `off`. It lands here because the locks need it; the command is step 2.
- `write_local` (729): temp name `job.json.<pid>.tmp`. `write_targets` (890): `factory-targets.json.<pid>.tmp`. Both in every mode.
- `class _FileLock`: one module-level file descriptor and a depth counter per lock. `__enter__` reads the mode once: `off` is a no-op (the file is never opened). Otherwise `flock(LOCK_EX | LOCK_NB)` in a 0.2 s poll until `PAR_LOCK_WAIT`, then `die("lock busy; run again", 5)`. `__exit__` releases at depth 0 only when this entry took it. Instances: `par_lock()` and `git_lock()`.
- Order guard: entering `par_lock` while `git_lock` is held and `par_lock` is not raises `RuntimeError` (exit 6). It is a helper bug by definition.
- `git()` (473-485), modes `shadow` and `on` only:
  - writer test `_git_writes(args)`: `fetch`, `push`, `worktree add|remove|prune`, `branch -D`, `branch --unset-upstream`. Writers run inside `git_lock()`.
  - network test: `fetch`, `ls-remote`, `push` get `PAR_GIT_TIMEOUT`. Run through `Popen(start_new_session=True)`; on a timeout kill the process group, then `die("git remote unreachable (...); run again later", 5)` with today's text.
  - mode `off`: the body is today's `subprocess.run` call, unchanged.
- `cmd_push` (8050): the direct `git push -u` goes through a small `_git_run(args, cwd, net=True)` that applies the same lock and timeout and returns the `CompletedProcess`; the failure text stays `push failed: ...`.
- `cmd_gc` (9102): the direct `git worktree remove` takes `git_lock()`. A busy lock makes that one worktree a `keep worktree ...: lock busy` line, not an exit 5 for the whole gc.
- `verify_worktree_add` (5211, 5215) and `verify_worktree_remove` (5240, 5243): see Q4. Recommended: lock them too.

Tests (`test_parallel.py`):

| Test | Asserts |
|---|---|
| 39 `test_temp_files_carry_the_process_id` | Both temp names contain `os.getpid()`; in mode absent, `off`, `shadow`, `on`. |
| `test_two_processes_write_job_json_without_mixing` (race) | Two `par_driver` processes each call `write_local` 200 times; a third reads in a loop: every read parses, and no `.tmp` file is left. |
| `test_mode_file_absent_garbled_or_unknown_is_off` | Parametrized: no file, empty, `on`, `on 3 2026-11-26`, `on 2 notadate`, binary bytes. |
| `test_lock_is_a_noop_and_opens_no_file_when_off` | A spy on `builtins.open` and `os.open` sees neither lock path. |
| `test_lock_is_reentrant_within_one_process` | Nested `par_lock()` returns at once; released only at depth 0 (a second process gets it only after the outer exit). |
| 42a `test_locks_and_git_timeout` (lock part) | `PAR_LOCK_WAIT` 2 s. A child process holds `git.lock`: `F.git("fetch", ...)` exits 5 with `lock busy`; `F.git("diff", ...)` and `F.git("rev-parse", ...)` run. A fake `git` that sleeps makes a fetch exit 5 after `PAR_GIT_TIMEOUT` (patched to 1 s), and the child process group is gone. |
| `test_git_lock_wraps_only_the_writers` | Parametrized over 12 argument lists; a spy records which took the lock. |
| `test_lock_is_released_when_its_holder_dies` | SIGKILL the holding child; the next acquire succeeds within 1 s. |
| `test_lock_order_violation_is_an_internal_error` | `git_lock` then `par_lock` raises. |
| 1 (first part) | The differential harness: load `factory.pre-parallel` as `F0` and the new helper as `F`, run the same scripted calls against two `FakeLinear` stores with `time.time`, `os.urandom` and `now` frozen, and compare stdout, stderr, exit code and stored documents. In this step it covers `init`, `claim`, `active`, `set`, `commit`, `push`, `reopen`, `claimable`, `list`, `gc`, `stats`, `doctor`. A subprocess spy asserts git gets no `timeout`. |

Done-check: the full existing suite passes with no mode file; the new tests pass; `grep -n '\.tmp"' factory` shows no fixed name in `write_local` or `write_targets`.

### Step 2: `F parallel`, the mode file, `F doctor`

- `cmd_parallel(argv)`, modelled on `cmd_verify_mode` (1695-1720). Usage errors exit 2 before the owner check: unknown word, `--slots` without `on`, a value outside 0 to `PAR_SLOTS_MAX`. Not the owner: exit 1, `only the owner sets the parallel mode, from their own terminal`. No Linear call on any path. Prints `{"mode", "slots", "since", "host", "version"}`; `slots` is `null` outside `on`.
- `on` when the mode is already `on` keeps the stored date and changes only the slots (Q3).
- `cmd_doctor` (9772-9785): keep the list from `STORE.list()` (today only its length is used) and add `out["parallel"] = par_doctor(jobs or None)`: `mode`, `slots`, `since`, `version`, `free_gb`, `waiting` (id, holder, hours), `migration_holders` (unmerged jobs that hold a migration class), `warnings`. With Linear down the first five still print. The exit code stays Linear's.
- `main()` (9793 onward): `parallel`. Docstring: the new command.

Tests: 2 `test_parallel_mode_is_set_only_by_the_owner` (a `STORE` that raises on any call proves no Linear call); `test_parallel_prints_mode_slots_since_host_version`; `test_parallel_on_keeps_since_when_only_slots_change`; `test_parallel_usage_errors_exit_2`; `test_doctor_has_the_parallel_block_and_keeps_its_exit_code` (Linear offline: exit 1, block present).

Done-check: from a real terminal in the sandbox, `F parallel shadow`, `on --slots 2`, `on --slots 0`, `off` each print the expected JSON and leave the expected file; from a Claude session each write exits 1.

### Step 3: the `## Files` parser, `F files` (static part), classes, relation; spec-writer text

New pure functions (no Linear, no lock):

| Function | Does |
|---|---|
| `files_parse(text) -> (entries, spec_sha)` | 2.1. No entry: problem `no entry`. |
| `files_normalize(entries) -> (paths, problems)` | Spec 3.2 step 2: absolute, `..`, wildcard, white space, over 200 characters, `HOME_PATH` (7642). Strips a leading `./`. Drops duplicates by lower-cased path. |
| `files_exist(paths, base_sha) -> problems` | `git cat-file -e <base_sha>:<path>`; else the first two segments must exist. Folder entries use the same two-segment rule (appendix 6). |
| `files_exclusive(paths) -> bool` | A folder entry under 3 segments, or more than 40 entries. |
| `files_expand(paths) -> implied` | Any `package.json` adds `pnpm-lock.yaml`, `pnpm-workspace.yaml` and `.npmrc` (GOO-900); the contract pair adds each other. |
| `par_classes(paths) -> {"single", "wide", "ui"}` | 2.4, plus `UI_PATH` and `UI_EXCLUDE` (195-199). |
| `covers(a, b) -> bool` | Same lower-cased path, or a folder entry is a prefix. |
| `job_state(d, t) -> str` | `running`, `queued-here`, `queued-away`, `waiting`, `parked-commits`, `none`. Uses `is_running` (step 6 moves it under the lock; the function itself lands here). |
| `claim_of(d, cache) -> dict \| None \| "unknown"` | Spec 4.1. Sources for a real set, in order (appendix 7): `files.actual`; the local branch (`git diff --name-only --no-renames <merge-base> <branch>` in `REPO`); for a job with a PR, `gh pr view --json files` once per command; else unknown. |
| `unmerged(d, cache) -> bool` | Appendix 1: the Linear phase; for a parked holder with a PR one `gh pr view --json state` per command, cached; a failed read means unmerged. Used by `F slot`, `F files`, `F commit`, `F doctor`. |
| `relation(mine, holder, holder_claim, gate, t) -> dict \| None` | Every cell of spec 4.3. `gate` is `claim` or `admit`. Returns `{"job", "strength", "kind", "paths"}`. Honours `overlap_ok`. |

`cmd_files(job)` in this step: mode `off` prints `{"mode": "off"}` and exits 0 before it touches any file or the store. Modes `shadow` and `on` run steps 1 to 6 and print the result; in `on` a problem exits 2 with the list. Step 7 (claim or park) arrives in steps 5 and 6.

`HELPER_KEYS` (8167): add `files`, `waits_on`, `waiting_since`, `overlaps`. `OWNER_KEYS` (8174): add `overlap_ok`. `cmd_set` stores `overlap_ok` as a list (the generic branch at 8280 would store a string).

Agent text, `agents/factory-spec-writer.md` (build on the version `stage-gaps` installs; it edits the same `## Rules`):

- In the template, after the `## Acceptance criteria` block (52-56): the `## Files` block of 2.1.
- Under `## Rules` (91-116): the four rules of spec 3.1, with the appendix 8 change: a model change lists the folder entry `backend/alembic/versions/`, never a guessed revision file name.

Tests: 5, 6 (with the appendix 6 case: a new folder two levels deep is accepted), 7, 8, 9, 11 (parametrized over every cell of 4.3), 12, 13, 14, 15, 16 (relation part), 17, 18 (relation part), 47 (static part). Added:

| Test | Asserts |
|---|---|
| `test_files_mode_off_touches_nothing` | With the mode absent and `off`: `STORE` and `Path.read_text` both raise if called; exit 0, `{"mode": "off"}`, on a missing, a malformed and a good spec. |
| `test_relation_on_a_fixture_of_past_job_sets` | A small fixture (`tests/fixtures/parallel/past-sets.json`, 6 sets built by hand from P8: the contract pair, a workflow file, `main.py`, two UI sets, one docs-only pair) gives the expected hard and soft pairs. The probe folder `parallel-probe/` named by the spec no longer exists, so P9's 35 of 210 cannot be replayed. |
| `test_claim_of_falls_back_to_branch_then_pr_files_then_unknown` | Appendix 7, each source in turn; a failed `gh` read gives unknown. |
| `test_unmerged_reads_github_once_and_a_failed_read_is_unmerged` | Appendix 1. |
| `test_spec_writer_text_has_the_files_section_and_rules` (`test_parallel_text.py`) | The staged agent file contains the section and the folder rule for Alembic. |

Done-check: all of the above pass; `F files` on five real past specs (read-only copies) with a `## Files` section added by hand parses, classifies and expands as expected.

### Step 4: the real set in `F commit`, the log, `F stats`

- `real_set(wt) -> (paths, head)`: `git merge-base origin/develop HEAD` taken fresh (no fetch), then `git diff --name-only --no-renames -z <mb> HEAD`, minus `PAR_IGNORE`.
- `par_log(kind, **row)`: 2.5. Never raises: an `OSError` is swallowed.
- `par_fit(d)`: the 14 KB guard (2.2).
- `cmd_commit` (7872-7962), modes `shadow` and `on`: after the two prints at 7961-7962, call `par_record_commit(d, wt)`. It sets `files.actual`, `actual_head`, `drift`, grows the claim, recomputes the classes, records late overlaps under `overlaps`, saves once and logs `drift` and `late` rows. The whole call sits in `try/except (SystemExit, Exception)`: a failure prints `factory: the real file set was not recorded (...)` to stderr, logs `record-error` and leaves the exit code 0.
- **Plan around N1 (staged).** After a re-spec the staged helper may answer `already committed` instead of `nothing to commit`. The record call goes into one small function that both successful exits call. Do not copy or depend on the staged code; find its exit at build time.
- `cmd_stats` (8731-8755): in modes `shadow` and `on` add `"parallel": par_stats(jobs_seen)`. Mode `off` prints no such key (goal 3). Metrics: every row of spec 10.2 and 10.3 that reads the log or the documents. The pair truth uses `git merge-tree --write-tree` and `git commit-tree` as in 10.2, in both orders, at most 200 pairs, each git call with a 30 s timeout; a skipped pair is counted as skipped.

Tests: 19, 20, 23, 24, 46, 47 (document part). Added:

| Test | Asserts |
|---|---|
| `test_stats_has_no_parallel_block_when_off` | Byte-equal to `F0`. |
| `test_log_rows_are_single_lines_with_repo_relative_paths` | No `/Users/`, no port, at most 4000 bytes. |
| `test_two_processes_append_log_rows_without_interleaving` (race) | Two `par_driver` processes, 500 rows each: 1000 lines, all valid JSON. |
| `test_claim_goes_exclusive_past_14_kb` | Lists dropped, `spec_sha` and `claimed_at` kept. |
| `test_record_runs_when_the_head_is_ahead_and_nothing_is_staged` | Whatever the exit of the first call, the next `F commit` records the set. |
| `test_commit_output_is_unchanged_in_shadow` | stdout equals `F0`'s. |

Done-check: on a scratch repo, a commit, a develop merge and a rename each give the expected `files.actual`; `F stats` prints the block in `shadow` and not in `off`.

### Step 5: shadow wiring; the skill text

Helper:

- `par_usage(sid) -> dict`: its own reader of `usage/<sid>.json` for the second-job rule: fresh within `USAGE_MAX_AGE` (9210), both windows of `PAR_LIMITS_EXTRA` present with a future reset, each under its limit. It does not call `budget_state()`, whose body `stage-budget` is changing. For `FACTORY_BUDGET_LIMITS` see Q5.
- `free_gb()`: `shutil.disk_usage` on `FACTORY` (the pattern at 6191).
- `is_running(d, t)`, `running_here(jobs, t)`, `running_all(jobs, t)`: a job homed here runs when its lease has a holder and `time.time() < lease_expiry(d)` (1007-1012). A job homed elsewhere runs while its lease is live or lapsed for under `PAR_STALE_HOLDER_H`, or was written (`updated_at`) within it.
- `admit(d, jobs, new, sid, t) -> (bool, str)`: spec 5.1 steps 1 to 3. Pure: it reads what it is given plus disk and usage. In this step it is used for advice and log rows only.
- `invariant(jobs, t) -> list`: spec 9.2.
- `cmd_slot(argv)`: spec 8.2 steps 1 to 7. Mode `off` uses `cached_jobs()` (897-904) only, makes no Linear call and writes no log row. It takes no lock and no lease in any mode.
- `cmd_files` step 7 for `shadow`: `take_lease(d)` (appendix 3: exit 3 when another session holds it); `with par_lock():` reload, one `all_jobs()`, relations; always write the claim with `claimed_at`; log `claim`, a `would` row per hard relation, and a `would` row against the job that ran just before on this Mac as if it still ran (the newest other job homed here by `updated_at` that has a `files` object); log one `slot` sample. Exit 0 except the store's 3, 4 and 5.
- `cmd_commit` in `shadow`: one `slot` sample per commit, and `would` rows for a late overlap and for a migration refusal.
- `cmd_active(rest)`: parse `--slot K`. In this step: K of 2 or more in modes `off` and `shadow` first hands back a job whose lease is `mine` (appendix 2), else prints `{"idle": "parallel off"}`, exit 1. K = 1 runs today's body untouched.
- `main()`: `slot`, `files`, `active` with its arguments. Docstring.

Skill text. `skills/swe-factory/SKILL.md` (all of it lands here; the text is the same in every mode):

| Where (current lines) | Change |
|---|---|
| Inputs, 88-93 | `/swe-factory next [--slot K]`. |
| Ground rules, the lease, 109-119 | In mode `on` only `F init`, `F active`, `F claim` and `F wake` take a lease; exit 3 also means "no room to drive it now". |
| Step 1, 164-168 | `--parallel` has no effect while parallel mode is on; `INIT: REFUSED <reason>` in a manual run is reported to the user. |
| Step 2b table, 195-200 | Exit 0: run `F files <id>` first. New rows for `F files`: 0 set `phase=build round=1`; 1 parked as waiting, comment the waiting line, stop; 2 spec writer once more, then DEFECT; 3 stop touching the job; 4 stop the pass; 5 run again at most twice. |
| Resuming a job, 707-720 | A manual resume runs `F claim <id>` first for an active job, and after `F reopen` for a parked one; drive only on exit 0. New row: `blocked` with `waits_on`: `F wake <id>` (0 continue at `spec`; 3 report "no room"; 1 report the message) (appendix 4). |
| Autonomous step 1, 737-749 | `F active [--slot K]`; the mode-on reading of exits 1 and 3; exit 3 prints the ids under `running`. |
| New step 2b, after 750-760 | `F slot [--slot K]` with every exit rule of spec 5.7. Appendix 5: before `F wake`, run step 6's Linear-side checks on the waiting job's issue, except In Progress. Appendix 9: `F slot` exit 2 stops the pass and reports; a `F wake` exit 2 is retried once in the next pass, and the hold is set on exit 1 with the job still `blocked` or on a second exit 2. |
| Step 7, reopen, 849-865 | After `F reopen` exit 0: `F claim <job>` at once, then In Progress and the comment whatever it answered. Claim exits 0 continue; 1, 2, 3, 4, 5, 6 stop the pass. |
| Step 7, a free id, 866-878 | `F init` exit 1, whatever the text: print `Factory paused: <message>`, stop the pass. Never add `--parallel`. |
| Pacing, 901-905 | Parked as waiting, `F init` exit 1 and `F claim` exit 3 all wake in 60 s. |
| Inventory, 907-914 | `F slot`, `F parallel`, and where waiting jobs show. |

`skills/swe-review/SKILL.md`, "Stale" (509-511): waiting jobs older than 24 h, each as `<id> waits on <holder> since <time>; wake it on <home> with /swe-factory resume <id>`. Nothing else changes.

Tests: 1 (complete for `slot`, `files`, `active --slot`), 3, 4 (reopen, claim and init part), 44 (advice part), 45 (the row and the `new: false`). Added:

| Test | Asserts |
|---|---|
| `test_slot_takes_no_lock_and_no_lease` | A child holds `parallel.lock`: `slot` still answers; no lease changes. |
| `test_shadow_files_logs_would_wait_against_the_job_before_as_if_it_ran` | The `would` row names the earlier job. |
| `test_shadow_samples_a_slot_at_files_and_at_commit` | Two `slot` rows with usage and `free_gb`. |
| `test_shadow_files_exits_3_only_for_another_sessions_lease` | A free lease is taken, as today. |
| `test_active_slot_2_hands_back_my_job_when_off` | Appendix 2. |
| `test_skill_text_contract` (`test_parallel_text.py`) | The staged skills contain: `F slot`, `F files <id>`, `F claim <job>` in the reopen step, `F wake`, the init exit 1 rule, `Never add `--parallel``; and the review skill names waiting jobs under Stale. |

Done-check: a scripted pass (the calls of spec 5.7's table "A pass with the mode off", in order) gives byte-equal results to `F0` with the mode absent and `off`, and in `shadow` the same exits plus log rows. The owner's D9 answer from S3 is applied to `par_usage` before this step closes.

### Step 6: mode `on`

`take_lease(d, acquire=False)` (1029-1049). After `st` is computed: in mode `on`, with `st` in (`free`, `stale`) and `acquire` false, `die("job <id> has no live lease: F claim <id> takes it when there is room", 3)`. The owner (no session id) still returns at 1033. State `mine`, and modes `off` and `shadow`: unchanged.

Audit of the 20 call sites:

| Call site | Lines | `acquire` |
|---|---|---|
| `cmd_claim`, `cmd_active`, `cmd_init`, new `cmd_wake` | 1056, 1093, 1206 | **True**, after `admit` under `par_lock` |
| `record_plan_dispute`, `record_plan_problems` | 1566, 1687 | default; both catch `SystemExit` already |
| `verify_pin`, `cmd_diffbase`, `cmd_xreview`, `cmd_verify_env` (3), `cmd_verify_collect`, `cmd_commit`, `cmd_push`, `cmd_pr_create`, `cmd_pr_edit`, `cmd_set`, `cmd_escalate`, `cmd_canary` | 1664, 1879, 2060, 6103, 6113, 6164, 7564, 7878, 8023, 8084, 8127, 8307, 8328, 8617 | default: exit 3 on a free or stale lease in mode `on` |
| `cmd_adopt` | 9626 | default; owner only, so no lease is involved |

Other changes:

- `cmd_claim` (1052-1058), mode `on`, lease `free` or `stale`, a session caller: `with par_lock():` load, phase check, one `all_jobs()`, `admit`; a refusal is exit 3, `no room to drive <job> now: <reason>`; else `take_lease(d, acquire=True)`, save. Every other case: today's body.
- `cmd_active` (1070-1097), mode `on`: under `par_lock`. First a job whose lease is `mine`, in every mode and for every K, with no `admit` (appendix 2). Then K above `max(slots, 1)`: exit 1, idle. Then the `free` and `stale` jobs in today's order (rank, id; 1088-1089): the first that passes `admit` gets the lease and is printed, exit 0. Else exit 3 when `max(slots, 1)` jobs run here, exit 1 otherwise. The JSON adds `running` and `deferred` (id and reason).
- `cmd_init` (1130-1230), mode `on`: `git fetch` first (it stays at 1177 in modes `off` and `shadow`, so their order is untouched). Then `with par_lock():` from `all_jobs()` (1149) to `init_rival` (1211), including the rollback paths. The refusal at 1150-1155 becomes one `admit(None, jobs, new=True)`; a refusal prints `INIT: REFUSED <reason>` on stdout and exits 1 before anything is created. `--parallel` prints `--parallel has no effect while parallel mode is on` to stderr. `take_lease(data, acquire=True)`.
- `cmd_set` (8222-8317), mode `on`, after the lease at 8307: `spec` to `build` needs `files.claimed_at` and `files.spec_sha == ` the hash of the current section (appendix 8). Exit 1, `job <id> has no current claim: run F files <id>`.
- `cmd_files` step 7 for `on`: `take_lease(d)` (must be `mine`, appendix 3); `with par_lock():` reload, one `all_jobs()`, the full table of 4.3 with `unmerged()`. No hard relation: write `claimed_at` and `overlaps`, save, log `claim`, exit 0. A hard relation: 2.3 in one save, log `wait`, print `{"wait": {"on", "why"}}`, exit 1. Outside phase `spec`: see Q2.
- `cmd_wake(job)`: spec 4.6 steps 1 to 6. Fetch before the lock. In mode `off` no lock and the one-job rule; `shadow` the lock and the one-job rule; `on` the lock and `admit` steps 1 and 2. Fast-forward only when `git rev-list --count origin/develop..HEAD` is 0 and `git status --porcelain` is empty; else log `wake-no-ff`. One save: phase `spec`, round 0, `waits_on` and `waiting_since` removed, `verify_pin` and `verify_reproducible` removed (as `reopen --to spec` does at 8495-8496), the lease through `take_lease(d, acquire=True)`, the port repair of 8480-8482. `reopens` is not touched.
- `cmd_reopen` (after the phase check at 8413), mode `on`: a waiting job exits 1, `job <id> waits: only F wake sends it back`.
- `cmd_commit`: the migration refusal goes after the `mine` block (7945) and before `scan_diff` (7949). Paths: `mine` during a merge, else `seen`, deletions left out. It applies only when the claim (`predicted` plus `implied`) holds no path of that migration class (appendix 8), another unmerged job holds the class (`unmerged()`), and that job is not in `overlap_ok`. It reads `all_jobs()` only when such a path is present. On a refusal: `unstage()`, the text of spec 4.5, exit 1. After the stat (7962): the `FILES:` and `OVERLAP:` lines.
- `make_agent_env` (6184-6196): the port pick and the first record write run inside `par_lock()` (spec 5.4). `seed_tiktoken` (5075-5090): seed into `cache/tiktoken.<pid>.tmp/` and rename the file into place (spec 7).
- `main()`: `wake`. Docstring: all four commands, `active --slot`, and the mode-on meaning of exit 3.

Tests: 4 (wake part), 10, 16 (the `set` part), 21, 22, 25, 26, 27, 28, 29, 30, 31, 32, 33, 34, 35, 36, 37, 38, 40, 41, 42b, 43, 44, 45. Added, for the appendix and for races:

| Test | Asserts |
|---|---|
| `test_wake_then_files_claims_when_the_holder_merged_on_github_but_linear_says_pr_open` | Appendix 1: no park-wake loop, `waiting_since` not reset. |
| `test_active_slot_2_hands_back_my_job_after_the_kill_switch` | Appendix 2, added to 32 and 43: a slot-2 session keeps its job after `off` and after `--slots 1`. |
| `test_files_exits_3_without_my_lease` | Appendix 3: a job another session took over is neither claimed nor parked. |
| `test_build_guard_needs_claimed_at_not_only_a_matching_sha` | Appendix 8. |
| `test_listed_migration_folder_is_never_refused_at_the_commit` | Appendix 8. |
| `test_waiting_cap_counts_this_macs_waits` | Q6. |
| `test_two_claims_for_the_last_slot_exactly_one_wins` (race) | Two `par_driver` processes behind a barrier file: exits are {0, 3}; one lease in the store. |
| `test_two_inits_never_share_a_port_block_or_a_job_id` (race) | Two processes, disjoint requests: two jobs, ports differ by at least 3. |
| `test_two_files_claims_on_one_file_one_parks` (race) | Exits {0, 1}; the parked one has no `claimed_at` and names the other in `waits_on`. Never {0, 0}. |
| `test_active_from_two_sessions_hands_each_job_once` (race) | Two queued disjoint jobs, two sessions: each gets a different job. |
| `test_claim_after_reopen_against_active_one_driver` (race) | Session A `reopen` then `claim`, session B `active` at the same moment: exactly one holds the lease; the other exits 3 or gets another job. |
| `test_kill_switch_between_two_acquisitions` (race) | Process A holds `parallel.lock` in mode `on`; the mode file flips to `off`; process B's `claim` returns without waiting, by today's rules. No deadlock, no exit 6. |
| `test_gc_beside_init_takes_turns_on_git_lock` (race) | `gc --apply` removing a worktree while `init` adds one: both end 0 or the gc line says `lock busy`; never a git ref-lock error. |
| `test_owner_is_never_refused_by_a_lease_in_mode_on` | The owner's `set` on a queued job works. |
| `test_list_output_is_the_same_in_every_mode` | Including a waiting job. |
| `test_gc_leaves_a_waiting_job_and_its_worktree` | A waiting job is not closed, and its worktree stays. |
| `test_tiktoken_seed_is_an_atomic_rename` | Two seeds at once leave one complete file. |

Done-check: acceptance criteria 3 to 11 of spec 11.2, each by a scripted run through `par_driver` in a sandbox; the full suite passes; the differential test 1 still passes with the mode absent and `off`.

### Step 7: `factory-up`, the second loop, builder and reviewer text

`bin/factory-up`:

- `LOOPS` (31-35) keeps its three entries. New `EXTRA = {"name": "factory-2", "label": "factory-2", "prompt": "/loop /swe-factory next --slot 2"}`.
- `parallel_slots() -> tuple[str, int]`: runs `<bin>/factory parallel` and parses the JSON. Any failure (non-zero exit, bad JSON, timeout of 20 s) is `("off", 0)`. It never parses the mode file itself.
- In `main()` (110-131) the loop list is `LOOPS + [EXTRA]` only when the mode is `on` and slots are 2 or more. Otherwise `factory-2` is not started, not re-prompted and not touched; when the agent exists, one log line `factory-2: parallel is <mode>; left alone`.
- The watchdog still kills nothing. `--dry-run` shows the decision.

Agent text (build on what `stage-gaps` installs; it stages the same agent files and both skills, so the step 5 skill edits are also made on its installed version):

- `factory-builder.md`: after "Make the simplest change" (62-63), the `## Files` rule of spec 8.5. At the dev-server text (186-192), the Playwright line. In "Conflict rework" (160), the fetch retry line only if S2 counted failures.
- `factory-reviewer-ui.md` (49-62) and `factory-reviewer-ux.md` (47-58): the Playwright line.

Tests (`test_up.py`, with `herdr` and `subprocess.run` faked):

| Test | Asserts |
|---|---|
| `test_second_loop_starts_only_when_on_with_two_slots` | Parametrized: absent, `off`, `shadow`, `on 0`, `on 1` start nothing; `on 2` starts `factory-2` once with the exact prompt. |
| `test_second_loop_is_never_started_twice` | The agent exists: no `agent start`, in two runs in a row. |
| `test_second_loop_is_left_alone_when_the_mode_is_off` | Present and idle for over 2 h: no re-prompt. |
| `test_a_failed_parallel_read_means_no_second_loop` | Exit 6, bad JSON, timeout. |
| `test_two_watchdog_runs_do_not_overlap` | The `.up.lock` folder: the second run returns at once. |
| `test_agent_text_contract` (`test_parallel_text.py`) | The three agent files contain the Playwright line with both variables and "never ... 3000 or 8000"; the builder has the `## Files` rule and the migration sentence. |

Done-check: `factory-up --dry-run` in the sandbox under four mode states prints the expected plan; S4 is run and recorded in `parallel-stage0/result.json`.

### Step 8: install, mode-off pass, shadow

See sections 5 to 7. Done-check: both Macs print the same `PAR_VERSION` in `F doctor`; the mode-off pass by hand matches spec 5.7's table; the tester report (section 7) has no open FAIL; `F parallel shadow` is set on both Macs in a later quiet window.

## 4. Appendix minors: where each is fixed

| Minor | Fix | Step |
|---|---|---|
| 1 merged state read from two places | `unmerged()` used by `slot`, `files`, `commit`, `doctor` | 3, 6 |
| 2 `active --slot K` idles too early | `mine` first, in every mode and for every K | 5, 6 |
| 3 `F files` has no lease check | `take_lease(d)` before its read; exit 3 in the skill table | 5, 6 |
| 4 waking on a Mac with no loop | manual `/swe-factory resume <id>` runs `F wake`; the review loop's stale line names it | 5 |
| 5 a wake skips the Linear-side checks | step 2b runs step 6's checks first | 5 |
| 6 folder existence check | the two-segment rule for folders | 3 |
| 7 real set of old parked holders | `claim_of` source order | 3 |
| 8 build guard and migration refusal | `claimed_at` required; class-level compare; folder entry for Alembic | 3, 6 |
| 9 exit coverage and wording | skill rows for `claim` 1 and 2 and `slot` 2; shadow `files` exits 0 except 3, 4, 5 and takes `parallel.lock`; one retry of a wake exit 2; the waiting cap scope (Q6); the timeout stays 60 s unless S2 says otherwise | 5, 6 |

## 5. Open questions (real gaps only)

1. **Q1. The sandbox.** The task names a "FACTORY_HOME sandbox", but the helper has no such variable, and `HOME=<sandbox>` would also move the tester session's own Claude config. **Recommended:** no new production variable. The tester and the race tests use `tests/par_driver.py`, which patches the helper's paths and installs a file-backed store, exactly as the unit tests patch them. `FACTORY_HOME` is still exported so the two hooks follow. Alternative: add `FACTORY_HOME` and `FACTORY_REPO` to the helper; it is a new way for a session to point the helper at a folder with its own `parallel.mode`.
2. **Q2. `F files` outside phase `spec`.** The spec does not say. In mode `on` a call on a job in `build` with a hard relation would park a job that has commits, which v1 forbids (section 4.6). **Recommended:** outside `spec`, with a current claim print `{"claim": "kept"}` and exit 0; without one exit 2, `job is <phase>: F files runs in the spec stage`. It never parks outside `spec`.
3. **Q3. The `on` date.** "`on` stores today's date", and "jobs created before that date need no claim", but no helper rule in 8.3 reads the date, and `F parallel on --slots 0` on a Mac that is already `on` would reset it. **Recommended:** the date is kept when only the slots change; the build guard applies to every job that is in `spec` (such a job simply runs `F files`); the date is used only to window `F stats`.
4. **Q4. Git writers that P20 misses.** The verifier's worktree add and remove (5204-5243), the canary worktrees (8634-8713) and `fetch_pr_head` (6267) write the shared `.git`. The calls through `git()` get `git.lock` automatically. The direct `Popen` at 5215 can run for `VERIFY_WT_ADD_TIMEOUT` (300 s), longer than `PAR_LOCK_WAIT` (120 s). **Recommended:** lock it too, measure a detached `worktree add` in S2, and count the resulting exit 5s in the shadow hygiene row. If S2 shows adds over 60 s, raise `PAR_LOCK_WAIT` rather than leave the writer unlocked.
5. **Q5. `FACTORY_BUDGET_LIMITS` and the second job.** The staged knob changes the first-job limits. The spec fixes the second-job limits as constants. **Recommended:** the knob never loosens the second job: per window the second-job limit is `min(PAR_LIMITS_EXTRA, the first-job limit in force)`.
6. **Q6. Scope of the waiting cap.** Appendix 9 asks for it and gives no answer. **Recommended:** `PAR_MAX_WAITING` counts waiting jobs homed on this Mac. A job waiting on the MacBook Pro has no loop to wake it (appendix 4) and would otherwise shut the Mac mini's second slot for good.
7. **Q7. `F init` beside a queued job.** `admit` counts running jobs only. Today's guard (1150-1155) refuses while any job is unfinished. In mode `on` a manual `/swe-factory <request>` that skips `F active` can start a new job while a queued job homed here waits, which breaks the reason given in 4.3 ("the dispatcher drives them before anything new"). **Recommended:** for a new job, `admit` also says no while a queued job homed here would itself pass admission now, with the reason `drive <id> first`. The loop never meets it, because its step 1 already took that job.

Defaults taken without a question (say so if any is wrong): `INIT: REFUSED` goes to stdout as one line; `F stats` prints no `parallel` key in mode `off`; `F list` is unchanged; `F parallel` prints `"slots": null` outside `on`; a repo-root file entry (one segment) passes the existence check without a parent test; `admit` runs for `F init` whoever calls it, the owner included; test 1 compares against `factory.pre-parallel` loaded side by side, not against a frozen recording, so it stays valid after `stage-budget` and `stage-gaps`.

## 6. Install order, rollback, and how each mode is proven

### 6.1 Install (Mac mini first)

Preconditions: `stage-budget` and `stage-gaps` are live and their tests pass; live md5s equal `stage-parallel/BASE.md5`; `F list` shows no active job with a live lease from **any** session, manual `--parallel` runs included; `F parallel` does not exist yet, so the mode is off by absence.

1. Back up every file that will change to `~/.claude/factory/backup-<date>-parallel/`, and copy the live helper to `bin/factory.pre-parallel`.
2. Tests and `conftest.py`, then run the suite against the staged helper (`FACTORY_BIN`).
3. The helper: copy to `bin/factory.new`, then one `mv` onto `bin/factory`. From here the old skill plus the new helper is mode-off behaviour.
4. `bin/factory-up` (same copy and `mv`).
5. Agents: spec writer, builder, UI reviewer, UX reviewer.
6. Skills: `swe-factory`, then `swe-review`. The skill goes after the helper because the old helper answers `F slot` and `F files` with a usage error.
7. `F doctor`: `parallel.mode` off, `PAR_VERSION` 1. Then the mode-off pass by hand (spec 11.1) on test issues.
8. The MacBook Pro: a bundle in the form of `staging/mbp-bundle-2026-11-25` (`MANIFEST.tsv`, `install.sh`, `rollback.sh`); the same order; `F doctor` must print the same `PAR_VERSION`.
9. In a later quiet window: `F parallel shadow` on both Macs.
10. Stage 2 (`on --slots 2` on the Mac mini, `on --slots 0` on the MacBook Pro) only after the shadow targets hold, the verifier's shadow window is read (D15; `verify.mode` is `off` today) and the owner decides.

### 6.2 Rollback

Reverse order, and the mode first:

1. `F parallel off` on both Macs, from the owner's terminal.
2. Let the loop wake every waiting job (`F slot`, `F wake`), or the owner runs `F wake <id>`. Check: `F doctor` lists no waiting job.
3. Stop the `factory-2` herdr agent by hand (the watchdog never kills) and restore the old `factory-up`.
4. Restore the skills, then the agents, then `mv bin/factory.pre-parallel bin/factory`. Skills first: the new skill calls commands the old helper lacks.
5. Leftovers that do no harm: `parallel.mode`, `parallel-log.jsonl`, the two lock files, the new fields in job documents (the old helper keeps unknown keys on save), `## Files` in specs. A job still `blocked` with `waits_on` is reopened by the old helper with `F reopen <id> --to spec`.

### 6.3 Proof per mode

| Mode | Proof |
|---|---|
| absent, `off` | Test 1: the differential run against `factory.pre-parallel` (stdout, stderr, exit code, stored documents) over every existing command; the spies that see no lock file opened and no git timeout. Tests 4, 39, 43. The mode-off pass by hand. Tester phase B. |
| `shadow` | Test 3 and the step 5 additions: every exit equals mode `off`; `F commit` stdout is unchanged; the log has `claim`, `would` and `slot` rows; each job ends with `files.claimed_at` and `files.actual`. Tester phase C. |
| `on` | Tests 10 to 45 and the race tests; acceptance 3 to 11 scripted through `par_driver`. Tester phases D to G. |
| `F parallel off` (kill switch) | Test 43 with the appendix 2 case; `test_kill_switch_between_two_acquisitions`; tester phase H: with two jobs running and one waiting, switch off; both running jobs take their next `F set` and `F commit`; `F init` gives today's `unfinished job(s)` text; the waiting job is named by `F slot` only after no job is active and `F wake` returns it to `spec`; `factory-up --dry-run` leaves `factory-2` alone; no lock file's mtime changes after the switch. |

## 7. Live tester PLAN (outline)

A separate file, written for a fresh Claude session in a herdr pane, in the form of `<scratchpad>/hooktest/PLAN.md`. It tests the installed tools read-only and reports; it fixes nothing.

- **Sandbox.** `<scratchpad>/partest/factory-home/` holds `jobs/`, `usage/`, the mode file, the log, the locks and the file-backed store. `<scratchpad>/partest/repo/` is a clone of the target repo with its own bare `origin` (a local path, never GitHub). The shell has `FACTORY_HOME` set (the tester stops if it is empty) and an alias `F` that runs `par_driver.py` with those paths. Two herdr panes, so the two sessions have two real session ids.
- **Rules.** Never the live `~/.claude/factory`, never the primary checkout, no real Linear or GitHub write, no `rm` outside `partest/`, no kill of a process the tester did not start. A refused tool call is a finding, never a thing to work around. The owner sets the mode in the sandbox from their own terminal when a phase asks for it; a tester session must be refused (that refusal is itself a test).
- **Fake jobs.** A fake spec writer and builder are two small scripts: one writes `spec.md` with a given `## Files`, the other edits the listed files in the worktree and writes `build.md` (`STATUS: READY`, a `COMMIT:` line). No agent is spawned.
- **Phases.**
  - A. `F doctor`, `F parallel` read; a session's `F parallel on` is refused.
  - B. Mode absent: one job through `init`, `slot`, `decisions`, `files`, `set`, `commit`; outputs match the table of spec 5.7; a second `init` gets today's refusal; no lock file exists afterwards.
  - C. `shadow`: the same pass; exits unchanged; a malformed `## Files` does not stop it; the log rows are there.
  - D. `on --slots 2`, **disjoint** `## Files`: pane 1 and pane 2 each run `active`, `slot`, `init`, `files`, `set phase=build`, fake build, `commit`. Both proceed; ports differ; `F list` shows two leases; a third session's `claim` exits 3.
  - E. `on`, **overlapping** `## Files` (one shared file; then one shared class, `api-contract`; then two UI jobs): the second `files` exits 1 and the job is `blocked` with `waits_on`; `set phase=build` on it is refused; `reopen` on it is refused; after the first job is parked, `slot` names it under `wake`, `wake` fast-forwards it and returns it to `spec`, and the second `files` claims. Run both `files` calls at the same moment once, from the two panes.
  - F. **A migration job.** Job A lists `backend/alembic/versions/`, commits a revision and is parked as `pr-open` with a fake PR. Job B lists the same folder: parked with no time limit; not woken while A's fake PR is open; woken after the fake PR state is `MERGED` while the store still says `pr-open` (appendix 1); after the wake its base holds A's revision. Job C does not list a migration and its fake builder adds one: `COMMIT: REFUSED`, nothing staged. With `overlap_ok` set by the owner, C commits.
  - G. **The MacBook Pro, `--slots 0`.** A second sandbox with `FACTORY_HOST=mbp` and the same store. `init` is refused, also with `--parallel`; a queued job homed there is handed out by `active`; a second queued job that overlaps it is `deferred` and is handed out after the first parks; on the mini sandbox no second job is admitted while the mbp job has an unknown set (rule U), and it is admitted once `files.actual` is recorded.
  - H. The kill switch (6.3), then lowering `--slots 2` to `--slots 1` with two jobs running.
  - I. The watchdog: `factory-up --dry-run` under four mode states. A real start of `factory-2` is the owner's step, after the report.
- **Report.** One row per check: what was done, expected, observed (exact text), PASS or FAIL. Plus `lsof -iTCP:3000 -iTCP:8000 -sTCP:LISTEN` during D and E, and the invariant rows in the log (expected: none).

## 8. Risks

| # | Risk | Mitigation, and what proves it |
|---|---|---|
| 1 | **State races between two orchestrators.** Two sessions decide at the same moment on slots, claims or a lease. `save` is only an emulated compare-and-set with a 2 s settle (845-871). | Every acquisition and every claim runs load, `admit`, write, save inside `parallel.lock`. The race tests of step 6 use real processes. Across two Macs nothing orders the claims: the MacBook Pro has zero slots, and the invariant check reports a pair. |
| 2 | **A stale read inside the lock.** `all_jobs()` under the lock can still miss a write another Mac made in the last seconds. | Accepted in v1 (spec 6). The invariant row is a hard stop for stage 2. |
| 3 | **The same session, a new session id.** A loop that is restarted gets a new id; its old lease counts as a running job for up to 2 h and it cannot claim its own job. With two slots this shuts the second slot for that time. | Today's behaviour for one slot. `F slot` prints `running` with idle seconds; the owner can `F release <id>` from their terminal. Count it in stage 2. |
| 4 | **Lease collisions through a missed call site.** A mutating command that still takes a free lease in mode `on` gives a job two drivers. | The audit table of step 6; test 33 walks every mutating command on a job with a free lease and expects exit 3. |
| 5 | **Port collisions.** `allocate_port` (1117-1127) counts only active jobs on this Mac, so a waiting job's block can be reused; two inits could pick the same block; a tool falls back to port 3000. | `F init` picks under `parallel.lock`; `F wake` repairs a clash as `reopen` does; the verifier's pick takes the same lock; the Playwright line and one UI job per Mac; S5 and the tester's `lsof` check. |
| 6 | **gc and a parked job.** The watchdog's `F gc --apply` runs beside the loops. It could mark a holder merged between a waiting job's wake and its `F files`; it removes the venvs of `blocked` jobs idle over 7 days (9092-9094); its `git worktree remove` writes `.git`. | `unmerged()` makes the wake and the gate read the same state. A waiting job has no venv and its worktree is removed only in a done phase. `git.lock` covers the remove; a busy lock keeps the worktree for the next run. Tests `test_gc_leaves_a_waiting_job_and_its_worktree` and `test_gc_beside_init_takes_turns_on_git_lock`. |
| 7 | **A waiting job nobody wakes.** Its issue is cancelled, or it lives on a Mac with no loop. | Appendix 5 (checks before the wake) and appendix 4 (manual `F wake`, the review loop's stale line). `F doctor` lists waiting jobs with their age. |
| 8 | **The watchdog starts a second `factory-2`, or starts it at the wrong time.** A hand-started slot-2 loop plus the watchdog's; a mode read that fails; a re-prompt after the mode went off. | The agent name is the identity: an existing `factory-2` is never started again. A failed `F parallel` read means no second loop. With the mode not `on`, the agent is not touched. A third session is capped by `admit` in any case (exit 3 or idle), so the cost is tokens, not correctness. `test_up.py`. |
| 9 | **The lock is held too long.** `F wake` runs `ensure_worktree` under `parallel.lock`, which can run `ls-remote`, a fetch and `allocate_port`; the verifier's worktree add can hold `git.lock` for minutes (Q4). | Every call inside has a timeout; other callers exit 5 after 120 s and the skills already retry exit 5. S2 measures the real times. Exit 5 from a lock is a shadow hygiene metric. |
| 10 | **Mode `off` is not really today's behaviour.** One forgotten `if` and goal 3 is broken for every job. | The differential test against `factory.pre-parallel` runs in every step; the lock and timeout spies; the mode-off pass by hand before `shadow`. |
| 11 | **Merge trouble with the two staged changes.** They touch `cmd_commit`, `cmd_reopen`, `cmd_decisions`, `budget_state`, the agent files and both skills. | Build starts only after both are live; `BASE.md5`; `par_usage` reads the usage file itself; the N1 exit is found at build time, not assumed. |
| 12 | **Test leaks into the live factory folder.** New paths computed at import. | The four names in `conftest.py`'s `DEFAULTS` and `GUARDED`, and in the `jobs` fixture. |
| 13 | **The usage rule keeps slot 2 shut.** The loop's reading goes stale during long agent runs, or lacks `five_hour` (P14). | S3 runs before step 5 closes, and D9 is answered from it. |
| 14 | **The kill switch does not release a slot-2 job.** | Appendix 2 fix, tested in 32 and 43 and in tester phase H. |
| 15 | **A session edits the mode.** `is_owner` is not proof against a session. | Unchanged from the verifier's mode; the mode file is local and its loss means `off`, which is the safe side. Named for the owner; not solved here. |
