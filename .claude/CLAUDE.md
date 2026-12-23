# SWE Factory engine

This checkout owns the engine and dashboard. Follow the shared instructions
below for isolated tests and compatibility with the separate Mac app.

@../AGENTS.md

## Running checks

```sh
./run-tests.sh -k test_hook_stopped_kills_its_child -x             # one test, seconds; arguments go to pytest
./run-tests.sh                                                     # whole runtime suite, about 10 minutes
uv run --no-project --with pytest python -m pytest tests/plugin    # plugin sync and build, about 2 minutes
```

- Start with the tests for the code you changed. A broad `-k` word is not
  quick: `-k guard` selects about 5,000 tests and takes 5 minutes.
- Run the whole suite in the background and keep working on something
  independent while it finishes.
- `run-tests.sh` tests a temporary copy with its own `HOME`. A direct
  `pytest` call on `payload/factory/tests` skips that isolation.

## Files that mislead

- `hooks/hooks.json` and `payload.lock.json` are generated. Edit
  `payload/settings/factory-hooks.json` or the payload source, then run
  `python3 scripts/build-plugin`.
- `~/.claude/factory`, `~/.claude/agents/factory-*` and the installed skills
  are copies from the last release. Edit `payload/` here; an edit to a copy
  never reaches the repository.
- `tools/release.workflow.yml` is an inactive template. Until
  `tools/release-base` exists, every PR that changes what the plugin ships
  advances both plugin manifests.
