# Owner decisions on resets and sync

Both decisions are open. This inventory describes the current checks.
The [owner grant prototype](owner-grants.md) remains inactive.

## GOO-1159 · What a reset affects

| Operation | Scope and current checks |
| --- | --- |
| Clear or replace the process environment | Both hosts use [gh-guard](../payload/factory/bin/gh-guard). It rejects recognized shell commands that clear the environment or change Claude Code or Codex session markers. Its interpreter check recognizes edits to the environment or a copy when the code names a marker. A general rule for all interpreter clears remains undecided. |
| Clean up selected variables | Reading session markers, filtering unrelated build variables and setting test paths can preserve the session identity. The guard tests cover these cases separately from removing identity markers. |
| Start a verifier child | [verify_child_env](../payload/factory/bin/helper/sandbox.py) deliberately builds a fresh environment with a temporary home and runner-specific variables. The parent session retains its identity. |
| Replace the shared installation | Reinstall affects the shipped files on one Mac. See GOO-1160 below. It leaves jobs and credentials in place. |
| Reset shared leases | [lease-store reset](../payload/factory/bin/helper/lease.py) requires the owner terminal and fresh OS authentication. Across checked-out profiles it replaces only malformed remote stores, conditional on the observed commit. Valid stores and Linear claims remain intact. |
| Remove job resources | [verify-env --remove](../payload/factory/bin/helper/verify.py) tears down a round. [gc](../payload/factory/bin/helper/jobs.py) previews eligible cleanup unless given `--apply`, which can also reconcile completed PRs and prune stale leases. Answer cleanup retries label removal and thread confirmation for one question. |

The owner still needs to decide which broad replacements require independent
approval and which scoped cleanups and isolated child launches may continue.

## GOO-1160 · What sync replaces

[Claude Code](../hooks/hooks.json) and [Codex](../codex/hooks.json) run
[the same sync](../scripts/factory-sync) against `~/.claude`.
Each mode checks the package against its lock. Sync records installed
hashes in `factory/.plugin-sync.json` for helper integrity checks. Host
permissions, Claude settings, Codex hook approvals and plugin registration
stay outside this record and outside the shipped destinations.

| Mode | Replacement rules | Current authorization |
| --- | --- | --- |
| SessionStart | Installs missing files and upgrades known copies. Restores shipped runtime files in `factory/{bin,lib,ui,repos}` and `xreview-schema.json`. Keeps edited policies, docs, roles and skills as conflicts. Defers a version upgrade during local work. | Automatic |
| `--force PATH…` | Runs the **full sync** and additionally replaces named conflicting documents. Rejects unknown paths. Keeps the downgrade and same-version lock checks. | Owner terminal check |
| `--reinstall` | Reconciles every shipped destination, including edited documents and destination symlinks. Allows rollback and replacement of a different lock at the same version. | Owner terminal check |

Neither manual mode waits for active jobs or asks for fresh OS authentication.
Both reject agent session markers and agent ancestry. Sync backs up previously
unshipped edits to single-link regular files before replacement. It leaves
symlink targets alone, removes retired copies matching historical hashes and
keeps edited retired files. It also moves listed old helper backups out of
`bin/` into `factory/.plugin-sync-bak/`. Earlier releases included `factory/tests/` in
runtime restoration. GOO-1133 retires those files.

The owner still needs to decide separately whether automatic repair,
targeted conflict replacement and reinstall or rollback require fresh
authentication. Testing a declined prompt awaits that decision.

## Disposable checks

At `6ed6f57`, 125 focused runtime tests covered identity checks, child
environments, lease reset and scoped cleanup. All 126 tests in
`tests/plugin/test_sync.py` passed, including both hosts' session markers,
backups, forced replacement and rollback. In separate temporary homes the
two SessionStart commands from `63e80c5` restored and backed up an edited
helper, retained a policy edit and preserved both host configuration files.
Both manual modes refused nonterminal input. No live Mac was changed.
