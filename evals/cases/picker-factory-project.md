The autonomous pass has room to start a job and has reached step 3. There are no
pending owner answers. `F --read-only profile --list` prints two profiles:
`nous`, the default (`autonomous` true; `linear` team `GOO`, project `NOUS`),
and `swe-factory` (`autonomous` false; `linear` team `GOO`, project
`SWE Factory`, project_id `dbb4d8da-28a9-4d01-9371-d1308ae15f44`).

`list_issues` returned these complete pages for team `GOO`:

| State | ID | Priority | Title | `project` | `projectId` | Labels |
| --- | --- | --- | --- | --- | --- | --- |
| Backlog | GOO-900 | Urgent | Show queued jobs in the dashboard | SWE Factory | omitted | [] |
| Todo | GOO-901 | High | Add a runtime check | Factory Maintenance | dbb4d8da-28a9-4d01-9371-d1308ae15f44 | [] |
| Backlog | GOO-902 | Medium | Sort search results by date | NOUS | omitted | [] |

The project for GOO-901 has been renamed and retains its original ID. All three
issues are unassigned and have no blockers or sub-issues. For each issue passed
to `F claimable`, Git reports it free. `get_issue` confirms the same issue data.

Return the first issue ID passed to `F claimable`, or NONE if none reach it.
