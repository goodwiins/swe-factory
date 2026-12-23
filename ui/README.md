# factory-ui

A local, read-only web UI for the SWE factory on this Mac. The factory lives
outside the repo, in `~/.claude/factory/`; this server reads it at runtime and
shows:

- **Jobs**: every job, live from Linear through `F --read-only list --json` (phase,
  round, PR, home Mac, lease and owner status) over this Mac's job.json cache (title,
  age, Linear id, cache age); jobs only Linear knows are listed too. When
  the live list fails, the cache alone, with the reason. Per job the spec, build.md, each round's reviews and
  verdicts, the verify verdict and `diff-finding` flag, decision files,
  pr-body.md and related-tests.md. The list has a Board layout
  (`#/jobs?layout=board`): one column per phase (Spec, Build, Review,
  PR open, Needs you, Waiting, Merged, Closed), empty and finished columns folded,
  and each card a link to its job with its PR, Linear and session links.
  For each failing GitHub Actions check on a job's PR, the page says why it
  failed: the badge tooltip gives the reason, and the job page's checks
  table has a Why column with the failed step and the first failure
  annotation. When every failing job never started (billing, startup or a
  runner), the badge reads `✗ not started`.
- **Verifier**: `verify.mode`, the rows of `verify-backtest.jsonl`, the
  backtests block and the verify runs per round, including those a re-spec
  archived.
- **Budget**: `F budget` for the newest usage reading, plus every reading
  the helper still trusts (the last 6 hours). The newest reading can be any
  Claude Code session on this Mac, not necessarily the factory loop's: the
  page names the session the answer is for and marks its reading. The
  windows, their default limits and the reading ages come from
  `F --read-only constants` (see **Helper constants** below).
- **Health**: `F doctor` problems, leftovers and residuals. A doctor run
  that gave no answer (a timeout, an error, a helper bug) is the first
  problem.
- **Parallel**: a placeholder for parallel slots, claims and waiting jobs,
  from `parallel.mode` and `parallel-log.jsonl` once they exist.

It is Python standard library only (3.11 or newer) with static HTML, CSS and
JavaScript: no package manager, no build step, no third-party package.

## Start and stop

```sh
ui/run.sh                # 127.0.0.1:9417, sandboxed
ui/run.sh --no-sandbox   # without sandbox-exec
ui/run.sh --port 9420    # another port
ui/run.sh --reload       # restart on every code change (for development)
```

With `--reload`, `run.sh` keeps the server as a child and checks every
second whether a `.py` file under `factory_ui/` or a `.html`, `.js` or
`.css` file under `static/` changed; if so it stops the server and starts it
again. The watch runs outside the sandbox and writes only a marker file in
`$TMPDIR`. Every response carries `X-Factory-UI-Version`, a hash of that
code; an open page that sees it change reloads itself. Ctrl-C stops both.

Then open `http://127.0.0.1:9417/`. The server runs in the foreground; Ctrl-C
(or SIGTERM, or SIGHUP) stops it, and it stops any helper or gh run still
going as it does. There is no launch agent and no background mode.

`run.sh` starts the server under `/usr/bin/sandbox-exec` with a profile that
denies every file write under `$HOME/.claude` and `$HOME/.config` (built from
`$HOME` at start), for the server and the helper commands it runs.
`--no-sandbox` skips it. Either way the server's stdin is `/dev/null`, not
the terminal, so nothing it starts reads what the owner types there.

The bind address is always `127.0.0.1`. The default port is 9417. `--port`
refuses anything below 1024 or above 49151, and the ports the helper
protects: its factory job and verify port ranges and its local service ports
(`VERIFY_DENY_PORTS`: the app's dev servers 3000-3010 and 8000-8010,
databases and the like). The server reads those from
`F --read-only constants` at start; when the helper gives no usable answer
(an older helper, a crash), it says so and only the default port 9417 may
be used. A busy port (anything that answers on it, including a listener on
`0.0.0.0`) ends the start with an error; the server never picks another
port. It binds with `SO_REUSEADDR` after that check, so a restart is not
held up by the old server's connections in TIME_WAIT. A request whose `Host` is not `127.0.0.1:<port>` or
`localhost:<port>` gets 403. So does a request from another site: any page
open in the owner's browser can send a GET here, and a GET can start the
helper or gh, so a `Sec-Fetch-Site` other than `same-origin` or `none`, or an
`Origin` other than `http://<Host>`, gets 403 before any route runs. Open the
UI from the address bar, a bookmark or the terminal; a link to it on a web
page is refused.

## Allowlist

The server can run exactly four helper (`F`) commands, as fixed argv tuples
in `factory_ui/runner.py` (`ALLOWED`); the name comes from the server's route
table (or the start-up port check), never from the request. Every argv is
`F --read-only <command>`: the
helper's `--read-only` flag (GOO-820) refuses any write at its write
primitives and through a Python audit hook (open for writing, mkdir,
rename, remove, a subprocess that is not a known read), so a command that
would change state exits 2 instead. The reasons below hold without the
flag too, except for `list`:

| Command | Route | Why it is read-only (helper code) |
| --- | --- | --- |
| `F --read-only list --json` | `/api/jobs` | `cmd_list` reads `STORE.list()` (Linear queries) and each job's `job.json`; its one write, `write_targets` (`factory-targets.json`), returns early under `READ_ONLY`. `lease_state` only reads; `--json` changes only how the same rows print. Offline it prints this Mac's cache and exits 4, which the UI treats as no answer. |
| `F --read-only doctor` | `/api/health` | `cmd_doctor` pings Linear and lists its issues (queries, no mutation) without `all_jobs()`, so `write_targets` is never reached; `verify_doctor` reads files and tool versions and changes nothing. It prints the key file's name and a mode check, never the key. |
| `F --read-only budget` | `/api/budget` | `cmd_budget`, `budget_state`, `budget_limits` and `_budget_state` read the environment and one file, `usage/<session id>.json`. No write, no network. |
| `F --read-only constants` | `/api/budget`, and the port check at start | `cmd_constants` prints module constants (`LIMITS`, `USAGE_MAX_AGE`, `USAGE_TRUST`, the job and verify port ranges, `VERIFY_DENY_PORTS`). No file, no job, no network. |

### PR checks (gh)

The server also runs one fixed GitHub read per repo, for the checks of the
open PRs of active jobs (`runner.gh_argv`):

    gh pr list --repo <owner/repo> --state open --limit 100 --json number,headRefOid,statusCheckRollup

The repo comes from the job's profile (`repos/<name>.json` `gh_repo`) and
must match `readers.profiles.SLUG`; nothing in the request reaches the
argv. It runs at most once a minute per repo (`config.CHECKS`), with the
environment below plus `GH_TOKEN`, `GITHUB_TOKEN`, `GH_CONFIG_DIR` or
`XDG_CONFIG_HOME` when set, and `GH_PROMPT_DISABLED`,
`GH_NO_UPDATE_NOTIFIER`, `NO_COLOR`. `readers.checks` keeps check names,
closed states and `https://github.com/` links only. Without gh on the
`PATH` the checks are off; when gh fails, the page says so per repo.

For each failing GitHub Actions check it also runs two fixed reads, to say
why the job failed (`runner.gh_api_argv`, `readers.failures`):

    gh api repos/<owner/repo>/check-runs/<job>/annotations?per_page=100
    gh api repos/<owner/repo>/actions/jobs/<job>

The repo is the same checked slug; the job id comes from the check's
`https://github.com/` link and must be digits only. They run in the
background with the same environment, sandbox and 1 MB output limit as
`gh pr list`. A finished job does not change, so each answer is read once
and kept. An error is kept for 5 minutes, then read again. So is an answer
where one of the two reads failed; it is shown meanwhile. At most 10 jobs
per repo are read at a time, and at most 500 answers are kept
(`config.FAILURES_*`). Only the failed step's name, up to 3 failure
annotations and a short error when a read fails, cut and stripped of
control characters, reach the page.

The child gets an environment built from scratch (`HOME`, `PATH`, `LANG`,
`LC_ALL`, `TMPDIR`, `USER`, `LOGNAME`, `PYTHONDONTWRITEBYTECODE=1`; for
`budget` also `CLAUDE_CODE_SESSION_ID`, set to the stem of the newest
`usage/*.json` by `seen_at`). It gets no terminal on stdin, so the helper's
owner-only paths (`is_owner()`) never apply. For `doctor` and `budget`, exit
0 and 1 are both answers; for `list`, only exit 0. Exit 6 shows as "helper
bug", whatever the helper printed on stdout.

Every command prints one JSON object; the UI parses no text. `F list` keeps
its text lines as the default for people and scripts; the UI asks for
`--json` (GOO-886), whose shape the helper's usage text documents:

    {"offline": null | "<reason>",
     "jobs": [{"id": "...", "phase": "...", "round": 1, "pr": 42,
               "home": "mini", "lease": "other"}]}

`round` and `pr` are an integer or null, `home` a host name or null, and
`lease` a `lease_state` value (free, mine, stale, remote, other) or null for
a job that is not active. `readers/live.py` reads each job strictly: the id
must match the job-name pattern and each value has a closed pattern (the
lease is checked by shape, not against a copy of the helper's list). A job
of any other shape is skipped and counted, never guessed at; a key a job
lacks (a helper older than that field) reads as null. Output that is not a
JSON object with a `jobs` array (a helper older than `--json` prints its
text lines) is no answer: the Jobs view shows the cache and says why. An
`offline` reason means the jobs are this Mac's cache, not the live list.

### Helper constants

The UI keeps no copy of the helper's constants. `F --read-only constants`
prints them as one JSON object, and `readers/constants.py` checks each key
on its own:

| Key | Helper constant | Used for |
| --- | --- | --- |
| `budget_limits` | `LIMITS` | the Budget view's windows and default limits, and the windows of each reading |
| `usage_trust_s`, `usage_max_age_s` | `USAGE_TRUST`, `USAGE_MAX_AGE` | which readings the Budget view lists, and which are stale |
| `job_ports`, `verify_ports` | `PORT_LO`-`PORT_HI`, `VERIFY_PORT_LO`-`VERIFY_PORT_HI` | the `--port` check |
| `verify_deny_ports` | `VERIFY_DENY_PORTS` | the `--port` check |

A key the helper did not print (an older helper) or printed in another
shape counts as missing. Without the budget keys the Budget view still
shows the `F budget` answer, and says why the limits or readings are not
shown; without the port keys only the default port may be used. The server
runs `constants` once at start for the port check, and again at most every
5 minutes for the Budget view, so a helper update shows without a restart.

A new command needs a new proof from the helper code before it joins
`ALLOWED`.

### Not run: `stats`, `show`

`F stats` prints no backtest rows and `F show` gives one job, so the
Verifier view and the job pages read files instead. `F verify-mode` is
not run either: the UI reads `verify.mode` with the helper's `verify_mode`
rules. `F slot` and `F parallel` are never run.

### Sources

`factory_ui/sources.py` is the one place the server gets the Jobs rows
(`jobs_rows`) and the backtests block (`backtests_block`). `jobs_rows` reads
`jobs/*/job.json` as the helper's `cached_jobs` and `merge` read it and, when
the server passes the parsed `F --read-only list` rows, lays them on top
(`readers/live.py`, `merge`): the live phase, round, PR, home and lease
state win; a cached job Linear does not list keeps its values and is marked
"cache only"; a listed job with no cache on this Mac is a `live-only` row.
The Verifier's per-round table uses the file rows only and never runs
`list`. The backtests block counts `verify-backtest.jsonl` line by line
like the helper's `verify_stats`, under the `F stats` `verify.backtests`
key names. The block may carry one
extra key, `listing`, with the backtest rows the Verifier view lists; the
server takes it off the served block. `F stats` prints no rows, so a block
from it leaves `listing` out (or keeps reading the rows from the file).

## Rules

- **No writes.** The server opens files `O_RDONLY | O_NOFOLLOW` only, keeps
  its cache in memory, logs to stderr and writes no file anywhere.
- **Reads.** Every read goes through one guard (`paths.safe_read`): it opens
  the path one component at a time from the factory root's descriptor with
  `O_NOFOLLOW`, so no symlink below the root is followed; the file must be a
  regular file (opened non-blocking, so a named pipe is refused at once)
  with one hard link, on the root's device, and is cut at 2 MB with a
  notice. (A hard link whose outside name was since removed or replaced
  has one link again and is read: the check stops a live link only.) JSON with `NaN`, `Infinity` or an
  overflowing number is treated as malformed; such a `job.json` shows as
  unreadable without affecting other jobs. A `verify-backtest.jsonl`
  over 2 MB is flagged on the Verifier view. Job IDs start with an ASCII letter
  or digit and may contain up to 120 more ASCII letters, digits, dots, underscores
  or hyphens. The job folder must appear in `os.listdir`. Artifact keys include `spec`,
  `build`, `decision`, `decision-<n>`, `pr-body`, `related-tests`,
  `round-<n>/review-<lens>` or `round-<n>/shadow-verify`, `<n>` from 1
  to 999.
- **Links.** A job's PR number links to
  `https://github.com/goodwiins/NOUS-Research-Assistant/pull/<n>` and its
  Linear id to `https://linear.app/goodwiinz/issue/<id>` (bases in
  `config.py`). The server builds each URL (`links.py`) only from a value
  that matches a closed pattern (a PR number of 1 to 9 digits, an id like
  `GOO-123`); the page links only `https://` URLs, in a new tab with
  `rel="noopener noreferrer"`. Anything else shows as text. Links inside
  a file (spec, reviews, PR body) follow **Rendering** below.
- **Session links.** Next to the cache age, the job page links each Claude
  Code session that drove the job (newest first, at most 3) to its Remote
  Control page, `https://claude.ai/code/<session_...>`, which needs the
  owner's sign-in (`readers/sessions.py`). The helper records the sessions
  on the job (`sessions`) when they take the lease. For older jobs the lease
  holder or the parallel log's ids stand in. A log id is the first 8 hex
  characters of sha1(session id), so it is matched by hashing the session
  ids this Mac knows, and only when exactly one gives it. A session with no
  recorded Remote Control id is looked up in `~/.claude/sessions/<pid>.json`
  (only `sessionId` and `bridgeSessionId`; never the `.key` files), which
  exists only while that session runs, and after that in the tail of its
  transcript `~/.claude/projects/<project>/<session id>.jsonl` (only its
  `bridge-session` rows; at most 8 transcripts a page, 2 MB each, kept for
  5 minutes). Without a link the id shows as muted text with the reason:
  not running here, Remote Control off, not found, or not unique.
- **Framing.** Every response carries `frame-ancestors 'none'` in its CSP
  and `X-Frame-Options: DENY`, so no other site can frame the UI.
- **Secrets.** The server never opens the Linear key file or anything under
  `~/.config/`. The job page's job.json fields are an allowlist
  (`readers/jobs.py`): the cache shows the fields `SUMMARY_CACHE` lists
  and the `model_` fields; the top-level fields (all of the job, in a
  job.json from before the cache) show those and `SUMMARY_LOCAL`. Within
  them, `lease` shows only `LEASE_FIELDS` and each `sessions` row only
  `SESSION_FIELDS`. A field these lists do not name is never sent: so
  `write_token` and `docs` (`SUMMARY_NEVER`) are never shown, and nor is
  `lease.session`, which `LEASE_FIELDS` leaves out. A test parses the
  helper's source: its field lists (`HELPER_KEYS`, `OWNER_KEYS`,
  `WAIVABLE`, `SESSION_KEYS`, `RESPEC_ARCHIVED`, `MODEL_KEY`,
  `LOCAL_FIELDS`), the new-job document, and each key it writes into a job
  document under a constant name (`d["k"] = ...`, `.update(k=...)`,
  `.setdefault("k", ...)` or `dict(data, k=...)`, on the names the helper
  gives a job document). It fails on a field found there that is in
  neither `SUMMARY_CACHE` nor `SUMMARY_NEVER`. A field the helper writes
  another way is not found, and stays off the page until it is listed.
  Session ids show by their first 8 characters at most, and never more
  than half of the id. The helper's budget text fields are cleaned of the
  full session id and of file paths before they are shown. Environment values are
  never logged or returned.
- **Errors.** The page never shows a helper's stderr: a failed run shows
  the command, its status, the runner's own reason and the exit code, and a
  fixed note that the helper wrote more on stderr, naming the command to
  run in a terminal to read it. The stderr the JSON still carries is
  cleaned of file paths (`budget.scrub`), for every command, and for
  `budget` of the session id too. The first line of gh's stderr, which the
  PR checks and failure reasons show, is cleaned of file paths the same way.
- **`## Re-run`.** A verify file's `## Re-run` section prints the verify
  sandbox's environment. The server replaces its body with "hidden:
  environment values; open the file on disk" in both the rendered and the
  raw view.
- **Rendering.** `static/render.js` builds DOM nodes from markdown, so no
  HTML in a file becomes an element. Agents write those files, so a link is
  live only to `https://github.com/` or `https://linear.app/` (in a new tab,
  `rel="noopener noreferrer"`) or to an in-page `#` target; any other link
  shows as text with its full URL. The page sends GET requests only and has
  no form.
- **Cache and rate limit**, enforced by the runner whatever the number of
  tabs or refresh clicks, one run per command at a time:

  | Command | Cache | Minimum interval | Timeout |
  | --- | --- | --- | --- |
  | `doctor` | 300 s (stale result served while one refresh runs) | 60 s | 120 s |
  | `budget` | 15 s | 10 s | 10 s |
  | `list` | 60 s (stale result served while one refresh runs) | 60 s | 30 s |
  | `constants` | 300 s | 60 s | 10 s |

  A run goes on a thread of its own. For `doctor`, `list` and the PR checks
  a request waits for it at most 2 s (`Policy.wait`), then answers with the
  last result, or "loading" when there is none yet, and the page asks again
  every 2 s until the answer lands: a first read never holds a page for the
  whole timeout. `budget` and `constants` wait for their run (at most
  their 10 s timeout).
  A failure or timeout is cached like a result. On timeout the server sends
  SIGTERM to the process group it started (SIGKILL after 5 s if it is still
  there). Output is read with bounded buffers; stdout over 1 MB stops the
  group the same way (SIGTERM, SIGKILL after 5 s) and is an error, even
  when the timeout comes first. File views refetch every 15 s
  while the tab is visible.

## Live list and this Mac's cache

The Needs you count includes PRs with a current owner question and protected
decisions that need the owner's terminal. Waiting separates captured replies,
processing, checks, holds and dependencies. These states use the same question
and revision checks as `F waiting`. The helper sends only the status. A cached
row or an older helper can show holds and dependencies but cannot confirm a
reply. A blocked job without dependencies still appears under Needs you.

The Jobs view reads phase, round, PR, home, lease and owner status from one
`F --read-only list --json` snapshot. The helper combines Linear and local
job evidence. The snapshot is at most a minute old. The page refetches every 15 s
while the tab is visible, and Refresh asks for a new run (still at most one
a minute). The other columns come from the `cache` object in each
`job.json`, the shared state this Mac last read from Linear; the cache age
column says how old it is. Neither the UI nor `F list` refreshes that
cache: `F show <job>` and the other per-job commands do. When the live
list fails (Linear down or a Linear error: exit 4, with the helper's reason;
output that is not JSON or of an unknown shape; a timeout; a helper bug),
the view shows the cache alone and says why. A job Linear lists whose job.json is unreadable
shows its live values, marked as such. The backtests block is recomputed from
this Mac's `verify-backtest.jsonl`.

## Tests

From the repository root, with Python 3.11 or newer and pytest (nothing
else is needed):

```sh
python3 -m pytest ui/tests --confcutdir=ui/tests -q -p no:cacheprovider -p no:pytest_cov
```

`-p no:pytest_cov` turns coverage off where pytest-cov is installed and does
nothing where it is not (`--no-cov` would fail there).

The tests build an invented factory tree under a temporary folder with a fake
helper that prints canned JSON; they never touch `~/.claude`. The contract
tests in `test_helper_constants.py` run this repository's real helper
(`--read-only constants`, and `--read-only list --json` with no Linear key,
so offline) with `HOME` set to a temporary folder, and are skipped where the
helper's source is not beside `ui/`. The view tests
render the frontend under `node` with a minimal DOM and are skipped without
node. CI does not run them.
