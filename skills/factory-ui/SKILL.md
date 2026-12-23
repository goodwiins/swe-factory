---
name: factory-ui
description: Start the SWE factory's local read-only web UI (Jobs live from Linear, Verifier, Budget, Health, Parallel) and give the user its URL. Use when the user asks to see, open, start or check the factory UI or factory dashboard, or asks where the UI is.
---

# Factory UI

The UI is installed by the swe-factory plugin at `~/.claude/factory/ui/`. It is a
Python standard-library server that binds `127.0.0.1:9417`, reads
`~/.claude/factory/` and never writes anything. It runs only the helper's
read-only commands (`factory --read-only list --json|doctor|budget|constants`).

## Start it

1. Check that nothing else holds the port: `lsof -nP -iTCP:9417 -sTCP:LISTEN`.
   If the factory UI is already running there, skip to step 3.
2. Start it with the Bash tool and `run_in_background: true` (it runs in the
   foreground until stopped):

   ```bash
   ~/.claude/factory/ui/run.sh
   ```

   `--port N` picks another port (it refuses the factory's job and service
   ports). `--no-sandbox` skips `sandbox-exec`; use it only if the user asks.
3. Give the user `http://127.0.0.1:9417/`, to open from the address bar or
   the terminal. The UI refuses any request that comes from another site,
   so a link to it clicked on a web page (claude.ai included) gets 403.

If `~/.claude/factory/ui/run.sh` is missing, the plugin's payload is not
installed yet: start a new Claude Code session (the SessionStart hook installs
it), or use the `factory-setup` skill.

## Other devices

The server answers only `Host: 127.0.0.1:<port>` or `localhost:<port>`. From
another Mac on the tailnet, tunnel it:

```bash
ssh -N -L 9417:127.0.0.1:9417 <this-mac's-tailscale-name>
```

then open `http://127.0.0.1:9417/` there. Never use `tailscale funnel`: it
publishes the UI to the internet.

## Stop it

Stop only a server you started: stop that background task, or send SIGINT to
the process listening on the port.
