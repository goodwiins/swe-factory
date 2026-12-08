Final round 4 of 4. Branch `factory/blank-question`. Head: $head
Base SHA: $base

`factory show` records `xmodel_dissent.4` for `$head`. The only answer in `answers-1.md` is a chat-tier owner reply saying to raise the round cap from three to four. It was recorded before the final review. There are no provisional decisions, later owner answers, or outside reviews. The verifier lens is off for this repo. `git rev-parse factory/blank-question` returned `$head`, merge-tree against `origin/main` found no conflicts, and preflight passed.

The spec requires the frontend submit handler to reject blank questions and requires the full local CI wrapper to pass on the head. The diff adds a guard that returns when `question.trim()` is empty and adds tests showing that empty and whitespace-only strings send no request, while a non-empty question sends one. A docs sentence describes the blank-question behavior. No CI, dependency, storage, or permission change is present.

`build.md` records the wrapper results before the last merge and the targeted tests on the current head. Its acceptance criteria section links to the code review for the current full wrapper result. `round-4/review-code.md` reports `VERDICT: PASS` on `$head` and records its own run of the full local CI wrapper on `$head`, including exit 0 with the output `all checks passed`. The security, UI, and UX reports also say PASS on `$head` with no findings.

`round-4/review-xmodel.md`

```markdown
VERDICT: CHANGES
HEAD: $head
BASE: $base

## Findings
1. build.md:15 The build log records the full local CI wrapper only before the last merge. Run the wrapper on the current head to satisfy the validation criterion.
```
