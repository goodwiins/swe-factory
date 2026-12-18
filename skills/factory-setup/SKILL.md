---
name: factory-setup
description: Check the swe-factory plugin's install on this Mac and list what is still missing (payload conflicts, statusLine, allow rules, Linear key, herdr watchdog). Use when the user asks whether the factory plugin is installed, sees a "swe-factory: N file(s) differ" message, or asks to set up or finish the factory on a Mac.
---

# Factory setup

The swe-factory plugin ships the factory's code and installs it at the
paths the factory's guards and rules expect: `~/.claude/factory/` (helper,
hooks' scripts, lib, tests, docs, ui), `~/.claude/agents/factory-*.md` and
`~/.claude/skills/{swe-factory,swe-review,nous-merge-loop}/`. A SessionStart
hook (`scripts/factory-sync`) restores the shipped runtime and reports
hand-edited policy, agent and skill documents as **conflicts**.

This skill only reads and reports. It changes nothing.

## 1. Payload status

Find the installed plugin and run its status (read-only):

```bash
ls -d ~/.claude/plugins/cache/*/swe-factory/*/ | sort -V | tail -1
```

```bash
/usr/bin/python3 -I <that folder>scripts/factory-sync --status
```

For each status entry, tell the user the path and the reason.

- **trusted runtime to restore** means the next successful sync will put
  back the shipped file. It backs up edits under `~/.claude/factory/.plugin-sync-bak/`
  and replaces links without changing their targets. A mismatched helper
  stops even with `--read-only` (GOO-911). Help still prints usage and
  `doctor` reports only `helper_files` until the files match. The owner
  can also run `--force` as described below.
- **symlink on the path**: usually `~/.claude/skills/swe-factory` or
  `swe-review` still links into `~/claude-shared`. The owner removes the link
  (`rm` on the link only, never `-r`) and starts a new session.
- **changed by hand**: compare the live file with the plugin's copy
  (`diff <live> <plugin folder>/payload/...`). If the live copy holds work
  the repo lacks, it belongs in a PR to goodwiins/swe-factory first. If the
  plugin's copy is right, the **owner** runs, in their own terminal:
  `/usr/bin/python3 -I <plugin folder>scripts/factory-sync --force <path>`.
  It backs up the replaced file under `~/.claude/factory/.plugin-sync-bak/`.
  `--force` refuses without a terminal; never try to get around that.
- **error** (cannot write: permissions, a folder in the file's place): tell
  the owner the path and the reason; the other files installed anyway.
- **orphan**: a file the plugin no longer ships that was changed by hand.
  It is kept; the owner decides whether to delete it.
- **already installed from a different payload.lock.json**: two copies of
  the plugin share one version and disagree; nothing was replaced. The owner
  runs `--reinstall` (in their own terminal) from the copy that should win.
- **downgrade refused**: an older plugin than the installed one. To go back
  on purpose, the owner runs `--reinstall` from the older copy.
- **the upgrade waits**: a factory job is running on this Mac; the next
  session start after it installs the new version.
- **guard/gate file(s) not in place**: a guard or gate is missing or a link,
  so factory hooks that need it refuse. A new session restores it; if the
  message persists, give the owner the status output.

`--reinstall` backs up and replaces every file the plugin ships; like
`--force` it refuses without a terminal.

## 2. Claude Code version

The guards' hooks set `onFailure: "block"`, so a guard that times out
refuses the call. Claude Code reads that key from version 2.1.295 on.
An older version drops it with a warning ("hooks.json: unknown key(s) ...
ignored"), and a guard that times out then lets the call run (GOO-1054).
Check the version:

```bash
claude --version
```

If it is older than 2.1.295, or the command is missing, warn the owner:
the factory's guards fail open on a timeout until Claude Code is updated
(`claude update`, or a new Claude desktop app).

## 3. Things a plugin cannot set

Check each and report what is missing. Do not edit `~/.claude/settings.json`
yourself: give the owner the exact lines.

- **statusLine** (the budget gate reads the account's usage through it):
  `"statusLine": {"type": "command", "command": "\"bash\" \"$HOME/.claude/factory/bin/statusline-tap\""}`
  (`statusline-tap` then hands the input to `~/.claude/hooks/caveman-statusline.sh`,
  a hard-coded path: a Mac without that script shows an empty status line.)
- **Allow rules** in `permissions.allow`: `Bash(~/.claude/factory/bin/factory:*)`,
  `Bash(~/.claude/factory/bin/factory-bisect:*)`,
  `Bash(~/.claude/factory/bin/factory-related-tests:*)`,
  `Bash(~/.claude/factory/bin/factory-job-session:*)` (the loop opens each
  job's session with it).
- **No duplicate hooks**: `~/.claude/settings.json` must no longer hold the
  factory's own hook entries (gh-guard, linear-guard, factory-edit-check,
  factory-related-tests, factory-owner-chat). The plugin's `hooks/hooks.json`
  now carries them; both together run every check twice and the builder's
  test gate twice.
- **Host name**: `~/.claude/factory/bin/factory --read-only host` prints
  the name the helper and the loops use for this Mac. On the Mac mini it
  must print `mini`, the profiles' `sync_host` (the review loop's Linear sync
  runs only there; `F --read-only profile --list`): if it does not, the owner
  writes `mini` into `~/.config/nous-factory/host`.
- **Linear key**: the helper reads its Linear API key from the file it
  names (`F doctor` reports `key_file` and a mode check, never the key).
  Never open or print that file.
- **Watchdog** (optional): `factory-up` runs from launchd
  (`~/Library/LaunchAgents/local.swe-factory.up.plist`) and keeps the loops
  alive in herdr. Check with `launchctl list | grep swe-factory`. The loop
  runs each job in its own herdr session (`factory-job-session status` lists
  them); the watchdog closes those of merged, closed and abandoned jobs,
  and a parked job's (`pr-open`, `escalated`, `blocked`) a day after it
  first sees it parked. A closed session's conversation stays in Claude
  Code's history (`claude --resume`), and the job's state stays in its
  folder.
  It also reports each session's `issue`, `phase` and `pr` as herdr
  sidebar tokens. To show them (optional; the plugin never writes the
  owner's herdr config), the owner adds this to `~/.config/herdr/config.toml`
  and runs `herdr server reload-config`. The row applies to every herdr
  workspace, so a workspace that is not a job session shows an empty token
  row:

  ```toml
  [ui.sidebar.spaces]
  rows = [["state_icon", "workspace"], ["$issue", "$phase", "$pr"], ["branch", "git_status"]]
  ```

Then run `~/.claude/factory/bin/factory doctor` and report its problems.
