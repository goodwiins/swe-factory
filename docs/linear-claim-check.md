# Linear claim storage check

Use this bounded probe for the storage part of [S6](../payload/docs/PARALLEL-SPEC.md)
and the independent URL lookup in GOO-1117. The offline tests use a fake
transport and a temporary home.

```sh
python3 -m pytest -q tests/plugin/test_linear_claims.py
```

## Live check on a disposable issue

Obtain approval for the test issue and its two attachments first. Use a
new, unassigned issue in the SWE Factory project on the GOO team with the
exact title `[Test] SWE Factory Linear verification`. Keep it out of any
work queue. Never rename an existing job issue for this check. Use a
reviewed checkout with an existing Linear configuration. Do not put the
key in the command or test output.

```sh
python3 -I tools/check-linear-claims.py --write-test-issue "$test_issue_id"
```

Pass the issue identifier, including the GOO prefix. The probe verifies
the title, project and team before writing. It uses the checkout's
`LinearStore` with random synthetic IDs and a separate `example.invalid`
URL prefix. It does not claim work or change job modes.

1. Two workers each create an attachment with 40 predicted and 40 actual
   paths. The serialized document is 14,336 bytes by the runtime's measure.
2. A fresh reader for each attachment checks that `attachmentsForURL`
   returns exactly one result with the expected attachment ID, URL, issue,
   team, project and complete metadata.
3. Only once both reads match do the workers try a 14,337-byte input.
   The runtime drops the lists and makes the claim exclusive **before**
   writing. Both reduced documents must pass the same read-back checks.

Expect nine requests without retries, including the preflight. Save the
commit, UTC window, response counts, byte sizes and any HTTP 429s. A
recovered 429 still counts as a rate-limit response. Both attachments
remain on the test issue for inspection. On failure, a concurrent request
may already have finished. Inspect the issue before any repeat. A repeat
creates two new URLs. The probe never retries a mutation or deletes data.

The hourly figure extrapolates this short burst. It cannot establish
sustained throughput or replace replaying two complete workloads. A
successful run confirms storage at the guard and the local fallback. It
does not determine the provider's maximum size, authenticate production
writers, verify either client's scheduling behavior or authorize rollout.
