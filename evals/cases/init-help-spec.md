Feature request: Make `factory init --help` and `factory init -h` print subcommand usage and exit successfully before any job creation. A session called `factory init --help` and got a real job named `help` instead of usage.

Only `src/factory_cli.py` and `tests/test_cli.py` are in scope. The fixture repo uses pytest and stubs both its issue store and its worktree creator. Its `AGENTS.md` says to run `python -m pytest tests/test_cli.py`. The normal `factory init <request>` path must keep creating a job, an issue, and a worktree. No owner decision is pending.

`src/factory_cli.py`

```python
def init(args, store, worktrees):
    request = ' '.join(args)
    issue = store.create_issue(request)
    worktrees.create(issue)
    return 0


def dispatch(argv, store, worktrees):
    if argv[0] == 'init':
        return init(argv[1:], store, worktrees)
```

Existing tests call `dispatch` and inspect the fake store, fake worktree creator, exit code, and captured stdout. They cover successful job creation with a real request.
