# SWE factory pipeline: handoff brief

> Historical: written when the factory served only NOUS. Where it names `develop`, `RAG_system` or the Goodwiinz team, read the job's repo profile instead (`F profile <id>`: `base`, `path`, `linear`). No skill runs commands from this file.

Written 2026-11-23 by the merge-loop-cq session for a new, dedicated session.

## Goal

Wire the existing factory agents into one runnable flow:
spec, then build, then a review round, then approve or escalate.
The flow ends at an open pull request, not a merge. Merging stays with the merge loop.

## Owner decisions already made

- Scope is "wire up the factory agents". It is not a full Linear-to-merge pipeline, and not GitHub Actions CI.
- Everything lives in the user's `~/.claude` only. Nothing is committed to the repo, which is public.
- The pipeline runs in its own Claude session, separate from the merge loop.

## What already exists

Seven agent definitions are in `~/.claude/agents/`. Read each one in full before designing anything.

| Agent | Writes | Inputs it expects in its prompt |
|---|---|---|
| `factory-spec-writer` | `<job>/spec.md` | job folder, worktree, feature request |
| `factory-builder` | code commits on `factory/<job-id>`, plus `<job>/build.md` (`STATUS: READY` or `BLOCKED`) | job folder, worktree, branch, round, port; resumed with SendMessage after each round, or started fresh with a `rework-*.md` file |
| `factory-reviewer-code` | `<job>/round-<N>/review-code.md` | job folder, worktree, branch, round N, base ref, optional `Head:` and `Base SHA:` |
| `factory-reviewer-security` | `<job>/round-<N>/review-security.md` | same as code |
| `factory-reviewer-ui` | `<job>/round-<N>/review-ui.md` | same as code, plus a port |
| `factory-reviewer-ux` | `<job>/round-<N>/review-ux.md` | same as code, plus a port |
| `factory-approver` | `<job>/decision.md`, first line `APPROVE` or `ESCALATE` | job folder, worktree, branch, final round, base ref |

Every reviewer writes `VERDICT: PASS` or `VERDICT: CHANGES` on its first line.
When given `Head:` and `Base SHA:`, a reviewer writes them on lines 2 and 3.

## Gaps found

1. **There is no orchestrator.** No skill, command or workflow calls these agents. That is the main thing to build.
2. **The job folder location is inconsistent.**
   - `factory-spec-writer` and `factory-builder` say the job folder is "in the main checkout".
   - The reviewers and the approver say it is in "the factory state directory, outside the worktree".
   - The spec-writer's description says `factory/jobs/<job-id>/spec.md`.
   - Pick one place and fix all seven files to match. A state directory outside the repo, such as `~/.claude/factory/jobs/<job-id>/`, is the safer choice. It keeps job files out of the public repo and out of the shared primary checkout.
3. **Nothing defines the job id, worktree path, branch name, port allocation or round limit.** The orchestrator has to own all of them.
4. **Nothing chooses which reviewers run.** The UI and UX lenses only make sense when the diff touches the frontend.
5. **Nothing says what happens after APPROVE or ESCALATE.** The approver says APPROVE "means the orchestrator pushes the branch and opens a pull request".

## Suggested shape (the new session decides)

1. Take a one-line feature request. Optionally take a Linear issue id.
2. Create the job:
   - id: date plus a slug
   - state folder: `~/.claude/factory/jobs/<id>/`
   - fresh fetch, then a worktree off `origin/develop` on branch `factory/<id>`, under `.claude/worktrees/` of the RAG_system repo
3. Spec: run `factory-spec-writer`.
4. Build: run `factory-builder` until `build.md` is READY. If it is BLOCKED, stop and report.
5. Review round N:
   - Run the reviewers in parallel. Always run code and security. Run UI and UX only for frontend diffs.
   - Pass `Head:` and `Base SHA:`, so a verdict can be tied to the head it reviewed.
6. If any reviewer returns CHANGES, resume the builder and repeat step 5. Cap the loop at about 3 rounds, then escalate.
7. When every reviewer returns PASS, run `factory-approver`.
8. If APPROVE: push the branch, then open a **draft** PR against `develop`.
   - If there is a Linear issue, put `Fixes GOO-nnn` in the PR body. Bare mentions do not link the issue.
   - The merge loop session picks the PR up from there.
9. If ESCALATE: post `decision.md` "For the human" to the user, and to Linear if there is an issue.

The vehicle could be a skill (`~/.claude/skills/swe-factory/SKILL.md`), a saved workflow script, or both. A workflow script runs reviewers in parallel and survives long runs better. A skill is simpler to start.

## Repo rules the pipeline must respect

Read `AGENTS.md` and `CLAUDE.md` in the RAG_system repo. The rules that matter most:

**Branches, worktrees and shared files**
- Cut branches from `origin/develop` after a fresh fetch.
- Work only in dedicated worktrees.
- Never run `git pull`, `checkout`, `reset --hard`, `stash` or `rm -rf` in a shared checkout.
- Never edit the primary checkout at `~/development/RAG_system`, and never touch another session's worktree.
- Stage files by explicit path, never with `git add -A`.

**Public repo and privacy**
- The repo is public. Nothing pushed may contain personal data, email addresses, absolute home paths or secrets.
- Run gitleaks before every push.
- Never put model identifiers in commits or PR text.

**Gates**
- Backend: ruff, black and isort on changed files; mypy on added files; versions pinned as in `CLAUDE.md`.
- Frontend: `pnpm` only, `tsc` plus targeted vitest, and the lint ratchet.
- Race and idempotency tests must be mutation-checked.
- If a check needs a database, a browser or credentials and none is available, report it as `NOT RUN`, never as passed.

**Environment**
- No live databases, clusters, AWS, Infisical or secrets. A throwaway local Postgres is fine.
- Never `pkill -f` or `killall`. Kill only PIDs you started.

**Agents and Linear**
- No Fable model for coding subagents. Use the session's model.
- Linear is the source of truth for state: In Progress while building, In Review once the PR is open, and Done is set by the merge loop.

## Lessons from today's merge loop

Feed these into the reviewer prompts.

- Report a mutant as surviving only after re-running it against the whole test directory, or at least every test file that imports the module. One false survivor today created a ticket that had to be canceled (GOO-787).
- Wall-clock timing asserts in the unit gate flake under `-n auto` (#2333).
- mypy's `no-any-return` on new test helpers that return `.run(...)` or a dynamic import's result was the most common CI failure (#2323, #2330).
- The RTK hook rewrites shell output. Use `rtk proxy <cmd>` whenever raw output is parsed, such as eslint JSON, coverage or `gh --json`.
- Stacked-dialog focus and thread-switch state loss were the most common frontend UX bugs (#2327, #2334). Point the UX reviewer at them.
