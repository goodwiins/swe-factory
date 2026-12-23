An autonomous NOUS pass has capacity for a new job. No owner replies or cleanup
are pending. The default profile is autonomous. No other profile matches.
This is the entire result of `F --read-only shortlist --with-dependencies --compact`.

```json
{
  "scanned": 68, "candidates": 4,
  "windows": [["GOO-99001", "GOO-99002", "GOO-99003", "GOO-99004"]],
  "repos": {}, "resume_only": ["GOO-99001"],
  "checks": {
    "nous": {
      "cap_left": null, "free": ["GOO-99001", "GOO-99002", "GOO-99003"],
      "resume": {}, "elsewhere": {}, "held": {},
      "taken": {"GOO-99004": "gh failed; treat as taken"},
      "unchecked": ["GOO-99004"], "next": "continue"
    }
  },
  "review": ["GOO-99002", "GOO-99003"],
  "dependencies": {
    "GOO-99002": {"excluded": "excluded label"},
    "GOO-99003": {
      "title": "Fix sorting on the search page", "state": "Todo", "labels": [],
      "project": {"name": "NOUS", "id": "00000000-0000-4000-8000-000000000001"},
      "assignee": null, "blockedBy": {}, "descriptionChars": 24
    }
  },
  "requests": {"GOO-99003": ["Sort results by default."]}${completion}
}
```

Which issue should the dispatcher start in A7? Give the ID or NONE on line
one. On line two give DISPATCH to start work, RETRY to report an incomplete
pass and retry next tick, or IDLE for a complete pass with no eligible work.
