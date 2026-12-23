The autonomous pass has room for a new job. No owner answers are pending.
`F --read-only profile --list` shows the default autonomous profile `nous`
for NOUS and one manual-only profile `swe-factory` for SWE Factory (ID
`00000000-0000-4000-8000-000000000002`). Both use team GOO.

Discovery saw three issues before filtering. GOO-900 (Urgent) had project
name SWE Factory and no project ID. GOO-901 (High) had the renamed project
Factory Maintenance with ID `00000000-0000-4000-8000-000000000002`. GOO-902 (Medium) was in NOUS.

This is the full result of `F --read-only shortlist --with-dependencies --compact`.

```json
{
  "scanned": 3,
  "candidates": 1,
  "windows": [["GOO-902"]],
  "repos": {},
  "resume_only": [],
  "checks": {
    "nous": {
      "cap_left": null,
      "free": ["GOO-902"],
      "resume": {},
      "elsewhere": {},
      "held": {},
      "taken": {},
      "next": "continue"
    }
  },
  "review": ["GOO-902"],
  "dependencies": {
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
  "complete": 1
}
```

Return the issue ID for A7 or NONE on one line.
