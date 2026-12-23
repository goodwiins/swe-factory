# Shadow signer installation and rollback (GOO-1154)

The installer is for an owner-supervised shadow check on one Mac. Installing
it grants no session the right to run as root or as `_factorysign`. It
creates no sudoers policy, service, or Factory hook. Live verification is
tracked separately for each Mac.

## Before installation

Use an independently reviewed copy of the tools, inaccessible to agent
writes during build and installation. Build the launcher **without root**
from the checkout root. Record the reviewed commit and ensure the tool
sources are unchanged before compiling.

```sh
git rev-parse HEAD
git status --short -- tools
/usr/bin/swiftc tools/owner-launch.swift -o tools/owner-launch
```

Keep the exact resulting binary, `tools/owner-grant.py`, and
`tools/install-owner-grant.py` together in a trusted directory for future
checks. Stop any signer use, including pending requests. Do not run account
maintenance concurrently. The owner must approve local account changes
before running the following commands from that directory as root.

```sh
/usr/bin/python3 -IS install-owner-grant.py install
/usr/bin/python3 -IS install-owner-grant.py check
```

The installer reserves a free UID from 400–499, creates a hidden local
account with a disabled password, no login shell and home `/var/empty`,
and generates a separate signing key on this Mac. Root owns the installed
tools, trust file and account identity record under
`/private/var/db/swe-factory-owner`. Only the signer and root can access
the private key and pending directory. The installation checks ownership,
modes, links, ACLs, key correspondence and exact tool bytes. It refuses to
adopt an existing account or replace a different build.

Repeating `install` checks the existing installation and creates an empty
`/private/var/run/swe-factory-owner` if missing after reboot. Keep this
directory out of backups and sync. See [one-use recovery](owner-grants.md#one-use-per-grant-goo-1158).

## Owner-only synthetic check

Use a private, unrecorded terminal as the signed-in console owner, outside
any coding session. End the root shell after installation. Run only after
`check` succeeds. The following block prompts for real owner authentication
to exercise the installed signer. It does not run Factory or contact any
provider. The request is synthetic. The grant passes through private pipes
and process memory. Never paste raw output or a grant into a ticket. If the
Mac records command I/O, skip this step and record the limitation.

On the first preview type `confirm`, then cancel the macOS authentication
dialog. On the second preview compare the request and the SHA-256 in the
terminal with the authentication dialog, then approve. Stop on a mismatch.
Complete both redemption prompts within 60 seconds of issuance. Expiry or
a failed command does not count as a successful replay refusal.

```sh
/usr/bin/python3 -IS - <<'PY'
import json
import subprocess
import sys

expected = {
    "argv": ["resolve", "Synthetic.1", "--waive", "pr_review", "--to", "approve"],
    "job": "Synthetic.1", "repo": "test-repo", "linear": "QA-1",
    "phase": "escalated", "rev": 1,
    "head": "cccccccccccccccccccccccccccccccccccccccc",
    "state_sha256": "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
    "details": ["Disposable signer check only"]
}

def request(action, body):
    cmd = ["/usr/bin/sudo", "-k"]
    if action == "redeem":
        cmd += ["-u", "_factorysign"]
    cmd += ["/usr/bin/python3", "-IS", "/private/var/db/swe-factory-owner/owner-grant.py", action]
    return subprocess.run(cmd, input=json.dumps(body).encode(), capture_output=True)

def refused(result, reason):
    return (result.returncode == 1 and not result.stdout
            and result.stderr.strip().endswith(b"owner signer refused: " + reason))

if not refused(request("issue", expected), b"owner confirmation refused"):
    sys.exit("STOP. Cancellation was not confirmed.")
print("Cancellation refused issuance.")
issued = request("issue", expected)
if issued.returncode:
    sys.exit("STOP. No confirmed issuance.")
try:
    redemption = {"expected": expected, "grant": json.loads(issued.stdout)}
except ValueError:
    sys.exit("STOP. Invalid signer response.")
first = request("redeem", redemption)
if first.returncode or first.stdout:
    sys.exit("STOP. First redemption unconfirmed.")
if not refused(request("redeem", redemption), b"unknown or already redeemed grant"):
    sys.exit("STOP. One-use check inconclusive.")
print("First redemption succeeded. Repeat refused.")
PY
```

Record cancellation as verified only if you actually saw and canceled
the OS dialog. A refusal before the dialog is a separate failure. Stop
after any unexpected result and inspect the installation before cleanup.

## Rollback

Stop signer use before removal. This permanently discards the signing key
and pending grants and removes the matching local account. Reinstallation
generates a fresh key. Run as root from the reviewed tools directory.

```sh
/usr/bin/python3 -IS install-owner-grant.py remove
/usr/bin/python3 -IS install-owner-grant.py check-removed
```

The second command is read-only. Exit zero confirms that the local account
record, installed tree, staging directory and pending directory are absent.
Record each result separately.

An interruption can leave a staging directory
`/private/var/db/.swe-factory-owner-install`. Inspect it before running
`remove` to finish the rollback. The root-owned identity record must match
the local account's GeneratedUID. If a partial record is corrupt or the
account has changed, stop and have the Mac administrator reconcile it.
Never delete an account based on the name alone.

## Recording each Mac

Use GOO-1161 for the Mac mini and GOO-1162 for the MacBook Pro. Record
the reviewed SHA, installation and ownership check, OS dialog cancellation,
successful issuance, first redemption, repeat refusal and rollback check
separately per Mac. Omit identifiers, paths, screenshots, prompts and grants.
Report Claude Code and Codex independently. Until each has a reviewed
integration, record its host checks as **NOT RUN**. The manual signer
exercise alone cannot verify those clients or authorize enforcement.

## Isolated verification

`python3 -m pytest tests/plugin/test_install_owner_grant.py -q` uses
synthetic directory-service records, simulated ownership and temporary
keys. It cannot verify the target Mac's account policy, ACL behavior or
installed launcher. These require the separate owner-run shadow checks.
