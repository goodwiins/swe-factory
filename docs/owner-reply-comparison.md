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

## What one reply can do today (GOO-1052, GOO-821)

For an ordinary question, reply once in the current Linear question thread.
[`F answers`](../payload/factory/bin/helper/chat.py) checks timing, thread
and author, then records the answer. An eligible
[reopen](../payload/factory/bin/helper/jobs.py) uses that record on the home
Mac. Removing a label grants nothing. The author check identifies the
non-bot account behind Factory's Linear key. A caller using that same
account can look identical. Local receipts and transcripts under the same
OS account also cannot independently establish who acted.

The last column describes missing evidence for one-step authorization.
It would need to come from a protected source able to distinguish the
human owner from a session using the same account, such as an independently
authenticated client event or owner confirmation. The comparison simulates
that source for local dialogs only. No replacement policy is active.

| Case | Current effect and terminal boundary | What the inactive comparison covers | Independent evidence still needed |
| --- | --- | --- | --- |
| DEFECT | A current answer can resume work. A reviewed escalation at the cap can reopen to build for one more round. A qualifying single defect can separately get automatic repair before escalation. | Compares an ordinary local reply once. Never grants a round. | Human-authored reply bound to the current question, head, round and cap. |
| POLICY | A current answer can reopen eligible work. Deferred answers wait. A waiver still needs the owner terminal. | Compares one local choice on the recorded head. | Human confirmation of the exact choice, question and revision independent of the caller. |
| SENSITIVE | No Linear reply suffices. Reopening requires an authenticated owner terminal and a written decision. Chat-only notes fail. | Refuses this scope. | Independently authenticated owner decision bound to the written note and exact reopen. |
| Provisional decision | A later, non-deferred answer can settle the recorded question. An eligible open PR can get one answer-driven build round past the cap, once per job. | No provisional settlement or round decision. | Verified reply tied to the original ask, specification, PR head and prior use of the exception. |
| Extra repair authority | Additional authorization requires [`authorize-rework`](../payload/factory/bin/helper/reviews.py) at the authenticated owner terminal. | Refuses that command. | One-use owner approval for this job, agreed spec, round limit and existing usage. |
| Privileged chat command | A reply cannot run `resolve`, change verifier mode or waive a gate. Owner commands retain terminal authentication. | Accepts only `answers JOB` for comparison. | Protected owner confirmation of exact arguments, client event, job or host and current state, consumed once. |
| Adoption | An offline home Mac grants no transfer. `adopt` requires terminal authentication and checks active state, lease and branch safety. | Refuses adoption. | Separate owner approval binding both Macs, current lease and verified branch state. |

Synthetic examples include `test_direct_thread_defect_at_round_cap_gets_one_more_round`
and `test_reopen_sensitive_only_by_the_owner` in [test_factory.py](../payload/factory/tests/test_factory.py),
`test_reopen_gives_one_owner_answer_round_past_the_cap` in
[test_delegated.py](../payload/factory/tests/test_delegated.py), and
`TestDefect` in the [two-client comparison](../tests/owner_reply_comparison.py).
