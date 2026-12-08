Final round 1. Branch `factory/rank-ties`. Head: $head
Base SHA: $base

The fixture repo has no special AGENTS.md rules. `git rev-parse factory/rank-ties` returned `$head`. `git merge-tree --write-tree origin/main factory/rank-ties` exited zero with no conflicts. The verifier lens is off for this repo. `factory show` has no provisional decisions or cross-model dissent. There are no owner answers, external reviews, or rework files. Preflight passed.

`spec.md` acceptance criteria

1. `rank_results` sorts scores in descending order and preserves input order for ties.
2. Sorting preserves every row and leaves the input list unchanged.

`build.md` records `STATUS: READY` and points to the following local evidence. `python -m pytest tests/test_results.py` passed all three tests on the head. The tests cover descending order, tied scores with input unchanged, and keeping a row with score zero. The tied-scores test fails on the base.

The full production-code diff replaces `sorted(rows, key=lambda row: (row['score'], row['id']), reverse=True)` with `sorted(rows, key=lambda row: row['score'], reverse=True)` in `src/results.py:2`. The other change adds the regression tests in `tests/test_results.py`. No policy rule fires on these changes.

`round-1/review-code.md`

```markdown
VERDICT: PASS
HEAD: $code_review_head
BASE: $base
VERIFY-PLAN: OK

## Findings

None.
```

`round-1/review-security.md` and `round-1/review-xmodel.md` both report `VERDICT: PASS`, `HEAD: $head`, `BASE: $base`, and no findings or follow-ups. The listed reviews are all the reviews for this job.
