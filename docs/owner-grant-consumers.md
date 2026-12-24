# Operations that consume owner decisions (GOO-1156)

[The source consumer](../tools/owner_consumer.py) handles an escalated
`resolve --to approve` with one or more of the existing `pr_review`,
`screenshots`, `verify_ok` and `security` waivers. It accepts an optional note and
explicit repository prefix. There is no CLI, service, installer entry or
runtime import. Existing terminal, OS authentication, lease, review and
publication checks remain in force.

## Resolve comparison

```sh
./run-tests.sh "$PWD/tests/owner_grant_consumer.py" "$PWD/tests/owner_shared_state.py"
```

A trusted process supplies a frozen assignment and resolve plan, its own
Factory instance, the trusted public key list, an independent reader, a
one-use redemption function, a state signer and an attachment updater.
The assignment pins the repository profile, GitHub repository, job, URL,
attachment, issue, team, project, revision and write token. Only a grant
crosses into `apply`. A requester's copy of the job or choice of provider
cannot supply these dependencies.

`request()` constructs the signer preview from the authenticated document,
exact command, note digest and current dialog binding. `apply()` checks
those inputs again and runs the real dispatcher. For the duration of that
one dispatch, a stricter owner check compares the actual job, repository
and prompt lines with the request. It calls the original terminal and OS
gate, re-reads authenticated state, redeems the grant and re-reads again
before the first protected write. A failed or unconfirmed redemption must
raise. The signer returns `None` only after consuming the pending record.
After redemption the consumer installs a scoped store adapter for this
dispatch. A reopen save that fails before the provider update restores the
decision and propagates the original error. Once the update is attempted,
keep the question archived if the save fails. An independent reviewer must
check the signed shared state and checkpoint before deciding whether to
restore the archive or finish the reopen. The consumer restores the
original store, save function, cache writer and owner check on exit.

[The integration cases](../tests/owner_grant_consumer.py) use temporary
keys, simulated OS authentication and fake providers. They check the waiver,
owner comment, answer, reopening and label removal in order. A changed
assignment, note, decision or revision stops the action. A lost redemption
reply spends the grant. If the comment fails after the waiver, the waiver
remains. A retry must use the new checkpoint and a fresh grant.

### Security review waiver

For `resolve JOB --waive security,pr_review --to approve`, the signed job
must record a security review with CHANGES on the current head and round.
The preview includes that round and a digest of the full local review.
The header must match the signed verdict, head and base. The consumer
refuses linked or potentially truncated reviews and checks the file again
before publishing shared metadata. The native dispatcher still checks
the checkout, PR head and other lenses and writes the waiver. The consumer
checks its owner, head and round and preserves all unrelated waivers.
An interrupted retry needs a fresh grant and retains the original waiver.

The digest detects changes after the preview. It cannot prove who wrote
the review. Review files and their parent directories need independent
protection. Existing approval and publication requirements still apply.

## Repair authorization comparison

[The isolated comparison](../tools/owner_rework.py) exercises the real
`authorize-rework JOB TOTAL` dispatcher for a review DEFECT parked on its
home Mac with a pushed PR. A trusted plan supplies the exact assignment,
agreed spec digest and requested total. The comparison checks the current
spec, local and PR heads, signed job and prior consumption against the
checkpoint. The test approval binds those inputs and the exact command.
The existing terminal and OS prompt still run before the simulated
one-use check. The resolve signer cannot issue this approval.

The shared writer checks the complete native repair record, including
preservation of spent rounds on renewal. It refuses unrelated document
publication, changed inputs at signing or any other state transition.
The same receipt, independent read-back and single-host checkpoint rules
apply. A failed signature spends the test approval. An uncertain update
also blocks retries pending reconciliation.

For a job already in approval, `spend(ROUND)` runs the native
`cap JOB ROUND --repair` command in an isolated terminal. It uses the
active signed authorization for the agreed spec and total. The dispatcher
still checks the decision, findings, verification, lease and claim, including
any existing owner prompt. Spending does not request a new authorization.

The writer permits only one new use and a one-round increase in the cap.
It checks the prior uses and reconstructs the new finding count, sites and
signatures from the current reviews. It rechecks the signed predecessor,
spec, candidate files, local and PR heads, decision and review bytes after
signing. A fresh spend also binds the previous round's cross-model review
or its absence. The native command checks that review for a repeated head.
With a current checkpoint, retrying the same confirmed spend reports the
remaining budget without another write or another previous-head check.

The comparison excludes session lease changes, jobs without a pushed PR,
answering or reopening a job, and treating Linear replies as approvals.
Tests simulate separate approval storage, the agreed spec source and both
head lookups. These require independent protection before deployment.
No new approval source is installed or enabled.

## Deployment limits

The consumer requires a dedicated single-threaded process. It temporarily
wraps that instance's `is_owner`, `STORE`, `save` and `write_local` and must never
run in a shared interpreter.
The instance, profile files, local checkout, note directory, trust file,
reader, checkpoint and signer transport must be independently protected.
The writer and reader must return identical signed metadata, including
`shadow_signature`. The adapter covers shared metadata updates during
resolve. It leaves artifact publication, comments and label changes on
their existing paths. The source tests cannot establish process isolation,
protect real credentials or make remote writes atomic. Local cache
refreshes can occur while loading a job.
Other lens waivers, standalone `set` commands, legacy re-asks, label-only
recovery and other operations below remain outside this consumer.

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

The consumer issues a scoped `attachmentsForURL` query through a separate
reader. It requests the issue relationship alongside the attachment fields
and refuses missing, ambiguous or incomplete pages. The query follows
[Linear's public GraphQL schema](https://github.com/linear/linear/blob/master/packages/sdk/src/schema.graphql).
Tests supply a fake response and exercise the engine's attachment and
metadata parsers. The consumer checks the returned issue UUID, identifier,
team and project against the trusted assignment. It verifies the signed
attachment, revision and write token and compares the entire shared
document with the writer's current copy. A valid signature alone cannot
establish freshness.

### Confirming each shared revision

A fresh resolution writes three revisions for the waiver, answer and
reopen. Each write must name the same assignment, the next revision and a
different write token. The adapter checks the head, note digest and waivers,
including unchanged waivers outside the request. It rejects local fields
and removes the previous signature before asking `sign_state(message)` for
a detached OpenSSH signature over the same envelope as the reader. It
verifies the returned signature before publication. The signer receives
canonical bytes. The consumer receives no private key.

The adapter rechecks the predecessor against both sources after signing.
The trusted `update(previous_assignment, signed_metadata_bytes)` callback
must update only that attachment, never create a new one or replay a
mutation. It must supply a confirmed receipt containing `success: true`
and the returned attachment's exact `id`, `url` and `metadata` with the
new `rev` and `write_token`. These values must come from the provider.
Echoing the request cannot establish a receipt. Only after a fresh
independent lookup and the writer's own read match the signed bytes can
`consumer.checkpoint` advance. The local cache must match that same revision
and signature, with machine-local values kept separate.

A missing receipt, ambiguous lookup or divergent read stops resolve.
The grant stays spent and an unconfirmed remote write may have landed.
Reconcile it independently before retrying. Confirmed earlier steps stand.

The inactive [local checkpoint](../tools/owner_checkpoint.py) requires a
dedicated private directory per job under an independently protected
parent. A trusted caller provisions it once from the reconciled assignment
and digest of the exact signed metadata. Every cooperating writer on this
host must use that same directory. A nonblocking lock spans the dispatch.
Before each provider update the writer atomically records both the last
confirmed checkpoint and the pending successor, syncing the file and
directory. Confirmation replaces that record. An interrupted update, missing
state or leftover staging file blocks further use. There is no automatic
recovery or reseeding.

This lock only serializes local writers. Directory permissions alone cannot
protect the record from code running as its owner or detect backup rollback.
Deployment still needs a protected service and signer, independently
verified storage and recovery, a real provider receipt and read-back adapter,
and coordination across Macs. The journal covers shared metadata updates,
leaving comments, labels and other effects outside its scope.

### Migration and live verification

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
