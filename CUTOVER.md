# Cutover: from the hand-installed factory to the plugin

Owner steps, once per Mac (mini, then mbp). After the cutover the repo is the
source of truth: changes land as PRs here and reach `~/.claude` through a
plugin update, not by copying files into `~/.claude/factory` by hand.

The loops are paused for the whole cutover (step 1 to step 5): between
step 2 and step 5 every factory hook is registered twice, once in
`settings.json` and once by the plugin, so a builder's test gate would run
twice and send a job back twice for one failure. The helper's state (jobs,
verify records, usage, modes, owner answers) stays where it is; only code
files are touched.

## 0. Before

- Merge the plugin branch and tag the release (`v0.1.0`).
- On the Mac: `gh auth status` works and `gh auth setup-git` is done (the
  repo is private; Claude Code clones it with your git credentials).
- Save local changes to runtime files in the repo before cutover. The
  first sync backs up local edits and restores the shipped runtime. It
  leaves edited policy, agent and skill documents in place as conflicts.

## 1. Pause the loops, back up

Wait until no factory job is mid-step (the loops `factory`, `factory-2`,
`merge` and `review` in herdr idle between ticks). Stop the watchdog so it
does not restart them, then stop the `/loop` in each of those herdr agents
(interrupt it; leave the agents open):

```bash
launchctl bootout gui/$(id -u) ~/Library/LaunchAgents/local.swe-factory.up.plist
```

Then back up:

```bash
ts=$(date +%Y%m%d-%H%M%S); mkdir -p ~/factory-cutover-$ts
cp ~/.claude/settings.json ~/factory-cutover-$ts/
paths=(factory/bin factory/lib factory/policy.md factory/xreview-schema.json agents skills/nous-merge-loop)
if [[ -d ~/.claude/factory/tests ]]; then paths+=(factory/tests); fi
tar -C ~/.claude -czf ~/factory-cutover-$ts/code.tgz "${paths[@]}"
```

## 2. Install the plugin

The hand-installed files and `settings.json` hooks stay in place for now,
so the factory keeps working through every step below.

```bash
claude plugin marketplace add goodwiins/swe-factory
claude plugin install swe-factory@swe-factory
```

Optional, for updates on every session start: `/plugin` > Marketplaces >
swe-factory > enable auto-update. Background updates need a git credential
that never prompts.

Until step 5 every factory hook runs twice (once from `settings.json`,
once from the plugin). That is why the loops stay paused: start no factory
job, review or merge loop by hand until step 5 is done.

## 3. First session: adopt the payload

Start Claude Code. The SessionStart hook installs the payload and prints
`swe-factory: installed 0.1.0 (...)`. Files already identical are adopted
without a write. Sync removes test files matching earlier releases and
keeps local edits. Run `./run-tests.sh` from the source checkout for tests.
These documents may still need attention after a hand install.

| Path | Why | Fix |
| --- | --- | --- |
| `skills/nous-merge-loop/SKILL.md` | the repo copy writes `~` for the home folder | `--force` |
| `skills/swe-factory/SKILL.md` (and `job.md`, `loop.md`, `reference.md` beside it), `skills/swe-review/SKILL.md` | the folders are symlinks into `~/claude-shared` | step 4 |

In your own terminal (`--force` backs up each file it replaces under
`~/.claude/factory/.plugin-sync-bak/<time>/`):

```bash
plugin="$(ls -d ~/.claude/plugins/cache/*/swe-factory/*/ | sort -V | tail -1)"
/usr/bin/python3 -I "${plugin}scripts/factory-sync" --status
/usr/bin/python3 -I "${plugin}scripts/factory-sync" --force .claude/skills/nous-merge-loop/SKILL.md
```

## 4. Replace the shared skill links

`~/.claude/skills/swe-factory` and `swe-review` link into `~/claude-shared`.
The sync never writes through a link. Remove the links themselves (no
`-r`), then run the sync at once so the skills are never missing. The block
finds the plugin again (this may be a new shell) and removes nothing when
it cannot:

```bash
plugin="$(ls -d ~/.claude/plugins/cache/*/swe-factory/*/ | sort -V | tail -1)"
test -f "${plugin}scripts/factory-sync" \
  && rm ~/.claude/skills/swe-factory ~/.claude/skills/swe-review \
  && /usr/bin/python3 -I "${plugin}scripts/factory-sync" --session-start \
  && /usr/bin/python3 -I "${plugin}scripts/factory-sync" --status \
  || echo "stopped: plugin not found or a step failed"
```

`--status` must now show 0 conflicts and 0 errors. From now on edit those
two skills here, not in claude-shared.

## 5. Take the factory hooks out of settings.json

Only after step 4 shows a clean status. In `~/.claude/settings.json`,
delete only the hook entries whose command names one of `gh-guard`,
`linear-guard`, `factory-edit-check`, `factory-related-tests`,
`factory-owner-chat` (compare with `payload/settings/factory-hooks.json`).
Keep `statusLine`, the `permissions` allow rules and every other hook.

Then check, in a new session: `/hooks` lists each factory hook once, with
the plugin as its source. Run `~/.claude/factory/bin/factory doctor`, and
start the watchdog again; it re-prompts the loops:

```bash
launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/local.swe-factory.up.plist
```

## Rollback

### To an earlier plugin release

The sync refuses to install an older release over a newer one (and the same
version from a different lock), so a rollback is explicit. Install the
release you want, then, in your own terminal (it needs a terminal on stdin;
an agent's Bash call is refused):

```bash
claude plugin install swe-factory@swe-factory   # at the release to go back to
plugin="$(ls -d ~/.claude/plugins/cache/*/swe-factory/<version>/)"
/usr/bin/python3 -I "${plugin}scripts/factory-sync" --reinstall
/usr/bin/python3 -I "${plugin}scripts/factory-sync" --status
```

`--reinstall` backs up every file it replaces whose content no release
shipped (under `~/.claude/factory/.plugin-sync-bak/<time>/`), replaces every
shipped file whatever the state file, the installed version or a running job
says, removes the retired files that still hold shipped content, and
rewrites the state file. It never writes through a symlinked folder (it
reports those). Run it too when the state file is lost or two plugin copies
of one version disagree.

### Back to the hand install

```bash
claude plugin uninstall swe-factory@swe-factory
cp ~/factory-cutover-<ts>/settings.json ~/.claude/settings.json
tar -C ~/.claude -xzf ~/factory-cutover-<ts>/code.tgz
# The sync wrote real folders where the links were: remove them first,
# or ln -s would create the link inside them.
rollback_skills=$(mktemp -d "$HOME/factory-rollback-skills.XXXXXX") || exit 1
for skill in swe-factory swe-review; do
  mv "$HOME/.claude/skills/$skill" "$rollback_skills/$skill" || exit 1
done
ln -s ~/claude-shared/skills/swe-factory ~/.claude/skills/swe-factory
ln -s ~/claude-shared/skills/swe-review ~/.claude/skills/swe-review
rm -f ~/.claude/factory/.plugin-sync.json ~/.claude/factory/.plugin-sync.lock
# If the watchdog is still stopped from step 1:
launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/local.swe-factory.up.plist
```

Files the plugin added that the backup did not hold (for example
`~/.claude/factory/ui/`) stay; they run only when called. If
`~/.claude/factory/bin/factory` is still the plugin's (GOO-911 on) after
this, its sync record is missing. Even `--read-only` commands stop.
Help still prints the usage text and `doctor` reports the missing record.
Put the hand install's `bin/factory` back from `code.tgz`, or reinstall the
plugin. Old copies that
`--force` replaced are in `~/.claude/factory/.plugin-sync-bak/`.

## After the cutover

- Since the retirement of `export.py` in 0.2.33, nothing copies from
  `~/.claude` into the repo. Make changes in the repo and send a PR.
  Session sync restores the shipped runtime and reports document conflicts.
- With the plugin disabled or uninstalled, its hooks (the guards and gates)
  stop but the files under `~/.claude` stay. `factory doctor` reports the
  plugin's state, and the helper refuses state-changing commands from a
  session whose settings disable the plugin.
- The factory design session's staging and `install-*` flow ships through a
  PR here, then a version bump in `.claude-plugin/plugin.json` and
  `python3 scripts/build-plugin`.

## Optional two-Mac activation

Use this after installing the same package on both Macs. Run from the MacBook
(host ID `mbp`) with the mini (host ID `mini`) reachable via `ssh macmini`.
Both machines need the same GitHub repository profiles and a checkout for
each profile. Paths may differ. The MacBook needs an authenticated GitHub CLI
to resolve renamed origins.

Pause both dispatch loops and let active jobs finish. In your own terminal,
run the read-only check, then apply the settings.

```bash
/usr/bin/python3 -I scripts/activate-two-macs
/usr/bin/python3 -I scripts/activate-two-macs --apply
```

Factory prompts for owner authentication on each changed setting. The script
reduces the mini to one managed slot, enables the Git lease store on each
Mac, then sets the MacBook to one slot. Enabling leases probes each checked-out
repository by writing its shared store ref. Independent Herdr sessions use
separate capacity.

If a step fails, keep both loops paused. Correct the reported problem and
repeat the apply command. Completed settings persist across retries. Resume
the loops after the script verifies both hosts.
