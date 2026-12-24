# Engineering standards for SWE Factory

Use this guide with [AGENTS.md](../AGENTS.md). It applies to development
in this checkout. Keep the installed Factory disabled.

## Find the owner of the behavior

| Change | Start here | What to preserve |
| --- | --- | --- |
| CLI, job state or leases | `payload/factory/bin/factory` and `payload/factory/bin/helper/` | Callers rely on exit codes, output formats and which files a command can change. |
| Agent instructions and host adapters | `payload/agents/`, `payload/skills/` and `codex/` | Both hosts must respect the same engine decisions. Keep prompts in sync with actual commands. |
| Build or installation | `scripts/build-plugin` and `scripts/factory-sync` | Generate artifacts from source. Preserve local edits when sync reports a conflict. |
| Dashboard | `ui/factory_ui/` and `ui/static/` | Reads must leave job state unchanged. Keep the Mac app contract in [AGENTS.md](../AGENTS.md#dashboard-and-mac-app-compatibility). |

## Make the change easy to review

- **Name the decision.** Prefer a name like `lease_expired` over `flag`.
  Separate checks from writes so a reviewer can see what authorizes a change.
  Reuse the existing validator when two callers need the same rule.
- **Handle errors where recovery is possible.** Catch specific exceptions
  around the operation that can fail. Distinguish missing, unreadable and
  invalid state. If ownership or approval is uncertain, stop before writing.
  Give the operator a useful reason without printing private job contents.
- **Preserve command boundaries.** Pass arguments as a list to Python
  subprocess calls. Quote shell expansions and check failures before using
  output. Keep diagnostics separate from machine-readable stdout.
- **Respect the target interpreter.** A syntax check cannot catch a call to
  a newer library API. Exercise changed Mac entry points on Python 3.9.
  Keep shell scripts compatible with their declared interpreter.
- **Edit sources.** Change Claude hook definitions in
  `payload/settings/factory-hooks.json`. Regenerate `hooks/hooks.json` and
  `payload.lock.json` with `python3 scripts/build-plugin`. For shipped changes,
  follow [Releasing](../README.md#releasing) for both manifest versions.

## Write a regression test that demonstrates the rule

Use a temporary job tree, synthetic data and fake external commands. Assert
what the caller observes. Avoid assertions about private helper call order.
For timing rules, control the clock or fixture timestamps instead of sleeping.

For example, a lease change should cover both of these cases in separate tests.

| Setup | Action | Expected evidence |
| --- | --- | --- |
| The caller holds a valid lease and meets every other prerequisite | Run a lease-protected write | The command succeeds and the intended state changes. |
| A different live session holds the lease | Attempt the same write | The CLI exits with code 3. The lease and protected job state stay unchanged. |

For owner decisions, begin with the [offline replay](../AGENTS.md#improving-owner-decisions).
For cross-host changes, exercise Claude Code and Codex fixtures separately.

## Choose verification by changed behavior

Run commands from the repository root. Start with a focused test while
iterating, then run each affected suite on the final tree.

| Area | Check |
| --- | --- |
| Runtime, guards or agent behavior | Focus with a matching pytest expression such as `./run-tests.sh -k guard -x`, then run `./run-tests.sh` in its isolated home. |
| Agent prompts, eval cases or grading | Run `uv run --no-project --python 3.12 python -m unittest discover -s evals -p 'test_*.py'`. Run `python3 -IB evals/improve.py --check` and follow the [comparison plan](plans/2026-12-23-continuous-improvement.md). Report offline results separately from fresh model runs. |
| Tracked Python, including executable scripts | `uv run --no-project --python 3.9 python .circleci/compile-py39.py` |
| Plugin build, sync or host integration | Run the plugin tests below on both CI interpreters. |
| Packaged files | `/usr/bin/python3 -I scripts/build-plugin --check` |
| Dashboard or Mac compatibility | Run the [dashboard and applicable app checks](../AGENTS.md#dashboard-and-mac-app-compatibility). |
| Development docs only | Verify links, paths and command examples against the checkout. Check that Claude still imports the shared instructions. No version bump is needed. |

Use the Python versions in the [GitHub Actions matrix](../.github/workflows/plugin.yml)
and the [pinned requirements](../.circleci/test-requirements.txt) used by the Linux jobs.

```sh
uv run --no-project --python 3.9 --with-requirements .circleci/test-requirements.txt python -m pytest tests/plugin -q -rs -p no:cacheprovider
uv run --no-project --python 3.12 --with-requirements .circleci/test-requirements.txt python -m pytest tests/plugin -q -rs -p no:cacheprovider
```

Before recommending a merge, follow [Merge verification](ci.md#merge-verification).
Match each result to the current PR head and base. Record the GitHub Actions
`ci` result and the Mac jobs. A queued Actions check is pending.
For a cancelled check, read its annotations before attributing it to a timeout.

Before reporting, inspect `git status --short`, the staged and unstaged
diffs, and any new files. Account for every changed file. Report the tested
revision, any uncommitted edits, checks and skips as described in the
[development goal loop](../AGENTS.md#development-goal-loop).

## References

- [Google Engineering Practices](https://google.github.io/eng-practices/review/reviewer/looking-for) covers design, complexity, naming and review of tests.
- [PEP 8](https://peps.python.org/pep-0008/) explains local consistency and narrow exception handling.
- [Google Testing Blog](https://testing.googleblog.com/2014/04/testing-on-toilet-test-behaviors-not.html) explains how to organize tests around observable behavior.
