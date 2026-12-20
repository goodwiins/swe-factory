# SWE Factory CI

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
CircleCI job.

```sh
results_dir=$(mktemp -d)
bash .circleci/run-macos-tests.sh "$base_sha" focused "$results_dir"
```

Use `full` for a pre-release or scheduled runtime and verifier run. The
runner saves JUnit reports and writes `macos-result.json` after both commands
pass and the sandbox tests actually run. The runner fetches `main` to confirm
that the supplied base is current.

## Merge verification

1. Verify the PR's current head has a successful `linux` check from the
   CircleCI Checks GitHub App and inspect that run's artifact.
2. Check that the artifact head is the PR head and that its base matches the
   current target branch SHA. Update the PR and rerun CI when the base moves.
3. At the PR head, compare the downloaded CircleCI artifact with the Mac's
   result. Use the Linux job's `checkout-evidence.json` for the first argument.
   The Mac also writes a file with that name.

   ```sh
   git fetch --no-tags origin +refs/heads/main:refs/remotes/origin/main
   python3 -I .circleci/check-macos-evidence.py \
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

Where GitHub rulesets support it, pin the required `linux` check to the
CircleCI Checks App and require an up-to-date branch. Keep the job-level
commit statuses for diagnostics.

## Factory CI report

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
