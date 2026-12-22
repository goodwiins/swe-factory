# Operations that consume owner decisions (GOO-1156)

The only consumer exercised here is a **test fixture** for an escalated
`resolve --waive pr_review --to approve --note ...`. No production command
accepts a shadow grant. Existing terminal, OS authentication, lease, review
and publication checks remain in force.

## Resolve comparison

```sh
./run-tests.sh "$PWD/tests/owner_grant_consumer.py"
```

[The fixture](../tests/owner_grant_consumer.py) prepares a synthetic grant
from the expected prompt and the fake Linear document. A separate consumer
takes only the grant. It runs the actual command dispatcher on fixed
arguments in a temporary home with fake GitHub and Linear. At the simulated
OS check it rebuilds the expected request from the command's own prompt,
a fresh document read, the local decision and spec binding, and the note.
The signature covers the entire shared document digest as well as the
revision. The consumer redeems once and reads the inputs again before
letting the same dispatch continue. It never returns a reusable approval.

The success case checks the waiver, owner comment, answer, reopening and
label removal in order. Mismatched commands, changed documents at the same
revision, changed revisions, note or decision edits, expiry, lost redemption
replies and changes during redemption must leave the job parked. If a post
fails after the waiver, that write remains. Only fresh authorization for
the current state lets the command finish without repeating the waiver.

The fixture runs in one Python process. It demonstrates behavior with a
trusted fixture store and simulated owner check. It cannot establish
process isolation, authenticate a live provider, or make independent remote
writes atomic. Other waiver combinations, label-only recovery and the
remaining operations below lack independent grant consumers.

## Source inventory

Paths below are relative to [payload/factory/bin/helper](../payload/factory/bin/helper)
unless stated otherwise. This inventory covers the owner checks and
related writes in the engine at `63e80c5`. Recheck the named functions as
the runtime changes.

| Operation and source | State to reconstruct and writes to keep with the consumer |
| --- | --- |
| `jobs.py` — `cmd_resolve`, `resolve_comment`, `resolve_label` | Verify repository, job, phase, revision, question, note, review files, local and remote heads and waiver list. Save the waiver, post the reply, collect answers, reopen and remove the Linear label. Recover each interrupted step from current state. |
| `jobs.py` — `cmd_set`, `cmd_reopen` | Recheck protected fields, phase, hold, lease, waivers, round, review head and current answer. Save the transition and handle decision, answer, round and verifier archives. Preserve the separate sensitive and edited-decision checks. |
| `reviews.py` — `cmd_authorize_rework`, `cap_repair` | Verify spec digest, head, requested rounds and prior consumption before saving a bounded repair authorization or spending it. |
| `jobs.py` — `cmd_adopt`, `cmd_migrate` | Validate originating Mac, remote branch, local commits and lease before attaching a worktree and transferring the claim. For migration bind every legacy job file and destination before writing backups and uploading documents. |
| `lease.py` — `cmd_release`, `cmd_lease_store`, `_store_push` | Verify writer and lease generation before an override. Bind the selected repositories, expected Git object and store contents for probes or resets to the remote `refs/factory-state/store` write. Keep the local `lease-store` switch consistent. |
| `parallel.py` — `cmd_parallel`, `claim_problem`. `ci.py` — `cmd_ci_stale`. `verify.py` — `cmd_verify_mode` | Recheck claim exceptions and bind the Mac, previous mode, new mode, slot count and effective date. Replace `parallel.mode`, `ci-stale.mode` or `verify.mode` on that Mac. |
| `publish.py` — `cmd_pr_create --confirm-absent`, `cmd_pr_comment` | Reconcile the draft intent with GitHub under the writer lock before clearing it. Bind the PR identity, current head, owner text digest and duplicate marker before posting an owner comment. |

## Other paths that write the same state or act on it

These paths need separate decisions about trusted access. An owner grant
for one operation conveys no permission to perform another.

| Source | Direct effects and remaining checks |
| --- | --- |
| `store.py` — `write_local`, `save_shared`, `write`, `post_comment`, `add_label`, `remove_label` | Replaces local `job.json`, publishes job artifacts and mutates Linear. Authenticate shared inputs and reconcile revisions, write tokens and missing replies (GOO-1117). Cache refreshes can occur on reads. |
| `../factory-owner-chat`, `../factory-up`, `chat.py` — `cmd_answers`, `cmd_defer_answer` | Append local chat records, post replies, write answer files and markers and change labels. Verify provenance and stored content independently (GOO-1079, GOO-1118, GOO-1157). |
| `publish.py` — `cmd_commit`, `cmd_push`, `create_legacy_draft`, `create_recoverable_draft`, `cmd_pr_edit`, `cmd_pr_comment`, `cmd_put_upload` | Commit locally, push a branch, create or update a GitHub draft, post comments and upload artifacts. Bind repository, target ref, exact head, reviewed content and upload destination to their existing publication checks. |
| `ci.py` — `cmd_ci_refresh`, `cmd_merge_gate` | Close and reopen a PR for CI, mark ready or squash merge. Recheck repository, PR state, evidence and head at the write and reconcile an unknown result before retry. |
| `verify.py` — `verify_remove_env`, `cmd_verify_confirm`, `cmd_verify_collect`. `reviews.py` — `cmd_xreview` | Remove environments, persist verification results and write review files. Reporter authentication and environment reset policy remain separate decisions (GOO-1119, GOO-1159). |
| [scripts/factory-sync](../scripts/factory-sync) — `apply`, `reinstall` | Replaces installed runtime files and sync metadata. Check selected installation, package and local edits. The fresh authentication policy is tracked in GOO-1160. |

Before any enforcement decision, move each selected writer and its provider
access into an independently protected boundary, test the known refusal
and interruption cases there and compare with existing behavior on both
hosts. This source-only comparison neither installs a service nor changes
account permissions.

## Authenticating shared job state (GOO-1117)

Run `./run-tests.sh "$PWD/tests/owner_shared_state.py"` to exercise the
[isolated reader](../tests/owner_shared_state.py). The fixture signs an
attachment ID, exact URL, shared metadata and issue relation with a
temporary OpenSSH key in the separate `swe-factory-shared-state-shadow-v1`
namespace. A resolve grant cannot serve as a state signature.

The real `LinearStore.get` query and parser read `id`, `url` and `metadata`
from a **fake** `attachmentsForURL` response. The expected job URL and
profile come from the local fixture profile. The related issue UUID,
identifier, team ID and project ID come from a separate simulated lookup
by attachment ID. Those identifiers must match the trusted assignment.
The reader rejects ambiguous results, validates the signature against the
allowed signer, then compares the entire shared document, including
revision and write token, with an independently held current copy. A valid
signature alone cannot establish freshness. Only then may the separate
one-use grant drive the simulated resolve.

For migration, keep old unsigned documents available for inspection. Block
their use for GitHub writes, merge and cleanup until an independent reviewer
reconciles the attachment, issue relationship, revision and contents against
trusted records. Require a new authenticated write and verified read-back.
Never sign an existing snapshot merely because its shape passes validation.
Exclude `worktree`, `folder` and `port` before signing or publishing. Refuse
attachments that supply these fields and use the local Mac's values only
after verification. This is proposed handling for enforcement. The shipped
reader and existing documents are unchanged.

**Live verification remains open.** The fixture supplies both an independent
current copy and an issue lookup. A deployed reader needs protected sources
for those inputs. On a designated test issue, an independent read-only
client must confirm that `attachmentsForURL` returns the expected attachment
ID, exact URL and metadata and check the attachment's issue, team and project
against the designated assignment. Record that evidence separately.
