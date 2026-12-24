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

## Code quality

Read [Engineering standards](docs/engineering-standards.md) before editing
code. Use its verification table to select checks for every affected area.

- Start with one observable outcome. Trace the caller, the code that owns
  the behavior and an existing test. Keep unrelated cleanup out of the diff.
- Keep policy in the engine. Preserve CLI exit codes, JSON fields and job
  state transitions. If a contract must change, update its consumers, tests
  and documentation together.
- Follow nearby naming and formatting. Give each function one clear job.
  Explain unusual constraints in comments. Avoid speculative abstractions.
- Keep tracked Python compatible with the Python 3.9 syntax check. Use
  the standard library and bundled code for entry points run with `-IS`.
- For a bug, reproduce it in an isolated test first. Check the intended
  result and any side effects that must stay absent on failure.
- Review the final diff against the acceptance criteria. Run `git diff --check`
  and check staged edits with `git diff --cached --check`.

## Linear issues after merge

Claude Code and Codex must **never reopen a merged issue**. Before changing
an issue's status, check GitHub for the PR that implements it. Once that PR
merges, keep the original issue **Done**. If Linear missed the transition,
mark it Done. A PR that only mentions the issue does not count.

For each distinct piece of remaining work, including an owner decision,
deployment, skipped verification or later regression, create a separate
**Backlog** issue in SWE Factory (`P-GOO-4`). Reuse an existing follow-up
if it already covers the work. Link it to the original issue and record
the merged revision, the remaining gap and how to verify completion.

## Dashboard and Mac app compatibility

This repository owns Factory jobs, owner and lease rules, and the dashboard.
The separate `swe-factory-app` checkout owns SwiftUI, the per-Mac probe,
and Herdr controls. Keep the dashboard read-only. Test with temporary job
trees and fake commands. Never attach to live agents or change active jobs
for verification.

Match the whole job ID against `[A-Za-z0-9][A-Za-z0-9._-]{0,120}`. Keep
`payload/factory/bin/factory-job-session`, `ui/factory_ui/paths.py`, and
`ui/static/app.js` consistent with the app's `Sources/Model.swift` and
`Sources/probe.py`. IDs such as `GOO-1234` and `Example.2` must work in
lists, browser links, review history, and decision artifacts. Keep the
existing directory membership, symlink, and artifact checks.

Run the dashboard suite from this checkout with pytest and Node available.

```sh
python3 -m pytest ui/tests --confcutdir=ui/tests -q -p no:cacheprovider -p no:pytest_cov
```

For changes that affect the Mac app, run the following from the app checkout,
passing the path to the engine worktree under review.

```sh
python3 -ISB Tests/dashboard_check.py /path/to/swe-factory
```

Record both revisions and distinguish isolated test results from installed
behavior. For shipped dashboard changes, follow the [packaging instructions](README.md#releasing)
to advance both plugin manifests and regenerate `payload.lock.json`. Changes
to these development instructions alone do not require a version bump.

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
   what remains unverified, and what would unblock it. Before merge, leave
   the blocked issue open. After merge, track the blocker in a separate
   Backlog issue as described above.

### Improving agent decisions

Follow the [continuous improvement plan](docs/plans/2026-12-23-continuous-improvement.md).
Run `python3 -IB evals/improve.py --check` to choose a failure or stale
case. Reproduce it with a sanitized fixture and a nearby counterexample.
Change one cause, rerun the affected cases on Claude and Codex, and compare
against the original baseline. Review the verdicts before replacing either
baseline. Keep raw reports outside Git. Report fresh results separately from
replay and grader corrections.

For one autonomous pass, run `python3 -IB evals/cycle.py` to preview the
next paired case. Follow the [pilot procedure](docs/plans/2026-12-23-continuous-improvement.md#one-autonomous-pass)
for live work. Keep candidate patches private until both hosts pass and
an independent reviewer accepts the change. Check the actual diff for
policy changes, fixture-specific answers and unintended scope. Apply
approved edits in an isolated branch, run the normal release checks and
open a draft PR only when authorized. Never merge a generated correction
automatically.

### Improving owner decisions

For an owner decision regression, follow the [offline replay](README.md#owner-decision-replay)
before changing the runtime. Capture a failing synthetic case first. Never put
real replies, transcripts, job identifiers or credentials into fixtures.
Use `python3 -I evals/owner_loop.py --baseline "$baseline"` to choose the
next failing case. Fix one cause at a time and rerun the full replay against
the original baseline. Stop when all cases pass or report the blocker.
Keep the regression in the runtime suite and finish the checks above.
