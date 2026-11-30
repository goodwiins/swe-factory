# Cutover: from the hand-installed factory to the plugin

Owner steps, once per Mac (mini, then mbp). After the cutover the repo is the
source of truth: changes land as PRs here and reach `~/.claude` through a
plugin update, not by copying files into `~/.claude/factory` by hand.

Do it while no factory job is mid-step: the loops (`factory`, `factory-2`,
`merge`, `review` in herdr) idle between ticks. The helper's state (jobs,
verify records, usage, modes, owner answers) stays where it is; only code
files are touched.

## 0. Before

- Merge the plugin branch and tag the release (`v0.1.0`).
- On the Mac: `gh auth status` works and `gh auth setup-git` is done (the
  repo is private; Claude Code clones it with your git credentials).
- Any change made under `~/.claude/factory` since the last export is in the
  repo (`/usr/bin/python3 export.py --check` says `in sync`). Otherwise the
  sync reports those files as conflicts and leaves them alone.

## 1. Back up

```bash
ts=$(date +%Y%m%d-%H%M%S); mkdir -p ~/factory-cutover-$ts
cp ~/.claude/settings.json ~/factory-cutover-$ts/
tar -C ~/.claude -czf ~/factory-cutover-$ts/code.tgz factory/bin factory/lib factory/tests factory/policy.md factory/xreview-schema.json agents skills/nous-merge-loop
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

Until step 5 every guard runs twice (once from `settings.json`, once from
the plugin). That is harmless, only slower.

## 3. First session: adopt the payload

Start Claude Code. The SessionStart hook installs the payload and prints
`swe-factory: installed 0.1.0 (...)`. Files already identical are adopted
without a write. Expected conflicts on a Mac that ran the hand install:

| Path | Why | Fix |
| --- | --- | --- |
| `factory/tests/test_factory.py`, `factory/tests/test_verify_s4.py` | the repo copies are redacted (synthetic session id, env-based path) | `--force` both |
| `skills/nous-merge-loop/SKILL.md` | the repo copy writes `~` for the home folder | `--force` |
| `skills/swe-factory/SKILL.md`, `skills/swe-review/SKILL.md` | the folders are symlinks into `~/claude-shared` | step 4 |

In your own terminal (`--force` backs up each file it replaces under
`~/.claude/factory/.plugin-sync-bak/<time>/`):

```bash
plugin="$(ls -d ~/.claude/plugins/cache/*/swe-factory/*/ | sort -V | tail -1)"
/usr/bin/python3 -I "${plugin}scripts/factory-sync" --status
/usr/bin/python3 -I "${plugin}scripts/factory-sync" --force .claude/factory/tests/test_factory.py .claude/factory/tests/test_verify_s4.py .claude/skills/nous-merge-loop/SKILL.md
```

## 4. Replace the shared skill links

`~/.claude/skills/swe-factory` and `swe-review` link into `~/claude-shared`.
The sync never writes through a link. Remove the links themselves (no
`-r`), then run the sync at once so the skills are never missing:

```bash
rm ~/.claude/skills/swe-factory ~/.claude/skills/swe-review
/usr/bin/python3 -I "${plugin}scripts/factory-sync" --session-start
/usr/bin/python3 -I "${plugin}scripts/factory-sync" --status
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
let `factory-up` re-prompt the loops (or restart them).

## Rollback

```bash
claude plugin uninstall swe-factory@swe-factory
cp ~/factory-cutover-<ts>/settings.json ~/.claude/settings.json
tar -C ~/.claude -xzf ~/factory-cutover-<ts>/code.tgz
# The sync wrote real folders where the links were: remove them first,
# or ln -s would create the link inside them.
rm -rf ~/.claude/skills/swe-factory ~/.claude/skills/swe-review
ln -s ~/claude-shared/skills/swe-factory ~/.claude/skills/swe-factory
ln -s ~/claude-shared/skills/swe-review ~/.claude/skills/swe-review
rm -f ~/.claude/factory/.plugin-sync.json ~/.claude/factory/.plugin-sync.lock
```

Files the plugin added that the backup did not hold (for example
`~/.claude/factory/ui/`) stay; they run only when called. Old copies that
`--force` replaced are in `~/.claude/factory/.plugin-sync-bak/`.

## After the cutover

- `export.py` is retired: nothing copies from `~/.claude` into the repo any
  more. A file someone changes by hand under `~/.claude/factory` shows as a
  conflict at every session start until it goes through a PR.
- The factory design session's staging and `install-*` flow ships through a
  PR here, then a version bump in `.claude-plugin/plugin.json` and
  `python3 scripts/build-plugin`.
