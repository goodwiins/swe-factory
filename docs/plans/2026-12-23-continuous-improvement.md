# Continuous improvement for agent decisions

The goal is to catch a repeated mistake before it reaches another job.
Start with one observed decision, preserve a synthetic example, and compare
both hosts before and after a change. Keep Factory disabled throughout.

## 1. Choose one decision

Run `python3 -IB evals/improve.py --check` from the repository root.
Start with an outstanding failure. Otherwise refresh changed inputs, then
extend coverage one case at a time. Use `--json` to see the full list per host.

For a new incident, describe the expected action and the observable mistake.
Recreate the smallest snapshot in `evals/cases/` with invented identifiers,
paths and data. Add its ID, origin and expectations to `evals/cases.json`.
Keep transcripts, real job IDs, owner replies, credentials and reports out of
Git. The identifier test catches common mistakes. Review each fixture manually.

## 2. Reproduce and isolate the cause

Add one test that rejects the bad action and one that accepts the right one.
Include a near miss where the same action would be wrong. For example, a
complete shortlist permits dispatch and a partial read requires retry.
Run the affected grader tests before changing a prompt or the engine.

Use local replay to distinguish a grading error from an agent error. Check
policy and the relevant engine test before choosing which to change.
For an owner decision, also follow the [owner replay procedure](../../README.md#owner-decision-replay).
Keep the original baseline and fix one cause at a time.

## 3. Compare the same cases on both hosts

Use a private temporary directory and the same model on each host before
and after the change. Substitute the relevant cases for this example.
A graded failure still produces a useful report. Stop on a runner error.
The seed used Claude Code 2.1.357 with `--model claude-mythos-5-2` and
Codex CLI 0.172.0 with its default model. The example uses those settings.
The suggested next commands omit the model. Add the original model when
comparing against a previous run.

```sh
results=$(mktemp -d) && (
  for host in claude codex; do
    set -- --host "$host"
    if [ "$host" = claude ]; then set -- "$@" --model claude-mythos-5-2; fi
    python3 evals/run.py "$@" --case picker-shortlist \
      --case picker-shortlist-incomplete --json > "$results/$host.json" || test "$?" = 1 || exit 2
  done
  python3 -IB evals/improve.py --check \
    --report "$results/claude.json" --report "$results/codex.json"
)
```

For a new case, run the example with that case before editing. Preserve the
initial verdicts outside Git, then repeat the example after the change and
compare against the saved directory.

```sh
before=$(mktemp -d) && (
  for host in claude codex; do
    python3 -IB evals/improve.py --record "$results/$host.json" > "$before/$host.json" || exit 2
  done
)
# After the change, run the example again to obtain fresh reports, then compare.
python3 -IB evals/improve.py --baseline-dir "$before" \
  --report "$results/claude.json" --report "$results/codex.json"
```

Keep model and CLI versions in the verification notes. IDs cover the host,
rendered prompt and snapshot, case definition and grading inputs. For grades
that use the engine, any change in the engine or its loaded helpers makes
the results stale. Each process captures the grader sources at import,
including the code that parses the answer and decides pass or fail. An
edit during a live call takes effect on the next invocation. IDs cannot
authenticate a report or prove that the model stayed the same.

## 4. Review and keep the regression

Use `--record` on a fresh report to propose one replacement at a time.
Review the diff and copy the candidate only after checking its source and
verdict. Never redirect onto the original file. Partial runs preserve the
other cases. Do not delete or overwrite failures to make a check pass.

Keep measured case IDs stable. The checkout job compares the reviewed
keys with both files in the base commit. Deleting or renaming a measured
case fails the check, even if the catalog and both baselines change together.
Keep the old case as a control and add a new ID for a different behavior.
The first baseline commit may start from a base with neither file.

```sh
python3 -IB evals/improve.py --check --against "$(git rev-parse origin/main)"
```

```sh
python3 -IB evals/improve.py --record "$results/claude.json" > "$results/claude-candidate.json"
diff -u evals/baselines/claude.json "$results/claude-candidate.json"
```

Repeat for Codex. Run the [affected checks](../engineering-standards.md)
and request independent review of the fixture, change and evidence. Record
the tested revision, host and model, before and after verdicts, regressions,
skips and follow-ups in Linear. A grader correction or a replay pass alone
cannot establish better agent behavior.

## 5. Check each proposed change

The Linux and macOS dashboard jobs in [GitHub Actions](../ci.md#github-actions)
check the committed baselines offline. A recorded failure blocks the shared
`ci` check even if another case improves or the failing prompt changes.
A changed pass becomes stale. Missing and stale passes are advisory while
coverage grows. Use `--strict` to require a current pass on every case for
both hosts. Consider making it required after both catalogs are covered.

The initial cases cover complete and incomplete shortlists, an interrupted
draft and an unconfirmed Linear update. The two decision cases use short
prompts. Use the `orchestrator-*` cases to check the shipped instructions.
Expand to the role prompts and new incidents as they are reviewed. The
evidence check never calls a model, updates a baseline, merges a change
or installs a plugin. Normal review and release checks still apply.


## One autonomous pass

Use a reviewed checkout. A preview only reads local inputs. Failures take
priority over stale evidence across both hosts. With `--expand`, the next
unmeasured pair comes last. Use `--case` to request a specific pair.

```sh
python3 -IB evals/cycle.py --expand
```

The live pilot covers six pairs in `evals/cycle.py` for picker, code review
and approval decisions. An unsupported failure needs a person to choose a
counterexample. Give the two CLIs the model IDs available on this machine.
The pilot uses Claude Mythos 5.2 and requires an explicit Codex model. The
following example uses the Codex model from the reviewer and approver runs.

```sh
private=$(mktemp -d) && python3 -IB evals/cycle.py --expand \
  --codex-model gpt-6.3-astra --out "$private/pass"
```

Only `--out` starts live runs. The destination must be new and outside the
checkout. Omit `--expand` for routine checks to spend nothing when the
reviewed inputs are current. The local command runs once. CI never uses
signed-in model CLIs.

1. Run both cases on both hosts without tools. Retain the original reports
   for `improve.py --report` and `--record`. If both cases fail, stop.
2. Repeat a failure once on each affected host. For a consistent failure,
   ask Mythos for a single, general wording change. Ambiguous causes,
   engine errors and grading mistakes need separate investigation.
3. Render a temporary prompt, keeping the fixtures and graders unchanged.
   Require the failing case and the control to pass on both hosts. A
   second run repeats the target and checks a third case withheld from the
   author. A separate Codex invocation reviews the evidence. Only explicit
   approval produces `proposal.patch`. The private `review.json` preserves
   the decision. A pass takes at most sixteen calls including confirmation,
   proposal, reruns and review.
4. Review the diff in a separate worktree. Check that it preserves policy
   and generalizes beyond the fixtures. Run additional held-out cases and
   the [release checks](../engineering-standards.md) before a draft PR.
   Include the plugin version and regenerated files for shipped changes.
   Never publish private reports, apply a proposal blindly or merge it
   automatically.

Exit 0 means no work or a clean pair. Exit 1 means a failure remains in
the checkout, including when a candidate passed in isolation. Exit 2 means
incomplete evidence, an unsupported case or an inconsistent result.
Candidate reports apply to the proposed wording only. Recheck a candidate
after applying it. Neither a passing pair nor a single approved patch
establishes broad improvement.
