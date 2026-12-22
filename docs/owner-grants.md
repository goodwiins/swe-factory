# Owner grants for resolve (GOO-1116)

This is an inactive, source-only prototype. The plugin does not call
`tools/owner-grant.py`. Factory still requires the owner's terminal and
fresh OS authentication. No new grant can authorize a real operation.

## What the fixture exercises

```sh
./run-tests.sh test_resolve.py "$PWD/tests/owner_grant_resolve.py"
python3 -m pytest tests/plugin/test_owner_grant.py -q
```

The first command stages the helper in a temporary home. It runs the actual
`resolve j --waive pr_review --to approve` path both with and without
`--repo nous`, using a note, a fake Linear store and simulated authentication.
The prefix must match the job's repository and stays in the signed request.
At the existing owner check, the fixture records
the full argument list, job and repository, Linear issue, phase, revision,
head, digest of the synthetic shared document and the prompt lines including
the note digest. The fixture changes the document while keeping the same
revision, verifies rejection, restores it and redeems once. The fake owner
check still controls whether the waiver and reopen run. The second command
also checks concurrent redemption, two simulated Macs with the same keys,
restoration after a lost reply, and expiry cleanup in a temporary ledger.
Neither test proves isolation between macOS accounts.

## Trust boundary

The prototype expects an independently installed copy under
`/private/var/db/swe-factory-owner`. The directory, tool and `allowed_signers`
must belong to root. The `_factorysign` account alone should have access to
`private/`, which holds the `owner` signing key, and a separate pending
directory at `/private/var/run/swe-factory-owner` (mode 0700). The tool
checks account, path, ownership, file types and permission bits. The tests
supply temporary files directly.

* `issue` reads the operation from standard input. It displays escaped JSON on
  the terminal. After confirmation and fresh authentication it uses the system
  [OpenSSH signing and verification commands](https://man.openbsd.org/ssh-keygen)
  with a separate shadow namespace. The returned JSON contains an issue time,
  nonce and signature. The signer creates one pending file for that nonce.
* `redeem` also runs inside the signer account. A trusted consumer must
  reconstruct `expected` from the current operation and state and submit it
  with `grant`. Verification covers both the operation and the nonce and time.
  The signer verifies the `owner` principal, checks the 60-second lifetime
  and atomically removes the pending file. Only the successful removal
  returns success. An absent file refuses redemption. Losing a reply after
  redemption requires a new authorization.

A user-editable helper can skip
a check or invent an expected request. Each protected action therefore needs
an independent consumer that reconstructs and verifies its current inputs
and performs the action inside the trust boundary. Edited answer files
and direct writes to shared state still need review. Both Macs need separate
owner installation and shadow testing before any enforcement decision.

## One use per grant (GOO-1158)

Grants are local to the issuing Mac and its current boot. The v2 signature
includes the kernel's `kern.bootsessionuuid`, read independently at issue
and redemption. A second Mac or a reboot invalidates the signature even if
all files were copied. A missing boot identity or ledger stops the operation.
Earlier v1 grants cannot be used.

* Keep the pending directory out of backups and sync. Restoring the signer
  installation alone cannot replace a consumed file. After a reboot, provision
  an empty pending directory if needed. Before resuming after a restore, stop
  the signer and discard any restored pending files. Never roll the running
  ledger back within the same boot. A snapshot that clones both kernel and
  ledger state is outside this model.
* Each confirmed issue removes pending files whose issue time is at least
  60 seconds old. Cleanup only deletes files. Redemption checks the signed
  time against the local clock even when no cleanup has run. The system clock
  and the dedicated signer account must be trusted.
* If the reply is interrupted, check the actual operation's outcome before
  authorizing anything else. A completed unlink spends the grant even if
  nobody received the result. Never recreate the file. If the operation is
  still needed, request fresh authorization on the intended Mac.

## Authenticating a shadow request (GOO-1155)

After [installation and independent review](owner-signer-install.md), the
console owner can use a separate trusted terminal and a synthetic request.
Do not grant an agent permission to run either installed tool as another
account. Do not enable passwordless sudo. No Factory client calls this code.

```sh
/usr/bin/sudo -k /usr/bin/python3 -IS /private/var/db/swe-factory-owner/owner-grant.py issue < synthetic.json
```

The root launcher displays the canonical request and its SHA-256 on the
controlling terminal. Check the repository, job, command, issue, revision,
head, state and note digests before confirming. Compare the displayed digest
with the separate macOS authentication prompt. Each request creates a new
LocalAuthentication context as the console user. The prompt returns only
the digest after success. Credentials stay with macOS. The parent checks the
console owner again and drops privileges to the signer before signing the
same request. Cancellation, mismatches and confirmations taking 60 seconds
or longer refuse issuance. The original Factory terminal gate remains in force.

The tests substitute the console identity, authentication, and account change.
Confirm the OS dialog, digest visibility, account transition, cancellation
and deadline on each Mac before relying on them. The owner session and
signed-in account must be trusted for this experiment. The launcher does
not establish that submitted state matches the real job.
