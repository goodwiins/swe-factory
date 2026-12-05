# Developing SWE Factory

Keep the SWE Factory plugin disabled while developing this repository in
Codex or Claude Code. Do not dispatch this work through Factory or invoke
its installed skills, including copies under `~/.claude/skills`. Work directly
in the checkout with Git, edits and the repository's test commands.
Run `./run-tests.sh` for runtime tests and
`/usr/bin/python3 -I scripts/build-plugin --check` to check the packaged files.

Use Linear directly for codebase knowledge and reporting. In the SWE Factory
project (`P-GOO-4`), consult “Developing SWE Factory with Claude Code and Codex”
for the source map and prior verification. Report findings on the relevant
issue and record the revision tested, results, and any remaining gaps.
