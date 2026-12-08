# Factory UI: why a GitHub Actions check failed

Date: 2026-12-07
Status: implemented on branch claude/github-actions-runs-report-e7c08a

## Problem

The factory UI's Jobs page shows each open job PR's GitHub checks badge
(`ui/factory_ui/readers/checks.py`, `gh pr list --json statusCheckRollup`).
A failing badge says only that checks failed and names them. It does not say
why. In December 2026 every `plugin` run on goodwiins/swe-factory failed in
2 to 4 seconds with no steps. The cause was in the check-run annotation:

> The job was not started because recent account payments have failed or
> your spending limit needs to be increased.

From the badge, that failure looked the same as a failing test.

## Goal

For each failing GitHub Actions check on a job's PR, show the first failed
step and the failure annotations. Mark jobs that never started (billing,
startup or runner failures), so they read differently from test failures.

Out of scope: log tails, checks from other providers, base-branch runs, and
closed or merged PRs.

## Backend

- **Which checks.** A check gets details only when its state is `fail` and
  its `detailsUrl` matches
  `https://github.com/{slug}/actions/runs/{run}/job/{job}`. The slug must
  equal the row's repo. For Actions, the job id is the check-run id. Other
  checks get no `failure` key.
- **Reads.** Two fixed reads per failed job, both through `runner._spawn`.
  They use the same environment, sandbox and output limit as `gh pr list`.
  Argv is built only from a slug that matches `profiles.SLUG` and an id made
  of digits:
  - `gh api repos/{slug}/check-runs/{job}/annotations?per_page=100`. Keep only
    annotations with `annotation_level == "failure"`: at most 3 messages,
    1000 characters each (the page shows the first 300), control characters
    stripped.
  - `gh api repos/{slug}/actions/jobs/{job}`. Take the name of the first
    step with `conclusion == "failure"` and the step count.
- **Summary per job.** `{"step": str | None, "messages": [str],
  "not_started": bool}`. `not_started` is true when the job has 0 steps.
  On error the summary is `{"error": str}`.
- **Cache.** A new `Failures` class in `runner.py`, keyed by
  `(slug, job id)`. A completed job does not change, so an answer never
  expires. The cache holds at most 500 entries and drops the oldest first.
  An error is kept for 5 minutes, then the reads are tried again.
- **Limits.** At most 10 reads per repo in flight at once; the page's 15 s
  poll picks up the rest. Until then they show "details pending".
- **Wiring.** `Server.add_checks` calls `add_failures`, which sets
  `check["failure"]` on the matching items of `r["checks"]["checks"]`. The rollup format does not change
  otherwise.

## Page

- **Jobs list badge.** The tooltip gives one line for each failing check:
  `name: step "Run tests"` or `name: not started: <first annotation>`. When
  every failing check is `not_started`, the badge reads `✗ not started`
  instead of `✗ N failing`.
- **Job page checks table.** A new **Why** column after Check:
  - Failed step: `step: <name>`, with the first failure annotation in muted
    text under it.
  - Not started: an amber `not started` tag and the annotation.
  - Read error: `details unavailable: <error>`.
  - Not read yet: `details pending`.
  - Every other check: `–`.
- **Plain-text job summary.** Add ` — step X` or ` — not started: <msg>` to
  each failing check line.
- **Escaping.** Text renders through `h()` text nodes only, as now. The page
  shows the first 300 characters of an annotation. The full text is in the
  `title` attribute.

## Errors

- No gh: Checks is off, so Failures is off too.
- If one read fails and the other succeeds, show what the successful read
  returned. The summary has `"partial": true` and is read again after
  5 minutes, like an error; the page keeps showing it meanwhile.
- If both reads fail, the summary is `{"error"}`, kept for 5 minutes, and the
  page shows `details unavailable`.
- The timeout is `config.CHECKS.timeout` (30 s).
- Output over 1 MB, or JSON of the wrong shape, counts as an error. It does
  not crash the page.

## Testing

- `ui/tests/test_failures.py` reader tests:
  - the billing annotation fixture;
  - a failed step with annotations;
  - notice-only annotations, which are dropped;
  - control characters and oversized text, which are cut;
  - invalid JSON, which gives an error.
- Argv tests: only the two `gh api` paths are allowed. A hostile slug or id
  raises an error before anything is spawned. Extend `test_allowlist.py`
  and `test_child_env.py`.
- Cache tests, with a fake clock:
  - a completed job is read only once;
  - at most 10 reads per repo are in flight at once;
  - an error is retried after 5 minutes.
- Server test: `add_checks` attaches `failure` only to failing Actions
  checks.
- DOM tests with `dom_harness.js`:
  - the `not started` badge;
  - the Why column cells;
  - the tooltip lines;
  - escaping of GitHub text.
- Final checks: `./run-tests.sh` and
  `/usr/bin/python3 -I scripts/build-plugin --check`.
