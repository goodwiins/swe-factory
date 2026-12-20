# SWE Factory CI

Travis CI runs one Linux job on pull requests targeting `main` and on pushes
to `main`. It checks the PR head against the first parent of GitHub's test
merge, then checks the release version, Python 3.9 compatibility, plugin
packaging on Python 3.9 and 3.12, the offline eval grader, the dashboard
with Node 24, and the Linux runtime suite. The suites run sequentially.
The job prints `checkout-evidence.json` during `before_install`. Use the
record only after the whole job passes. A new commit on a PR branch must
contain the current `main` to pass. Other branch pushes are excluded.

The CircleCI `linux` workflow checks packaging on Python 3.9 and 3.12,
release versions, the eval grader, and the dashboard. Its
`factory-payload-linux` job runs the factory payload suite with
`./run-tests.sh`, except the verifier files that need `sandbox-exec`;
tests that need codesign, libproc or the macOS builder sandbox skip there
and run in the macOS verification below. Open the
`packaging-and-dashboard-python312` job to download `checkout-evidence.json`.
The artifact identifies the tested head and tree, the fetched base SHA,
and whether changed paths require macOS tests. A candidate that falls
behind `main` must be updated and tested again.

The `checkout-base` job runs the same base and version check first, on its
own. The other three jobs require it, so a head that does not contain `main`
fails in seconds and the long jobs do not start. `factory-payload-linux`
runs in four containers. `.circleci/split-payload-tests.py` gives each
container whole test files, picked by the file timings of earlier runs, and
fails the container if its shares do not cover every file exactly once.
Each container downloads the timings itself, so two containers can split
the files differently. Each one records its file list and shares, and the
`payload-split-check` job fails unless all four records are the same.

The helper's first line pins its interpreter to `/usr/bin/python3 -IS`
(GOO-911). The Linux image (`cimg/python:3.12.16-node`, Ubuntu 22.04) has
`/usr/bin/python3` 3.10.12, so the payload tests that run the helper as its
own file exercise the pin there; the Macs run it on the Command Line Tools'
Python 3.9.6. A test that needs `/usr/bin/python3` skips where it is missing.
`run-tests.sh` writes the test home's `.plugin-sync.json` (the record the
helper checks its own files against) for the copy it installs there.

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

1. Use the successful CircleCI Checks App `linux` check and download
   `checkout-evidence.json` from the Python 3.12 packaging job. If CircleCI
   blocked the workflow before execution for lack of credits, verify that
   reason on the job and use the Travis CI App's successful pull request
   check instead. A failing test, a skipped build or an old packaging-only
   Travis check cannot serve as a pass.
2. For Travis, open the check on the current PR head. Confirm that it ran
   both checkout and Linux scripts, copy the JSON object from the checkout
   step to `checkout-evidence.json`, and take the numeric build ID from the
   check URL ending in `/builds/<id>`. Check that the branch and job ID
   match the log. Verify the head and base against the live PR for either
   provider. Update the PR and rerun CI if the base moves.
3. In a clean checkout of that PR head, compare the Linux record with
   the Mac's result. Use the matching command for the provider.

   ```sh
   git fetch --no-tags origin +refs/heads/main:refs/remotes/origin/main
   # CircleCI
   python3 -I .circleci/check-macos-evidence.py \
       "$download_dir/checkout-evidence.json" "$results_dir/macos-result.json"
   # Travis CI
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

This manual fallback leaves provider statuses, required checks, owner
approval and release automation unchanged. The release publisher still
requires a successful CircleCI check on `main`.

## Factory CI report

The report covers CircleCI only. A successful Travis build does not change it.

`factory --repo swe-factory --read-only ci-report <pr-number>` reports the
head, base, workflow and check verdict. A fresh result requires one successful
job each for `packaging-python39`, `packaging-and-dashboard-python312` and
`factory-payload-linux` in that workflow. A fresh result also reports whether
the recorded Factory approval matches that PR revision. The command returns
`unknown` when artifact access or identity cannot be confirmed.
Configure `FACTORY_CIRCLECI_TOKEN` through the operator's secret
store with access to the project's artifacts, and keep it out of model
sessions. The report supplies evidence for the owner and leaves the existing
merge approval rules in place. Compare its results with five manual merge
decisions before considering enforcement.
