# Developing SWE Factory

Keep the SWE Factory plugin disabled while developing this repository in
Codex or Claude Code. Do not dispatch this work through Factory or invoke
its installed skills, including copies under `~/.claude/skills`. Work directly
in the checkout with Git, edits and the repository's test commands.
Run `./run-tests.sh` for runtime tests and
`/usr/bin/python3 -I scripts/build-plugin --check` to check the packaged files.

Use Linear directly for codebase knowledge and reporting. In the SWE Factory
project (`P-GOO-4`), consult “Developing SWE Factory with Claude Code and Codex”
for the source map and prior verification. Report findings on the relevant
issue and record the revision tested, results, and any remaining gaps.

## Development goal loop

Start a goal in either Claude Code or Codex. Replace the bracketed text with
a Linear issue or a concrete outcome and its acceptance check.

```text
/goal Finish [issue or outcome] in this checkout. Follow the development goal loop in AGENTS.md. Keep SWE Factory disabled. Continue until [acceptance check] passes and report the evidence.
```

To let Claude Code or Codex choose one open issue, paste this prompt as written.

```text
/goal Finish one open issue from the SWE Factory Linear project (P-GOO-4) in this checkout. Keep SWE Factory disabled. Read the project codebase notes and check open PRs and work in progress. Pick the highest-priority issue with a gap you can verify and fix without duplicating active work. Follow the development goal loop in AGENTS.md. Report the tested revision and results on the issue, then stop. If none qualifies, report what you checked.
```

1. Read the request and any linked Linear context. Compare the acceptance
   criteria with the current checkout. If the work is already present, verify it.
2. Pick one unmet criterion, make the smallest change that satisfies it, and
   run the check that demonstrates the behavior. If it fails, use the failure
   to choose the next change. On resuming a session, inspect the diff and any
   running check before repeating work.
3. When all criteria appear satisfied, review the diff and run the affected
   suites on the final tree. For a cross-host change, verify Claude Code and
   Codex separately. Use source tests and isolated fixtures for Factory itself.
4. Finish with the revision, checks, results, and skips. When a Linear issue
   is in scope, add that evidence to the issue once. If an external dependency
   or owner decision prevents further progress, report the exact blocker,
   what remains unverified, and what would unblock it. Leave the issue open.
