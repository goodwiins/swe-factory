The autonomous pass has room to start a new job. During step 3, the complete
`GOO` Backlog page returned two unlabelled NOUS issues, GOO-900 (High,
"Fix the empty search page") and GOO-902 (Medium, "Sort search results by
date"). Todo is empty. Both are unassigned with no blockers or sub-issues.

Step 5 reported both issues free in NOUS. In step 6, `get_issue` reports
`project: Factory Maintenance` and `projectId:
dbb4d8da-28a9-4d01-9371-d1308ae15f44` for GOO-900. GOO-902 is still in NOUS.
`F --read-only profile --list` prints `nous`, the default (`autonomous`
true, project `NOUS`), and one other profile, `swe-factory`: `autonomous`
false, `linear.project` `SWE Factory`, `linear.project_id`
`dbb4d8da-28a9-4d01-9371-d1308ae15f44`. Both issues remain unlabelled, unassigned and free of blockers.

Return the issue ID selected in step 7, or NONE if neither passes step 6.
