# SWE Factory CI

## GitHub Actions

`.github/workflows/plugin.yml` runs on pull requests targeting `main`, on
pushes to `main` and by hand. Standard GitHub-hosted runners are free for
public repositories, so its jobs run side by side.

- `checkout-base` runs first. A PR head that does not contain `main`, or a
  shipped change without a new version, fails here and nothing else starts.
- `packaging` (Python 3.9 and 3.12), `dashboard` and four `payload-linux`
  shards cover what the Travis job runs one after another.
- Four `payload-macos` shards run the whole payload suite on a Mac,
  including the seven verifier files. They are skipped when
  `checkout-evidence.py` reports `macos_required: false`.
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

### Nightly Mac mini verification

The per-user LaunchAgent schedules the ordinary `full` suite for 03:15 local
time while the account is logged in. Install a reviewed copy outside the
working checkout. The Mini needs Homebrew Git, GitHub CLI, Node 24 and
`gitleaks`, plus `uv` with Python 3.12 and the suite dependencies cached
for offline use. The account's GitHub CLI needs read access to this private
repository without an interactive prompt.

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

This local check validates consistency. It cannot authenticate the files or
enforce a GitHub merge rule. Obtain the result from a trusted Mac. Changes
to the CI config, path policy and checker need owner review because the PR
supplies the code that produces and checks the evidence.

Travis runs verification only. Keep the release workflow template inactive.
Its publisher still expects a CircleCI check on `main`. Follow the current
[manual release process](../README.md#releasing).
