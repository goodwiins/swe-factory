# SWE Factory CI

## GitHub Actions

`.github/workflows/plugin.yml` runs on pull requests targeting `main`, on
pushes to `main` and by hand. Standard GitHub-hosted runners are free for
public repositories, so its jobs run side by side.

- `checkout-base` runs first. A PR head that does not contain `main`, or a
  shipped change without a new version, fails here and nothing else starts.
- `packaging` (Python 3.9 and 3.12), `dashboard` and four `payload-linux`
  shards cover what the Travis job runs one after another. `dashboard` also
  runs on a Mac, for the port guard and the sandbox tests.
- Four `payload-macos` shards run the whole payload suite on a Mac,
  including the seven verifier files. They are skipped when
  `checkout-evidence.py` reports `macos_required: false`. A push to `main` is
  compared with the tip before the push, so every commit in it counts.
- To replace a failed or cancelled push run, re-run that run: it keeps its
  base. A new manual run on `main` always includes the Mac shards, but it
  checks the version against the first parent only.
- `ci` passes only if every job it needs passed. Require this one check in
  branch protection.

`.circleci/split-payload-tests.py` picks each shard's files from the seconds
in `.circleci/payload-test-seconds.json`. A file without an entry counts as
10 seconds and still runs. Update the numbers when the shards drift apart.

Keep self-hosted runners, including the Mac mini, out of this workflow. A
fork's pull request would run its code on them.

## Travis CI

Travis CI runs one Linux job on pull requests targeting `main` and on pushes
to `main`. It checks the PR head against the first parent of GitHub's test
merge, then checks the release version, Python 3.9 compatibility, plugin
packaging on Python 3.9 and 3.12, the offline eval grader, the dashboard
with Node 24, and the Linux runtime suite. The suites run sequentially.
The job prints `checkout-evidence.json` during `before_install`. Use the
record only after the whole job passes. A new commit on a PR branch must
contain the current `main` to pass. Other branch pushes are excluded.

The CircleCI workflow is disabled. Travis and the Mac use shared scripts
and requirements under `.circleci/` without contacting CircleCI. The
historical Factory `ci-report` command reads CircleCI and cannot verify
Travis builds. Use the [merge checks](#merge-verification) below.

The Linux suite excludes seven verifier files that need macOS. The
helper runs on the system Python at `/usr/bin/python3`, while the test
suite runs on Python 3.12. Tests that need codesign, libproc or the
builder sandbox run on macOS.

## macOS verification

Run this from a worktree at the PR head on an isolated Mac with `uv`,
Python 3.12, Node.js 24, and `gitleaks`. Use the base SHA recorded by the
Linux job.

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
dashboard. Each of the seven verifier modules Travis omits must execute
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

1. Open the current PR head's **Travis CI - Pull Request** check from the
   Travis CI GitHub App. Require a successful build that ran both
   `.travis/checkout.sh` and `.travis/linux.sh`. A skipped build or an old
   packaging-only check is insufficient.
2. Copy the JSON object from the checkout step to `checkout-evidence.json`.
   Take the numeric build ID from the check URL ending in `/builds/<id>`.
   Check the branch and job ID against the log. Verify the head and base
   against the live PR. Update the PR and rerun CI if the base moves.
3. In a clean checkout of that PR head, compare the Travis record with
   the Mac's result.

   ```sh
   git fetch --no-tags origin +refs/heads/main:refs/remotes/origin/main
   python3 -I .circleci/check-macos-evidence.py --travis-build "$build_id" \
       "$download_dir/checkout-evidence.json" "$results_dir/macos-result.json"
   ```

   The check recomputes `macos_required` from the changed paths and compares
   the repository, head, tree and base with Git. Omit the second argument
   only if macOS is optional. A supplied result must report a passing
   `focused` or `full` suite. Add `--full` to require a full run even for
   documentation changes. On `main` itself the base is its first parent.

This default check validates consistency only. Obtain the result from a
trusted Mac. Changes to CI, path policy and the checker need owner review.

### Optional signed Mac results for PRs

Run the checker in a clean PR checkout from an independent environment.
Keep reviewed copies of `check-macos-evidence.py` and `checkout-evidence.py`
together outside that checkout. Protect them and the OpenSSH
`allowed_signers` file from PR code and artifact downloads. Provision the
Mac verifier's public key independently under principal `macos-verifier`.
Use a personal or root-owned trust file without group or public write access.

The trusted verifier must attest to the actual run. It supplies an OpenSSH
signature over the original bytes of `macos-result.json` in namespace
`swe-factory-macos-result-v1`, saved beside it as `macos-result.json.sig`.
Keep signing authority separate from the tested code. Never sign an
unverified result supplied by a PR.

Use the live GitHub PR head and current main SHA, refresh `origin/main`
and verify the successful Travis App check as above.

```sh
python3 -I "$reviewed/check-macos-evidence.py" --allowed-signers "$trust/allowed_signers" \
    --pr-head "$head_sha" --pr-base "$base_sha" --travis-build "$build_id" \
    "$download_dir/checkout-evidence.json" "$results_dir/macos-result.json"
```

Omit the Mac path for an unaffected change. A supplied Mac result always
requires a signature in this mode. The checker authenticates only the Mac
record.

For a read-only GitHub cross-check, add `--github-pr "$pr_number"` to the
signed command above. Keep all three pins. Use a trusted `gh` installation
with read access to the PR, refs and checks. Before and after checking the
artifacts, the checker reads the open PR, current `main` ref and latest
Travis PR check and suite. It requires the same repository for both branches,
one successful check from app 67, one matching PR association on both the
check and suite, and a Linux record naming the source branch and build.
Missing data, changed pins or a replacement check stop verification.
Without `--github-pr` the comparison stays offline.

GitHub reports current PR associations. They cannot prove which base the
Travis job actually tested, which steps ran or where the Linux JSON came
from. Check the job ID, checkout record and steps against the trusted build
log. The reads are separate snapshots. Recheck at merge. All checks above
are read-only.

### Publish a trusted PR check

Use a dedicated GitHub App installed on `goodwiins/swe-factory` with read
access to contents and pull requests and write access to checks. Keep its
installation credentials on the independent verifier. Never give PR code,
the test process or a PR workflow access to the publisher or signing key.
Use a clean checkout for inspecting Git objects only. Run the reviewed
checker from outside it. The owner supplies the App ID and trusted public
keys independently of the PR. The App ID differs from its installation ID.

After verifying the Travis log, use the signed command with both
`--github-pr` and `--publish-check`. Run one publisher at a time per head.
The `gh` process must already authenticate as the verifier App.

```sh
python3 -I "$reviewed/check-macos-evidence.py" --allowed-signers "$trust/allowed_signers" \
    --pr-head "$head_sha" --pr-base "$base_sha" --travis-build "$build_id" \
    --github-pr "$pr_number" --publish-check "$app_id" \
    "$download_dir/checkout-evidence.json" "$results_dir/macos-result.json"
```

For an unaffected PR, omit the Mac path. The independently computed path
policy decides whether that is allowed. Pass `--full` to require a full
suite regardless of paths. Fork PRs need a reviewed same-repository branch
before the checker can verify their Travis association.

After the first live check, the publisher starts `macOS/trusted` on the
PR head. Its external ID records the PR, base SHA and Travis build. It
checks the returned App and run IDs, verifies the records and rechecks
the live PR and Travis result before reporting success. Bad evidence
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
PR with the current base, `Travis CI - Pull Request` from App 67, and
`macOS/trusted` from the dedicated App. It adds no approval count and
grants no bypass. Activation stops direct pushes, including admin pushes.

1. Before enabling enforcement, confirm reliable Mac runs and enroll the
   verifier independently. Rehearse on a disposable protected branch with
   the same rules. Verify that an affected PR with missing, failed, stale
   or insufficient evidence stays blocked. Confirm the correct App can
   pass a signed result and a docs-only change without a Mac result.
2. With owner approval, review existing rules and import the disabled
   draft under **Settings → Rules → Rulesets**. Verify both expected App
   sources and the strict up-to-date requirement before activating.
   Never accept an arbitrary source to work around an enrollment failure.
3. Read back `gh api repos/goodwiins/swe-factory/rules/branches/main`.
   Confirm both App IDs and the current-base rule. If delivery fails,
   pause merges. With owner approval, disable only this ruleset and
   verify the previous rules remain in effect.

### Release verification

Travis runs verification only. Keep the release workflow template inactive.
After [client migration](../README.md#moving-releases-out-of-prs), the
template accepts only a successful `Travis CI - Branch` check from the
Travis app (ID 67) on the current `main` commit. The publisher checks the
latest run, build URL and suite again before updating either ref. A PR
check cannot publish. Until activation, follow the
[manual release process](../README.md#releasing).
