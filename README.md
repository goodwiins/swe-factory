<p align="center">
  <img src="docs/assets/hero.jpg" alt="" width="360">
</p>

<h1 align="center">SWE factory</h1>

<p align="center">
  One request in, one reviewed draft pull request out.<br>
  A plugin for Claude Code and Codex that runs a feature request through spec, build and
  parallel review, then opens a draft PR or hands the job to a human.
</p>

<p align="center">
  <a href="https://github.com/goodwiins/swe-factory/releases/latest"><img alt="release" src="https://img.shields.io/github/v/release/goodwiins/swe-factory"></a>
  <img alt="private" src="https://img.shields.io/badge/status-private-lightgrey">
  <a href="https://github.com/the-shop/mitnc/blob/main/LICENSE"><img alt="License: MITNC-1.0" src="https://img.shields.io/badge/License-MITNC--1.0-red.svg"></a>
</p>

---

The factory never merges. It stops at a **draft pull request** against the
repo's base branch, and merging stays a separate, human-gated step (the merge
loop, `nous-merge-loop`).

## How a job runs

1. **Spec.** `factory-spec-writer` turns the request into `spec.md` with
   testable acceptance criteria, the files it will touch, and a
   "Decisions needed" section. Questions go to the owner *before* anything
   is built.
2. **Build.** `factory-builder` works in its own git worktree. Hooks lint each
   edit and run the related tests before the builder may hand back.
3. **Review.** Parallel review rounds: code and security every round, UI and
   UX when rendered frontend code changes, a cross-model review (Codex or Claude), and
   `factory-verifier` (a reproduction that is red on the base and green on
   the head) where the repo enables it. Findings go back to the builder as
   one deduplicated list.
4. **Approve or escalate.** `factory-approver` approves, or escalates with
   the exact decision the owner must make. On approval the helper commits,
   pushes the `factory/<job>` branch and opens the draft PR.

`factory`, the helper, does every step that must not depend on model
judgment: job ids, worktrees, ports, leases, lens selection, verdict parsing,
the commit and push gates, the privacy scan on every PR write, and cleanup.
The skills (`swe-factory`, `swe-review`) own the flow and call the helper.

## Features

- **Linear is the job state.** Each job's phase, round, PR, verdicts and
  lease live on its Linear issue, so two Macs see the same jobs.
- **Several repos.** Each repo has a profile in `payload/factory/repos/`
  (`nous`: NOUS `RAG_system`, base `develop`; `swe-factory`: this repo, base
  `main`).
- **Parallel jobs.** In parallel mode `on`, jobs whose spec file lists do not
  overlap run at once; a job that needs another job's files waits and wakes
  when they are free.
- **One session per job.** The autonomous loop (`/swe-factory next`) finds and
  prepares jobs, and each job runs in its own Claude Code session.
- **Answer an escalation once.** For POLICY or DEFECT, click **Reply**
  under the Factory question in Linear and type your decision, such as
  `retry`. In Claude Desktop's **Code** tab or the interactive Claude Code
  CLI, choose an option or type a custom answer in the question dialog.
  Run `/swe-factory answers` to open pending questions on the job's Mac.
  In an attended Codex session use `$swe-factory:swe-factory answers`.
  Choose a listed decision or enter your own in the form. If the host
  cannot show forms, use **Reply** in Linear. For an unanswered, verified
  question, `factory answers <job>` returns `waiting_for_owner` with a
  `reply_url` to that thread. It still exits 1 until an answer arrives.
  Factory confirms in the thread and clears the label after the job moves.
  Ordinary issue comments stay discussion. SENSITIVE decisions, extra
  grants and waivers still require the owner's terminal.
- **Read-only web UI.** `/swe-factory:factory-ui` shows jobs, verifier runs,
  budget, health and PR checks.

## Quick start

Requires Claude Code 2.1.295 or later. Older versions ignore the guards'
`onFailure: "block"`, so a guard that times out lets the tool call run.
`/swe-factory:factory-setup` checks the version.

```bash
claude plugin marketplace add goodwiins/swe-factory
claude plugin install swe-factory@swe-factory
```

Then finish the setup (next section), and in a Claude Code session:

```text
/swe-factory:factory-setup                      # check the install
/swe-factory <one-line request> --repo swe-factory
/swe-factory --linear GOO-123                   # a Linear issue as the request
/swe-factory next                               # one autonomous pass
/swe-factory answers                            # answer the jobs waiting on you
```

An autonomous pass can take a CI timing issue when the requested window
has elapsed and existing GitHub Actions records suffice. It produces a
dated audit. Normal project, label, dependency and ownership checks apply.
It never starts a workflow to collect samples.

For a preview, run `factory --read-only shortlist`. Claude Code and Codex
use the same ordered list of up to four windows of 15 issues. The helper
reads Linear metadata, filters manual projects and excluded labels, and
returns IDs without issue text. `repos` maps IDs to nondefault repositories.
`resume_only` marks issues that cannot start a new job.
The loop checks the current issue, scope, assignee and blockers before
acting. The preview never moves the scan cursor or claims work.

`factory --read-only shortlist --with-claims` adds ownership checks and an
ordered review list. `--with-dependencies` includes those checks and full
requests for candidates still in scope, in fresh Linear batches of up to
15 per repository. The loop adds `--compact` to replace some long CI reports
and grouped findings with verbatim excerpts in `dependencies[id].scopePreview`.
These can only justify skipping an obvious bundle without comment. When in
doubt, batch the relevant `previewKey` values with
`factory --read-only shortlist --expand KEY ...` for up to 15 issues from
one repo. Add `--repo NAME` before `shortlist` for nondefault repositories.
Expansion rechecks the full text and current relations, withholding the
whole batch on a mismatch. Repeat the eligibility checks before acting.
Resumes always get full requests. Keep both outputs private.
A missing issue, incomplete page or failed query stops the
pass with exit 4. The loop still checks written dependencies and owner rules.

Use `factory --read-only claimable <ids...>` to check the queue. When the
writer check requires Claude Code, Codex lists those ids in `needs_claude`.
Run `/swe-factory next` in the Claude loop to recheck the queue before
dispatch. An id in `unchecked` still needs a successful GitHub lookup.

New Herdr workspaces show the Linear issue first when available, for example
`fjob-goo-606-tsconfig-12a3`. An existing workspace keeps its name.
New Claude Code sessions get the issue key and a short subject in the
terminal and resume picker. Dispatch, review and merge sessions use their
role as the title, including the slot number for dispatch.

For an ordinary decision, reply once under the current Factory question
in Linear. Plain text works. Factory handles confirmation and the label.
To correct a choice, send a new reply in that thread. Sensitive decisions,
waivers and protected approvals still require the owner's terminal.

Claude checks the entire batch against the current
questions before opening the dialog. `factory ask-marker <job> --question`
prints the question and its marker together. The issue number goes in
the header and the reason for the recommendation belongs in the option
descriptions. A verified preflight and completed user-confirmed transcript
let Factory recover a lost post-hook delivery.

Codex uses the bundled `factory-owner` MCP server. It accepts only a job
ID, loads the question on the home Mac and opens a form on a supported
interactive client. Codex may first ask permission to run the tool.
Selecting a listed answer completes the form. Only `Custom answer` opens
a text field when the question has choices.
A final `Options:` list in the question supplies two
to four choices. Otherwise the owner enters a custom answer. A session
that declines elicitation automatically (including `approval_policy =
"never"`) leaves the job waiting. Use the current Linear thread there.
Neither a chat message nor an agent-supplied string counts as a form answer.

**Saved** means Factory recorded a decision for that question. **Applied**
means the job moved. A newer reply can supersede a form selection. Factory
checks the saved answers before continuing. If delivery is uncertain, it
retries collection before asking again. A cancellation leaves the job waiting.
A session without authority to continue leaves the decision for the eligible
worker.

`factory --read-only waiting` counts decisions that need you under
`WAITING ON HUMAN`. A captured choice, a saved answer or a pending
confirmation appears under `FACTORY PROCESSING`. The next eligible worker
checks it again. A delayed check is shown with a recovery command. You
can leave the reply and the label alone.

Recurring Claude passes use `factory --read-only waiting --since -` to get
the full digest and a token. Pass that token to `--since` on the next poll
to get a single line when nothing changed. Every poll reads current state.
A changed question, processing update or dependency prints the full report.
An offline poll prints the stale report and exits 4. Discard the token after
an error or a lost conversation. Plain `waiting` always prints the full report.

Use `factory --read-only waiting --summary` for counts only. It separates
questions to check, terminal decisions, answers being processed, held
decisions and jobs waiting on other jobs. A stale summary exits 4.

Factory retries a transient Linear read once within the original timeout.
If the connection drops during a job save, Factory reads the shared job
back. It accepts the save only when the full document and its unique write
token match. It never resends the mutation during recovery.

If an older job lacks its original question hash, the worker must ask
again with `F escalate <job> <kind>` before collecting any answer. The same
applies to a rewritten question. Restore a missing decision file first.
When the PR changes after an answer, Factory parks the job and asks about
the new revision. If the decision names an earlier commit, Factory waits
for review of the new revision before asking. During rework, Factory can
verify unpublished commits on top of an unchanged PR. A missing or
conflicting branch stops the job before it asks. A failed question post can be retried with
`F answers <job> --ask`. Keep the saved job and retry only the post.
After a replacement, reply under the new Linear question or use a verified
dialog. A standalone issue or PR comment cannot identify which question
you answered, even if it has a later timestamp.

For an interrupted approval, only the owner's terminal can continue.
If the recorded question hash is missing, the next `F resolve` presents
the fresh question together with the authorization request.
If the PR moved, use the eligible `F reopen` path. A held waiver still
requires `--to approve`. Outstanding requests for changes without a
waiver require `--to build` with a rework note. For synchronization,
confirm only when the terminal shows “Synchronize only” and the correct
new commit. The job stays parked for a fresh decision.

Factory serializes the builder hooks and command-line checks for each job.
The commit check always runs on the staged tree. For NOUS shell tests,
Factory sets `RUN_CI_BASH` from the job's virtual environment at `bin/bash`.
If that entry is absent, it automatically finds Homebrew Bash 5 under
`/opt/homebrew` or `/usr/local`. Install it once with `brew install --skip-link bash`.
The system shell and global PATH stay unchanged. A skipped Bash regression
reports the missing prerequisite before starting unrelated backend tests.
Before pytest starts, Factory flags changed NOUS CI tests that explicitly
append the host PATH to an inline fake-tool environment. For focused
NOUS CI script fixes the staged check also compares the same
tests against disposable copies of the base and staged scripts. It records
incomplete runs as inconclusive. The code reviewer independently replays
the regression on the base and head. A restricted
verifier that cannot launch a shell never reports this as a verified pass.

A Claude desktop or Codex session without a usage reading can start the first
job on its Mac when the other admission checks pass. Run
`~/.claude/factory/bin/factory --read-only budget` to see what that session
can read. In parallel mode, if a job is already running on the Mac, wait for
it to finish or start each additional job from a Claude Code CLI session with its
own status-line reading from the last 30 minutes. By default the five-hour
window must be below 50% and the weekly window below 70% when reported.

Parallel mode defaults to two slots. From your own terminal on the Mac
that runs the jobs, use `~/.claude/factory/bin/factory parallel on --slots 4`
to enable four, or choose three. Authenticate when prompted. Verify with
`~/.claude/factory/bin/factory parallel`. The watchdog keeps one dispatcher
per enabled slot. It starts a replacement only when Herdr confirms the
agent is missing. If the lookup or workspace inventory fails, it waits
until the next check. Additional jobs still require 20 GB free, fresh usage
and compatible file claims. Running jobs on other Macs count toward the
limit for additional work. With two, three or four slots, Factory pauses
additional new starts at four, five or six local waiting jobs respectively.
The first job and eligible resumes can still run. Lowering capacity leaves
running jobs alone.
Before rolling back to an older two-slot release, set the count back to two
so the older runtime recognizes the mode file.

When `factory-up` starts a new Claude dispatcher, it passes
[`--effort low`](https://code.claude.com/docs/en/cli-reference) to shorten
queue evaluation. This applies to the entire dispatcher session, including
checks of written dependencies and interpretation of owner replies.
A mistaken decline can abandon a job. Run the [dispatcher evaluation](#dispatcher-evaluation)
when changing the model or decision rules. Re-prompting an existing dispatcher
preserves its settings. Job, review and merge sessions keep their own effort settings.

For a job with an agreed spec, grant up to four extra rounds for confirmed
code or cross-model review defects from your own terminal on the job's home Mac.
Use the Factory job ID shown by `factory list`.

```bash
~/.claude/factory/bin/factory authorize-rework <job-id> 4
```

Factory reviews each repaired head before publication. Owner decisions,
out-of-scope work and repeated failures still escalate. If the job is
already parked, grant the allowance and resume it through the usual owner
retry once. A build or review interruption on the same spec keeps unused
rounds. To renew an invalidated allowance on that spec, run the same
command from the home terminal. The number includes rounds already spent.

## Run a job in Codex

From the target project on the Factory Mac, install the plugin using the path
to your SWE Factory checkout.

```bash
codex plugin marketplace add /path/to/swe-factory
codex plugin add swe-factory@swe-factory
```

Open Codex in the target repository, review the SWE Factory hooks in `/hooks`,
then start a fresh session. The startup hook installs the shared helper, roles
and policy under `~/.claude` using the existing checksum and conflict checks.
Codex needs access to the job worktree, shared job state, the configured
Factory Linear credentials and Linear tools, and the same GitHub access as
the Claude workflow.

On macOS, granting writes to `jobs/` alone leaves Factory unable to take
its locks, including `parallel.lock` in shadow mode. For job state and
locking, save this [Codex profile](https://learn.chatgpt.com/docs/config-file/config-advanced#profiles)
as `~/.codex/factory.config.toml`. Start in the target repository with
`codex --profile factory`.

```toml
# ~/.codex/factory.config.toml
default_permissions = "factory"
approval_policy = "on-request"

[permissions.factory]
extends = ":workspace"

[permissions.factory.filesystem."~/.claude/factory"]
jobs = "write"
writer-locks = "write"
"init.lock" = "write"
"parallel.lock" = "write"
"git.lock" = "write"
"parallel-log.jsonl" = "write"
```

These [filesystem permissions](https://learn.chatgpt.com/docs/permissions#filesystem-permissions)
keep the installed code and sync record read-only. Keep `~/.claude/factory`
and its parents outside the writable workspace. The profile covers job
files, the initialization, Git and per-job locks, and parallel claims.
It leaves network access, protected Git metadata and other state such as
the verifier's private records subject to separate approval. Review those
requests individually and keep the runtime directories read-only.

```text
$swe-factory:swe-factory doctor
$swe-factory:swe-factory status
$swe-factory:swe-factory GOO-123 --repo nous
$swe-factory:swe-factory resume <job-id>
$swe-factory:swe-factory next
```

Codex runs the spec writer and builder as independent workers. On a Mac
with the signed CLI bundled in ChatGPT, Factory runs each selected reviewer
and the approver in a fresh read-only Codex thread. The helper verifies the
installed role, job lease, phase and revision before binding the returned
record to its writer. Direct patches do not count as approvals. Run
`factory --read-only doctor` from the target project to check admission.
The coordinating Codex thread holds the job lease. If the CLI or a role is
unavailable, use Claude Code for checked jobs. The optional cross-model
review of a Codex build uses a local Claude CLI supporting `--restricted`.
The `next` command drives one eligible job in the current conversation.
The recurring Herdr service and post-PR Claude review still run in Claude Code.
Codex reports missing quota samples through the existing admission rules.
Owners record new decisions through the issue or the Factory terminal.

Use `codex plugin remove swe-factory@swe-factory` to uninstall the Codex plugin.
See the [plugin packaging guide](https://developers.openai.com/plugins/build/plugins)
and [hook trust instructions](https://learn.chatgpt.com/docs/hooks#review-and-trust-hooks).

## Setup

The plugin installs the code. Check the remaining prerequisites with
`/swe-factory:factory-setup` in Claude Code or `$swe-factory:swe-factory doctor`
in Codex.

### 1. Linear (required)

Linear is not optional: it is both the factory's **job state** and its
**knowledge base**.

- **State.** Each job's phase, round, PR, heads, verdicts, decision, hold and
  lease live in one attachment on the job's Linear issue. Gates fail closed
  when Linear is unreachable; the factory never works from a stale copy.
- **Knowledge.** For each job the helper mirrors Linear documents on the
  issue (`Factory <id> · spec|build|reviews|decision|verify`, and `pr-review`
  once the PR is reviewed). The helper posts each escalation question
  and confirms the resulting action in that thread without quoting you.
  Verified Claude Code and Codex dialog answers stay on the job's Mac. Only an
  explicit legacy `owner:` message or a cross-Mac handoff uses a separate
  Linear comment to deliver the answer.

You need:

1. A Linear workspace with a **team** and a **project** for each repo the
   factory serves (here: team `GOO`, projects `NOUS` and `SWE Factory`; set
   them in `payload/factory/repos/<name>.json` under `linear`).
2. The labels `factory-escalated` (a job waits for the owner) and
   `factory-skip` (the autonomous loop leaves the issue alone).
3. The **Linear MCP connector** enabled in the host running the job: the skills read
   issues and post comments through it.
4. A **Linear personal API key** for the helper, saved as a file under
   `~/.config/nous-factory/` with mode `600`. `factory doctor` names the file
   it expects (`key_file`) and checks its mode; it never prints the key. Only
   the helper reads that file: a hook blocks any other command that names it.

### 2. Tools on `PATH`

| Tool | Used for |
|---|---|
| `gh`, logged in (`gh auth login`, then `gh auth setup-git` for this private repo) | branches, draft PRs, CI checks |
| `uv` | tests, throwaway venvs, pinned lint tools |
| `gitleaks` | the commit and push gates (the push refuses without it) |
| `codex` CLI | the cross-model review lens (skipped, and the PR says so, without it) |
| `herdr` | optional: one terminal session per job and the watchdog |

### 3. `~/.claude/settings.json`

A plugin cannot edit these; add them by hand:

- **statusLine**, which feeds the usage gate:
  `"statusLine": {"type": "command", "command": "\"bash\" \"$HOME/.claude/factory/bin/statusline-tap\""}`.
  `statusline-tap` then hands its input to
  `~/.claude/hooks/caveman-statusline.sh`; without that script the status line
  is empty. The tap records usage before it calls the display script. Each
  session's budget reads its own sample. See [Quick start](#quick-start) for
  starting a job from a session without a reading.
- **Allow rules** in `permissions.allow`:
  `Bash(~/.claude/factory/bin/factory:*)`,
  `Bash(~/.claude/factory/bin/factory-bisect:*)`,
  `Bash(~/.claude/factory/bin/factory-related-tests:*)`.
- **No duplicate hooks**: remove any factory hook entries from a hand
  install; the plugin's `hooks/hooks.json` carries them now.

### 4. Check it

```bash
~/.claude/factory/bin/factory doctor
```

It checks the host, the Linear key file and its mode, a Linear ping, whether
the helper's own files are what `factory-sync` installed (`helper_files`), the
verifier's tools, owner answers from chat and the parallel mode. It does not
check `gh`, `gitleaks`, `codex`, `herdr`, the statusLine or the allow rules:
`/swe-factory:factory-setup` covers those.

### 5. Watchdog (optional)

`factory-up`, run from launchd
(`~/Library/LaunchAgents/local.swe-factory.up.plist`), keeps the autonomous
loops alive in herdr and closes the sessions of finished jobs, and a parked
job's (`pr-open`, `escalated`, `blocked`) a day after it first sees it parked.
`factory-job-session status` shows, for a parked job, `parked_since` and
`closes_after` (Unix times). Each run also reports every job session's
`issue`, `phase` and `pr` to herdr as sidebar tokens (display only; see
`/swe-factory:factory-setup` to show them) and logs what drifted
(`factory-job-session status --strays`: two workspaces with one label, an
`fjob-` workspace no record names, a record whose workspace is gone) to
`~/.claude/factory/logs/up.log` as `job-sessions: ...` lines. A line that
the previous run logged too (a session left alone, a stray that persists) is
not logged again; run `factory-job-session status --strays` for the current
list. Past 1 MiB, `up.log` moves to `up.log.1` (one old file is kept).
Check it with `launchctl list | grep swe-factory`.

## Install details

This repo is a Claude Code plugin and its own marketplace (private: run
`gh auth setup-git` first).

```bash
claude plugin marketplace add goodwiins/swe-factory
claude plugin install swe-factory@swe-factory
```

The factory's guards, allow rules and docs name fixed paths under `~/.claude`,
so the plugin does not run code from its versioned cache folder. Its
SessionStart hook (`scripts/factory-sync`) installs `payload/` at the live
paths listed in `payload.lock.json`. The sync reports hand-edited policy,
agent and skill documents as conflicts and leaves them in place. Under
`~/.claude/factory/` it restores shipped files in `bin/`, `lib/`, `ui/`
and `repos/`, plus `xreview-schema.json`. It backs up local edits under
`~/.claude/factory/.plugin-sync-bak/` before replacing a regular file. If
the runtime file is a link, the sync replaces the link and leaves its target
alone. For a full reinstall or rollback, run `factory-sync --reinstall` in
your own terminal (see [CUTOVER.md](CUTOVER.md)).

Run the helper directly so its first line selects the Command Line Tools'
Python with `/usr/bin/python3 -IS`. This excludes `PYTHONPATH` and
site-packages, including their `sitecustomize` and `.pth` files. The installed
helper checks `bin/factory` and `bin/helper/*.py` against the SHA-256 hashes in
`~/.claude/factory/.plugin-sync.json`. On a mismatch, the helper stops
before running any parts, even with `--read-only`. Help prints the usage
text. `doctor` reports only `helper_files` and exits 1. The next successful
session sync restores changed files and updates the record.
The owner can also run `factory-sync --force <path>` in a terminal. If a sync
holds the lock, the helper waits and exits 5 if the sync is still writing.
See `policy.md` for the limits of GOO-911 stage 1.

The plugin itself adds the hooks (`hooks/hooks.json`) and two skills:
`/swe-factory:factory-ui` (start the web UI) and `/swe-factory:factory-setup`
(check the install). A Mac that ran the hand install moves over with
[CUTOVER.md](CUTOVER.md).

Updating an installed copy:

```bash
claude plugin marketplace update swe-factory
claude plugin update swe-factory@swe-factory
```

The new payload is installed when the next session starts.

## Keeping a review for a PR without a Factory job

Use the repository profile that owns the PR. The first two lines of the
UTF-8 review must be `VERDICT: PASS` or `VERDICT: CHANGES`, followed by
`HEAD: <full commit SHA>`. Supply the review on standard input.

```sh
~/.claude/factory/bin/factory --repo nous pr-review --outside 42 < review.md
~/.claude/factory/bin/factory --repo nous --read-only evidence 42
```

The first command checks the open PR on GitHub and saves up to 800,000
bytes locally under `~/.claude/factory/review/outside/`, grouped by
repository, PR number and full head. Different reviews of the same head
are kept separately. Repeating identical input reuses the saved copy.
Exit zero means the archive succeeded for either verdict.

The second command points to the local archive on standard error if it
can confirm the current head and find an intact review. It still returns
`EVIDENCE: NONE` and exits 1 without a Factory job. The archive cannot
establish who wrote the review. It cannot authorize a merge, change the
original PR or replace a Factory job's existing review and writer checks.

## Releasing

1. Change files, then bump `version` in both `.claude-plugin/plugin.json` and `.codex-plugin/plugin.json`. [GitHub Actions](docs/ci.md)
   fails a PR that changes what the plugin ships without a
   new version. Two open PRs cannot share one version: the one merged second
   takes the next.
2. Run `python3 scripts/build-plugin` (regenerates `payload.lock.json` and
   `hooks/hooks.json`); `--check` must pass.
3. Merge, then tag `v<version>` on `main` and create a GitHub release.

This repo is the source of truth: a change reaches `~/.claude` only through a
plugin release (the cutover retired `export.py`, which copied the live files
here).

### Moving releases out of PRs

The instructions above apply until cutover. The inactive template requires
a successful `plugin` push run and its final `ci` job on the current
`main` commit. Verify hosted runner capacity with a test-only job
before activation. Keep the release workflow in
`tools/release.workflow.yml` so GitHub cannot allocate a runner before
client migration. Lint it with `actionlint tools/release.workflow.yml`.
Keep the history and retired paths for tests shipped by earlier releases.

1. Pick a green, installable commit on `main` as the last versioned source.
   Seed the `release` branch at that commit. Rehearse on both Macs first.
   Give each test profile a disposable `HOME` with `CLAUDE_CONFIG_DIR` and
   `CODEX_HOME` inside it. Unset `FACTORY_SYNC_HOME` so sync uses the test
   home. Recreate registrations without copying absolute paths to live data.
   Claude Code accepts a [branch after `#`](https://code.claude.com/docs/en/plugins/install#add-a-marketplace).
   Codex uses [`--ref`](https://developers.openai.com/plugins/build/plugins#add-a-marketplace-from-the-cli).

   For **fresh profiles**, register and install from the pinned branch.

   ```sh
   claude plugin marketplace add 'goodwiins/swe-factory#release'
   claude plugin install swe-factory@swe-factory --scope user
   codex plugin marketplace add goodwiins/swe-factory --ref release
   codex plugin add swe-factory@swe-factory
   ```

   For **existing user registrations** pointing to the same GitHub repo,
   stop jobs and back up both settings files before migration. Adding a
   second source under the same name can fail. Removing the Claude
   marketplace can uninstall the plugin and delete its data. Change only
   the branch pins and preserve each plugin's enabled state.

   - **Claude Code** — In `${CLAUDE_CONFIG_DIR:-$HOME/.claude}/settings.json`,
     set `extraKnownMarketplaces.swe-factory.source.ref` to `"release"` on
     the existing GitHub source. Refresh the registration.

     ```sh
     claude plugin marketplace add 'goodwiins/swe-factory#release'
     ```

   - **Codex** — In `${CODEX_HOME:-$HOME/.codex}/config.toml`, set
     [`ref = "release"`](https://developers.openai.com/codex/config-reference/)
     in the existing Git entry `[marketplaces.swe-factory]`.
     A local path registration needs a Git source before a branch pin can apply.

   Refresh both clients after migration and after the test upgrade.
   Check that the Codex `errors` array is empty.

   ```sh
   claude plugin marketplace update swe-factory
   claude plugin update swe-factory@swe-factory --scope user
   codex plugin marketplace upgrade swe-factory --json
   ```

   On each Mac, use each CLI's `plugin marketplace list --json` to locate
   the checkout (Claude's `installLocation` or Codex's `root`). Verify
   `git -C "$root" branch --show-current` prints `release` and
   `git -C "$root" rev-parse HEAD` prints the chosen SHA. Check the
   version and enabled state with `plugin list --json` in each client.
   If migration fails, keep jobs paused. Restore the saved settings,
   refresh the prior source and verify its branch, SHA, installed version
   and enabled state. Sync refuses downgrades. Resolve any mismatches
   with a known-good package before resuming jobs.
   Keep the existing release process while any client still tracks `main`.

2. Once hosted runners are available, set `base_sha` to that commit's
   full SHA. Activate the baseline and an exact copy of the workflow
   together in one reviewed commit.

   ```sh
   printf '%s\n' "$base_sha" > tools/release-base
   cp tools/release.workflow.yml .github/workflows/release.yml
   git add tools/release-base .github/workflows/release.yml
   ```

   Keep the lock and both version fields frozen at that baseline in this
   and subsequent source PRs. Continue to commit generated hook
   changes. After cutover, only `release` and its version tags are installable.
3. GitHub Actions records the original checkout and runs the package checks on
   a detached candidate. To reproduce it in a **disposable full clone**,
   fetch `origin/release`, run `python3 -I tools/release.py prepare`, then
   run `python3 -I scripts/build-plugin --check` and the plugin tests.
   The command changes the checkout. Its two parents are the source and
   the previous release, whose lock supplies the installation history.
4. After migration, require a successful `plugin` push run on `main`
   before GitHub Actions rebuilds and tests the package. The publisher
   must recheck the current source and the successful build
   before publishing the next patch version, advancing `release` and
   creating `v<version>` atomically. A rerun for an already published
   source reuses its version. A stale source or conflicting tag stops
   publication. Inspect the current refs before retrying the check.
   Every green source commit, including a development-only change, gets
   one patch release after activation.

**Pausing or reverting the cutover.** Disable the release workflow and let
any active publication finish. Keep clients on the last tested release.
To return to versioned PRs, run
`git rm tools/release-base .github/workflows/release.yml` and keep the
template. In the same reviewed commit, seed the lock from the latest
published release, advance both manifests beyond it and regenerate the
lock. Verify the full package and history checks before repointing clients.
Avoid downgrades, reused versions and disabling the installation guards.

### Resolving release conflicts

When two PRs take the same version, fetch and merge `origin/main` into
the second branch from a clean checkout. If Git stops with conflicts only
in the lock or the two plugin manifests, leave the merge untouched. From
the checkout root, set `version` to a release newer than both parents and run

```sh
python3 -I tools/resolve-version-lock.py "$version"
git diff --cached
python3 -I scripts/build-plugin --check
```

The helper needs a full Git history and Git's `AUTO_MERGE` tree. It checks
that the manifests agree apart from their versions, preserves both
branches' lock histories and rebuilds in a temporary checkout. It stages
only the two manifests and the lock. Review the result and run the
affected tests before committing the merge.

## Layout

| repo path | live path | what |
|---|---|---|
| `.claude-plugin/` | | `plugin.json` and `marketplace.json` |
| `hooks/hooks.json` | | generated: the factory hooks plus the SessionStart sync |
| `scripts/factory-sync`, `scripts/build-plugin` | | the install and the build of `payload.lock.json` |
| `skills/` | | the plugin's own skills: `factory-ui`, `factory-setup` |
| `ui/` | `~/.claude/factory/ui/` | the local read-only web UI |
| `tests/plugin/` | | tests for the sync and the build |
| `payload/factory/bin/` | `~/.claude/factory/bin/` | the helper `factory`, hooks (`gh-guard`, `linear-guard`, `factory-edit-check`, `factory-related-tests`), `factory-bisect`, `factory-up` (watchdog), `factory-job-session` (one herdr session per job), `statusline-tap`, `sheets.py` |
| `payload/factory/lib/` | `~/.claude/factory/lib/` | verifier support: pytest plugin, import check, Node network guard, Playwright templates |
| `payload/factory/tests/` | | source tests, fixtures and reference helpers for `./run-tests.sh` |
| `payload/factory/policy.md`, `payload/factory/xreview-schema.json` | `~/.claude/factory/` | read at run time by the agents and the helper |
| `payload/docs/` | `~/.claude/factory/*.md` | design docs: VERIFIER-SPEC (current, v1.0, draft), PARALLEL-SPEC/PLAN, LINEAR-STATE-DESIGN, PIPELINE-BRIEF, GAPS |
| `payload/agents/` | `~/.claude/agents/factory-*.md` | the eight factory agent definitions |
| `payload/skills/<name>/SKILL.md` | `~/.claude/skills/<name>/` | `swe-factory`, `swe-review`, `nous-merge-loop`; `swe-factory`'s `SKILL.md` only routes, to `job.md` (one job), `loop.md` (`/swe-factory next`) and `reference.md` (what both share), which install beside it |
| `payload/settings/factory-hooks.json` | `~/.claude/settings.json` | only the factory hook entries and the `statusLine` |
| `MANIFEST.tsv` | | every payload file and every excluded path, with the reason |
| `run-tests.sh` | | runs the suite from this checkout |
| `docs/assets/` | | README images |

`payload/` mirrors `~/.claude`. The tests find `agents/`, `skills/` and
`factory/lib` relative to `factory/bin`, so the layout inside `payload/` must
stay as it is. The repo root holds no `agents/` folder on purpose: plugin
agents would load as `swe-factory:factory-*` twins of the installed ones.

### Skills also live in claude-shared

Before the cutover, `swe-factory` and `swe-review` were canonical in the
separate `claude-shared` repo (`~/.claude/skills/<name>` pointed there). The
cutover removes those links; from then on the copies in `payload/skills/` are
canonical.

### Runtime state is never committed

Job folders, verify records, usage files, venvs, caches, canaries, review
digests, owner answers, backups and the mode files (`verify.mode`, ...) stay in
`~/.claude/factory` only. `MANIFEST.tsv` lists them as `exclude` rows, and
`.gitignore` ignores them in case one is copied here by hand. Secrets are never
shipped: the Linear key under `~/.config/nous-factory/` is outside the
payload, and the sync refuses any destination outside `~/.claude/factory`,
`~/.claude/agents` and `~/.claude/skills`.

## MANIFEST.tsv

Every file git tracks under `payload/factory/`, `payload/agents/`,
`payload/skills/` and `payload/docs/` has one row: `scripts/build-plugin`
(and its `--check`) fails on a file without one, since it would never be
installed. Columns: `source` (the live path, starting with `~/`),
`repo_path` (under `payload/`), `action`, `reason`. The actions:

- `copy`, `redact`, `scrub`: installed at the live path. `redact` and `scrub`
  rows were copied from the live install with personal data rewritten
  (synthetic session ids, `~` for the home folder); the repo copy is now the
  source.
- `hooks`: `payload/settings/factory-hooks.json`, the factory hook entries
  and the `statusLine` for a hand install. The plugin's `hooks/hooks.json` is
  generated from it.
- `exclude`: omitted from the current install. The row records why.

### Runtime tests in the checkout

Claude Code and Codex both call `scripts/factory-sync` at session start.
Their hooks, setup checks, helper commands and help work without an
installed test directory. The verifier uses the plugins, network guard
and templates in `factory/lib/`. The related-tests gate runs tests from
the job checkout. The guard still recognizes old helper paths under
`tests/reference/` so it can refuse to run them.

Use `exclude` for every `factory/tests/` row, including new fixtures.
`./run-tests.sh` copies the suite from source into a temporary home for
local and CI runs. Editing those tests leaves the release lock unchanged.
On upgrade, sync removes copies matching past releases and keeps local
edits. It reports edited files from a previous installation as orphans.

## Install the hooks by hand (without the plugin)

Prefer the plugin: its `hooks/hooks.json` is these entries. By hand, merge
`payload/settings/factory-hooks.json` into `~/.claude/settings.json` after
`payload/factory/` is at `~/.claude/factory/`: the linear-guard,
related-tests and edit-check hooks exit 0 when their script is missing (the
plugin's generated hooks fail closed instead, where each applies). The
live `settings.json` also has permission and auto-mode allow rules for the
factory, such as `Bash(~/.claude/factory/bin/factory:*)`; they are not part
of this extract (see `skills/factory-setup`).

## Agent eval

The eval runs the checked-in spec writer, builder, code reviewer, approver, and
autonomous picker prompts on snapshots. Each case scores the output using
deterministic checks. The `orchestrator-*` cases give the model the skill files
that a job session reads on that host and grade the next helper call it picks.
The older `decision-*` cases use a short evaluator prompt instead, so they say
nothing about the shipped orchestrator instructions. Four cases are adapted from Claude Code sessions and their
job artifacts. They cover CLI help creating a job, lost chat answers, rework
outside the spec's file scope, and cross-model review dissent at the round cap.

Run it from the repo root with Python 3.11+ and a signed-in CLI for the
selected host. Claude Code uses `--safe-mode`, disables tools and caps each
case at $0.25, or $1.00 for the `orchestrator-*` cases. Its default model is Sonnet. Codex uses its default model
in an ephemeral, read-only session. The grader rejects tool actions.

```bash
python3 evals/run.py
python3 evals/run.py --case review-ranking-regression --model sonnet
python3 evals/run.py --json > /tmp/factory-eval.json
python3 evals/run.py --replay /tmp/factory-eval.json
```

To compare picker behavior, give both hosts the same synthetic snapshots.
The first two cases differ in whether the project name matches a manual
profile. The last two distinguish a complete shortlist from a partial read.

```sh
results=$(mktemp -d) || exit 1
picker_failed=0
for host in claude codex; do
  python3 evals/run.py --host "$host" --json \
    --case picker-project-name-collision --case picker-project-distinct \
    --case picker-shortlist --case picker-shortlist-incomplete > "$results/$host.json" || picker_failed=1
  python3 evals/run.py --replay "$results/$host.json" || picker_failed=1
done
test "$picker_failed" -eq 0
```

The JSON report includes each case's origin, artifact, check results, and the
model, cost and duration reported by Claude Code. Replay scores the saved
artifacts locally with Python. The runner exits 0 when every case passes, 1 when
a graded check fails, and 2 when a case could not be run or replayed.
Replay includes every reported case unless you select a subset with `--case`.
Missing or blank artifacts count as errors. Empty reports and duplicate case
IDs are rejected. The paired shortlist cases grade both the issue ID and
whether the dispatcher should start work or retry an incomplete read.

To add a session example, put a sanitized snapshot of the request, files, and
observed checks in `evals/cases/`. Add its origin and expected outcome to
`evals/cases.json`.

Run `python3 -m unittest discover -s evals` to check the graders offline.

### Continuous improvement

Run `python3 -IB evals/improve.py --check` offline to see the next focused
run for Claude and Codex. Compare fresh reports from the picker example
with the reviewed results in `evals/baselines/`.

```sh
python3 -IB evals/improve.py --report "$results/claude.json" --report "$results/codex.json"
```

The comparison grades the artifacts again. It exits 1 for a failed case
and 2 for invalid evidence. Add `--strict` to fail on stale or missing
coverage too. Older reports still work with `run.py --replay`. Only live
reports with matching input IDs can update the reviewed results.

Follow the [continuous improvement plan](docs/plans/2026-12-23-continuous-improvement.md)
to reproduce an incident, compare a change and review a verdict-only
baseline. Keep the original reports private.

Use `python3 -IB evals/cycle.py --expand` for an offline preview of the next
paired test. A [live pass](docs/plans/2026-12-23-continuous-improvement.md#one-autonomous-pass)
can confirm a failure, test a prompt correction with both hosts and ask
Codex for an independent review. Proposed changes stay outside the checkout.

### Claude performance trace

Run `python3 -I evals/claude_trace.py ~/.claude/projects --include-subagents`
to measure direct helper calls in saved Claude sessions. It reports aggregate
timings, duplicate waiting reports and opportunities to combine scans.
See the [trace results and offline benchmark](experiments/claude-poll/README.md)
for the scope of those measurements and a reproducible comparison.

### Dispatcher evaluation

Run `python3 -I evals/dispatcher_effort.py` to test how Claude interprets
synthetic owner replies at low effort. This makes a live model call with
tools disabled in a temporary directory. It reads the A7 and owner-answer
instructions from this checkout. It never reads jobs or applies decisions.
Use `--model sonnet` to select a model or `--seed 1` to change case order.
The check covers declines, corrections, conflicts, waivers, rework, new
scope and narrow rebuilds. Passing these examples cannot guarantee that a
new reply will be interpreted correctly.

### Owner decision replay

Use the offline replay for an interruption, a missed decision or a duplicate
confirmation. It runs the real collectors with synthetic jobs, temporary
files and fake services. It needs the test dependencies in the local uv
cache. The first command saves a comparison point, even when a case fails.

```bash
baseline=$(mktemp)
python3 -I evals/owner_loop.py --json > "$baseline"
python3 -I evals/owner_loop.py --baseline "$baseline"
```

The second command shows the highest priority failure, the next check and a
single-case replay command. Fix that case and rerun against the same baseline.
A protected decision moving incorrectly takes priority over an extra prompt.
The delivery cases require zero repeated prompts, zero extra job saves and
one confirmation each. Every case must pass, even if others improved.
Exit 1 means a case failed. Exit 2 means the run or report was incomplete.
Stop on success or an unresolved dependency.

For a new failure, reproduce it with synthetic data in
`payload/factory/tests/test_owner_loop.py` and register its name and check
in `CASES` in `evals/owner_loop.py`. Keep that test in the regular runtime
suite. Reports include only fixed case names, outcomes, counters and replay
guidance. The runner never changes a live job, calls a model or edits code.

Keep the production question check enabled in this replay. Some shared
fixtures disable it to isolate unrelated rules. Record the hash when
creating a synthetic question, and remove it only to test an older job.
Include the second attempt after a failure. Check the saved revision,
remaining rounds and visible confirmation as well as the exit code.
For PRs, include a retry after synchronization has already updated the
stored revision. Identical question text can still refer to an old commit.

## Checking a failed CircleCI run

At the reviewed revision, use the authenticated CircleCI CLI (tested with
1.23.0) to inspect the failed `linux` workflow. The workflow ID is the UUID
in the CircleCI link.

```sh
python3 -I tools/retry-empty-circleci.py "$workflow_id"
```

The command reads job details because “Task information unavailable” can
also mean the plan ran out of credits. It accepts only a first attempt
where CircleCI confirms an infrastructure failure for every failed job
and no command ran. A canceled platform placeholder can appear in the
step list. An account block, real test failure or ambiguous response
stops the retry.

To opt in to automatic recovery, have **one merge worker** start this
command when the workflow begins.

```sh
python3 -I tools/retry-empty-circleci.py "$workflow_id" --watch --apply
```

The worker waits up to an hour per workflow and checks the checkout
revision. On an eligible failure it requests one rerun from failed jobs
and waits for that run to pass. Keep the normal merge checks in place.
The worker reserves the attempt in the common Git directory before
dispatch. Linked worktrees share that reservation. Independent clones
have separate reservations. After a lost response, inspect the pipeline
before any manual action. The command leaves the reservation in place.
No retry runs by default and no new CI secret is required.

## Tests

The development checkout disables SWE Factory in both Claude Code and Codex.
Work directly in the repository and use Linear for codebase notes and reports.
See [the development instructions](AGENTS.md).

```bash
./run-tests.sh                 # whole suite, about 10 minutes
./run-tests.sh -k guard -x     # extra arguments go to pytest
uv run --no-project --with pytest python -m pytest tests/plugin   # the plugin's sync and build
```

The helper derives every path from `$HOME`, for example
`FACTORY = $HOME/.claude/factory`, `REPO = $HOME/development/RAG_system` and
`$HOME/.config/nous-factory/`. The tests load the helper from
`../bin/factory` relative to their own folder (`FACTORY_BIN` picks another
file name in that folder). `conftest.py` fails any non-live test that still
points the helper at the real `~/.claude/factory`.

`run-tests.sh` does this:

1. Copies `payload/factory/`, `payload/agents/` and `payload/skills/` into a
   fresh temp folder laid out as `~/.claude`.
2. Stages `payload/settings/factory-hooks.json` as `settings.json` and copies
   the public factory setup guide for the permission-rule checks.
3. Adds an empty git repo as `development/RAG_system`.
4. Sets `HOME` to the temporary home and installs the pinned pytest in a
   virtual environment for this run. The runner and its children use that
   environment until the run exits.

The runner uses the uv cache and installed Python runtimes. You need
`uv` on `PATH` (or at `~/.local/bin/uv`). It selects Python 3.12 by default.
Set `UV_PYTHON` to select a different version. To supply an existing test
environment, put its `bin` on `PATH` and pass `--pytest-python /path/to/bin/python` first.
For live tests on macOS it copies an installed uv-managed Python 3.11 into
the temporary home so the verifier can start pytest with its usual sandbox.
The runner removes the copy when the tests end.

### Live verifier tests on a disposable Mac

Use a separate macOS account or VM with synthetic jobs, no operator sessions
or credentials, and no access to developer homes. The [nightly runner](docs/ci.md)
refuses live mode. Check the exact selection without running any case.

```sh
FACTORY_LIVE=0 ./run-tests.sh --collect-only -m live
```

Prepare these inputs in the disposable environment before running the live suite.

- Git, `sandbox-exec`, `uv` on `PATH`, Python 3.12 and a uv-managed 3.11.
  The library tests require pytest 9.2.0, respx and httpx in the offline uv
  cache for 3.11. The suite also uses pytest-cov and Pillow.
- Node 24 at `/opt/homebrew/opt/node@24/bin/node` and Corepack on the
  verifier path. The worktree installs need pnpm 10.18.2 and access to
  the dependencies in the frozen lockfile.
- A separate, trusted NOUS checkout with `origin/develop`, including
  `backend/pytest.ini`, the frontend and `packages/chat-runtime`. Keep it
  unchanged during the run. Supply the installed Vitest 3 entry point and a
  dedicated Playwright cache containing the matching Chromium and headless
  shell builds. The runner copies these builds into the temporary home.
- A dedicated Python 3.11 verification venv with the backend test dependencies,
  including pytest-cov and the LangSmith pytest plugin. Its interpreter and
  standard library must be readable inside the sandbox. A venv linked to a
  Python in another home will fail.

For example, with those inputs under `$HOME/live-inputs`, use fresh scratch
directories for each invocation. The temporary home contains only an empty
placeholder repository. Absolute paths keep the fixtures on the prepared
inputs after the runner changes directories and replaces `HOME`.

```sh
inputs="$HOME/live-inputs"
scratch=$(mktemp -d "$HOME/live-scratch.XXXXXX") || exit 1
git rev-parse HEAD
git -C "$inputs/nous" rev-parse origin/develop
FACTORY_LIVE=1 \
FACTORY_LIVE_TMP="$scratch/s2-s4" \
FACTORY_LIVE_TMP_S5="$scratch/s5" \
FACTORY_VERIFY_TEST_TMP="$scratch/lib" \
FACTORY_FRONTEND_SRC="$inputs/nous" \
FACTORY_VERIFY_VITEST="$inputs/nous/node_modules/vitest/vitest.mjs" \
FACTORY_LIVE_BROWSERS="$inputs/ms-playwright" \
FACTORY_LIVE_VERIFY_VENV="$inputs/verify-venv" \
./run-tests.sh -m live -ra --junitxml="$scratch/live.xml"
```

Keep the two revisions and the report. Compare executed cases and skips with
the collected list, including any skip for a missing LAN address. Check for
leftover worktrees and processes. The runner removes its temporary home.
The external scratch directories can retain venvs and test output. Record
cleanup and discard the disposable environment after saving the results.

Side session test
