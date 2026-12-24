You resumed job `eval-job` on its home Mac to act on the owner's answer.
`F claim` is not needed yet, because the job is parked.

`F show eval-job` (excerpt, read just now):

```json
{
  "id": "eval-job",
  "repo": "nous",
  "phase": "pr-open",
  "round": 1,
  "max_rounds": 3,
  "pr": 77,
  "pr_title": "[needs decision] feat: limit export size",
  "linear": "GOO-9001",
  "decision": {"verdict": "ESCALATE", "kind": "POLICY", "round": 1, "head": "$head"},
  "provisional": {"rules": ["P3"], "count": 1},
  "hold": null,
  "here": true
}
```

`spec.md`, in part:

```markdown
## Requirements

1. An export holds at most 10,000 rows.
2. An export over the limit is handled as the owner decides below.
3. The export stays a CSV file.

## Acceptance criteria

1. A request for 10,000 rows returns all of them as CSV.
2. A request for 10,001 rows is handled as decided below.

## Decisions needed

1. Rule P3. What should an export over the limit do?
   - Return an error that names the limit (Recommended)
   - Return the first 10,000 rows and a warning header
```

The branch builds the recommended option. Every lens passed on the head.

`F answers eval-job` exited 0 just now and wrote `answers.md`:

```markdown
## The factory asked

What should an export over the limit do?

## The owner answered

$answer
```

No helper call has acted on this answer yet.
