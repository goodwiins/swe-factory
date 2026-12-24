# Clearing an unresolved draft attempt (GOO-1156, GOO-1117)

Run the [source comparison](../tools/owner_draft.py) in the disposable test home.

```sh
./run-tests.sh "$PWD/tests/owner_draft_comparison.py"
```

The only command under comparison is `pr-create JOB --confirm-absent`.
The preview binds the exact command, home Mac, assignment, signed job digest
and pending intent, including the original repository spelling, branch,
full pushed head, base and marker. The [fixture](../tests/owner_draft_comparison.py)
keeps the approved bytes behind a private, single-use token. The resolve
signer rejects this request. There is no installed approval mechanism.

The native dispatcher checks the job and the owner at their terminal.
Tests simulate OS authentication. Inside `confirm_draft_absent`, a scoped
wrapper checks the job writer lock and both copies of signed state before
and after consuming the token. The native GitHub lookup and reconciliation
still decide whether the intent can be cleared. The [shared writer](owner-grant-consumers.md#confirming-each-shared-revision)
permits only removal of that intent and the normal revision bookkeeping.
It refuses document publication. After signing, it checks the filtered
GitHub result again under the same lock, then checks the signed state again.
Any difference, even a reordered result, stops the update.

A refused lookup or signing failure spends the token. An uncertain update
also leaves the checkpoint pending until independently reconciled. The
lock covers cooperating local writers only. GitHub can still change after
the last lookup. The test uses temporary keys and fake GitHub and Linear
responses in a dedicated single-threaded process. It cannot prove provider
consistency, authorize a retry, create a PR or verify either installed host.
