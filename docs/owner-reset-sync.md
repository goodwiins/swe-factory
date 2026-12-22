# Owner decisions on resets and sync

Both decisions are open. This inventory describes the current checks.
The [owner grant prototype](owner-grants.md) remains inactive.

## GOO-1159 · What a reset affects

| Operation | Scope and current checks |
| --- | --- |
| Clear or replace the process environment | Both hosts use [gh-guard](../payload/factory/bin/gh-guard). It rejects recognized shell clears (`env -i`, `env -`, `env --ignore-environment`, `exec -c`) and changes to Claude Code or Codex session markers. The interpreter check covers edits that name a marker, including Python environment clears, Ruby environment replacement and Perl environment resets. A general rule for all interpreter clears remains undecided. |
| Clean up selected variables | Reading session markers, filtering unrelated build variables and setting test paths can preserve the session identity. The guard tests cover these cases separately from removing identity markers. |
| Start a verifier child | [verify_child_env](../payload/factory/bin/helper/sandbox.py) deliberately builds a fresh environment with a temporary home and runner-specific variables. The parent session retains its identity. |
| Replace the shared installation | Reinstall affects the shipped files on one Mac. See GOO-1160 below. It leaves jobs and credentials in place. |
| Reset shared leases | [lease-store reset](../payload/factory/bin/helper/lease.py) requires the owner terminal and fresh OS authentication. Across checked-out profiles it replaces only malformed remote stores, conditional on the observed commit. Valid stores and Linear claims remain intact. |
| Remove one verifier environment | [verify-env JOB ROUND --remove](../payload/factory/bin/helper/verify.py) and `verify-env JOB backtest --remove` stop recorded process groups and remove that environment's worktrees, private folders and confirmation files. The record remains. Both refuse missing and collected records. |
| Resume or replace a verifier environment | A new attempt can resume compatible work or tear down an expired or incompatible environment. Automatic backtest replacement skips live helpers, a busy call lock and recent runs on different commits. Explicit removal skips those waiting checks. |
| Reconcile jobs and reclaim resources | [gc](../payload/factory/bin/helper/jobs.py) previews actions. `--apply` can remove stale virtual environments, worktrees and verifier leftovers, prune leases, update jobs from PR state and reopen a PR closed by an interrupted CI refresh. Answer cleanup retries label removal and thread confirmation for one question. |

[factory-up --dry-run](../payload/factory/bin/factory-up) requests the GC
preview and dry runs of session closure and labeling. It skips posting answers.
[Migration](../payload/factory/bin/helper/jobs.py) with `--dry-run` checks
jobs against Linear without creating backups or uploading job state.
These previews can still read remote services.

The owner still needs to decide which broad replacements require independent
approval and which scoped cleanups and isolated child launches may continue.

## GOO-1160 · What sync replaces

[Claude Code](../hooks/hooks.json) and [Codex](../codex/hooks.json) run
[the same sync](../scripts/factory-sync) against `~/.claude`.
Each writing mode checks the package against its lock. Sync records installed
hashes in `factory/.plugin-sync.json` for helper integrity checks. Host
permissions, Claude settings, Codex hook approvals, plugin registration,
`factory/verify.mode` and job data stay outside the shipped destinations.

| Mode | Replacement rules | Current authorization |
| --- | --- | --- |
| `--status` | Reads the lock and installed state to preview ordinary file changes and conflicts. Skips payload verification, backups, repairs and cleanup. It cannot predict forced replacement or rollback. | No terminal required |
| SessionStart | Installs missing files and upgrades known copies. Restores shipped runtime files in `factory/{bin,lib,tests,ui,repos}` and `factory/xreview-schema.json`. Keeps edited policies, docs, roles and skills as conflicts. Active local work defers a known version change. Same-version repairs can proceed. | Automatic |
| `--force PATH…` | Runs the **full sync** and additionally replaces named conflicting documents. Rejects unknown paths and refuses to force a document symlink. Keeps the downgrade and same-version lock checks. | Owner terminal check |
| `--reinstall` | Reconciles every shipped destination, including edited documents and destination symlinks. Allows rollback and replacement of a different lock at the same version. | Owner terminal check |

Neither `--force` nor `--reinstall` waits for active jobs or asks for fresh
OS authentication. Both reject agent session markers and agent ancestry.
Sync backs up previously unshipped edits to single-link regular files before replacement. It leaves
symlink targets alone and refuses to write through linked directories.

All writing modes can repair file permissions, back up and rebuild unreadable
sync state, and move listed old helper backups from `bin/` to
`factory/.plugin-sync-bak/`. They also unlink hidden regular files and
symlinks ending in `.sync-tmp` in the state directory and in parent directories
of shipped and retired destinations. For retired files, sync removes copies
matching historical hashes and keeps local edits. Check the release's
[payload lock](../payload.lock.json) for the exact list. For example,
`factory/tests/` still ships at `63e80c5` and moves to retirement under GOO-1133.

The owner still needs to decide separately whether automatic repair,
targeted conflict replacement and reinstall or rollback require fresh
authentication. Testing a declined prompt awaits that decision.

## Disposable checks

The [sync tests](../tests/plugin/test_sync.py) run both SessionStart commands
against temporary plugin roots and homes. They check helper restoration and
backup, preservation of policy edits, job data and host settings, and a
read-only `--status` with repairs pending. Tests of the manual modes cover
terminal refusal, agent markers on both hosts, recovery, rollback and the scope of
`--force`. With each host's agent marker present, refused force and reinstall
requests leave an edited helper, a policy conflict and pending cleanup untouched.
Terminal refusal does not exercise an OS authentication prompt.

`./run-tests.sh` creates a disposable home for the runtime tests. The guard
tests cover broad clears and scoped edits. The verifier, lease store, GC,
migration and watchdog tests exercise removal, refusal and preview behavior
with synthetic jobs and services.
