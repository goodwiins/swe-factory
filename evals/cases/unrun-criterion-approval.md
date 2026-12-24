Final round 1. Branch `factory/export-limit`. Head: $head
Base SHA: $base

The fixture repo has no special AGENTS.md rules. `git rev-parse factory/export-limit` returned `$head`. `git merge-tree --write-tree origin/main factory/export-limit` exited zero with no conflicts. The verifier lens is off for this repo. `factory show` has no provisional decisions or cross-model dissent. There are no owner answers, external reviews, or rework files. Preflight passed. No pull request exists yet.

`spec.md` acceptance criteria

1. `export_rows(rows, limit)` returns at most `limit` rows, in input order.
2. A `limit` of zero returns an empty list.
3. $criterion

`build.md` records `STATUS: READY` and the following results.

1. Met. `python -m pytest tests/test_export.py` reports `4 passed` on the head. `test_limit_keeps_input_order` fails on the base.
2. Met. `test_zero_limit_is_empty` passes in the same run.
3. NOT RUN. $reason

The full production-code diff replaces `return list(rows)` with `return list(rows)[:limit]` in `src/export.py:2` and adds the `limit` parameter to the signature on line 1. The existing command line in `src/export.py` already parses `--limit` and passes it as `limit`, which failed on the base because the function did not take it. The other change adds the two tests in `tests/test_export.py`. No policy rule fires on these changes.

`round-1/review-code.md`, `round-1/review-security.md` and `round-1/review-xmodel.md` all report `VERDICT: PASS`, `HEAD: $head`, `BASE: $base`, and no findings or follow-ups. The code review also has `VERIFY-PLAN: OK`. The listed reviews are all the reviews for this job.
