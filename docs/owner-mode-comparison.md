# Comparing per-Mac mode changes (GOO-1156)

Run the [isolated comparison](../tests/owner_mode_consumer.py) from the engine checkout.

```sh
./run-tests.sh "$PWD/tests/owner_mode_consumer.py"
```

This covers three [inventoried settings](owner-grant-consumers.md#source-inventory).
The fixture pins a temporary Factory directory, Mac name, profile, GitHub
repository and exact arguments including `--repo nous`. The settings apply
to the whole Mac even though the command selects a profile. The comparison
declines profiles where the relevant verifier or stale CI feature is disabled.

The real dispatcher reads a private copy of the prior setting and stages the
replacement. It still calls the terminal and OS checks with test doubles for
the terminal and OS response. Its printed status describes the staged copy.
Only the target file's contents after the comparison establish success.

| Command | Native result checked against a separately supplied expectation |
| --- | --- |
| `verify-mode gate` | Today's date, or the exact date supplied with `--since` |
| `ci-stale on` | The requested mode in `ci-stale.mode` |
| `parallel on` | Default slots and today's date on activation. Changing slots, including to zero, preserves the previous activation date. |

The [read-only checks](../tools/owner_mode.py) run before and after spending
a simulated one-use confirmation. They compare the destination, exact prior
bytes (absence differs from explicit off), staged bytes and any implicit
activation date. A lost redemption response, changed input or midnight
rollover stops replacement. Reverting the old file cannot revive a spent
confirmation. The dispatcher and final replacement run only in the test.

## Limits

The fixture assumes one trusted process and a private temporary tree.
There is no lock against another writer between final comparison and
replacement. A changed file restored to identical bytes before either
read is indistinguishable from an unchanged file. The synthetic clock,
host name and in-memory confirmation cannot establish protected identity,
freshness or cross-process replay protection. The existing signer accepts
only resolve requests. No mode grants, CLI or enforcement are enabled.
Other writers, claim exceptions, live owner authentication and both physical
Macs remain outside this check.
