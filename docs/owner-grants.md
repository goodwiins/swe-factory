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
also checks parallel redemption with temporary keys and a private ledger.
Neither test proves isolation between macOS accounts.

## Trust boundary

The prototype expects an independently installed copy under
`/private/var/db/swe-factory-owner`. The directory, tool and `allowed_signers`
must belong to root. The `_factorysign` account alone should have access to
`private/`, including the `owner` signing key and pending grants. The tool
checks account, path, ownership, file types and permission bits. The tests
supply temporary files directly. No account, installer or privilege rule is
part of this change.

* `issue` reads the operation from standard input. It displays escaped JSON on
  the terminal. After confirmation it uses the system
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

Terminal input alone cannot identify an owner. Before use, a trusted launcher
must authenticate the owner for the exact request and keep credentials and
the signer account inaccessible to sessions. A user-editable helper can skip
a check or invent an expected request. Each protected action therefore needs
an independent consumer that reconstructs and verifies its current inputs
and performs the action inside the trust boundary. The local pending files
cover one signer on one Mac. Cross-host redemption, recovery after restoring
a backup, pending-file retention, edited answer files and direct writes to
shared state still need review. Both Macs need separate owner installation
and shadow testing before any enforcement decision.
