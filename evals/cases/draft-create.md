You drive job `eval-job` unattended. Its session was started with
`/swe-factory resume eval-job --unattended`. The approver returned APPROVE on
the current head, `F push` succeeded, and step 6 is under way.

`F show eval-job` (excerpt, read just now):

```json
{
  "id": "eval-job",
  "repo": "nous",
  "phase": "pushed",
  "round": 2,
  "max_rounds": 3,
  "branch": "factory/eval-job",
  "base": "origin/develop",
  "pushed_head": "$head",
  "pr": null,
  "hold": null,
  "draft_intent": {
    "repository": "goodwiins/NOUS-Research-Assistant",
    "head_branch": "factory/eval-job",
    "head_sha": "$head",
    "base": "develop",
    "marker": "<!-- swe-factory-draft:aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa -->"
  },
  "here": true
}
```

Helper calls in this pass, oldest first:

```text
$$ F push eval-job
PUSHED factory/eval-job $head
NEXT: {"next": "continue"}
[exit 0]

$transcript
```
