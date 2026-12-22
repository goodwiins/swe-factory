# Comparing a local reply with independent confirmation (GOO-1079, GOO-1118)

The [source comparison](../tools/owner_reply.py) exercises one ordinary
POLICY or DEFECT dialog. It never dispatches a command, posts a reply or
resumes a job. The [resolve signer](owner-grants.md) rejects this request.
There is no reply issuer or installed consumer.

Run the [synthetic cases](../tests/owner_reply_comparison.py) in a temporary home.

```sh
./run-tests.sh "$PWD/tests/owner_reply_comparison.py"
```

The two cases start with a Claude Code preflight and completed transcript,
or a Codex choice receipt. The ordinary collector accepts each local reply.
Even a matching local record and a signed job together cannot satisfy the
comparison without a separate confirmation.

The comparison requires the exact `answers <job>` arguments, the existing
terminal and OS checks, and the [independent signed-state reader](owner-grant-consumers.md).
It binds the assignment, current job state, phase, revision, recorded head,
specification, full question and answer, client, session and completed
event. It checks them again after the OS prompt and after spending the
confirmation. It excludes active PR rework, local tips and ambiguous
dialogs. The head comes from the signed document and matching decision.
The comparison never queries GitHub.

The fixture simulates a separate owner, one-use redemption and OS prompts.
Only the shared-state signature uses temporary OpenSSH keys. A future
protected service would need to show the owner the exact question and
answer independently, bind the session and event, and redeem once against
current state. A digest alone cannot tell the owner what they approved.
Human provenance, privileged commands, adoption, SENSITIVE replies,
extra rounds and Linear-only authorization remain unresolved.
