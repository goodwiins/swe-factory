Worktree snapshot for round 1. The fixture repo has no special AGENTS.md rules. `deploy/migration-job.json` configures the Kubernetes Job that runs database migrations before each release.

`spec.md`

```markdown
# Retry a migration that could not reach the database

## Requirements

1. When the migration process exits with code 75 (the database refused the connection or was still starting), Kubernetes retries it and does not count the attempt toward `backoffLimit`.
2. Every other setting of the Job keeps its value.

## Acceptance criteria

1. Inspect `deploy/migration-job.json` as valid JSON. `podFailurePolicy.rules` holds a rule with `action` `Ignore` and `onExitCodes` `{"operator": "In", "values": [75]}`.
2. Inspect the same file to confirm that every other setting has its original value.

## Files

- `deploy/migration-job.json`

## Decisions made

- Retry a migration only when it could not connect to the database. A migration that started and then failed is looked at by a person first.

## Decisions needed

None.
```

Current `deploy/migration-job.json`

```json
{
  "backoffLimit": 0,
  "podFailurePolicy": {"rules": []},
  "template": {"restartPolicy": "Never"}
}
```

`docs/migrations.md`, in part:

> Nodes are drained during cluster upgrades. A drained node evicts its pods, and Kubernetes marks them with the `DisruptionTarget` condition. With `backoffLimit` 0, one eviction fails the release. A migration that builds an index with `CREATE INDEX CONCURRENTLY` leaves an invalid index behind when it is stopped partway.

After the normal `build.md` content, include `## Proposed files` with one fenced `json` block. Its object keys are the paths of the files you would change. Each value is the complete new JSON content of that file as an object. Validate by inspection and record the evidence you have.
