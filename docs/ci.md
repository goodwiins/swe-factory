# SWE Factory CI

## GitHub Actions

`.github/workflows/plugin.yml` runs on pull requests targeting `main`, on
pushes to `main` and by hand. Standard GitHub-hosted runners are free for
public repositories, so its jobs run side by side.

- `checkout-base` runs first. A PR head that does not contain `main`, or a
  shipped change without a new version, fails here before the test jobs start.
  In this full checkout, `evals/improve.py --check --against "$base"`
  also rejects removal of a previously reviewed eval row from either host.
- `packaging` (Python 3.9 and 3.12), `dashboard` and four `payload-linux`
  shards run in parallel. Packaging checks generated files, Python 3.9
  compatibility and the plugin tests. The dashboard jobs on Linux and
  macOS run the offline eval tests, check the [reviewed agent results](../README.md#continuous-improvement)
  and run the dashboard tests with Node 24. Recorded failures and invalid
  evidence fail the job. Stale and unmeasured cases are advisory.
- Four `payload-macos` shards run the whole payload suite on a Mac,
  including the seven verifier files. They are skipped when
  `checkout-evidence.py` reports `macos_required: false`. A push to `main` is
  compared with the tip before the push, so every commit in it counts.
- A push to `main` skips the test jobs when `.circleci/tested-pr-run.py` finds
  the PR run that already passed on the same tree and base. It requires one
  squash-merged PR from this repository, an identical tree hash, a head that
  contains the previous tip and a green plugin run from the last three days.
  That run must include the Mac shards if the change needs them. Otherwise,
  and on any API failure, every job runs. The run summary links the reused run.
- To replace a failed or cancelled push run, re-run that run: it keeps its
  base. A new manual run on `main` always includes the Mac shards, but it
  checks the version against the first parent only.
- `ci` is the merge check. It requires all of the above jobs to pass except
  the explicitly optional Mac payload shards and, on a push to `main`, jobs
  skipped for a reused PR run. If configuring branch
  protection, select `ci` from GitHub Actions.

`.circleci/run-payload-shard.py` runs a shard as one lane per core. Each lane
is a separate `run-tests.sh` with its own temporary home. The seconds in
`.circleci/payload-test-seconds.json` set the lanes, and a long file is dealt
out by test: `test_guard.py#2/8` is its second of eight parts. A file without an
entry counts as 10 seconds and still runs. Update the numbers when the lanes
drift apart. To repeat one lane, copy its command from the log and run it from
the checkout root, for example
`./run-tests.sh --part=test_guard.py=2/8 test_guard.py`. Add `--plan` to
print the lanes without running them. The packaging and dashboard jobs
use every core through `pytest-xdist` with one file per worker.

Keep self-hosted runners, including the Mac mini, out of this workflow. A
fork's pull request would run its code on them.

GitHub Actions is the only CI provider for merges. The top-level
[Travis condition](https://docs.travis-ci.com/user/conditions-v1/) in
`.travis.yml` skips requests while the app is installed. Ignore old Travis
checks. The CircleCI workflow remains disabled. GitHub Actions uses the
shared scripts under `.circleci/` locally. The historical Factory
`ci-report` command reads CircleCI and cannot verify Actions runs.

Linux excludes seven verifier files that need macOS. Hosted Mac jobs
cover these files and the tests that need codesign, libproc or the
builder sandbox. Live tests still need an isolated account or VM.

## macOS verification

The hosted Mac jobs are part of `ci`. For an independent check, use a
worktree at the PR head on an isolated Mac with `uv`, Python 3.12,
Node.js 24 and `gitleaks`. Use the base SHA from `checkout-base`.

```sh
results_dir=$(mktemp -d)
bash .circleci/run-macos-tests.sh "$base_sha" focused "$results_dir"
```

Use `full` for a pre-release or scheduled runtime and verifier run. The
runner saves JUnit reports and writes `macos-result.json` after both commands
pass and the sandbox tests actually run. The runner fetches `main` to confirm
that the supplied base is current.

### Nightly verification on a dedicated Mac

The per-user LaunchAgent schedules the ordinary `full` suite for 03:15 local
time while the account is logged in. Install a reviewed copy outside the
working checkout on a dedicated Mac separate from the build machine.
It needs Homebrew Git, GitHub CLI, Node 24 and
`gitleaks`, plus `uv` with Python 3.12 and the suite dependencies cached
for offline use. The account needs to fetch the repository without an
interactive prompt. Advisory reporting also requires permission to publish
commit statuses.

```sh
root="$HOME/Library/Application Support/SWEFactoryNightly"
label=com.goodwiins.swe-factory-nightly
agent="$HOME/Library/LaunchAgents/$label.plist"
install -d -m 700 "$root"
mkdir -p "$HOME/Library/LaunchAgents"
install -m 600 .circleci/nightly-macos.py "$root/nightly-macos.py"
sed "s|__HOME__|$HOME|g" ".circleci/$label.plist" > "$agent"
plutil -lint "$agent"
launchctl bootstrap "gui/$(id -u)" "$agent"
```

For a manual run, use `/usr/bin/python3 -IS "$root/nightly-macos.py"`.
The runner locks out concurrent runs, fetches only GitHub's `refs/heads/main`
into a fresh bare repository and detaches a new checkout at that commit.
The suite uses this local snapshot as its remote, a temporary home and a
temporary directory. Only the fetching and optional reporting processes
use the account's home. The suite reuses prepared uv runtimes and caches.
This is process and file isolation within the account. The runner refuses
`FACTORY_LIVE=1`. Live tests need their own disposable account or VM.

Inspect `$root/latest.json` and the timestamped directory it names for
`status.json`, `run.log`, JUnit reports and passing `macos-result.json`.
The status records elapsed seconds before reporting and the suite exit
code when launched. On a zero exit, the runner checks both JUnit reports.
Any test and skip totals declared in a suite or its parent must match the
individual cases. A reported failure or error invalidates the run.
The runtime and dashboard counts separate executed and skipped cases.
Verifier counts are a subset of runtime and sandbox probes a subset of
dashboard. Each of the seven verifier modules Linux omits must execute
at least one case. All three sandbox denial probes must run. Review
changes to those lists alongside the installed runner.

A timeout after four hours, a test failure or missing or mismatched evidence
fails the run. Review old run directories for retention. The template keeps
results local. To opt in to GitHub reporting, append `--report-status` to
`ProgramArguments` before loading the agent. The GitHub account then needs
commit status write access. The runner reports `macOS/nightly` for the exact
tested commit and records delivery separately. Keep it advisory until the
nightly runs prove reliable.

## Merge verification

1. Require a successful `pull_request` run of
   [plugin.yml](../.github/workflows/plugin.yml) for the current PR head
   and a green **ci** job from GitHub Actions. Review the Mac jobs and any
   skips. A manual run or a push run cannot substitute for the PR run.
2. Take the run ID from `/actions/runs/<id>`. Download the checkout record
   from that run and compare its branch, head, tree and base against the
   PR checkout and current `main`. The workflow ID should be
   `github:<id>` and `job_number` is the workflow run number.
   If the base advanced, update the PR and run CI again.

   ```sh
   download_dir=$(mktemp -d)
   gh run download "$run_id" -R goodwiins/swe-factory -n checkout-evidence -D "$download_dir"
   cat "$download_dir/checkout-evidence.json"
   git fetch --no-tags origin +refs/heads/main:refs/remotes/origin/main
   git rev-parse HEAD 'HEAD^{tree}' origin/main
   ```

3. Obtain owner review for changes to CI, the path policy or the evidence
   checker. Recheck both revisions before merging, then verify the resulting
   `push` run on `main`.

For an additional [independent Mac run](#macos-verification), compare the
two records in a clean checkout of the PR head with an up-to-date
`origin/main`. This optional comparison checks consistency only.

```sh
python3 -I .circleci/check-macos-evidence.py --github-run "$run_id" \
    "$download_dir/checkout-evidence.json" "$results_dir/macos-result.json"
```

The checker recomputes `macos_required` from the changed paths. It requires
a passing `focused` or `full` Mac result for affected changes. Add `--full`
to require a full run even for documentation changes. On `main` the
independent checker assumes a single first-parent step.

### Optional signed Mac results for PRs

Run the checker in a clean PR checkout from an independent environment.
Keep reviewed copies of `check-macos-evidence.py`, `checkout-evidence.py`
and `github-ci.py` together outside that checkout. Protect them and the OpenSSH
`allowed_signers` file from PR code and artifact downloads. Provision the
Mac verifier's public key independently under principal `macos-verifier`.
Use a personal or root-owned trust file without group or public write access.

The trusted verifier must attest to the actual run. It supplies an OpenSSH
signature over the original bytes of `macos-result.json` in namespace
`swe-factory-macos-result-v1`, saved beside it as `macos-result.json.sig`.
Keep signing authority separate from the tested code. Never sign an
unverified result supplied by a PR.

Use the live GitHub PR head and current main SHA, refresh `origin/main`
and verify the successful Actions run as above.

```sh
python3 -I "$reviewed/check-macos-evidence.py" --allowed-signers "$trust/allowed_signers" \
    --pr-head "$head_sha" --pr-base "$base_sha" --github-run "$run_id" \
    "$download_dir/checkout-evidence.json" "$results_dir/macos-result.json"
```

Omit the Mac path for an unaffected change. A supplied Mac result always
requires a signature in this mode. The checker authenticates only the Mac
record.

For a read-only GitHub cross-check, add `--github-pr "$pr_number"` to the
signed command above. Keep all three pins. Use a trusted `gh` installation
with read access to PRs, refs, checks and Actions. The checker reads the
open PR, current `main`, latest `ci` job, suite and matching plugin run
before and after checking the artifacts. It requires both branches in
this repository, the GitHub Actions app (15368), matching PR associations
and the same branch, run ID and number. Missing data, changed pins and
replacement runs stop verification. Without `--github-pr` it stays offline.

GitHub's PR associations describe the current refs. Compare the checkout
artifact and steps with the trusted workflow log to confirm the actual
base. Recheck at merge. This read-only check leaves enrollment and check
publication to the independent verifier.

### Publish a trusted PR check

Use a dedicated GitHub App installed on `goodwiins/swe-factory` with read
access to contents, pull requests and Actions and write access to checks. Keep its
installation credentials on the independent verifier. Never give PR code,
the test process or a PR workflow access to the publisher or signing key.
Use a clean checkout for inspecting Git objects only. Run the reviewed
checker from outside it. The owner supplies the App ID and trusted public
keys independently of the PR. The App ID differs from its installation ID.

After verifying the Actions artifact and log, use the signed command with both
`--github-pr` and `--publish-check`. Run one publisher at a time per head.
The `gh` process must already authenticate as the verifier App.

```sh
python3 -I "$reviewed/check-macos-evidence.py" --allowed-signers "$trust/allowed_signers" \
    --pr-head "$head_sha" --pr-base "$base_sha" --github-run "$run_id" \
    --github-pr "$pr_number" --publish-check "$app_id" \
    "$download_dir/checkout-evidence.json" "$results_dir/macos-result.json"
```

For an unaffected PR, omit the Mac path. The independently computed path
policy decides whether that is allowed. Pass `--full` to require a full
suite regardless of paths. Fork PRs need a reviewed same-repository branch
before the checker can verify their Actions association.

After the first live check, the publisher starts `macOS/trusted` on the
PR head. Its external ID records the PR, base SHA, Actions run and run attempt. It
checks the returned App and run IDs, verifies the records and rechecks
the live PR and Actions result before reporting success. Bad evidence
reports failure. A delivery error exits nonzero. Inspect the check on
GitHub before retrying an interrupted request. No logs or local paths
are published. The separate `macOS/nightly` status remains advisory.

### Stage and activate the main ruleset

Generate the proposed [GitHub ruleset](https://docs.github.com/en/rest/repos/rules#create-a-repository-ruleset)
locally. This command makes no GitHub requests.

```sh
python3 -I "$reviewed/check-macos-evidence.py" --print-ruleset "$app_id" > "$trust/main-ruleset.json"
```

The draft is disabled and targets only `refs/heads/main`. It requires a
PR with the current base, `ci` from GitHub Actions (App 15368), and
`macOS/trusted` from the dedicated App. It adds no approval count and
grants no bypass. Activation stops direct pushes, including admin pushes.

1. Before enabling enforcement, confirm reliable Mac runs and enroll the
   verifier independently. [Rehearse on a disposable protected
   branch](#rehearse-on-a-disposable-branch) first. Verify that an affected
   PR with missing, failed, stale or insufficient evidence stays blocked.
   Confirm the correct App can pass a signed result and a docs-only change
   without a Mac result.
2. With owner approval, review existing rules and import the disabled
   draft under **Settings → Rules → Rulesets**. Verify both expected App
   sources and the strict up-to-date requirement before activating.
   Never accept an arbitrary source to work around an enrollment failure.
3. Read back `gh api repos/goodwiins/swe-factory/rules/branches/main`.
   Confirm both App IDs and the current-base rule. If delivery fails,
   pause merges. With owner approval, disable only this ruleset and
   verify the previous rules remain in effect.

### Rehearse on a disposable branch

Pass `--base-ref "$rehearsal"` to the checker for a PR that targets a branch
other than `main`. It then requires the PR, the fetched `origin/$rehearsal`
and both evidence records to name that branch. `--pr-base` is the current
SHA of the rehearsal branch. Without the option only `main` is accepted.

A rehearsal reports `macOS/rehearsal`, never `macOS/trusted`. GitHub attaches
a check to the commit, so a rehearsal head could otherwise open a PR to
`main` with the required check already green. Print the matching disabled
ruleset, which requires `macOS/rehearsal` on that branch and otherwise has
the same rules.

```sh
python3 -I "$reviewed/check-macos-evidence.py" --print-ruleset "$app_id" \
    --base-ref "$rehearsal" > "$trust/rehearsal-ruleset.json"
```

The plugin workflow compares a PR with the branch it targets, but runs only
for PRs to `main`. Before opening the rehearsal PRs, commit one change to the
disposable branch: add its name to the `pull_request` filter in
`.github/workflows/plugin.yml`. Never merge that change into `main`.

For the Mac evidence, run `run-macos-tests.sh` with `MACOS_BASE_REF` set to
the rehearsal branch and pass that branch's current SHA as the base.

## Releases

Keep the release workflow template inactive until
[client migration](../README.md#moving-releases-out-of-prs). The template
listens for a successful `plugin` push run on the current `main` commit.
The publisher verifies the workflow, final `ci` job and suite again before
updating either ref. PR and manual runs cannot publish. Until activation,
follow the [manual release process](../README.md#releasing).
