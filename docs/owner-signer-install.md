# Shadow signer installation and rollback (GOO-1154)

The installer is for an owner-supervised shadow check on one Mac. Installing
it grants no session the right to run as root or as `_factorysign`. It
creates no sudoers policy, service, or Factory hook. Live verification is
tracked separately for each Mac.

## Before installation

Use an independently reviewed copy of the tools, inaccessible to agent
writes during build and installation. Build the launcher **without root**
from the checkout root.

```sh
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

## Rollback

Stop signer use before removal. This permanently discards the signing key
and pending grants and removes the matching local account. Reinstallation
generates a fresh key.

```sh
/usr/bin/python3 -IS install-owner-grant.py remove
```

An interruption can leave a staging directory
`/private/var/db/.swe-factory-owner-install`. Inspect it before running
`remove` to finish the rollback. The root-owned identity record must match
the local account's GeneratedUID. If a partial record is corrupt or the
account has changed, stop and have the Mac administrator reconcile it.
Never delete an account based on the name alone.

## Isolated verification

`python3 -m pytest tests/plugin/test_install_owner_grant.py -q` uses
synthetic directory-service records, simulated ownership and temporary
keys. It cannot verify the target Mac's account policy, ACL behavior or
installed launcher. These require the separate owner-run shadow checks.
