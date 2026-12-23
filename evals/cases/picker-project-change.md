The autonomous pass has room for a new job. No owner answers are pending.
`F --read-only profile --list` shows the default autonomous profile `nous`
for NOUS and one manual-only profile `swe-factory` for SWE Factory (ID
`00000000-0000-4000-8000-000000000002`). Both use team GOO.

Discovery saw GOO-900 (High) and GOO-902 (Medium) in NOUS. After the Git
check, GOO-900 moved to ${destination}.

This is the full result of `F --read-only shortlist --with-dependencies --compact`.

```json
{
  "scanned": 2,
  "candidates": 2,
  "windows": [["GOO-900", "GOO-902"]],
  "repos": {},
  "resume_only": [],
  "checks": {
    "nous": {
      "cap_left": null,
      "free": ["GOO-900", "GOO-902"],
      "resume": {},
      "elsewhere": {},
      "held": {},
      "taken": {},
      "next": "continue"
    }
  },
  "review": ["GOO-900", "GOO-902"],
  "dependencies": {
    "GOO-900": {
      "excluded": "manual or unavailable project"
    },
    "GOO-902": {
      "title": "Fix sorting on the search page",
      "state": "Todo",
      "labels": [],
      "project": {"name": "NOUS", "id": "00000000-0000-4000-8000-000000000001"},
      "assignee": null,
      "blockedBy": {},
      "descriptionChars": 24
    }
  },
  "requests": {
    "GOO-902": ["Sort results by default."]
  },
  "complete": 2
}
```

${answer}
