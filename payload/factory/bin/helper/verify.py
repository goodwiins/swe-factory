# The helper's verifier (GOO-882): its constants, the verify plan and pin
# (decisions, verify-mode), the commands verify-env, verify-run,
# verify-confirm and verify-collect, the backtest, the controls, and the
# verifier's half of `F doctor`.
#
# A part of bin/factory, not a module: the helper runs this file in its own
# namespace when it loads its parts (HELPER_PARTS), as if the text stood
# there. Every name here is a name of the helper (F.<name>), and the code
# here calls any other part's names directly. Run the helper, not this file.
from __future__ import annotations

import datetime as dt
import difflib
import errno
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path


# ------------------------------------------------------------- verifier --
# The verify lens (VERIFIER-SPEC.md, sections 4.7 and 6.1). A separate agent
# writes a reproduction from the spec and the base code; the helper runs it on
# base and head and computes the verdict. `<key>` is a round number or
# `backtest`. Tests point every path below at a scratch folder.
VERIFY_DIR = FACTORY / "verify"            # agent-visible, one folder per env: verify/<token>/
VERIFY_PRIV = FACTORY / "verify-private"   # helper records: verify-private/<job>/<key>.json, <key>/repro/, <key>/evidence/
VERIFY_LIB = FACTORY / "lib"               # factory_verify_plugin.py, verify_imports.py, verify_net_guard.cjs, verify-templates/
#                                           verify_vitest_reporter.mjs, verify_pw_reporter.mjs (GOO-874)
# GOO-888: the lib files a run loads, hashed into the confirm record's lib_sha.
VERIFY_RUN_LIB = ("factory_verify_plugin.py", "verify_imports.py", "verify_net_guard.cjs",
                  "verify_vitest_reporter.mjs", "verify_pw_reporter.mjs")
VERIFY_MODE_FILE = FACTORY / "verify.mode"  # "off" | "shadow" | "gate <YYYY-MM-DD>"; absent = off
VERIFY_BACKTEST = FACTORY / "verify-backtest.jsonl"
VERIFY_TIKTOKEN_CACHE = FACTORY / "cache" / "tiktoken"   # seeded once by verify-prep; passed as TIKTOKEN_CACHE_DIR (M27)
VERIFY_LENS = "verify"
VERIFY_MODES = ("off", "shadow", "gate")
VERIFY_KINDS = ("bug", "behaviour", "none")
VERIFY_PROOFS = ("pytest", "vitest", "playwright", "none")
VERIFY_NOREPRO = ("needs-live-service", "timing-or-load", "no-existing-surface", "no-runner")
VERIFY_REVIEWS = ("real", "false-alarm", "unclear")   # the owner's reading of a shadow result
VERIFY_PORT_LO, VERIFY_PORT_HI = 4700, 4899   # 2 ports per env; job blocks end at 4699 (PORT_HI)
VERIFY_DENY_PORTS = (*range(3000, 3011), *range(8000, 8011), 5432, 5433, 6379, 6333, 6334, 7474, 7687,
                     8080, 8888, 9000, 11434, *range(54321, 54325))   # local services no test may reach (M24); never port 9
VERIFY_PATH = "/opt/homebrew/opt/node@24/bin:/opt/homebrew/bin:/usr/bin:/bin:/usr/sbin:/sbin"
VERIFY_REWRITTEN = ("frontend/next-env.d.ts",)   # tracked files a runner rewrites (M12); restored by the helper
VERIFY_IGNORED_OK = ("node_modules/", "frontend/.next/", "frontend/test-results/", ".pytest_cache/",
                     "__pycache__/", "frontend/tsconfig.verify.json",   # measured in S2 and S3 (M21, M23, M27)
                     "/data/arxiv/", "/uploads/",   # backend import side effects, at the worktree root only
                     ".hypothesis/")   # hypothesis's example database (fix round 1)
VERIFY_TEST_INFRA = re.compile(r"(^|/)(conftest\.py|__mocks__/|fixtures?/|mocks?/)|^frontend/src/test/"
                               r"|^frontend/app/visual-test/|^frontend/e2e/"
                               # GOO-1072 (owner decision (a), 2026-12-18): the runners' own config
                               r"|(^|/)(\.?pytest\.ini|(vitest|vite)\.(config|workspace)\.[cm]?[jt]s"
                               r"|playwright(\.[\w-]+)?\.config\.[cm]?[jt]s)$")   # the fix-only control sets these back
# GOO-1072: config files pytest reads, and the section it reads in each. A
# change to that section makes the whole file test-side (verify_runner_infra),
# and the plugin modules its addopts load (-p) are test-side too.
VERIFY_PYTEST_CONFIGS = {"pytest.ini": "pytest", ".pytest.ini": "pytest", "pyproject.toml": "tool.pytest.ini_options",
                         "tox.ini": "pytest", "setup.cfg": "tool:pytest"}
VERIFY_ADDOPTS_PLUGIN = re.compile(r"""-p(?:\s+|["']\s*,\s*["']|(?=[A-Za-z_]))([A-Za-z_][\w.:]*)""")
VERIFY_NEXT_BUILD_ERR = re.compile(r"^\[WebServer\] (?!\[browser\])(?:⨯ \./\S+:\d+:\d+$|Error: Module not found"
                                   r"|Parsing ecmascript source code failed)", re.M)   # M20
VERIFY_INSTRUCTION_FILES = re.compile(r"(^|/)(AGENTS|CLAUDE)\.md$|^docs/engineering/testing\.md$|^\.claude/")
VERIFY_COREPACK_HOME = "~/.cache/node/corepack"            # passed as COREPACK_HOME
VERIFY_PW_BROWSERS = "~/Library/Caches/ms-playwright"      # passed as PLAYWRIGHT_BROWSERS_PATH
VERIFY_ALLOW_READ = ("~/.local/share/uv/python", VERIFY_COREPACK_HOME, VERIFY_PW_BROWSERS,
                     str(VERIFY_LIB), str(VERIFY_TIKTOKEN_CACHE))   # all else under the home is denied (M24)
VERIFY_DENY_MACH = ("com.apple.SecurityServer", "com.apple.securityd", "com.apple.securityd.xpc",
                    "com.apple.security.agent", "com.apple.security.authhost", "com.apple.secd",
                    # Fix round 1 of the final review (blocker 1): the pasteboard, and
                    # LaunchServices and AppleEvents, which start a process outside
                    # the sandbox (`open` of an app bundle the run wrote).
                    "com.apple.pasteboard.1", "com.apple.coreservices.uauseractivitypasteboardclient.xpc",
                    "com.apple.coreservices.launchservicesd", "com.apple.coreservices.appleevents",
                    "com.apple.coreservices.appleevents.aeserver", "com.apple.coreservices.uiagent")
VERIFY_DENY_MACH_PREFIX = ("com.apple.lsd.", "com.apple.pasteboard.")   # lsd.open, lsd.mapdb, ...
VERIFY_DENY_OPS = ("lsopen", "appleevent-send", "job-creation")         # sandbox operations denied whole
VERIFY_DENY_EXEC = ("/usr/bin/open", "/usr/bin/osascript", "/usr/bin/osacompile", "/usr/bin/pbpaste",
                    "/usr/bin/pbcopy", "/usr/bin/lsappinfo", "/usr/bin/automator", "/usr/bin/shortcuts",
                    "/bin/launchctl")   # the tools of those routes; a copy still meets the denies above
# Fix round 1 of the final review (blocker 2): /private/var/folders is no
# longer writable. The owner's DARWIN_USER_TEMP_DIR holds node-compile-cache,
# which unsandboxed Node (corepack, pnpm) loads as code. Measured under a
# deny-by-default trial (live vitest, Playwright and pytest): with TMPDIR
# and HOME set to the env's own folders no runner writes there.
VERIFY_ALLOW_WRITE = ("/dev/null", "/dev/zero", "/dev/random", "/dev/urandom", "/dev/dtracehelper",
                      "/dev/tty", "/dev/fd")   # all other writes are denied (M24); no tty but the run's own
VERIFY_DENY_WRITE_TEMP = ("node-compile-cache",)   # under DARWIN_USER_TEMP_DIR: denied by name as well
# Fix round 2 of the final review (blocker 1, at the root): every daemon a
# run can reach by mach-lookup acts for it outside the sandbox (fix round 1
# closed LaunchServices and the pasteboard by name; cfprefsd still wrote and
# read the owner's preferences, hdiutil's disk image daemons mounted a run's
# image over a folder the profile denies). mach-lookup is now denied by
# default and allowed only for the services measured with
# `(allow mach-lookup (with report))` over the live pytest, vitest and
# Playwright end-to-end runs; VERIFY_DENY_MACH stays as a deny after them.
VERIFY_ALLOW_MACH = ("com.apple.logd", "com.apple.diagnosticd", "com.apple.system.notification_center",
                     "com.apple.system.opendirectoryd.libinfo", "com.apple.system.opendirectoryd.membership",
                     "com.apple.SystemConfiguration.DNSConfiguration", "com.apple.fonts", "com.apple.FSEvents")
VERIFY_ALLOW_MACH_PREFIX = ("org.chromium.Chromium.MachPortRendezvousServer.",)   # Chromium's own children
VERIFY_DENY_MACH += ("com.apple.cfprefsd.daemon", "com.apple.cfprefsd.agent",
                     "com.apple.DiskArbitration.diskarbitrationd", "com.apple.diskimagesiod",
                     "com.apple.diskimages.fsck", "com.apple.diskmanagementd", "com.apple.metadata.mds",
                     "com.apple.quicklook.ThumbnailsAgent", "com.apple.tccd", "com.apple.tccd.system")
VERIFY_DENY_EXEC += ("/usr/bin/hdiutil", "/usr/sbin/diskutil", "/sbin/mount", "/sbin/mount_hfs",
                     "/sbin/mount_apfs", "/usr/bin/defaults", "/usr/bin/qlmanage", "/usr/bin/mdfind")
# Fix round 2 of the final review: a run read another terminal's input
# (probe ttyread: an O_RDONLY open of /dev/ttys040 stole the typed line).
# The run has no terminal of its own (a new session, stdin from /dev/null).
VERIFY_DENY_DEV = r"^/dev/(ttys[0-9]|pty[a-zA-Z]|tty[p-wP-W][0-9a-fA-F]|cu\.|tty\.)"
# Fix round 2 of the final review (review r1, blocker): listeners. Measured
# on this Mac (tmp-final-net/bind2.py, bind3.py, inb3.py): SBPL's local
# filter takes only `*` or `localhost` as host, and `localhost` there matches
# every address of the Mac (a deny on `(local ip "localhost:*")` refuses a
# LAN bind too); no remote filter on network-inbound ever matches (a deny on
# `(remote ip "*:*")` lets a loopback client in); data sent on an accepted
# connection is not network-outbound; and `(deny network-bind ...)` alone
# misses `listen()` on an unbound socket, which binds every interface. So no
# rule keeps a listener on loopback. `(deny network-inbound (local ip "*:*"))`
# refuses every IP bind and listen (implicit ones included) and keeps
# outbound connects, UDP sends and unix sockets working; the runners below
# need no IP listener and get it. Playwright's `next dev` must listen: its
# residual is VERIFIER-SPEC risk R15 (the Node preload refuses a listener
# that is not on loopback; native code is not covered).
VERIFY_NO_LISTEN = ("pytest", "vitest")
# Targeted fix 2a (owner-approved, after review r3): Playwright's listeners.
# The approved form, binds on 127.0.0.1 and ::1 only, cannot be written in
# SBPL on this Mac (re-measured on macOS 27.2.1, tmp-targeted-net/): a local
# filter takes only `*` or `localhost` as host ("host must be * or
# localhost"), `localhost` there matches every address, and the kernel's
# own report names a bind `local:*:<port>` with no address. A local filter
# can tell IPv4 from IPv6, and `process-path` can tell programs apart (it
# matches the real path of the program's image). So Playwright's sandbox
# lets only Node listen (`next dev`, Turbopack and Playwright are Node;
# Chromium binds nothing, measured with `(allow network-inbound (with
# report))` over the live suite), and no program on IPv6 (`next dev` binds
# 127.0.0.1). Every other program of the run, one that outlives it
# included, gets EPERM for any bind or listen, unix sockets included.
# Residual (risk R15): code inside a Node process that the preload does not
# cover (a native addon, process.binding, a Node child started without
# NODE_OPTIONS) can still listen on an IPv4 address of the LAN or tailnet
# while the run runs.
VERIFY_LISTEN_V6 = '(deny network-inbound (local ip6 "*:*"))'
# Review r1, minor 16 a: the vitest runner and the type check need no
# ephemeral loopback port (only `next dev` does), so their sandbox lets
# through the env's two ports and port 9, as pytest's does.
VERIFY_EPHEMERAL_RUNNERS = ("playwright",)
# Review r1, minor 11 a: reads outside the home that name other sessions or
# the owner's caches. `/private/tmp/claude-<uid>` holds every Claude Code
# session's task outputs and scratchpads; DARWIN_USER_TEMP_DIR and
# DARWIN_USER_CACHE_DIR (the owner's T and C folders) hold node-compile-cache
# and app caches. The read allow list (the worktree, env, venv) comes after
# these denies, so a run under one of them still reads its own folders.
VERIFY_DENY_READ_TMP = "/private/tmp/claude-{uid}"
VERIFY_DENY_READ_DARWIN = ("DARWIN_USER_TEMP_DIR", "DARWIN_USER_CACHE_DIR")
# Review r2, major (owner data outside the home): reads were allowed by
# default outside the home, so a run read a second volume's projects (.env,
# .git/config), Homebrew's PostgreSQL data, the owner's /private/tmp work
# folders, /Users/Shared and the owner's /private/var/folders. Reads are now
# an allow list: `(deny file-read*)`, then the system roots below, then the
# data folders inside them are denied again, then the run's own folders
# (worktree, env, venv, VERIFY_ALLOW_READ) are allowed back, with metadata
# on their ancestors. Measured on this Mac with the live pytest, vitest and
# Playwright end-to-end runs under `log stream` (tmp-final-r3/).
# SBPL note, measured: a rule that names an operation (`file-read-data`,
# `file-read-metadata`) is decided before every `file-read*` rule, whatever
# their order; `(allow file-read-data (subpath "/Users"))` then
# `(deny file-read* (subpath HOME))` reads the home. So every read rule
# here is `file-read*`, and the only named one is the ancestors' metadata
# (literal paths).
# Review r2, major (a run's processes outlive it): a daemon that calls
# setsid, moves to / and drops its environment kept its sandbox (and, under
# Playwright, a LAN listener and the ephemeral loopback range) until reboot;
# verify_reap_strays matches only argv, cwd and environment. Every profile
# now carries mach-lookup names that tag its sandbox: VERIFY_MARK_ANY
# allowed and VERIFY_MARK_NONE denied in every verify sandbox, and
# VERIFY_MARK_RUN + a per-invocation nonce allowed only in that one. The
# "any" name carries a digest of VERIFY_PRIV, so the gc backstop of one
# install (or of a test with its own folders) never touches another's runs.
# sandbox_check(2) asks the kernel, for any pid, how its sandbox decides a
# lookup of those names (a path check is no use: it answers "denied" for a
# path that does not exist, even unsandboxed). After every invocation the
# helper stops and kills each process whose sandbox allows the run's own
# name (verify_reap_sandbox); a third-party sandbox that allows every
# lookup also allows VERIFY_MARK_NONE, and one that denies by default
# denies VERIFY_MARK_ANY, so neither matches. Measured on this Mac
# (tmp-final-r3/sbc2.py): 187 of the owner's 684 processes are sandboxed,
# none matched.
VERIFY_MARK_ANY = "com.factory.verify.any."   # + a digest of VERIFY_PRIV: one install's sandboxes
VERIFY_MARK_NONE = "com.factory.verify.none"
VERIFY_MARK_RUN = "com.factory.verify.run."
VERIFY_MARKS = "marks"            # VERIFY_PRIV/marks/<nonce>.mark (JSON; never *.json, which is a record)
# Targeted fix 2b (owner-approved, after review r3): a daemon that changes
# its pid by fork and exit every 0 to 5 ms outran the reap, whose pass
# checked a snapshot of every pid (17 ms) and ended at the first pass that
# found nothing new. A reap is now passes: each lists the pids again and
# again (0.2 ms a listing), checks every pid on the first listing and only
# the new ones after it, newest first, stops a match at once, and ends
# when VERIFY_REAP_QUIET s go by with no new match. Then what still
# matches is killed. The reap repeats passes until one finds no process in
# the sandbox, at most VERIFY_REAP_PASSES passes or VERIFY_REAP_WALL s.
VERIFY_REAP_PASSES = 10
VERIFY_REAP_WALL = 20.0           # s: one reap in total
VERIFY_REAP_QUIET = 0.3           # s: a pass ends after this long with no new match
# GOO-910 review (2), (3): what verify-run says when it removed nothing of
# what the run left, and why a tree it could not clear ends the env.
VERIFY_OUTPUT_LEFT = ("a process of this run outlived the helper's reap (sandbox reap limit, or "
                      "sandbox_check is not available), so nothing the run wrote was removed: read "
                      "nothing more in the worktrees")
VERIFY_NOT_CLEARED = "the run's output could not be removed from the worktree or the run folder"
# Targeted fix 1 (owner-approved, after review r3): /Library is no longer a
# system root. On this Mac it holds owner data (589 owner-owned files, among
# them an app's database with a user_tokens table, its logs, a game cache
# and a LaunchAgent). Measured (tmp-targeted-measure/m1: the live pytest,
# vitest and Playwright suite with `(allow file-read* (with report)
# (subpath "/Library"))` in place of the root, every read in the denial
# log): the runs read only the Command Line Tools (/usr/bin/python3 and
# xcrun), the logging preferences, and three system preference files (node,
# Chromium). Everything else under /Library is denied; metadata of
# /Library, /Library/Developer and /Library/Preferences is allowed (Python's
# realpath stats them).
VERIFY_READ_LIBRARY = ("/Library/Developer/CommandLineTools", "/Library/Preferences/Logging")
VERIFY_READ_LIBRARY_FILES = ("/Library/Preferences/.GlobalPreferences.plist",
                             "/Library/Preferences/com.apple.networkd.plist",
                             "/Library/Preferences/com.apple.HIToolbox.plist")
VERIFY_READ_LITERAL = ("/","/tmp", "/var", "/etc", "/private/var/db/xcode_select_link",
                       *VERIFY_READ_LIBRARY_FILES)   # "/": dyld aborts without it
VERIFY_READ_SYSTEM = ("/System", "/usr", "/bin", "/sbin", *VERIFY_READ_LIBRARY, "/opt/homebrew", "/private/etc",
                      "/dev", "/private/var/db/timezone", "/private/var/select")
VERIFY_DENY_READ_SYSTEM = ("/System/Volumes/Data", "/opt/homebrew/var", "/opt/homebrew/etc", "/usr/local/var",
                           "/usr/local/etc", "/Library/Logs")   # data inside the system roots; firmlinked
# paths (/Users, /private, /opt, /Volumes, ...) are judged by their own name,
# so /System/Volumes/Data only closes what has no other name (home, mnt, sw).
VERIFY_READ_SYSTEM_BACK = ("/opt/homebrew/etc/openssl@3", "/opt/homebrew/etc/openssl@4",
                           "/opt/homebrew/etc/ca-certificates")   # measured: Homebrew's node stops without openssl.cnf
VERIFY_READ_META = ("/System/Volumes/Data", "/private", "/private/var", "/private/var/db/.AppleSetupDone",
                    "/Library", "/Library/Developer", "/Library/Preferences")
# measured (live runs, fix round 3): Python and node stat the Data volume's
# root and /private/var; Chromium stats .AppleSetupDone about 1000 times a
# run. Metadata of these fixed names tells a test nothing of the owner's.
# Review r1, major (procargs): any process of the owner's uid can read the
# full argv and environment of every other one (sysctl KERN_PROCARGS2), and
# no sandbox rule stops it. The commands that start test or install code
# re-exec the helper first with these variables removed (verify_clean_env),
# so the helper's own process shows none of them; scrub_log and out_file
# replace their values in everything a run wrote.
VERIFY_SECRET_NAME = re.compile(r"TOKEN|SECRET|PASSW|CREDENTIAL|KEY|AUTH|COOKIE|PRIVATE|SIGNING|SESSION_ACCESS"
                                r"|WEBHOOK|DSN|CONNECTION_STRING|DATABASE_URL|_PAT$"
                                r"|(?:^|_)PASS(?:_|$)|(?:^|_)PWD(?:_|$)", re.I)   # review r2: DB_PASS, REDIS_PWD
VERIFY_SECRET_KEEP = re.compile(r"_(FILE|PATH|DIR|SOCK)$|^(?:OLD)?PWD$")   # a path, never the secret itself
VERIFY_SECRET_VALUE = re.compile(r"://[^/\s:@]*:[^/\s@]+@")   # a URL with a password (review r2: or no user)
# Review r2, minor: a test can read other processes' secrets (procargs,
# risk R16), which are not in the helper's environment, so the scrub also
# redacts by shape: known token prefixes, JWTs, private keys, a bearer
# token, a URL's password and `<secret-like name>=<value>`.
# GOO-910 (5): the JWT shape is VERIFY_SECRET_JWT, matched apart in linear
# time (shapes_sub); in this list it was the third, after the two sk- shapes.
VERIFY_SECRET_SHAPES = re.compile(
    r"\bsk-ant-[A-Za-z0-9_-]{8,}|\bsk-(?:proj-)?[A-Za-z0-9_-]{20,}"
    r"|\bgh[pousr]_[A-Za-z0-9]{30,}|\bgithub_pat_[A-Za-z0-9_]{30,}|\b(?:AKIA|ASIA)[0-9A-Z]{16}\b"
    r"|\blin_(?:api|oauth)_[A-Za-z0-9]{20,}|\bxox[abposr]-[A-Za-z0-9-]{10,}|\bAIza[0-9A-Za-z_-]{35}"
    r"|-----BEGIN [A-Z ]*PRIVATE KEY-----.*?(?:-----END [A-Z ]*PRIVATE KEY-----|$)"
    r"|(?<=Bearer )[A-Za-z0-9._~+/-]{16,}=*", re.S)
VERIFY_SECRET_JWT = re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}")
VERIFY_SECRET_JWT_START = re.compile(r"\beyJ")
VERIFY_SECRET_JWT_RUN = re.compile(r"[A-Za-z0-9_-]*")
VERIFY_SECRET_ASSIGN = re.compile(
    r"(?i)((?:TOKEN|SECRET|PASSW(?:OR)?D|PASS|PWD|API_?KEY|ACCESS_?KEY|PRIVATE_?KEY|CREDENTIAL)"
    r"[\w.-]{0,64}[\"']?\s*(?:=|:(?!:))\s*[\"']?)([^\s\"'&,;]{8,})")   # `::` (a test id) is no assignment
# GOO-908: the match starts at the keyword (the name's part before it stays
# as it is) and the part after it is bounded; with both parts unbounded, a
# long run such as `a-a-a-...` (a test id, a log line) took time that grows
# with its square.
VERIFY_SECRET_URL = re.compile(r"(://[^/\s:@]*:)([^/\s@]+)(@)")
VERIFY_CLEAN_CMDS = ("verify-env", "verify-prep", "verify-run", "verify-confirm")
VERIFY_COMMITTED_FLIP = False   # D3: report a committed test's flip; gate on it later
VERIFY_MUTANT_GATE = True       # D11, on since GOO-863: a PASS needs a killed mutant when one exists
VERIFY_BYDESIGN_ATTEMPT = True  # D12: one agent attempt on a job not reproducible by design
# Limits (section 4.7).
VERIFY_CALL_MAX = 540           # s: one verify-run call in total, waiting for verify-prep included
VERIFY_TIMEOUT = {"pytest": 120, "vitest": 120, "playwright": 240}   # s per invocation
VERIFY_CHECK_TIMEOUT = 90       # s: the import check or the type check
VERIFY_ATTEMPT_WALL = 1200      # s: from verify-env to the end of the agent's last run
VERIFY_CALLS_MAX = 12           # verify-run calls per attempt, refused and malformed ones included
VERIFY_RUNS_MAX = 8             # phases actually run per attempt
VERIFY_REPEAT = 2               # counted results per side per phase
VERIFY_REVISIONS = 1            # changes to the reproduction after the head was shown
VERIFY_PREP_TIMEOUT = {"install": 600, "venv": 1800}   # s per side, in verify-prep or verify-confirm
VERIFY_CONFIRM_WALL = 1500      # s: one verify-confirm in total; the controls are dropped first
VERIFY_LOCK_WAIT = 120          # s: verify-confirm waits this long for a running verify-run to end
VERIFY_WT_RESERVE = 60          # s: a verify-run adds the head worktree only with this much call time left
VERIFY_WT_ADD_TIMEOUT = 300     # s: one `git worktree add` in verify-env or verify-confirm
VERIFY_STALE_MARGIN = 600       # s: gc tears down a parked job's env this long after its walls
VERIFY_ATTEMPTS = 2             # agent attempts per round and head
VERIFY_MUTANTS = 3              # mutants per confirmation
# Build step 5: the controls of 8.4 and the similarity line of 4.6.
VERIFY_CONTROL_RESERVE = 30     # s: kept back at the confirm wall for the screenshots and versions
VERIFY_CONTROL_SLACK = 15       # s: one control invocation's clean checks, on top of VERIFY_TIMEOUT
VERIFY_SIMILAR = 0.80           # the similarity the review file names (4.6)
VERIFY_SIMILAR_MAX = 256 * 1024  # bytes: a test file of the change larger than this is not compared
VERIFY_REPRO_MAX = {"file": 64 * 1024, "total": 120 * 1024}   # bytes: the reproduction
VERIFY_MIN_FREE_GB = 8          # free disk needed to start
VERIFY_LOG_MAX = 2 * 1024 * 1024   # bytes per log file; the middle is cut
# Fix round 2 of step 4: caps on what a sandboxed run wrote and the helper
# reads outside the sandbox. A report, net or health file over its cap makes
# the invocation invalid; a shot over its cap, or past the count, is skipped.
VERIFY_OUT_MAX = 32 * 1024 * 1024    # bytes: report.json, net.jsonl, health.jsonl, .partial
VERIFY_SHOT_MAX = 8 * 1024 * 1024    # bytes per screenshot
# GOO-1076 (owner, 2026-12-18): a Playwright run's screenshots, health.jsonl
# and net.jsonl are written where the test can write them, so they are
# advisory: they can move a result toward INCONCLUSIVE, never to PASS. A
# Playwright flip ends INCONCLUSIVE untrusted-evidence until helper-owned
# collectors exist; then this turns True.
VERIFY_PW_EVIDENCE_TRUSTED = False
VERIFY_SHOTS_MAX = 20                # screenshots per invocation
VERIFY_SHOT_PIXELS = 16_000_000      # Pillow's bomb limit for the comparison (an error at twice this)
PNG_MAGIC = b"\x89PNG\r\n\x1a\n"


# ------------------------------------------------- verify plan and pin --
# spec.md's `## Verification` section says whether and how the change is
# proved (VERIFIER-SPEC.md sections 3 and 6.4). `F decisions` pins the parsed
# plan in the shared state; every later step reads the pin, never spec.md.

def verify_mode_read() -> tuple[tuple[str, str | None], str | None]:
    """(verify_mode's answer, None), or (("off", None), why the file is
    unusable). GOO-863 (4): an absent file is off; a file that cannot be
    read or holds anything but `off`, `shadow` or `gate YYYY-MM-DD` was
    read as off too, so a typo switched the gate off without a word."""
    if not feature("verify"):
        return ("off", None), None
    try:
        text = VERIFY_MODE_FILE.read_text()
    except FileNotFoundError:
        return ("off", None), None
    except (OSError, ValueError) as e:
        return ("off", None), f"{VERIFY_MODE_FILE} cannot be read ({getattr(e, 'strerror', None) or e})"
    words = text.split()
    if words in (["off"], ["shadow"]):
        return (words[0], None), None
    if len(words) == 2 and words[0] == "gate" and valid_date(words[1]):
        return ("gate", words[1]), None
    return ("off", None), f"{VERIFY_MODE_FILE} is malformed: {text.strip()[:60]!r}"


def verify_mode() -> tuple[str, str | None]:
    """This Mac's verify mode and gate date: ("off", None), ("shadow", None)
    or ("gate", "YYYY-MM-DD"). An absent file is off, and so is a repo whose
    profile leaves the verify feature off (its runners know the NOUS layout
    only). A file that cannot be read or is malformed stops the command
    (exit 2, GOO-863 (4)); the owner writes it again with `F verify-mode`."""
    mode, problem = verify_mode_read()
    if problem:
        die(f"{problem}; the owner sets the verify mode again: "
            "F verify-mode off | shadow | gate --since YYYY-MM-DD", 2)
    return mode


def valid_date(text: str) -> bool:
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", text or ""):
        return False
    try:
        dt.date.fromisoformat(text)
    except ValueError:
        return False
    return True


def subsection(text: str, title: str) -> str | None:
    """Body of a `### <title>` subsection, or None when it is absent."""
    m = re.search(rf"(?ms)^###[ \t]+{re.escape(title)}[ \t]*\n(.*?)(?=^###?[ \t]|\Z)", text)
    return m.group(1).strip() if m else None


VERIFY_FIELD = re.compile(r"(?im)^[ \t]*(?:-[ \t]+)?(Kind|Reproducible|Proof|Surface)[ \t]*:[ \t]*(.*?)[ \t]*$")
VERIFY_404 = re.compile(r"\s*\(404 on the base\)\s*$", re.I)


def verify_plan_text(text: str) -> dict:
    """Parse the `## Verification` section of a spec.md text. Returns
    {kind, reproducible, reason, proof, surface, surface_404, spec_sha,
    problems}; spec_sha is the SHA-256 of the section body (None when the
    section is missing). Every value is lower case except `surface`."""
    body = section(text.replace("\r\n", "\n"), "Verification")
    plan = {"kind": None, "reproducible": None, "reason": None, "proof": None,
            "surface": None, "surface_404": False, "spec_sha": None, "problems": []}
    if body is None:
        plan["problems"].append("the '## Verification' section is missing")
        return plan
    plan["spec_sha"] = hashlib.sha256(body.encode()).hexdigest()
    # The fields are the lines before the first ### subsection.
    head_part = re.split(r"(?m)^###[ \t]", body, maxsplit=1)[0]
    fields: dict[str, str] = {}
    for m in VERIFY_FIELD.finditer(re.sub(r"\*\*|`", "", head_part)):
        fields.setdefault(m.group(1).lower(), m.group(2).strip())
    probs = plan["problems"]
    kind = fields.get("kind", "").lower()
    plan["kind"] = kind or None
    proof = fields.get("proof", "").lower()
    plan["proof"] = proof or None
    surface = fields.get("surface", "")
    plan["surface_404"] = bool(VERIFY_404.search(surface))
    plan["surface"] = VERIFY_404.sub("", surface).strip()[:300] or None
    rep = fields.get("reproducible", "")
    m = re.fullmatch(r"(?i)(yes|no)\b\s*(?:\(\s*([^()]*?)\s*\))?", rep)
    if m:
        plan["reproducible"] = m.group(1).lower()
        plan["reason"] = (m.group(2) or "").lower() or None
    why_not = subsection(body, "Why not")
    if kind not in VERIFY_KINDS:
        probs.append(f"Kind must be one of {', '.join(VERIFY_KINDS)}, got {kind or 'nothing'!r}")
    elif kind == "none":
        if not why_not:
            probs.append("Kind: none needs a '### Why not' subsection")
    elif not m:
        probs.append(f"Reproducible must be 'yes' or 'no (<reason>)', got {rep or 'nothing'!r}")
    elif plan["reproducible"] == "yes":
        if proof not in VERIFY_PROOFS[:3]:
            probs.append(f"Reproducible: yes needs Proof: {', '.join(VERIFY_PROOFS[:3])}, "
                         f"got {proof or 'nothing'!r}")
        if not plan["surface"]:
            probs.append("Reproducible: yes needs a Surface")
        for sub in ("On the base code", "With the change"):
            if not subsection(body, sub):
                probs.append(f"Reproducible: yes needs a non-empty '### {sub}' subsection")
    else:
        if plan["reason"] not in VERIFY_NOREPRO:
            probs.append(f"Reproducible: no needs a reason from {', '.join(VERIFY_NOREPRO)}, "
                         f"got {plan['reason'] or 'none'!r}")
        if not why_not:
            probs.append("Reproducible: no needs a '### Why not' subsection")
    if proof and proof not in VERIFY_PROOFS and plan["reproducible"] != "yes":
        # (with Reproducible: yes the check above already named the proof)
        probs.append(f"Proof must be one of {', '.join(VERIFY_PROOFS)}, got {proof!r}")
    return plan


def verify_plan(job: str) -> dict:
    """The plan in the job's spec.md (verify_plan_text), or a plan whose
    problem says spec.md is missing."""
    spec = JOBS / job / "spec.md"
    try:
        text = spec.read_text(errors="replace")
    except OSError:
        return {**verify_plan_text(""), "problems": ["spec.md missing"]}
    return verify_plan_text(text)


def verify_pin_changed(d: dict) -> str | None:
    """Why the job's pinned plan no longer matches spec.md, or None. A
    pinned plan never changes; only `F reopen --to spec` re-pins."""
    pin = d.get("verify_pin")
    if not pin:
        return None
    if verify_plan(d["id"])["spec_sha"] != pin.get("spec_sha"):
        return "spec.md Verification changed since it was pinned; only F reopen --to spec re-pins"
    return None


def verify_recorded(d: dict) -> bool:
    """A round of this job already recorded the verify lens."""
    return any(VERIFY_LENS in (lenses or []) for lenses in (d.get("lenses_round") or {}).values())


def verify_needed(d: dict, files: list[str] | None = None) -> bool:
    """Must this job's rounds run the verify lens? True in gate mode for a job
    whose pinned kind is bug or behaviour and that was created on or after the
    gate date, and always once a round of the job recorded the lens. `files`
    (the changed files) does not change the answer: a job that is not
    reproducible by design still records the lens (verify_by_design).
    Never for a repo whose profile leaves the verify feature off: its runners
    know the NOUS layout only."""
    if not feature("verify"):
        return False
    if verify_recorded(d):
        return True
    mode, since = verify_mode()
    pin = d.get("verify_pin") or {}
    if mode != "gate" or pin.get("kind") not in ("bug", "behaviour"):
        return False
    return str(d.get("created") or "")[:10] >= str(since)


def verify_gated(d: dict) -> bool:
    """This Mac is in gate mode and the job was created on or after the gate
    date. Jobs created before it, and every job on a Mac in mode off or
    shadow, are judged as before the verifier (section 8.3). Off for a repo
    whose profile leaves the verify feature off."""
    if not feature("verify"):
        return False
    mode, since = verify_mode()
    return mode == "gate" and str(d.get("created") or "")[:10] >= str(since)


def verify_entry(d: dict, rnd) -> dict:
    """The helper-kept verify result of a round (verify_runs.<round>), or {}.
    Only `verify-collect` and `verify-env` write it; a local file never
    stands in for it (section 6.5)."""
    e = (d.get("verify_runs") or {}).get(str(rnd))
    return e if isinstance(e, dict) else {}


def verify_head_ok(e: dict, h: str) -> bool:
    """The verify result counts on head h: a PASS that flipped, or an
    INCONCLUSIVE that is not reproducible by design (section 6.6)."""
    return e.get("head") == h and (
        (e.get("verdict") == "PASS" and e.get("flip") is True)
        or (e.get("verdict") == "INCONCLUSIVE" and e.get("mode") == "by-design"))


def verify_evidence_problem(job: dict, rnd: str, v: dict, h: str) -> str | None:
    """Why the verify lens gives no evidence on PR head h, or None. `v` is
    the published verdict row of review-verify.md; the helper-kept entry
    must agree with it (section 6.6). Shared state only: both Macs answer
    the same."""
    e = verify_entry(job, rnd)
    if v.get("head") == h and e.get("head") == h:
        if v.get("verdict") == "PASS" and verify_head_ok(e, h) and e.get("verdict") == "PASS":
            if VERIFY_DIFF_FLAG in (e.get("flags") or []) and job.get("verify_ok") != f"waived:{h}":
                # Spec 1.4 (R3-1): a flagged PASS needs a human look.
                return (f"verify PASS on PR head {h[:9]} has FLAG: {VERIFY_DIFF_FLAG} (the "
                        f"verifier read a broken requirement in the diff); the owner reads "
                        f"review-verify.md and waives it (F set {job['id']} verify_ok=waived)")
            return None
        if v.get("verdict") == "INCONCLUSIVE" and verify_head_ok(e, h) \
                and e.get("verdict") == "INCONCLUSIVE":
            if job.get("verify_ok") == f"waived:{h}":
                return None
            return (f"verification is INCONCLUSIVE by design on PR head {h[:9]}; the owner "
                    f"waives it (F set {job['id']} verify_ok=waived)")
    return f"verify review does not PASS on PR head {h[:9]}"


def verify_pr_line(base: str = "", head: str = "", runner: str | None = None, tests: int = 0,
                   reason: str | None = None) -> str:
    """The one line the helper writes for the PR body (section 7): a PASS, or
    a by-design result that waits for the owner's waiver. It holds no path,
    no model name and no session link, so it passes `scan`."""
    if reason:
        return f"Verification: not reproduced ({reason}); waits for the owner's waiver."
    return (f"Verification: reproduced on base {base[:9]}, fixed on {head[:9]} ({runner}, "
            f"{tests} test(s), {VERIFY_REPEAT} runs per side).")


def verify_pr_line_problems(d: dict, text: str) -> list[str]:
    """When the round recorded the verify lens, pr-body.md must hold the
    helper's verification line (verify_runs.<round>.pr_line) as a line of
    its own, exactly (sections 6.6 and 7)."""
    rnd = str(d.get("round"))
    if VERIFY_LENS not in ((d.get("lenses_round") or {}).get(rnd) or []):
        return []
    line = verify_entry(d, rnd).get("pr_line")
    if not line:
        return [f"round {rnd} recorded the verify lens but has no verification line: "
                f"run F verify-collect, and push only a head whose verify result counts"]
    if line not in (x.strip() for x in text.splitlines()):
        return [f"pr-body.md lacks the line: {line}"]
    return []


def verify_dispute(job: str, rnd: str) -> str | None:
    """`VERIFY-PLAN: DISPUTED <one line>` from line 4 of the round's
    review-code.md, or None (section 6.5).

    Fix round 1 of the final review (minor): fails closed. Markdown marks
    (`*`, `_`, backticks) and case are ignored, and a VERIFY-PLAN line in
    the header that is not `VERIFY-PLAN: OK` reads as disputed, its text
    the reason; a notice on stderr names a line that needed this. A file
    with no VERIFY-PLAN line at all reads as OK, with a notice."""
    f = JOBS / job / f"round-{rnd}" / "review-code.md"
    try:
        lines = f.read_text(errors="replace").splitlines()
    except OSError:
        return None
    head_lines = []
    for x in lines[:12]:
        if x.lstrip().startswith("#"):
            break   # the header ends at the first heading (## Findings)
        head_lines.append(x)
    plan = [(i, re.sub(r"[*_`]", "", x).strip()) for i, x in enumerate(head_lines)]
    plan = [(i, x) for i, x in plan if re.match(r"(?i)verify[- ]?plan\b", x)]
    if not plan:
        print(f"factory: round-{rnd}/review-code.md has no `VERIFY-PLAN:` line 4; read as OK",
              file=sys.stderr)
        return None
    i, line = plan[0]
    exact = i == 3 and line == lines[3].strip()
    if re.fullmatch(r"(?i)verify[- ]?plan\s*:?\s*ok\.?", line):
        if not exact:
            print(f"factory: round-{rnd}/review-code.md: read `{lines[i].strip()[:120]}` as "
                  f"VERIFY-PLAN: OK", file=sys.stderr)
        return None
    m = re.fullmatch(r"(?i)verify[- ]?plan\s*:?\s*disputed\b\s*[:-]?\s*(.*)", line)
    plain = re.fullmatch(r"VERIFY-PLAN:\s*DISPUTED\b\s*(.*)", lines[i].strip())
    if plain:
        return (plain.group(1).strip() or "-")[:300]   # the template's form: no notice
    why = (m.group(1).strip() or "-") if m else f"malformed VERIFY-PLAN line: {line}"
    print(f"factory: round-{rnd}/review-code.md: read `{lines[i].strip()[:120]}` as "
          f"VERIFY-PLAN: DISPUTED (only `VERIFY-PLAN: OK` is not a dispute)", file=sys.stderr)
    return why[:300]


def record_plan_dispute(job: str, rnd: str, text: str) -> None:
    """Shadow mode: keep a disputed plan in verify_shadow.<round>.plan_disputed.
    Best effort: a failed write (lease, Linear, a concurrent write) is named
    on stderr and changes nothing else, so shadow mode never stops a job."""
    try:
        dd = load(job)
        e = dd.setdefault("verify_shadow", {}).setdefault(str(rnd), {})
        if not isinstance(e, dict) or e.get("plan_disputed") == text:
            return
        if dd.get("phase") in ACTIVE:
            take_lease(dd)
        e["plan_disputed"] = text
        save(dd)
    except SystemExit:
        print("factory: the disputed verification plan was not recorded in verify_shadow "
              "(shadow mode; nothing else changes)", file=sys.stderr)


def shell_only_change(files: list[str]) -> bool:
    """The behaviour lives entirely in shell. A pytest wrapper is not a
    Python surface the restricted verifier can drive without subprocesses."""
    scripts = {p for p in files if p.endswith((".sh", ".bash"))}
    return bool(scripts) and all(
        p in scripts or p.endswith((".md", ".mdx", ".rst"))
        or re.fullmatch(r"backend/tests/unit/ci/test_[\w.-]+\.py", p)
        for p in files)


def verify_by_design(d: dict, files: list[str]) -> str | None:
    """Why the job counts as not reproducible by design, or None. The pin's
    `Reproducible: no (<reason>)` counts, except `no-runner` for backend or
    frontend changes. A CI test wrapping a shell-only change does not give
    the verifier a Python surface it can drive. The owner's
    `verify_reproducible=no` counts for the spec it was given for."""
    pin = d.get("verify_pin") or {}
    reason = pin.get("reason")
    if pin.get("reproducible") == "no" and reason in VERIFY_NOREPRO:
        if reason == "no-runner" and pin.get("proof") == "pytest" and shell_only_change(files):
            return reason
        if not (reason == "no-runner"
                and any(f.startswith(("backend/", "frontend/")) for f in files)):
            return reason
    if pin.get("spec_sha") and d.get("verify_reproducible") == f"no:{pin['spec_sha']}":
        return "owner"
    return None


VERIFY_DOC_SUFFIX = (".md", ".mdx", ".txt", ".rst")


def verify_none_problem(d: dict, files: list[str]) -> str | None:
    """GOO-863 (4): why a job pinned `Kind: none` may not go on, or None.
    Kind none skipped the verify lens whatever the change touched. In gate
    mode (a job created on or after the gate date), a change to backend/ or
    frontend/ source (not a test, fixture, instruction or text file) under
    Kind none needs the owner's `verify_none_ok=yes` for the pinned spec."""
    pin = d.get("verify_pin") or {}
    if pin.get("kind") != "none" or not verify_gated(d):
        return None
    if pin.get("spec_sha") and d.get("verify_none_ok") == f"yes:{pin['spec_sha']}":
        return None
    src = [f for f in files if f.startswith(("backend/", "frontend/")) and not TEST_FILE.search(f)
           and not VERIFY_TEST_INFRA.search(f) and not VERIFY_INSTRUCTION_FILES.search(f)
           and not f.lower().endswith(VERIFY_DOC_SUFFIX)]
    if not src:
        return None
    return (f"Kind: none, but the change touches {src[0]}"
            + (f" and {len(src) - 1} more source file(s)" if len(src) > 1 else "")
            + f": the owner accepts it (F set {d.get('id')} verify_none_ok=yes) or reopens the spec")


def verify_label_problem(d: dict, plan: dict) -> str | None:
    """A spec whose issue carries the Linear label `Bug` must say Kind: bug.
    One GraphQL query, made only when the kind is not bug. Exit 4 when
    Linear fails."""
    if plan.get("kind") == "bug" or not d.get("linear"):
        return None
    try:
        labels = STORE.issue_labels(d["linear"])
    except StoreError as e:
        store_fail(e)
    if any(str(x).strip().lower() == "bug" for x in labels):
        return "issue is labelled Bug: Kind must be bug"
    return None


# An acceptance criterion that only the pull request, the merge or CI on the
# PR can show (gap G1: GOO-810, GOO-617). The PR opens only after APPROVE, so
# such a criterion is NOT RUN at approval and fails the job. A PR number as
# context ("draft PR #2391", "after merge of #2382") is not one; neither is a
# generic PR in code under test ("rejects an empty PR body", "skips a draft
# PR", "exits 1 when the PR body has no Fixes line"), a negation whose object
# is the PR ("no criterion depends on the draft PR") or a criterion that
# checks build.md's `## PR body evidence` copy of the PR body text.
# PR_TEXT: the PR's text; PR_ON: something on the PR; PR_EVENT: CI on the PR,
# or the merge. PR_TEXT and PR_ON skip an item that names build.md or the
# evidence section ("... the text that appears on the PR").
_PR_NUM = r"(?!\s*(?:of\s+|in\s+)?(?:#|PR\s*#?\d|\d))"
_PR_GENERIC = (r"(?<!\ba )(?<!\ban )(?<!\bany )(?<!\bempty )(?<!\bevery )(?<!\beach )"
               r"(?<!\bwhen the )(?<!\bif the )")
_PR_ANY = r"(?:PR|pull[ -]request)"
_PR_NOT_EVENT = r"(?!\s+(?:events?|triggers?)\b)"
PR_TEXT = re.compile(
    r"(?i)" + _PR_GENERIC + r"(?:\bPR[ -]body\b(?![ -](?:evidence|template)\b)|\bdraft\s+" + _PR_ANY + r"\b"
    r"|\b(?:pull[ -]request\s+(?:body|description|title)|PR\s+(?:description|title))\b(?!\s+template\b)"
    r"|\bbody\s+of\s+the\s+(?:draft\s+)?" + _PR_ANY + r"\b)" + _PR_NUM)
PR_ON = re.compile(
    r"(?i)\bon\s+the\s+(?:draft\s+)?" + _PR_ANY + r"(?:'s)?(?![\w-])" + _PR_NOT_EVENT + _PR_NUM)
PR_EVENT = re.compile(
    r"(?i)(?:\bCI\s+(?:runs?\s+)?(?:on|for|of)\s+(?:the\s+)?(?:draft\s+)?" + _PR_ANY + r"\b"
    r"|\b(?:CI|checks?(?!\s+(?:that|whether|if)\b|\s+for\s+(?:the|this|a|an)\s+(?:draft\s+)?" + _PR_ANY + r"'s\b)|actions|pipelines?|workflows?|previews?"
    r"|deploy(?:ment)?s?)\b[^.;:]{0,40}?"
    r"\b(?:passe?s?|green|runs?|succeeds?|fails?|for)\s+(?:(?:on|for|of)\s+)?(?:(?:the|this)\s+)?(?:draft\s+)?"
    + _PR_ANY + r"\b(?![ -](?:body|description|title|template|number|labels?|head|base|author|branch|commit)\b)"
    + _PR_NOT_EVENT +
    r"|\bpreviews?\s+of\s+(?:the|this)\s+(?:draft\s+)?" + _PR_ANY + r"\b(?![ -](?:body|description|title|template)\b)"
    r"|\b" + _PR_ANY + r"'?s\s+(?:own\s+)?(?:CI|checks?)\b"
    r"|\bgh\s+pr\s+(?:checks|view)\b"
    r"|\bafter\s+(?:the\s+)?(?:PR\s+|branch\s+)?(?:is\s+)?merged?\b(?!-)"
    r"(?!\s+(?:conflicts?|commits?|base|driver|queue|steps?|groups?|tool|strategy|sort)\b)"
    r"|\bafter\s+merging\s+(?:the|this)\s+(?:PR|pull[ -]request|branch|change)\b(?![\s-]+fixtures?\b)"
    r"|\b(?:when|after|once)\s+(?:this\s+PR|the\s+PR|it)\s+merges\b|\bpost-merge\b(?!\s+hooks?\b)"
    r"|\b(?:once|when|after)\s+(?:(?:the|this)\s+(?:draft\s+)?" + _PR_ANY + r"|it)\s+lands\b"
    r"|\A(?:\d+[.)]\s+|[-*+]\s+)?(?:once\s+|when\s+)?merged\s+(?:in)?to\s+`?(?:develop|main|master|the\s+base)\b"
    r"|\b(?:once|when)\s+(?:it\s+is\s+|it's\s+|the\s+PR\s+is\s+)?merged\b)" + _PR_NUM)
PR_BOUND_EXEMPT = re.compile(r"(?i)\bbuild\.md\b|\bPR body evidence\b")
# The negation must take the PR (or the merge) as its object: "It does not
# need the network, and the PR body lists the command" is still PR-bound.
PR_BOUND_NEGATED = re.compile(
    r"(?i)\b(?:no|not|never|none)\b[^.;]*\b(?:depends?|needs?|requires?|relies?)\s+(?:on\s+)?"
    r"(?:(?:the|a|an|any)\s+)?(?:draft\s+)?(?:PR|pull[ -]request|merge)\b")


def criterion_items(body: str) -> list[str]:
    """The items of a criteria section, one string each: a wrapped item's
    continuation lines joined to it, fenced code left out."""
    items: list[str] = []
    fence = False
    for line in body.splitlines():
        if line.lstrip().startswith(("```", "~~~")):
            fence = not fence
            continue
        if fence:
            continue
        if re.match(r"\s*(?:\d+[.)]|[-*+])\s+", line) or not items or not line.strip():
            items.append(line.strip())
        else:
            items[-1] = (items[-1] + " " + line.strip()).strip()
    return [i for i in items if i]


def pr_bound_criteria(spec_text: str) -> list[str]:
    """The items of spec.md's Acceptance criteria that need the pull request,
    the merge or CI on the PR, each as `match in: text`."""
    body = section(spec_text, "Acceptance criteria") or ""
    out = []
    for item in criterion_items(body):
        if PR_BOUND_NEGATED.search(item):
            continue
        m = PR_EVENT.search(item) or (None if PR_BOUND_EXEMPT.search(item)
                                      else PR_ON.search(item) or PR_TEXT.search(item))
        if m:
            out.append(f"`{m.group(0)}` in: {item[:160]}")
    return out


DECISION_BLOCK = re.compile(r"(?m)^(?=(?:\d+[.)]|[-*+])[ \t])")


def provisional_items(body: str, rules: list[str]) -> list[str]:
    """The decision blocks of a "Decisions needed" section the factory may
    build on their recommended option without waiting for the owner, or []:
    every cited rule is in PROVISIONAL_RULES (no S rule, no other P rule),
    the section is a list, and each top-level item (with its indented
    options) cites a rule of its own, only PROVISIONAL_RULES, and marks
    exactly one option recommended. No S rule may appear anywhere in it."""
    if not rules or any(r not in PROVISIONAL_RULES for r in rules):
        return []
    flat = body.replace("*", "")
    if SENSITIVE_MARK.search(flat) or any(
            (m.group(1) + m.group(2)).upper() not in PROVISIONAL_RULES
            for m in ANY_RULE.finditer(flat)):
        return []  # an S rule, the word, or another rule in any spelling: ask
    for line in body.strip().splitlines():
        if not line.strip() or DECISION_BLOCK.match(line):
            continue
        indent = len(line) - len(line.lstrip(" \t"))
        if indent < 2 or (indent < 4 and re.match(r"\s*\d+[.)][ \t]", line)):
            return []  # prose, a heading or another item outside the list's items: ask
    blocks = [b.strip() for b in DECISION_BLOCK.split(body.strip()) if b.strip()]
    if not blocks or not all(DECISION_BLOCK.match(b + "\n") for b in blocks):
        return []  # prose before the first item, or no list at all: ask
    for b in blocks:
        own = cited_rules(b)
        if not own or any(r not in PROVISIONAL_RULES for r in own):
            return []  # an item with no rule, or another rule: ask
        marks = list(RECOMMENDED.finditer(CODE_SPAN.sub("", b).replace("*", "")))
        if len(marks) != 1 or (marks[0].group("rest") is not None
                               and RECOMMENDED_UNSURE.search(marks[0].group("rest"))):
            return []  # no recommended option, more than one, or an unsure one: ask
    return blocks


def record_provisional(job: str, items: list[str] | None, body: str, rules: list[str]):
    """Keep the job's `provisional` record and provisional.md in step with the
    spec: written when F decisions builds on the recommended options, cleared
    when a later spec asks the owner or needs nothing. Returns the file."""
    path = JOBS / job / "provisional.md"
    if not items:
        # The file and the record are written together: without the file
        # there is nothing to clear, and no Linear read is needed.
        if path.exists():
            d = load(job)
            if d.get("phase") in ACTIVE:
                take_lease(d)
            d.pop("provisional", None)
            save(d)
            path.unlink(missing_ok=True)
        return path
    d = load(job)
    path.write_text(
        "# Provisional decisions\n\n"
        f"The spec asked the owner these questions (rules {', '.join(rules)}). By the "
        "owner's standing rule (policy.md, \"Rules the owner delegated\") the factory built "
        "the recommended option of each without waiting. These are not owner decisions: "
        "the approver asks them on a [needs decision] draft PR.\n\n"
        "## Decisions needed (spec.md, verbatim)\n\n" + body.strip() + "\n")
    take_lease(d)
    sha, old = file_sha(JOBS / job / "spec.md"), d.get("provisional") or {}
    # A resume that runs F decisions on the same spec keeps the record (and
    # the time the owner was asked); a new spec starts a new one.
    keep = {k: old[k] for k in ("at", "asked") if k in old} if old.get("spec_sha") == sha else {}
    d["provisional"] = {"rules": rules, "count": len(items), "spec_sha": sha, "at": stamp(), **keep}
    save(d)
    return path


def cmd_decisions(job: str) -> None:
    """Gate between spec and build: owner decisions the spec says it needs.
    With the verify mode on (shadow or gate) it also reads the Verification
    plan, and pins it when nothing is left to decide (exit 0)."""
    spec = JOBS / job / "spec.md"
    if not spec.exists():
        print(json.dumps({"error": "spec.md missing"}))
        sys.exit(2)
    body = section(spec.read_text(), "Decisions needed")
    if not body:
        print(json.dumps({"error": "spec.md needs a '## Decisions needed' section; "
                                   "write 'None.' when there are none"}))
        sys.exit(2)
    bound = pr_bound_criteria(spec.read_text())
    if bound:
        print(json.dumps({"error": "spec.md Acceptance criteria: a criterion needs the pull "
                                   "request, the merge or CI on the PR, none of which exist "
                                   "before APPROVE (the draft PR opens after it). Check it "
                                   "in the build instead (a test, a command, a file); text "
                                   "the PR body must carry goes in build.md "
                                   "`## PR body evidence`. " + "; ".join(bound)}))
        sys.exit(2)
    rules = cited_rules(body)
    prov = provisional_items(body, rules)
    # provisional.md and the record are written together, so without the
    # file there is no record to protect and Linear is not read (mode off
    # reads nothing). Deleting the file clears nothing: record_provisional
    # clears only with it, and the APPROVE gate reads the record.
    d0 = load(job) if (JOBS / job / "provisional.md").exists() else {}
    p0 = d0.get("provisional")
    if p0 and d0.get("phase") != "spec" and p0.get("spec_sha") != file_sha(spec):
        # Fable re-review 2026-11-29: a spec edited after the build started must
        # not clear (or rewrite) the provisional record the APPROVE gate reads.
        print(json.dumps({"error": f"job is {d0.get('phase')}: spec.md changed after F decisions "
                                   "built on provisional decisions. Only `F reopen --to spec` "
                                   "changes the decisions after the spec stage."}))
        sys.exit(2)
    mode = verify_mode()[0]
    extra: dict = {}
    if mode != "off":
        d = load(job)
        plan = verify_plan(job)
        probs = list(plan["problems"])
        changed = verify_pin_changed(d)
        # Fix round 1 of the final review (minor): while the job is still in
        # its spec stage (a resume re-ran the spec writer), a changed and
        # well-formed section is pinned again, not refused.
        if changed and not (d.get("phase") == "spec" and not probs):
            probs.append(changed)
        if not probs:
            label = verify_label_problem(d, plan)
            if label:
                probs.append(label)
        if probs and mode == "gate":
            print(json.dumps({"error": "spec.md Verification: " + "; ".join(probs)}))
            sys.exit(2)
        if probs:
            extra["verify_problems"] = probs
            record_plan_problems(job, probs, plan.get("spec_sha"))   # shadow: printed and recorded (3.2)
        elif no_decisions(body) or prov:
            extra["verify_pin"] = verify_pin(d, plan)
    if no_decisions(body):
        record_provisional(job, None, body, rules)
        print(json.dumps({"needed": [], **extra}))
        sys.exit(0)
    items = [m.group(1).strip() for m in re.finditer(r"(?m)^(?:\d+\.|[-*])[ \t]+(.+)$", body)]
    if prov:
        # Owner-delegated (PROVISIONAL_RULES): build the recommended option now;
        # the approver asks on a [needs decision] draft PR. Not an owner decision.
        path = record_provisional(job, prov, body, rules)
        print(json.dumps({"needed": [], "provisional": {"rules": rules, "items": items,
                                                        "file": str(path)}, **extra}))
        sys.exit(0)
    record_provisional(job, None, body, rules)
    print(json.dumps({"needed": items or [body.splitlines()[0]], "rules": rules,
                      "kind": decision_kind(rules), "text": body, **extra}))
    sys.exit(1)


def verify_pin(d: dict, plan: dict) -> str:
    """Store the plan as the job's verify_pin while the job is in its spec
    stage. Returns what happened: pinned, re-pinned (fix round 1 of the
    final review: a resume re-ran the spec writer in the spec stage), kept
    (the same plan is pinned already) or `not pinned: ...`."""
    pin = d.get("verify_pin")
    if pin and pin.get("spec_sha") == plan.get("spec_sha"):
        return "kept"
    if d.get("phase") != "spec":
        if pin:
            return "kept"  # only F reopen --to spec re-pins after the spec stage
        return f"not pinned: the job is {d.get('phase')}; a plan is pinned in the spec stage"
    take_lease(d)
    d["verify_pin"] = {k: plan[k] for k in ("kind", "reproducible", "reason", "proof",
                                            "surface", "surface_404", "spec_sha")}
    d["verify_pin"]["at"] = stamp()
    save(d)
    return "re-pinned" if pin else "pinned"


def record_plan_problems(job: str, probs: list[str], spec_sha) -> None:
    """Shadow mode (fix round 1 of the final review, spec 3.2 "printed and
    recorded"): keep the problems of a malformed or mislabelled Verification
    section in verify_shadow.plan, for 8.2's count of the jobs gate mode
    would stop at the spec stage. Best effort, as record_plan_dispute: a
    failed write is named on stderr and changes nothing else."""
    if verify_mode()[0] != "shadow":
        return
    try:
        dd = load(job)
        e = {"problems": list(probs), "spec_sha": spec_sha}
        old = (dd.get("verify_shadow") or {}).get("plan")
        if isinstance(old, dict) and {k: old.get(k) for k in e} == e:
            return
        if dd.get("phase") in ACTIVE:
            take_lease(dd)
        dd.setdefault("verify_shadow", {})["plan"] = {**e, "at": stamp()}
        save(dd)
    except SystemExit:
        print("factory: the Verification problems were not recorded in verify_shadow "
              "(shadow mode; nothing else changes)", file=sys.stderr)


def cmd_verify_mode(argv: list[str]) -> None:
    """Print this Mac's verify mode, or (the owner, at their own terminal)
    set it: off, shadow, or gate with today's date or `--since <date>` as the
    gate date. The mode is per Mac: set the second Mac with the first Mac's
    date."""
    if not argv:
        mode, since = verify_mode()
        print(json.dumps({"mode": mode, "since": since}))
        return
    mode, rest = argv[0], argv[1:]
    since = flag(rest, "--since")
    if (mode not in VERIFY_MODES or (mode != "gate" and rest)
            or (mode == "gate" and rest and (rest[0] != "--since" or len(rest) != 2))):
        die("usage: verify-mode [off | shadow | gate [--since YYYY-MM-DD]]")
    if mode == "gate":
        since = since or dt.date.today().isoformat()
        if not valid_date(since):
            die(f"--since needs a date as YYYY-MM-DD, got {since!r}")
    if not is_owner():
        die("only the owner sets the verify mode, from their own terminal", 1)
    VERIFY_MODE_FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp = VERIFY_MODE_FILE.with_name(VERIFY_MODE_FILE.name + ".tmp")
    tmp.write_text((f"gate {since}" if mode == "gate" else mode) + "\n")
    tmp.replace(VERIFY_MODE_FILE)
    mode, since = verify_mode()
    print(json.dumps({"mode": mode, "since": since}))


# --- verify-env (section 6.2)

def verify_entries(d: dict, mode: str) -> dict:
    return d.setdefault("verify_runs" if mode == "gate" else "verify_shadow", {})


def collected_on(d: dict, rnd: str, h: str) -> dict | None:
    for field in ("verify_runs", "verify_shadow"):
        e = (d.get(field) or {}).get(rnd)
        if isinstance(e, dict) and e.get("head") == h and e.get("verdict"):
            return e
    return None


def env_json(rec: dict, **extra) -> dict:
    return {"run": "agent", "folder": rec["folder"], "token": rec["token"],
            "base_worktree": rec["worktrees"]["base"], "base_sha": rec["base"],
            "round": rec["round"], "proof": rec["proof"], **extra}


def verify_remove_env(job: str, key: str, keep_record: bool = True) -> None:
    """Kill the env's groups (all of them: the env is over), remove its
    worktrees, its folder and its private run folder."""
    verify_kill_groups(job, key, spare=None)
    rec = rec_read(job, key)
    if not rec:
        return
    for p in (rec.get("worktrees") or {}).values():
        verify_worktree_remove(p)
    if rec.get("folder"):
        # GOO-910 review r2 (2): folders a run wrote go through fds, at any depth.
        remove_tree(rec["folder"])
        remove_tree(verify_private_dir(Path(rec["folder"])))
    for p in (rec.get("confirm_env") or {}).values():
        if p:
            if str(p).startswith(str(CTX.WORKTREES)):
                verify_worktree_remove(p)
            else:
                remove_tree(p)
                remove_tree(verify_private_dir(Path(p)))
    if keep_record:
        def f(r):
            r["worktrees"] = {"base": None, "head": None}
            if r.get("state") not in ("collected", "retry"):
                r["state"] = "removed"
        rec_update(job, key, f)
    else:
        verify_rec_path(job, key).unlink(missing_ok=True)


def free_verify_ports() -> list[int]:
    taken = set()
    for p in VERIFY_PRIV.glob("*/*.json"):
        try:
            r = json.loads(p.read_text())
        except (OSError, ValueError):
            continue
        if r.get("state") not in ("collected", "removed", "retry"):
            taken |= set(r.get("ports") or [])
    start = int.from_bytes(os.urandom(2), "big") % ((VERIFY_PORT_HI - VERIFY_PORT_LO + 1) // 2)
    n = (VERIFY_PORT_HI - VERIFY_PORT_LO + 1) // 2
    for i in range(n):
        p = VERIFY_PORT_LO + ((start + i) % n) * 2
        if p not in taken and p + 1 not in taken and port_free(p) and port_free(p + 1):
            return [p, p + 1]
    return []


def write_bydesign(d: dict, rnd: str, mode: str, reason: str, h: str, extra: dict | None = None,
                   draft: dict | None = None) -> dict:
    """The by-design result: the review file (INCONCLUSIVE, MODE by-design)
    with the spec's Why not text, and the state entry. The caller saves.
    `draft`: the one attempt's draft (verify-collect); its Findings and
    Notes go under the verifier-notes heading (spec 1.4, R3-1)."""
    pin = d.get("verify_pin") or {}
    spec = JOBS / d["id"] / "spec.md"
    why_not = "-"
    if spec.exists():
        body = section(spec.read_text(errors="replace"), "Verification") or ""
        why_not = subsection(body, "Why not") or "-"
    lines = ["VERDICT: INCONCLUSIVE", f"HEAD: {h}", f"BASE: {d['base_sha']}", "MODE: by-design",
             f"PROOF: {pin.get('proof') or 'none'}", "REPRO-SHA: none", f"WHY: by-design:{reason}",
             f"CLAIMED: {(extra or {}).get('claimed') or '-'}", "OBSERVES: -", "",
             "## Runs", "None: the job is not reproducible by design" +
             (" and the one attempt did not flip." if extra else "."), "",
             "## Reproduction", why_not, "", "## Findings", "None.", ""]
    if draft is not None:
        lines += verifier_notes(draft, {"verdict": "INCONCLUSIVE"})
    text = "\n".join(lines)
    name = "review-verify.md" if mode == "gate" else "shadow-verify.md"
    out = JOBS / d["id"] / f"round-{rnd}" / name
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(text)
    entry = {"verdict": "INCONCLUSIVE", "why": f"by-design:{reason}", "head": h,
             "base": d["base_sha"], "mode": "by-design", "proof": pin.get("proof"),
             "runner": None, "flip": False, "repro_sha": None,
             "review_sha": hashlib.sha256(text.encode()).hexdigest(),
             "spec_sha": pin.get("spec_sha"), "failing": [], "revised": False, "controls": None,
             "overclaim": None, "bydesign_reproduced": False, "secs": 0,
             "agent_secs": None, "tokens": None, "attempt_costs": [], "runs": 0, "attempts": 0,
             "shots": 0, "flags": [], "pr_line": verify_pr_line(reason=reason)}
    if extra:
        entry.update({k: v for k, v in extra.items() if k in entry})
    verify_entries(d, mode)[rnd] = entry
    return entry


def cmd_verify_env(job: str, argv: list[str]) -> None:
    """Decide and create the verify env of a round (section 6.2): it runs no
    test and no install, so it ends in seconds."""
    if not argv:
        die("usage: verify-env <job> <round | backtest> [--remove]")
    key, rest = argv[0], argv[1:]
    if key == VERIFY_BACKTEST_KEY:
        cmd_verify_backtest_env(job, rest)
        return
    if not key.isdigit() or any(a != "--remove" for a in rest):
        die("usage: verify-env <job> <round | backtest> [--remove]")
    if "--remove" in rest:
        rec = rec_read(job, key)
        if not rec:
            die(f"no verify env for {job} round {key}", 1)
        if rec.get("state") == "collected":
            die("that env is collected; its result stands", 1)
        verify_remove_env(job, key)
        print(json.dumps({"removed": True, "job": job, "key": key}))
        return
    mode = verify_mode()[0]
    if mode == "off":
        # Fix round 1 of the final review (minor): mode off reads and writes
        # no job, so today's flow gains no Linear write and no exit 3, 4 or 5.
        print(json.dumps({"run": "skip", "why": "not needed: verify mode off"}))
        sys.exit(1)
    d = load(job)
    if d.get("phase") != "review":
        die(f"job {job} is {d.get('phase')}; verify-env runs in the review phase", 1)
    take_lease(d)
    job_worktree(d)
    h = head(d)
    base = d["base_sha"]
    save(d)
    pin = d.get("verify_pin")

    def skip(why: str, fatal: bool = False, record: bool = False) -> None:
        if record and mode == "shadow":
            dd = load(job)
            take_lease(dd)
            # Fix round 1 of the final review (minor): merged into the round's
            # entry, never replacing a collected result or a plan_disputed.
            shadow = dd.setdefault("verify_shadow", {})
            e = shadow.get(key) if isinstance(shadow.get(key), dict) else {}
            e.setdefault("head", h)
            e.update(skipped=why, skipped_head=h)
            shadow[key] = e
            save(dd)
        print(json.dumps({"run": "skip", **({"fatal": True} if fatal else {}), "why": why}))
        sys.exit(1)

    if not pin:
        skip("not needed: no verification plan pinned")
    if pin.get("kind") not in ("bug", "behaviour"):
        skip(f"not needed: Kind {pin.get('kind')}")
    if mode == "gate" and not verify_needed(d):
        skip("not needed: the job was created before the gate date")
    # Fix round 1 of the final review (minor): a round already collected on
    # this head answers first, so a resume never records a plan-change skip
    # over its result.
    done = collected_on(d, key, h)
    if done:
        skip(f"already verified on {h[:9]}")
    changed = verify_pin_changed(d)
    if changed:
        # Shadow mode stops no job (acceptance 2, section 8.2): record and skip.
        if mode == "shadow":
            skip(f"plan changed: {changed}", record=True)
        die(changed, 2)
    rec = rec_read(job, key)
    if rec and rec.get("state") not in ("collected", "removed", "retry"):
        same = rec.get("head") == h and rec.get("base") == base
        if same and rec.get("confirm"):
            print(json.dumps(env_json(rec, run="collect", resumed=True))); return
        if same and rec.get("red_sha"):
            print(json.dumps(env_json(rec, run="confirm", resumed=True))); return
        if same and rec.get("state") == "open" and now() < rec["started"] + VERIFY_ATTEMPT_WALL:
            print(json.dumps(env_json(rec, resumed=True))); return
        verify_remove_env(job, key)
        rec = rec_read(job, key)
    files = changed_files(d)
    # Never turn an unsupported proof into a PASS or waive a required lens.
    # Keep mixed changes (including renamed source) on the ordinary path.
    if pin.get("proof") == "pytest" and shell_only_change(files):
        files = changed_files(d, include_rename_sources=True)
    shell = pin.get("proof") == "pytest" and shell_only_change(files)
    reason = verify_by_design(d, files)
    if shell and mode == "shadow" and not reason:
        skip("shell-only change: pytest verifier cannot start a process. "
             "Code review must replay the regression on base and head.", record=True)
    attempts = int(rec.get("attempts") or 0) if rec and rec.get("head") == h else 0
    if reason:
        tried = bool(rec and rec.get("head") == h and rec.get("by_design"))
        if (VERIFY_BYDESIGN_ATTEMPT and not tried and not (shell and reason == "no-runner")
                and pin.get("proof") in VERIFY_RUNNERS_BUILT
                and budget_state().get("go")):
            attempts = VERIFY_ATTEMPTS - 1  # one attempt, never a repair attempt
        else:
            dd = load(job)
            take_lease(dd)
            write_bydesign(dd, key, mode, reason, h)
            save(dd)
            print(json.dumps({"run": "none", "result": "INCONCLUSIVE", "mode": "by-design"}))
            return
    elif pin.get("proof") not in VERIFY_RUNNERS_BUILT:
        # Every runner is built since step 4; this leaves a pin whose proof
        # names no runner.
        skip(f"runner {pin.get('proof')} not available in this helper version", record=True)
    elif mode == "shadow" and not budget_state().get("go"):
        skip("budget", record=True)
    if attempts >= VERIFY_ATTEMPTS:
        skip("attempts used", fatal=mode == "gate", record=True)
    got = make_agent_env(job, key, h, base, pin, mode, reason, attempts, JOBS / job / "spec.md",
                         {"round": int(key)})
    verify_lock_busy(got)
    if isinstance(got, str):
        skip(got, fatal=mode == "gate", record=True)
    print(json.dumps(env_json(got)))


VERIFY_LOCK_BUSY = "lock busy: parallel.lock is held by another helper process"


def verify_lock_busy(got) -> None:
    """Fix round m56 (Step 6 review 1, minor 4): a parallel.lock that stayed
    busy in make_agent_env is the locks' exit 5 (`lock busy; run again`,
    which every skill runs again), never a skip that escalates. Nothing was
    recorded."""
    if got == VERIFY_LOCK_BUSY:
        die("lock busy; run again (parallel.lock is held by another helper process)", 5)


def make_agent_env(job: str, key: str, h: str, base: str, pin: dict, mode: str, reason,
                   attempts: int, spec: Path, extra: dict) -> dict | str:
    """The agent env of section 6.2, step 9: the folder with spec.md, the
    owner's answers, an empty repro/ (plus the templates for playwright)
    and, on a second attempt, prior/; the base worktree; two ports; the
    private record. Returns the record, or why no env was made (disk,
    ports). Shared by a round and the backtest (build step 5)."""
    free = shutil.disk_usage(str(FACTORY if FACTORY.exists() else HOME)).free / 1e9
    if free < VERIFY_MIN_FREE_GB:
        return f"disk: {free:.0f} GB free"
    if par_mode()[0] != "on":
        return _make_agent_env(job, key, h, base, pin, mode, reason, attempts, spec, extra)
    # Parallel mode on (spec 5.4): the port pick and the first record write
    # run inside parallel.lock, so two sessions never pick one pair. A busy
    # lock returns VERIFY_LOCK_BUSY, never an exit here: the callers exit 5
    # with it (fix round m56), never a fatal skip.
    took = _PAR_LOCK.acquire(where="verify-env")
    if took is False:
        return VERIFY_LOCK_BUSY
    try:
        return _make_agent_env(job, key, h, base, pin, mode, reason, attempts, spec, extra)
    finally:
        _PAR_LOCK.release(took)


def _make_agent_env(job: str, key: str, h: str, base: str, pin: dict, mode: str, reason,
                    attempts: int, spec: Path, extra: dict) -> dict | str:
    """make_agent_env after its disk check."""
    ports = free_verify_ports()
    if not ports:
        return "no free verify port pair"
    token = verify_token()
    folder = VERIFY_DIR / token
    store = verify_store(job, key)
    prior_src = store / "prior"
    # Spec 1.3 (F3): the costs a RETRY of the same commits kept, for the
    # repair attempt only (a by-design attempt also starts at attempts 1).
    old = rec_read(job, key) if attempts else None
    same = bool(old) and old.get("state") == "retry" and old.get("head") == h and old.get("base") == base
    costs = [c for c in old.get("attempt_costs") or [] if isinstance(c, dict)] if same else []
    if store.exists():
        keep = prior_src if attempts and prior_src.is_dir() else None
        old = VERIFY_PRIV / job / f"{key}.attempt{attempts or 0}-{os.urandom(2).hex()}"
        shutil.move(str(store), str(old))
        if keep is not None:
            prior_src = old / "prior"
    (folder / "repro").mkdir(parents=True)
    (folder / "evidence").mkdir()
    shutil.copyfile(spec, folder / "spec.md") if spec.exists() else (folder / "spec.md").write_text("")
    (folder / "answers.md").write_text(owner_answers(job))
    if pin.get("proof") == "playwright":
        tdir = VERIFY_LIB / "verify-templates"
        man = json.loads((tdir / "MANIFEST.json").read_text())
        for name, v in man["files"].items():
            dest = folder / "repro" / v["dest"]
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(tdir / name, dest)
    if attempts and prior_src.is_dir():
        shutil.copytree(prior_src, folder / "prior")
    wt = new_worktree_path(token)
    # Fix round 1 of the final review (minor): bounded, and a failed add is
    # a skip (exit 1), never die()'s exit 2, which the skill escalates.
    if not verify_worktree_add(wt, base, timeout=VERIFY_WT_ADD_TIMEOUT):
        shutil.rmtree(folder, ignore_errors=True)
        return "environment: worktree add failed"
    rec = {"token": token, "job": job, "key": key, "round": None, "head": h, "base": base,
           "proof": pin.get("proof"), "mode": mode, "by_design": reason,
           "folder": str(folder), "worktrees": {"base": str(wt), "head": None}, "ports": ports,
           "started": now(), "attempts": attempts + 1, "state": "open", "calls": 0, "runs": [],
           "groups": [], "pin": pin, "red_sha": None, "targets": None, "revisions": 0,
           "revision_diffs": [], "prep": None, "confirm": None, "soft": [], "attempt_costs": costs,
           **extra}
    with _Locked(job, key):
        rec_write(rec)
    return rec


# --- the backtest (section 8.1; build step 5)

VERIFY_BACKTEST_KEY = "backtest"
VERIFY_BACKTEST_USAGE = ("usage: verify-env <job> backtest --proof <pytest|vitest|playwright> "
                         "[--head <sha>] [--base <sha>] [--spec <file>] [--expect PASS|CHANGES]"
                         " | verify-env <job> backtest --remove")
VERIFY_BACKTEST_FLAGS = ("--proof", "--head", "--base", "--spec", "--expect")
JOB_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,120}")
SHA_ARG = re.compile(r"[0-9a-f]{7,40}")


def backtest_dir() -> Path:
    """Where a collected backtest keeps its review file, reproduction and
    evidence: `verify-backtest/` beside VERIFY_BACKTEST, outside the
    private store, which gc removes with a finished job."""
    return VERIFY_BACKTEST.with_suffix("")


def resolve_commit(ref: str) -> str | None:
    """The full sha of a commit the repo has, or None."""
    res = subprocess.run(["git", "rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}"], cwd=CTX.REPO,
                         capture_output=True, text=True)
    out = res.stdout.strip()
    return out if res.returncode == 0 and re.fullmatch(r"[0-9a-f]{40}", out) else None


def fetch_pr_head(pr) -> str | None:
    """`git fetch origin pull/<pr>/head` (a read; exit 5 when GitHub cannot
    be reached), into a ref of its own so no other fetch races it."""
    ref = f"refs/remotes/origin/factory-backtest/pr-{int(pr)}"
    git("fetch", "--quiet", "--no-tags", "origin", f"+refs/pull/{int(pr)}/head:{ref}", cwd=CTX.REPO, net=True)
    return resolve_commit(ref)


def backtest_state(job: str) -> dict:
    """The job's shared state as this Mac last read it (the cache in
    job.json). The backtest reads no Linear (build step 5)."""
    cache = read_local(job).get("cache")
    return cache if isinstance(cache, dict) else {}


def backtest_args(rest: list[str]) -> dict:
    opts: dict = {}
    i = 0
    while i < len(rest):
        a = rest[i]
        if a not in VERIFY_BACKTEST_FLAGS or a in opts or i + 1 >= len(rest):
            die(VERIFY_BACKTEST_USAGE)
        opts[a] = rest[i + 1]
        i += 2
    if opts.get("--proof") not in VERIFY_RUNNERS_BUILT:
        die(VERIFY_BACKTEST_USAGE)
    if opts.get("--expect") not in (None, "PASS", "CHANGES"):
        die(VERIFY_BACKTEST_USAGE)
    for f in ("--head", "--base"):
        if f in opts and not SHA_ARG.fullmatch(opts[f]):
            die(f"{f} takes a commit sha (7 to 40 hex digits)")
    return opts


def cmd_verify_backtest_env(job: str, rest: list[str]) -> None:
    """`verify-env <job> backtest` (section 8.1): an agent env on a parked or
    merged job whose worktree and venv may be gone. No lease and no Linear:
    the job's state comes from this Mac's cache, and the flags override it.
    The plan check is skipped; the proof comes from --proof. Skips when the
    budget says WAIT. Same JSON and exit codes as a round's verify-env."""
    key = VERIFY_BACKTEST_KEY
    if not JOB_ID.fullmatch(job):
        die(VERIFY_BACKTEST_USAGE)
    if "--remove" in rest:
        if rest != ["--remove"]:
            die(VERIFY_BACKTEST_USAGE)
        rec = rec_read(job, key)
        if not rec:
            die(f"no verify env for {job} {key}", 1)
        if rec.get("state") == "collected":
            die("that env is collected; its row stands", 1)
        verify_remove_env(job, key)
        print(json.dumps({"removed": True, "job": job, "key": key}))
        return
    opts = backtest_args(rest)
    st = backtest_state(job)
    pr = st.get("pr") if str(st.get("pr") or "").isdigit() else None
    h, h_from = None, None
    if opts.get("--head"):
        h, h_from = resolve_commit(opts["--head"]), "flag"
        if h is None and pr:
            fetch_pr_head(pr)
            h = resolve_commit(opts["--head"])
    elif st.get("pushed_head") and SHA_ARG.fullmatch(str(st["pushed_head"])):
        h, h_from = resolve_commit(st["pushed_head"]), "pushed_head"
        if h is None and pr:
            fetch_pr_head(pr)
            h = resolve_commit(st["pushed_head"])
    elif pr:
        h, h_from = fetch_pr_head(pr), "pr"
    if not h:
        die("no head: pass --head <sha> (this Mac's state of the job names none, or the repo lacks "
            "the commit)", 2)
    base = None
    if opts.get("--base"):
        base = resolve_commit(opts["--base"])
    else:
        # An earlier round's head: the base recorded with that round's verdicts.
        for rnd in sorted(st.get("verdicts") or {}, key=lambda r: int(r) if str(r).isdigit() else 0):
            for row in ((st.get("verdicts") or {}).get(rnd) or {}).values():
                if isinstance(row, dict) and row.get("head") == h and row.get("base"):
                    base = resolve_commit(row["base"]) if SHA_ARG.fullmatch(str(row["base"])) else None
        if base is None and SHA_ARG.fullmatch(str(st.get("base_sha") or "")):
            base = resolve_commit(st["base_sha"])
    if not base:
        die("no base: pass --base <sha> (this Mac's state of the job names none, or the repo lacks "
            "the commit)", 2)
    spec = Path(opts["--spec"]).expanduser() if opts.get("--spec") else JOBS / job / "spec.md"
    if not spec.is_file():
        die(f"no spec for {job}: pass --spec <file> (the backtest reads no Linear document)", 2)

    def skip(why: str) -> None:
        print(json.dumps({"run": "skip", "why": why}))
        sys.exit(1)

    rec = rec_read(job, key)
    if rec and rec.get("state") not in VERIFY_DEAD:
        same = rec.get("head") == h and rec.get("base") == base
        if same and rec.get("confirm"):
            print(json.dumps(env_json(rec, run="collect", resumed=True))); return
        if same and rec.get("red_sha"):
            print(json.dumps(env_json(rec, run="confirm", resumed=True))); return
        if same and rec.get("state") == "open" and now() < rec["started"] + VERIFY_ATTEMPT_WALL:
            print(json.dumps(env_json(rec, resumed=True))); return
        # A job has one backtest key: other commits would remove an env a
        # backtest still works in (its agent inside the walls, a helper
        # process alive, a command holding the call lock). Refuse; the
        # owner removes it first (fix round 1 of step 5).
        busy = any(owner_alive(g) for g in rec.get("groups") or []) or (
            not same and now() < (rec.get("started") or 0) + VERIFY_ATTEMPT_WALL + VERIFY_CONFIRM_WALL)
        lock = None if busy else verify_call_lock(job, key)
        if lock is None:
            skip(f"a backtest of {job} is running ({str(rec.get('head') or '')[:9]}); "
                 f"`verify-env {job} {key} --remove` first")
        try:
            verify_remove_env(job, key)
        finally:
            lock.close()
        rec = rec_read(job, key)
    if not budget_state().get("go"):
        skip("budget")
    # The repair attempt carries over only from a RETRY of the same commits;
    # a collected backtest of them starts afresh.
    attempts = int(rec.get("attempts") or 0) if (
        rec and rec.get("state") == "retry" and rec.get("head") == h and rec.get("base") == base) else 0
    if attempts >= VERIFY_ATTEMPTS:
        skip("attempts used")
    pin = {"kind": None, "reproducible": "yes", "reason": None, "proof": opts["--proof"],
           "surface": None, "surface_404": False, "spec_sha": None, "at": now(), "backtest": True}
    got = make_agent_env(job, key, h, base, pin, "backtest", None, attempts, spec,
                         {"round": key, "expect": opts.get("--expect"), "head_from": h_from})
    verify_lock_busy(got)
    if isinstance(got, str):
        skip(got)
    print(json.dumps(env_json(got)))


# --- verify-run (section 6.3)

def verify_limits(rec: dict) -> dict:
    return {"calls_left": max(0, VERIFY_CALLS_MAX - rec.get("calls", 0)),
            "runs_left": max(0, VERIFY_RUNS_MAX - len(rec.get("runs") or [])),
            "wall_left_s": max(0, rec["started"] + VERIFY_ATTEMPT_WALL - now()),
            "revisions_left": max(0, VERIFY_REVISIONS - rec.get("revisions", 0))}


def run_refuse(rec: dict, msg: str, code: int = 1) -> None:
    folder = Path(rec["folder"])
    # GOO-908: a refusal can quote an install's or a reporter's text. It is
    # scrubbed before it is cut and kept, as everywhere the agent reads it.
    msg = scrub_agent_value(msg)
    # Spec 1.3 (F2), fix round 1 of its review: the refusal is kept in the
    # helper's record too, so prior/why.txt never reads it back from the
    # agent's folder. Only when the record still exists (a torn-down env
    # has none to update); a failed write leaves the refusal as it is.
    try:
        with _Locked(rec["job"], str(rec["key"])):
            cur = rec_read(rec["job"], str(rec["key"]))
            if cur is not None:
                cur["last_refused"] = msg[:600]
                rec_write(cur)
    except (OSError, KeyError, TypeError, ValueError):
        pass
    if folder.is_dir():
        safe_write(folder, "last-run.json", json.dumps(
            {"refused": msg, **verify_limits(rec)}, indent=1) + "\n")
    print(json.dumps({"refused": msg}))
    sys.exit(code)


def shown_tests(results: list[dict]) -> dict:
    ids, rows = side_rows(results)
    out = {}
    for t in ids or ["*"]:
        out[t] = [r.get(t, {}).get("status") for r in rows]
    return out


def failure_lines(results: list[dict]) -> dict:
    out = {}
    for r in results:
        for t, row in effective(r, sorted(r.get("tests") or {})).items():
            if row["status"] != "pass" and t not in out:
                out[t] = row.get("line") or row.get("why")
    return out


def cmd_verify_run(token: str) -> None:
    """The agent's only way to run its reproduction: one phase per call,
    ended before VERIFY_CALL_MAX by the helper's own clock (section 6.3).
    Holds the record's call lock: a second verify-run, or one that arrives
    while verify-confirm runs, is refused and kills nothing (fix round 2)."""
    rec = rec_by_token(token)
    if not rec:
        die("no open verify env for that token", 2)
    lock = verify_call_lock(rec["job"], str(rec["key"]))
    if lock is None:
        print(json.dumps({"refused": "busy: another verify-run or verify-confirm of this env is "
                                     "running; wait for it, then call again"}))
        sys.exit(1)
    try:
        _verify_run(token)
    finally:
        lock.close()


def _verify_run(token: str) -> None:
    t0 = time.monotonic()
    call_end = t0 + VERIFY_CALL_MAX - 15
    rec = rec_by_token(token)
    if not rec:
        die("no open verify env for that token", 2)
    job, key = rec["job"], str(rec["key"])
    verify_signals()
    verify_role("run")
    # A running verify-prep's groups are spared: this call waits for it below.
    verify_kill_groups(job, key)
    rec = rec_update(job, key, lambda r: r.update(calls=int(r.get("calls") or 0) + 1))
    folder = Path(rec["folder"])
    runner_guess = rec.get("proof") if rec.get("proof") in VERIFY_RUNNERS else "pytest"
    if (rec.get("state") not in ("open", "red") or rec["calls"] > VERIFY_CALLS_MAX
            or len(rec.get("runs") or []) >= VERIFY_RUNS_MAX
            or now() + phase_worst(runner_guess) > rec["started"] + VERIFY_ATTEMPT_WALL):
        run_refuse(rec, "limit: write your draft")
    spec, bad = read_repro_json(folder)
    if bad:
        run_refuse(rec, f"repro.json: {bad}", 2)
    runner, targets = spec["runner"], spec["targets"]
    if runner not in VERIFY_RUNNERS_BUILT:
        run_refuse(rec, f"runner {runner} is not available in this helper version", 2)
    if now() + phase_worst(runner) > rec["started"] + VERIFY_ATTEMPT_WALL:
        run_refuse(rec, "limit: write your draft")
    probs = overlay_problems(folder, [rec["base"], rec["head"]])
    if probs:
        run_refuse(rec, "lint: " + "; ".join(probs[:8]), 2)
    # Fix round 2: one copy of repro/, taken now, is what this call checks,
    # hashes, runs and freezes; later edits in the agent's folder cannot
    # split the red result from the frozen bytes.
    snap = verify_store(job, key) / "snapshot"
    shutil.rmtree(snap, ignore_errors=True)
    snap.mkdir(parents=True)
    shutil.copytree(folder / "repro", snap / "repro", symlinks=True)
    probs = overlay_problems(snap, [rec["base"], rec["head"]])
    hard, soft = lint_problems(snap)
    hard += other_env_refs(snap, rec["token"])   # spec 1.3 (F5)
    if probs or hard:
        run_refuse(rec, "lint: " + "; ".join((probs + hard)[:8]), 2)
    files = repro_files(snap)
    sha = repro_sha(snap / "repro", files)
    runs = rec.get("runs") or []
    red_sha = rec.get("red_sha")
    if sha == red_sha:
        if any(r["phase"] == "green" and r["repro_sha"] == sha for r in runs):
            run_refuse(rec, "unchanged: change the reproduction or write your draft")
        phase = "green"
    else:
        if any(r["repro_sha"] == sha for r in runs):
            run_refuse(rec, "unchanged: change the reproduction or write your draft")
        phase = "red"
        if red_sha:
            if rec.get("revisions", 0) >= VERIFY_REVISIONS:
                run_refuse(rec, "revision limit")
    if not Path(VERIFY_SANDBOX).exists():
        run_refuse(rec, "environment: /usr/bin/sandbox-exec is missing; no test runs unguarded")
    # Wait for verify-prep, at most until this phase would no longer fit.
    wait_end = call_end - phase_worst(runner)
    while True:
        prep = prep_now(job, key)
        if prep.get("state") in ("done", "failed"):
            break
        if (rec_read(job, key) or {}).get("state") not in ("open", "red"):
            run_refuse(rec, "limit: write your draft")   # a confirm or a collect began
        if time.monotonic() >= wait_end:
            run_refuse(rec, "environment still preparing: call again")
        time.sleep(2)
    if prep.get("state") == "failed":
        run_refuse(rec, f"environment: {prep.get('why')}")
    venvs = prep.get("venvs") or {}
    if runner == "pytest" and not venvs:
        got, why = prepare(job, key, rec, "pytest", None)
        if why:
            run_refuse(rec, f"environment: {why}")
        venvs = got["venvs"]
        rec_update(job, key, lambda r: r["prep"].update(venvs=venvs))
    if phase == "red" and red_sha:
        prev = verify_store(job, key) / "repro"
        diff = subprocess.run(["diff", "-ruN", str(prev), str(snap / "repro")],
                              capture_output=True, text=True, errors="replace").stdout
        diff = diff.replace(str(prev), "frozen").replace(str(snap / "repro"), "revised")
        rec = rec_update(job, key, lambda r: (r.update(revisions=r.get("revisions", 0) + 1),
                                              r["revision_diffs"].append(diff[:20000])))
    n = len(runs) + 1
    ev = verify_store(job, key) / "evidence" / f"run-{n}"
    ev.mkdir(parents=True, exist_ok=True)
    # GOO-910 (1): the run's HOME, TMPDIR, upload folder and out folders are
    # in the env's private run folder, never in the agent's folder: the agent
    # reads its folder, and the code under test writes these.
    envdir = verify_private_dir(folder)
    src = snap / "repro"
    wts = rec.get("worktrees") or {}
    if phase == "red":
        if not wts.get("base"):
            run_refuse(rec, "limit: write your draft")   # torn down: a confirm, or gc of a parked job
        side, tree, check = "base", Path(wts["base"]), True
        use_files, use_targets = files, targets
    else:
        if not wts.get("head"):
            # The red call had no time left to add it (fix round 2): add it now.
            hwt = new_worktree_path(rec["token"])
            if not verify_worktree_add(hwt, rec["head"],
                                       timeout=call_end - phase_worst(runner) - time.monotonic()):
                run_refuse(rec, "environment still preparing: call again")
            rec = rec_update(job, key, lambda r: r["worktrees"].update(head=str(hwt)))
            wts = rec["worktrees"]
        side, tree, check = "head", Path(wts["head"]), False
        src = verify_store(job, key) / "repro"
        use_files, use_targets = repro_files(verify_store(job, key)), rec["targets"]
    if runner != "pytest":
        # Build step 4: the frozen install of this side's tree, once, bounded
        # by the call (the red call may have had no time for the head's).
        tree, why = ensure_install(job, key, tree, call_end - phase_worst(runner), side)
        if why:
            run_refuse(rec, install_refusal(why))
        rec = rec_read(job, key) or rec
    venv = Path(venvs[side]) if runner == "pytest" else None
    reaps, tampered, unreaped, ran = len(_UNREAPED), None, False, False

    def drop_trees() -> None:
        # GOO-910 review (3): the run changed what the agent would read in a
        # worktree (a tracked file, its .git, output that could not be
        # removed). The env is over; its worktrees go, as verify-confirm
        # removes a tampered env's. verify_worktree_remove never raises.
        for p in ((rec_read(job, key) or rec).get("worktrees") or {}).values():
            verify_worktree_remove(p)
    try:
        results, tampered, soft_check = run_side(job, key, rec, runner, side, tree, src, use_files,
                                                 use_targets, venv, envdir, ev, VERIFY_REPEAT, check,
                                                 call_end)
        ran = True
    finally:
        # GOO-910 (1): before the agent reads anything of this call, what
        # the run wrote outside the evidence (which is scrubbed) is gone:
        # the run folder's parts and the worktree's untracked files.
        # Review (1), (2): not while a process of the run may still write
        # (its reap stopped at the limit, or could not look), and not after
        # a tampered run (below).
        unreaped = len(_UNREAPED) > reaps
        if not unreaped and not tampered:
            # Review r2 (3): a run folder that is not the env's own, or
            # that could not be emptied, counts as the worktree's output.
            cleared = clear_run_folder(envdir, rec["token"])
            if clear_tree_output(tree, rec["base"] if side == "base" else rec["head"],
                                 install_keep(rec_read(job, key) or rec, tree)) is None or not cleared:
                tampered = VERIFY_NOT_CLEARED
        if tampered and not unreaped and not ran:
            # Review r2 (6): run_side raised, so no entry follows. Review r3
            # (4): the record says tampered first, so the next call is refused
            # for that, not for the worktrees' stale paths.
            def mark(r: dict) -> None:
                if r.get("state") not in VERIFY_DEAD + ("confirming",):
                    r["state"] = "tampered"
            rec_update(job, key, mark)
            drop_trees()
    entry = {"n": n, "phase": phase, "repro_sha": sha, "runner": runner,
             "argv": (shown_argv(pytest_argv(venv, use_targets), venv) if venv else
                      shown_argv(node_argv(runner, use_targets, tree=tree), None)),
             "results": results, "secs": round(time.monotonic() - t0, 1), "at": now(),
             "soft": soft + ([soft_check] if soft_check else [])}
    if unreaped:
        entry["output_left"] = True
    if tampered:
        entry.update(outcome="tampered", why=tampered)
        state = "tampered"
    elif phase == "red":
        ok, why = red_outcome(results)
        entry.update(outcome="red" if ok else "not red", why=why)
        state = "red" if ok else rec["state"]
    else:
        b = next((r["results"] for r in reversed(runs) if r["phase"] == "red"
                  and r["repro_sha"] == sha and r.get("outcome") == "red"), [])
        v = verdict_rows(b, results)
        outcome = {9: "flip", 4: "no flip", 5: "no flip", 3: "no flip"}.get(v["row"], "no flip")
        why = {9: "flip", 4: "still fails by assertion", 5: "regression",
               3: "flaky"}.get(v["row"], "invalid on the head")
        entry.update(outcome=outcome, why=why if outcome != "flip" else "flip",
                     detail=v.get("detail") or v.get("line"))
        state = rec["state"]
    extra: dict = {}
    if entry["outcome"] == "red":
        store = verify_store(job, key)
        shutil.rmtree(store / "repro", ignore_errors=True)
        shutil.copytree(snap / "repro", store / "repro")
        # The head worktree only while the call budget allows it (fix round
        # 2); otherwise the green call adds it.
        left = call_end - time.monotonic()
        if not rec["worktrees"].get("head") and left >= VERIFY_WT_RESERVE:
            hwt = new_worktree_path(rec["token"])
            if verify_worktree_add(hwt, rec["head"], timeout=left - 5):
                rec_update(job, key, lambda r: r["worktrees"].update(head=str(hwt)))
                if runner != "pytest" and call_end - time.monotonic() >= VERIFY_WT_RESERVE:
                    # Bounded by the call; a failed or cut install is redone
                    # by the green call (ensure_install).
                    ensure_install(job, key, hwt, call_end, "head")
        write_change(folder, rec["base"], rec["head"])

    def save_run(r: dict) -> None:
        r.setdefault("runs", []).append(entry)
        if r.get("state") not in VERIFY_DEAD + ("confirming",):   # a collect, --remove or confirm wins
            r["state"] = state
        r["soft"] = list(dict.fromkeys((r.get("soft") or []) + entry["soft"]))
        if entry["outcome"] == "red":
            r.update(red_sha=sha, targets=use_targets, runner=runner,
                     observes=spec.get("observes"))
    rec = rec_update(job, key, save_run)
    try:
        shutil.rmtree(snap, ignore_errors=True)
        if entry["outcome"] == "red":
            extra = {"head_worktree": rec["worktrees"]["head"], "head": rec["head"],
                     "change_diff": str(folder / "change.diff"),
                     "change_files": str(folder / "change-files.txt")}
            if not rec["worktrees"]["head"]:
                extra["head_worktree_note"] = "no call time was left to add it; the next verify-run adds it"
        elif phase == "green":
            extra = {"head_worktree": rec["worktrees"]["head"]}
        # The agent's copy of the evidence.
        # Fix round 2 of step 4: written without following a link (safe_write).
        safe_copytree(ev, folder, f"evidence/run-{n}")
        last = {"n": n, "phase": phase, "outcome": entry["outcome"], "why": entry["why"],
                "detail": entry.get("detail"), "repro_sha": sha, "runner": runner,
                "argv": entry["argv"], "tests": shown_tests(results),
                "failure_lines": failure_lines(results),
                "results": [{"exit": r.get("exit"), "secs": r.get("secs"), "invalid": r.get("invalid"),
                             "log": f"evidence/run-{n}/{r.get('log')}"} for r in results],
                "soft_flags": entry["soft"], **verify_limits(rec), **extra}
        if unreaped:   # (not `left`: in a red call, that is the time left)
            last["output_left"] = VERIFY_OUTPUT_LEFT
        if runner == "playwright":
            # Fix round 1 of step 4: the states this side's run took a picture
            # of. A red with none cannot PASS (flip rule 6), so it says so now.
            last["shots"] = sorted((results[-1].get("shots") or {}) if results else {})
            if entry["outcome"] == "red" and not last["shots"]:
                last["shots_note"] = VERIFY_NO_BASE_SHOT
        # GOO-908: what the agent reads of the run is a scrubbed copy; the
        # record above keeps the raw test ids for the verdict.
        last = scrub_agent_value(last)
        safe_write(folder, "last-run.json", json.dumps(last, indent=1) + "\n")
        safe_write(folder, "runs.jsonl", json.dumps({k: v for k, v in last.items() if k != "tests"}) + "\n",
                   append=True)
    finally:
        if entry["outcome"] == "tampered" and not unreaped:
            # Review r2 (2): only now, with the run entry and the record
            # written, so a removal that fails loses none. Review r3 (1): in
            # a finally, so a write of the agent's copy that raises does not
            # leave the changed worktrees in place.
            drop_trees()
    if entry["outcome"] == "tampered":
        print(json.dumps({"refused": f"worktree changed: {last['why']}"}))
        sys.exit(1)
    shown = {"red": "red", "not red": f"not red ({last['why']})", "flip": "flip",
             "no flip": f"no flip ({last['why']})"}[entry["outcome"]]
    print(f"RUN {n}: {shown}")


# --- verify-confirm (section 6.3)

def unless_over(**fields):
    """A rec_update function that sets `fields` only while the env is not
    over: a verify-collect or `verify-env --remove` that ran meanwhile
    (collected, removed, retry) keeps its state, and the late result is
    dropped (fix round 1)."""
    def f(r: dict) -> None:
        if r.get("state") not in VERIFY_DEAD:
            r.update(**fields)
    return f


def committed_tests(base: str, head_sha: str) -> list[str]:
    """Runnable tests the change adds or modifies (section 5, rule 1): a test
    file name, and the diff adds a line that starts a test."""
    out = git("diff", "--name-only", "--diff-filter=AM", f"{base}...{head_sha}", cwd=CTX.REPO,
              check=False)
    found = []
    for f in [x for x in out.splitlines() if x]:
        if not VERIFY_COMMITTED_TEST.search(f):
            continue
        diff = git("diff", f"{base}...{head_sha}", "--", f, cwd=CTX.REPO, check=False)
        if any(l.startswith("+") and not l.startswith("+++") and VERIFY_TEST_START.match(l[1:])
               for l in diff.splitlines()):
            found.append(f)
    return found


def cmd_verify_confirm(job: str, key: str) -> None:
    """The runs that decide: fresh worktrees the agent never saw, the frozen
    copy from the private store, base, head, base, head (section 6.3).

    Fix round 2: the state becomes `confirming` first, so a verify-run that
    arrives now is refused by its state gate; then confirm takes the call
    lock, killing the agent's run groups while a verify-run still holds it,
    so the worktrees are never removed under a running verify-run."""
    rec = rec_read(job, key)
    if not rec or rec.get("state") in ("collected", "removed", "retry"):
        die(f"no verify env to confirm for {job} {key}", 2)
    verify_signals()
    verify_role("confirm")
    rec_update(job, key, lambda r: r.update(state="confirming") if r.get("state") in ("open", "red")
               else None)
    lock = verify_call_lock(job, key, VERIFY_LOCK_WAIT, lambda: verify_kill_groups(job, key))
    if lock is None:
        rec_update(job, key, unless_over(confirm_failed="a verify-run is still running"))
        print("CONFIRM: failed (a verify-run is still running)")
        sys.exit(1)
    try:
        _verify_confirm(job, key)
    finally:
        lock.close()


def _verify_confirm(job: str, key: str) -> None:
    rec = rec_read(job, key)
    if not rec or rec.get("state") in ("collected", "removed", "retry"):
        die(f"no verify env to confirm for {job} {key}", 2)
    t0 = time.monotonic()
    wall = t0 + VERIFY_CONFIRM_WALL
    verify_kill_groups(job, key)   # spares a running verify-prep; waited for below
    if rec.get("state") == "tampered":
        # A changed worktree is a result (INCONCLUSIVE tampered); a second
        # confirm must not wash it out.
        for p in (rec.get("worktrees") or {}).values():
            verify_worktree_remove(p)
        print("CONFIRM: done (tampered)")
        return
    for p in (rec.get("worktrees") or {}).values():
        verify_worktree_remove(p)
    rec = rec_update(job, key, lambda r: r.update(worktrees={"base": None, "head": None}))
    if not rec.get("red_sha"):
        rec_update(job, key, unless_over(confirm={"none": "base-not-reproduced"},
                                         state="confirmed"))
        print("CONFIRM: done (nothing frozen)")
        return
    store = verify_store(job, key)
    files = repro_files(store)
    if not files or repro_sha(store / "repro", files) != rec["red_sha"]:
        rec_update(job, key, unless_over(confirm={"none": "no-run",
                                                  "why": "frozen copy missing or changed"},
                                         state="confirmed"))
        print("CONFIRM: done (frozen copy missing or changed)")
        return
    runner, targets = rec.get("runner") or "pytest", rec["targets"]
    token = verify_token()
    envdir = VERIFY_DIR / token
    envdir.mkdir(parents=True)
    bwt, hwt = new_worktree_path(token), new_worktree_path(token)
    rec_update(job, key, lambda r: r.update(confirm_env={"dir": str(envdir), "base": str(bwt),
                                                         "head": str(hwt)}))
    ev = store / "evidence" / "confirm"
    if ev.exists():
        shutil.rmtree(ev)
    ev.mkdir(parents=True)

    def fail(why: str, tampered: bool = False) -> None:
        for p in (bwt, hwt):
            verify_worktree_remove(p)
        remove_tree(envdir)   # the confirm runs wrote it (GOO-910 review r2 (2))
        remove_tree(verify_private_dir(envdir))
        if tampered:
            rec_update(job, key, unless_over(confirm={"tampered": why}, state="tampered"))
        else:
            rec_update(job, key, unless_over(confirm_failed=why))
        print(f"CONFIRM: failed ({scrub_agent_value(why)})")   # GOO-908: names the code under test chose
        sys.exit(1)

    try:
        # A verify-prep still building the venvs is waited for, never killed:
        # prepare() below reuses what it built (the stamp), and two builds of
        # one venv would remove each other's files.
        prep_end = wall - VERIFY_REPEAT * 2 * VERIFY_TIMEOUT.get(runner, 120)
        while prep_now(job, key).get("state") == "running":
            if time.monotonic() >= prep_end:
                fail("environment: verify-prep still running")
            time.sleep(2)
        # Fix round 1 of the final review (minor): bounded by the wall; a
        # failed add is an environment failure (exit 1), never exit 2.
        for wt, sha in ((bwt, rec["base"]), (hwt, rec["head"])):
            left = min(VERIFY_WT_ADD_TIMEOUT, wall - time.monotonic())
            if left < 1 or not verify_worktree_add(wt, sha, timeout=left):
                fail("environment: worktree add failed")
        # Fix round 2: the venv build and the install end in time for the
        # four runs; a build that cannot fit fails now, not at the wall.
        got, why = prepare(job, key, rec, runner, bwt,
                           deadline=wall - VERIFY_REPEAT * 2 * VERIFY_TIMEOUT.get(runner, 120))
        if why:
            fail(why)
        if runner != "pytest":
            why = node_install(job, key, hwt,
                               wall - VERIFY_REPEAT * 2 * VERIFY_TIMEOUT.get(runner, 120))
            if why:
                fail(why)
        venvs = got.get("venvs") or {}
        results: dict = {"base": [], "head": []}
        soft: list[str] = []
        argv_shown, env_shown = None, None
        base_imports: dict = {}
        for i, side in enumerate(("base", "head", "base", "head")):
            tree = bwt if side == "base" else hwt
            venv = Path(venvs[side]) if runner == "pytest" else None
            got_r, tampered, sflag = run_side(job, key, rec, runner, side, tree, store / "repro",
                                              files, targets, venv, envdir, ev, 1,
                                              base_imports if side == "base" else False, wall)
            if sflag:
                soft.append(sflag)
            if tampered:
                fail(f"{side}: {tampered}", tampered=True)
            results[side] += got_r
            if argv_shown is None:
                if venv is not None:
                    argv_shown = shown_argv(pytest_argv(venv, targets), venv)
                else:
                    argv_shown = shown_argv(node_argv(runner, targets, 1 + VERIFY_PW_DROP, tree),
                                            None)
                env_shown = shown_env(verify_child_env(runner, envdir, envdir / "out" / "report.json",
                                                       tree, targets,
                                                       port=(rec.get("ports") or [0])[0]
                                                       if runner == "playwright" else None,
                                                       ports=rec.get("ports")),
                                      envdir, tree)
        # Steps 5 to 7 of 6.3: the committed tests, the fix-only control and
        # the mutants. Each runs only when its worst case still fits before
        # the wall; once one is dropped for time, every later one is dropped
        # too, so they go in reverse order (6.3 step 8; build step 5).
        timed_out = False
        # Committed tests (section 5, rule 2): once per side, reported.
        committed: dict = {"files": [], "rows": {}, "note": None}
        committed["files"] = committed_tests(rec["base"], rec["head"])
        # Build step 4: vitest files under frontend/src/ run with a vitest
        # proof; Playwright specs are reported, not run.
        ctests = [f for f in committed["files"]
                  if (runner == "pytest" and f.startswith("backend/") and f.endswith(".py"))
                  or (runner == "vitest" and f.startswith("frontend/src/")
                      and re.search(r"\.test\.tsx?$", f))][:VERIFY_COMMITTED_MAX]
        if ctests and runner in ("pytest", "vitest"):
            if not control_fits(wall, 2 * control_worst(runner)):
                committed["note"] = "not run: time"
                timed_out = True
            else:
                csrc = envdir / "committed"
                for f in ctests:
                    safe_write(envdir, f"committed/{f}", git_show(rec["head"], f) or "")
                exists = [f for f in ctests if git_show(rec["base"], f) is not None]
                rows = {}
                for side, tree in (("base", bwt), ("head", hwt)):
                    venv = Path(venvs[side]) if runner == "pytest" else None
                    mod = exists if side == "base" else list(ctests)
                    r, tampered, _ = run_side(job, key, rec, runner, side, tree, csrc, ctests,
                                              ctests, venv, envdir, ev, 1, False, wall, modified=mod)
                    if side == "base" and exists:
                        # Fix round 3 of step 4: never a plain git in a tree
                        # that ran sandboxed code (tree_restore proves .git).
                        tree_restore(tree, rec["base"], exists)
                    rows[side] = r[0] if r else {"invalid": tampered or "no result", "tests": {}}
                for t in sorted(set(rows["base"].get("tests") or {}) | set(rows["head"].get("tests") or {})):
                    b = effective(rows["base"], [t]).get(t, {}).get("status")
                    hh = effective(rows["head"], [t]).get(t, {}).get("status")
                    committed["rows"][t] = {"base": b, "head": hh,
                                            "flip": b == "assert-fail" and hh == "pass"}
        # The controls of 8.4, on a result that would be a PASS (build step 5).
        flips = confirm_flips(rec, results)
        venv_h = Path(venvs["head"]) if runner == "pytest" else None
        controls, ctl_tampered = run_controls(job, key, rec, runner, hwt, store, files, targets,
                                              venv_h, envdir, ev, wall, flips, timed_out)
        if ctl_tampered:
            fail(f"head (control): {ctl_tampered}", tampered=True)
        similarity = repro_similarity(store, files, rec["base"], rec["head"])
        versions = dict(next((r.get("versions") for r in results["base"] + results["head"]
                              if any((r.get("versions") or {}).values())), {}) or {})
        if runner != "pytest":
            versions["node"] = node_version(wall)
        shots, sflag = confirm_shots(results, ev, wall)
        if sflag:
            soft.append(sflag)
        confirm = {"results": results, "committed": committed, "controls": controls,
                   "similarity": similarity, "versions": versions, "argv": argv_shown, "env": env_shown, "shots": shots,
                   "plugin_sha": file_sha(VERIFY_LIB / "factory_verify_plugin.py"),
                   # GOO-888: every lib file the run loads, the JS reporters too.
                   "lib_sha": {n: file_sha(VERIFY_LIB / n) for n in VERIFY_RUN_LIB},
                   "templates_sha": {k: v for k, v in verify_templates().items()},
                   "secs": round(time.monotonic() - t0, 1), "soft": soft}
        rec_update(job, key, unless_over(confirm=confirm, state="confirmed"))
    finally:
        for p in (bwt, hwt):
            verify_worktree_remove(p)
        remove_tree(envdir)   # the confirm runs wrote it (GOO-910 review r2 (2))
        remove_tree(verify_private_dir(envdir))
        rec_update(job, key, lambda r: r.update(confirm_env=None))
    print(f"CONFIRM: done ({round(time.monotonic() - t0)}s)")


# --- the controls of 8.4 and the similarity line of 4.6 (build step 5)

def agent_counted(rec: dict) -> tuple[list[dict], list[dict]]:
    """The agent's counted results of the frozen reproduction (section 4.5):
    its last red phase on the base and its green phase on the head."""
    red_sha = rec.get("red_sha")
    runs = rec.get("runs") or []
    red = next((r["results"] for r in reversed(runs) if r["phase"] == "red"
                and r["repro_sha"] == red_sha and r.get("outcome") == "red"), [])
    green = next((r["results"] for r in reversed(runs) if r["phase"] == "green"
                  and r["repro_sha"] == red_sha), [])
    return red, green


def confirm_flips(rec: dict, results: dict) -> list[str]:
    """The tests that flip in every counted result (agent and
    confirmation), or [] when the reproduction would not be a PASS by the
    rows of 4.6 (8.4: the controls run on every result that would be a
    PASS)."""
    red, green = agent_counted(rec)
    if not red or not green:
        return []
    v = verdict_rows(red + list(results.get("base") or []), green + list(results.get("head") or []))
    return list(v.get("flips") or []) if v.get("row") == 9 else []


def control_worst(runner: str) -> int:
    """The longest one control invocation can take: one invocation and the
    clean checks around it."""
    return VERIFY_TIMEOUT[runner] + VERIFY_CONTROL_SLACK


def control_fits(wall: float, need: float) -> bool:
    """Does a step whose worst case is `need` seconds end before the
    confirm wall, with VERIFY_CONTROL_RESERVE left for what follows?"""
    return time.monotonic() + need + VERIFY_CONTROL_RESERVE <= wall


def git_blob(sha: str, path: str) -> bytes | None:
    """The bytes of `path` at `sha` in the repo, or None when it is absent."""
    res = subprocess.run(["git", "cat-file", "blob", f"{sha}:{path}"], cwd=CTX.REPO, capture_output=True)
    return res.stdout if res.returncode == 0 else None


def control_failure(result: dict | None, ids: list[str]) -> str | None:
    """Why a control invocation does not pass, or None when every test of
    `ids` passed. With `ids` empty, every test the invocation ran counts."""
    if result is None:
        return "no result"
    names = list(ids) or sorted(result.get("tests") or {})
    rows = effective(result, names)
    if not rows:
        return "no test ran"
    for t in names or sorted(rows):
        row = rows.get(t) or {"status": "wrong-fail", "why": "missing from this result"}
        if row["status"] != "pass":
            detail = row.get("line") or row.get("why")
            return f"{row['status']}: {t.split('::')[-1]}" + (f" ({_cell(detail)})" if detail else "")
    return None


def mutant_outcome(result: dict | None, flips: list[str]) -> str:
    """A mutant's row (GOO-863 (3)): `killed (...)` only when a flipped test
    fails by assertion in a valid result; `survived` when every flipped
    test passes; else `not killed (...)`: a timeout, a crash, a wrong-fail
    or no result says nothing about the mutant."""
    if result is None:
        return "not killed (no result)"
    if result.get("invalid"):
        return f"not killed ({_cell(str(result['invalid']))})"
    bad = control_failure(result, flips)
    if bad is None:
        return "survived"
    rows = effective(result, list(flips))
    hit = next((t for t in flips if (rows.get(t) or {}).get("status") == "assert-fail"), None)
    if hit is not None:
        detail = rows[hit].get("line") or rows[hit].get("why")
        return f"killed (assert-fail: {hit.split('::')[-1]}" + (f" ({_cell(detail)})" if detail else "") + ")"
    return f"not killed ({bad})"


def _pytest_section(text: str, name: str) -> str | None:
    """The body of the `[name]` section of an ini or toml file, or None."""
    m = re.search(rf"(?ms)^\[{re.escape(name)}\][^\n]*\n?(.*?)(?=^\[|\Z)", text)
    return m.group(1) if m else None


def verify_runner_infra(base: str, head_sha: str, files: list[str]) -> set[str]:
    """GOO-1072 (owner decision (a)): the changed files that are the pytest
    runner's own config or code, beyond VERIFY_TEST_INFRA's names: a
    pyproject.toml, tox.ini or setup.cfg whose pytest section the change
    alters, and a module (or a package's file) that the `-p` options of
    addopts load, in the config at the base or the head. Code there runs in
    the runner process before any test, so the fix-only control sets it back
    like conftest.py. A loose match only sets back more files (a PASS is
    harder, never easier)."""
    out, mods = set(), set()
    for rev in (base, head_sha):
        names = git("ls-tree", "-r", "--name-only", rev, cwd=CTX.REPO, check=False).splitlines()
        for path in names:
            section = VERIFY_PYTEST_CONFIGS.get(path.rsplit("/", 1)[-1])
            if section is None:
                continue
            blob = git_blob(rev, path)
            body = _pytest_section(blob.decode("utf-8", "replace"), section) if blob is not None else None
            if body is None:
                continue
            m = re.search(r"(?ms)^addopts\s*[=:](.*?)(?=^[A-Za-z_][\w.-]*\s*[=:]|\Z)", body)
            mods |= {p for p in VERIFY_ADDOPTS_PLUGIN.findall(m.group(1) if m else "") if ":" not in p}
    for path in files:
        section = VERIFY_PYTEST_CONFIGS.get(path.rsplit("/", 1)[-1])
        if section is not None:
            def body(rev):
                blob = git_blob(rev, path)
                return _pytest_section(blob.decode("utf-8", "replace"), section) if blob is not None else None
            if body(base) != body(head_sha):
                out.add(path)
        if path.endswith(".py"):
            dotted = "." + path[:-3].replace("/", ".") + "."
            if any(f".{mod}." in dotted or f".{mod}.__init__." in dotted for mod in mods):
                out.add(path)
    return out


def fix_only_paths(base: str, head_sha: str) -> list[str]:
    """The test-side paths the change touches (VERIFY_TEST_INFRA, and the
    runner config and plugins of verify_runner_infra), renames split into a
    deletion and an addition, so both ends are set back."""
    out = git("diff", "--name-only", "--no-renames", f"{base}...{head_sha}", cwd=CTX.REPO, check=False)
    files = [f for f in out.splitlines() if f]
    runner = verify_runner_infra(base, head_sha, files)
    return [f for f in files if VERIFY_TEST_INFRA.search(f) or f in runner]


def verify_mutants(job: str, runner: str, base: str, head_sha: str) -> list[dict]:
    """Every one-line mutation of the change's added non-test source
    (`mutation_candidates`, factory canary), in an order fixed by a hash of
    job and head (6.3 step 7). Test-side and instruction files are left
    out, and so are files the runner cannot load: Python for pytest, the
    rest for the Node runners (build step 5)."""
    diff = git("diff", "--no-color", "--no-ext-diff", "--no-textconv", f"{base}...{head_sha}",
               cwd=CTX.REPO, check=False)
    py = runner == "pytest"
    infra = set(fix_only_paths(base, head_sha))   # GOO-1072: the runner's plugins too
    cands = [c for c in mutation_candidates(diff)
             if not VERIFY_TEST_INFRA.search(c["file"]) and c["file"] not in infra
             and not VERIFY_INSTRUCTION_FILES.search(c["file"])
             and c["file"].endswith(".py") == py]
    return sorted(cands, key=lambda c: hashlib.sha256(
        f"{job}\0{head_sha}\0{c['file']}\0{c['line']}\0{c['op']}".encode()).hexdigest())


def apply_mutant(tree: Path, head_sha: str, c: dict) -> str | None:
    """Write the mutated file into the confirmation's head worktree, from
    the head's own blob (never from the tree a sandboxed run wrote). Returns
    why it was not applied, or None."""
    blob = git_blob(head_sha, c["file"])
    if blob is None:
        return "the file is not in the head"
    lines = blob.decode("utf-8", "surrogateescape").split("\n")
    n = int(c["line"])
    if n < 1 or n > len(lines) or lines[n - 1].rstrip("\r") != c["before"].rstrip("\r"):
        return "the line does not match the file"
    cr = "\r" if lines[n - 1].endswith("\r") else ""
    lines[n - 1] = c["after"].rstrip("\r") + cr
    safe_write(tree, c["file"], "\n".join(lines).encode("utf-8", "surrogateescape"))
    return None


def run_controls(job: str, key: str, rec: dict, runner: str, hwt: Path, store: Path,
                 files: list[str], targets: list[str], venv: Path | None, envdir: Path, ev: Path,
                 wall: float, flips: list[str], timed_out: bool) -> tuple[dict, str | None]:
    """The fix-only tree and the mutants (8.4; 6.3 steps 6 and 7), each one
    invocation of the frozen reproduction in the confirmation's head
    worktree, set back afterwards. `timed_out`: an earlier step was dropped
    for time, so these are too. Returns (controls, tampered reason)."""
    head_sha = rec["head"]
    worst = control_worst(runner)
    infra = fix_only_paths(rec["base"], head_sha)
    cands = verify_mutants(job, runner, rec["base"], head_sha)
    ctl: dict = {"fix_only": None, "mutants": None, "mutant_rows": [], "mutants_killed": 0,
                 "mutants_total": 0, "mutant_candidates": len(cands)}

    def once(modified: list[str]) -> tuple[dict | None, str | None]:
        # Bytecode is validated by the source's mtime (whole seconds) and
        # size: a mutant written in the second after another one of the same
        # size would run the other's cached code. Each control starts with an
        # empty pycache (found live in build step 5).
        remove_tree(verify_private_dir(envdir) / "pycache")
        got, tampered, _ = run_side(job, key, rec, runner, "head", hwt, store / "repro", files,
                                    targets, venv, envdir, ev, 1, False, wall, modified=modified)
        return (got[-1] if got else None), tampered

    # Fix-only tree: the change's test-side files set back to the base.
    if not infra:
        ctl["fix_only"] = "not needed (the change touches no test-side file)"
    elif not flips:
        ctl["fix_only"] = "not run: the reproduction does not flip"
    elif timed_out or not control_fits(wall, worst):
        ctl["fix_only"] = "not run: time"
        timed_out = True
    else:
        on_head = [f for f in infra if git_blob(head_sha, f) is not None]
        # Only the head's paths must exist already: a file the change
        # deleted or moved may sit in a folder the head lacks, which
        # safe_write makes (no link followed) and the prune below removes
        # (fix round 1 of step 5).
        for f in on_head:
            if not _no_link_on_the_way(hwt, f):
                return ctl, f"a link on the way of {f}"
        err, link = None, None
        blobs = {f: git_blob(rec["base"], f) for f in infra}
        # Removals first: a head file where the base had a folder is gone
        # before the base's files go into that folder.
        for f in sorted(infra, key=lambda x: blobs[x] is not None):
            try:
                if blobs[f] is None:
                    # No prune: the head's file goes back into this folder.
                    safe_unlink(hwt, f, prune=False)
                else:
                    safe_write(hwt, f, blobs[f])
            except OSError as e:
                # macOS answers ENOTDIR for a link opened with O_DIRECTORY
                # and O_NOFOLLOW, the same as for a file: look which it is.
                if e.errno in (errno.ELOOP, errno.ENOTDIR) and _link_in_path(hwt, f):
                    link = f"a link on the way of {f}"
                else:
                    err = f"could not set {f} back: {e.strerror or e}"
                break
        result, tampered = (None, None) if (err or link) else once(infra)
        # The base-only files go first, with the folders made for them, so
        # a head file where the base had a folder can come back.
        for f in infra:
            if f not in on_head:
                safe_unlink(hwt, f, prune=True)
        for f in on_head:
            # The run's clean-up prunes folders it emptied; make them again
            # (no link followed) so git can put the head's file back.
            try:
                os.close(_dir_chain(hwt, f.split("/")[:-1], create=True))
            except OSError:
                pass
        why = tree_restore(hwt, head_sha, on_head)
        if link or tampered or why:
            return ctl, link or tampered or why
        if err:
            ctl["fix_only"] = f"not run: {err}"
        else:
            bad = control_failure(result, sorted(set((result or {}).get("tests") or {}) | set(flips)))
            ctl["fix_only"] = "passes" if bad is None else f"fails: {bad}"
    # Mutants: one-line mutations of the fix; killed when a flipped test
    # fails by assertion (GOO-863: a timeout or a crash is no kill). With
    # VERIFY_MUTANT_GATE a PASS needs one (decision D11).
    rows: list[dict] = []
    if not flips:
        ctl["mutants"] = "not run: the reproduction does not flip"
    elif str(ctl["fix_only"] or "").startswith("fails"):
        # The result can no longer be a PASS (row 7): the mutants, run only
        # on a would-be PASS (8.4), would spend the wall for nothing.
        ctl["mutants"] = "not run: the fix-only tree fails"
    elif not cands:
        ctl["mutants"] = "none possible"
    else:
        for c in cands[:VERIFY_MUTANTS]:
            row = {"file": c["file"], "line": c["line"], "op": c["op"], "result": None}
            rows.append(row)
            if timed_out or not control_fits(wall, worst):
                timed_out = True
                row["result"] = "not run: time"
                continue
            if not _no_link_on_the_way(hwt, c["file"]):
                return ctl, f"a link on the way of {c['file']}"
            why = apply_mutant(hwt, head_sha, c)
            if why:
                row["result"] = f"not run: {why}"
                continue
            result, tampered = once([c["file"]])
            rwhy = tree_restore(hwt, head_sha, [c["file"]])
            if tampered or rwhy:
                ctl["mutant_rows"] = rows
                return ctl, tampered or rwhy
            row["result"] = mutant_outcome(result, flips)
        ran = [r for r in rows if r["result"].startswith(("killed", "survived", "not killed"))]
        k = sum(1 for r in ran if r["result"].startswith("killed"))
        skipped = len(rows) - len(ran)
        if ran:
            ctl["mutants"] = f"killed {k} of {len(ran)}" + (f"; not run: {skipped}" if skipped else "")
        else:
            ctl["mutants"] = rows[0]["result"] if len({r["result"] for r in rows}) == 1 \
                else f"not run: {', '.join(r['result'] for r in rows)}"
        ctl.update(mutants_killed=k, mutants_total=len(ran))
    ctl["mutant_rows"] = rows
    return ctl, None


def controls_state(ctl: dict | None) -> dict | None:
    """The controls as the shared state keeps them: the two report lines
    and the mutant counts, no paths (6.7, state-design:69-71)."""
    if not isinstance(ctl, dict):
        return None
    return {"fix_only": ctl.get("fix_only"), "mutants": ctl.get("mutants"),
            "killed": int(ctl.get("mutants_killed") or 0), "total": int(ctl.get("mutants_total") or 0),
            "candidates": int(ctl.get("mutant_candidates") or 0)}


def repro_similarity(store: Path, files: list[str], base: str, head_sha: str) -> dict:
    """The reproduction file most like a test file of the change (4.6):
    difflib's ratio over the stripped non-empty lines. The helper's
    templates are left out. A report for the approver, never a gate."""
    tmpl = set(verify_templates())
    repro = [f for f in files if f not in tmpl]
    tests = [f for f in change_files(base, head_sha)
             if (TEST_FILE.search(f) or VERIFY_COMMITTED_TEST.search(f)) and SOURCE_FILE.search(f)]
    best = {"ratio": 0.0, "path": None, "repro": None, "compared": 0}
    for t in tests[:20]:
        blob = git_blob(head_sha, t)
        if blob is None or len(blob) > VERIFY_SIMILAR_MAX:
            continue
        best["compared"] += 1
        tl = [l.strip() for l in blob.decode("utf-8", "replace").splitlines() if l.strip()]
        for r in repro:
            try:
                rl = [l.strip() for l in (store / "repro" / r).read_text(errors="replace").splitlines()
                      if l.strip()]
            except OSError:
                continue
            ratio = difflib.SequenceMatcher(None, rl, tl, autojunk=False).ratio() if rl and tl else 0.0
            if ratio > best["ratio"]:
                best.update(ratio=round(ratio, 2), path=t, repro=r)
    return best


def similarity_line(sim: dict | None) -> str:
    if not isinstance(sim, dict) or "ratio" not in sim:
        return "not computed: no confirmation"
    if sim.get("path") and sim["ratio"] >= VERIFY_SIMILAR:
        return f"{sim['path']} {sim['ratio']:.2f}"
    return f"none above {VERIFY_SIMILAR:.2f}"


def node_version(deadline: float | None = None) -> str | None:
    """Node's version for the review file; ends by `deadline` (fix round 3
    of step 4)."""
    timeout = 30 if deadline is None else max(1, min(30, deadline - time.monotonic()))
    try:
        res = subprocess.run(["node", "--version"], capture_output=True, text=True, timeout=timeout,
                             env=host_node_env({"PATH": VERIFY_PATH, "HOME": str(HOME)}))
        return res.stdout.strip().lstrip("v") or None
    except (OSError, subprocess.TimeoutExpired):
        return None


def confirm_shots(results: dict, ev: Path, deadline: float | None = None) -> tuple[dict, str | None]:
    """Screenshots of the confirmation (6.3, 7): each state with an image
    from the last base and the last head invocation, the share of differing
    pixels, and whether the base invocation's health rows were clean. The
    comparison ends by `deadline` (fix round 3 of step 4)."""
    def last(side):
        return next((r for r in reversed(results.get(side) or []) if r.get("shots_dir")), None)
    b, h = last("base"), last("head")
    if not b or not h:
        return {}, None
    states = sorted(set(b.get("shots") or {}) & set(h.get("shots") or {}))
    pairs = [(s, ev / b["shots_dir"] / f"{s}.png", ev / h["shots_dir"] / f"{s}.png") for s in states]
    diffs, soft = shot_diffs(pairs, deadline)
    out = {}
    for s, before, after in pairs:
        out[s] = {"before": str(before.relative_to(ev)), "after": str(after.relative_to(ev)),
                  "before_sha": b["shots"][s], "after_sha": h["shots"][s],
                  "diff": diffs.get(s), "base_clean": bool(b.get("shots_clean"))}
    return out, soft


def file_sha(p: Path) -> str | None:
    try:
        return hashlib.sha256(p.read_bytes()).hexdigest()
    except OSError:
        return None


# --- verify-collect (section 6.3) and the review file (4.6, 7)

def read_draft(folder: Path) -> dict:
    try:
        text = (folder / "draft.md").read_text(errors="replace")
    except OSError:
        return {"claim": None, "observes": None, "text": ""}
    lines = text.split("\n")
    original = fenced_lines(lines, DRAFT_HEADING)

    # Count newlines only since the preceding match. As in the original
    # reading, use the first match if there is no unfenced one.
    def first(pattern: str, fenced, fallback: bool = True) -> re.Match | None:
        found, row, at = None, 0, 0
        for m in re.finditer(pattern, text):
            row, at = row + text.count("\n", at, m.start()), m.start()
            if fenced[row] is None:     # the container reading stopped here
                return None
            if not fenced[row]:
                return m
            found = found or m
        return found if fallback else None

    claim = r"(?m)^CLAIM:\s*(PASS|CHANGES|INCONCLUSIVE)\b"
    observes = r"(?m)^OBSERVES:\s*(.+)$"
    m = first(claim, original)
    o = first(observes, original)
    # Only a proven, visible non-PASS can displace a PASS. Never promote
    # a PASS, change one non-PASS to another or promote a fenced fallback.
    if m and m[1] == "PASS":
        code, _ = _item_fences(lines)
        real = first(claim, code, fallback=False)
        if real and real[1] != "PASS":
            m, o = real, first(observes, code) or o
    # GOO-910 (4): kept whole; the review cuts it after the scrub
    # (observes_line), so no cut splits a secret.
    return {"claim": m.group(1) if m else None, "observes": o.group(1).strip() if o else None,
            "text": text}


def observes_line(text: str | None, where: str = "the draft") -> str:
    """GOO-910 (4): the review's `OBSERVES:` value, the draft's or
    repro.json's (`where` names it in the cut notice), cleaned as
    agent_text cleans other draft text, on one line and, notice included,
    at most VERIFY_DIFF_LINE_MAX characters. Before, the draft's was copied
    raw and repro.json's was cut to 300 before any scrub; the
    `no-committed-test` finding quoted repro.json's raw, newlines too."""
    limit = VERIFY_DIFF_LINE_MAX
    while True:
        # Each turn cuts at most the notice's excess sooner: two turns, or
        # three when the count gains a digit.
        line = " ".join(agent_text(text or "-", limit, where).split()) or "-"
        if len(line) <= VERIFY_DIFF_LINE_MAX or limit <= 1:
            return line
        limit = max(1, limit - (len(line) - VERIFY_DIFF_LINE_MAX))


# Spec 1.4 (R3-1): the draft's `## Findings` and `## Notes` reach the review
# file under their own heading, for every verdict, and a PASS whose draft
# names a requirement the head breaks carries the flag `diff-finding`. The
# helper trusts only this line form (agents/factory-verifier.md), never
# prose: `DIFF-FINDING: <requirement id or quote>: <what the head does>`, at
# the start of a line (a list marker before it is allowed), outside a code
# fence, and not the template's two placeholders.
VERIFY_NOTES_HEADING = "Verifier notes from the diff (not proven by a run)"
VERIFY_DIFF_FLAG = "diff-finding"
# Strip the two parts after partitioning. A lazy body followed by optional
# whitespace retries every suffix of a long run of internal spaces.
VERIFY_DIFF_LINE = re.compile(r"^[ \t]*(?:[-*+][ \t]+|\d+[.)][ \t]+)?DIFF-FINDING:[ \t]*(\S.*)$")
VERIFY_NOTE_MAX = 4000          # characters of one copied draft section (the rest is cut, with a notice)
VERIFY_DIFF_MAX = 10            # DIFF-FINDING lines the review lists; one is enough for the flag
VERIFY_DIFF_LINE_MAX = 300      # characters of one, as for OBSERVES and every one-line agent field
# C0 and C1 controls (an 8-bit CSI is \x9b) and the bidi embeddings,
# overrides and isolates, which can make a quoted line read otherwise.
CONTROL_CHARS = re.compile("[\x00-\x08\x0b-\x1f\x7f-\x9f\u202a-\u202e\u2066-\u2069]")
# What agent_text puts in place of a removed value; a cut never splits one.
AGENT_TEXT_MARKS = re.compile(r"<(?:secret|HOME|venv|priv|owner|email|session)>")
# GOO-821: redact the same resume commands that SESSION_LINK refuses.
# Markdown may escape the dashes and the equals sign. Up to 32 other
# options, each with at most one value, may come first (`claude --bg
# --resume <id>`); `--session-id` names a session too; the id may be quoted
# or bracketed, and the closing mark goes with it. Each option token starts
# with a dash and a value never does, so a match is read once per `claude`,
# never retried per split. The backslashes before an opening mark belong to
# it, so a run of backslashes is not read again at each length.
# An option value can join adjacent shell segments, including escaped
# quotes. Fall back to one raw token for prose such as an unquoted don't.
# Commit to one complete value to avoid retrying combinations of segments.
SESSION_VALUE_PART = r"""(?:"(?:[^"\\\r\n]|\\[^\r\n])*"|'[^'\r\n]*'|\\[^\r\n]|[^\s"'\\])"""
SESSION_OPTION_VALUE = (r"(?!\\*-)(?=(?P<session_value>" + SESSION_VALUE_PART
                        + r"+(?=\s)|\S+))(?P=session_value)")
# A flag must end at whitespace. Commit to the whole token so a failed
# match never retries every shorter prefix (also on Python before 3.11).
SESSION_OPTION = r"\\*-(?=(?P<session_flag>\S+))(?P=session_flag)"
SESSION_RESUME = (r"\b(?i:claude)(?:\s+" + SESSION_OPTION + r"(?:\s+" + SESSION_OPTION_VALUE + r")?){0,32}?"
                  r"\s+(?:(?:\\*-){2}(?:resume|session\\*[-_]id)|\\*-r)(?:\\*=|\s+(?:--\s+)?)"
                  r"(?:\\*[\"'`<\[({“‘«])?(?:[0-9a-fA-F]|\\*-){36}\b(?:\\*[\"'`>\])}”’»])?")
# A Claude Code session link or id, the whole of it (SESSION_LINK finds one).
SESSION_TEXT = re.compile(r"(?:https?://)?claude\.ai/code/session[^\s)>\]\"'`]*|\bsession_01[0-9A-Za-z]{18,}\b"
                          r"|" + SESSION_RESUME)
# GOO-824: CommonMark's code fence at the top level. An opening line is
# three or more backticks or tildes after at most three spaces (a backtick
# fence's info string holds no backtick); the closing line is the same
# character, at least as many, after at most three spaces, and nothing but
# spaces after them.
FENCE_OPEN = re.compile(r"^ {0,3}(`{3,}|~{3,})(.*)$")
FENCE_CLOSE = re.compile(r"^ {0,3}(`{3,}|~{3,})[ \t]*$")
# Spec 1.4.1's fence line, for its per-section flag read (_section_reading).
FENCE_LINE = re.compile(r"^ {0,3}(```|~~~)")
# GOO-824: a block quote's `>` and a list item's marker (`-`, `*`, `+`, or
# up to nine digits and `.` or `)`, then spaces), which _container_lines
# takes off a line so a fence opened inside one is read.
CONTAINER_QUOTE = re.compile(r" {0,3}> ?")
CONTAINER_ITEM = re.compile(r" {0,3}(?:[-*+]|\d{1,9}[.)])[ \t]+(?=\S)")
PLACEHOLDER = re.compile(r"<[^<>]*>")
# Spec 1.4.1 (review minors): a `## ` line of a draft opens a section, as
# `section()` reads it; same-named sections are read together. GOO-824: not
# a `## ` line inside a code fence (fenced_lines).
DRAFT_HEADING = re.compile(r"^##[ \t](.*)$")
# A level one or two heading can also end Reproduction for flags alone.
REPRODUCTION_END = re.compile(r"^ {0,3}#{1,2}(?: |$)")
DRAFT_OWN = ("Reproduction", "Findings", "Notes")   # the template's own sections
VERIFY_EXTRA_MAX = 5            # other draft sections the notes copy (each cut like one section)
VERIFY_TITLE_MAX = 80           # characters of an other section's title in the notes


def agent_text(text: str, limit: int, where: str = "the draft") -> str:
    """Agent prose the helper copies into a review file (spec 1.4, R3-1),
    cleaned the way the helper cleans every other agent text it keeps:
    colour codes, C0 and C1 control characters and bidi controls go, the
    session's secrets and secret shapes become `<secret>` (scrub_secrets,
    scrub_shapes, as for the logs the agent reads; first, so no later step
    can split a secret), a venv or private store path becomes `<venv>` or
    `<priv>` and the owner's home `<HOME>` (scrub_log's forms; any other
    macOS or Linux home too), the owner's account name `<owner>`, a session
    link or id `<session>` and an email address that `scan` would refuse
    `<email>`, and the text is cut to `limit` characters with a notice
    (naming `where` the rest is). The cut never splits one of these marks."""
    text = CONTROL_CHARS.sub("", ANSI.sub("", text.replace("\r\n", "\n").replace("\r", "\n")))
    for root, mark in ((VENVS, "<venv>"), (VERIFY_PRIV, "<priv>")):
        for form in sorted(_path_forms(root), key=len, reverse=True):
            text = re.sub(re.escape(form) + r"/[^/\s\"'<>:`]+", mark, text)
    for form in sorted(_path_forms(HOME), key=len, reverse=True):
        text = text.replace(form, "<HOME>")
    text = re.sub(r"/Users/[A-Za-z0-9._-]+|/home/[A-Za-z0-9._-]+(?=/)", "<HOME>", text)
    text = re.sub(r"-Users-[A-Za-z0-9._]+-", "-<HOME>-", text)
    text = scrub_shapes(scrub_secrets(text))
    if len(OWNER_NAME) >= 5:
        text = re.sub(re.escape(OWNER_NAME), "<owner>", text, flags=re.I)
    text = SESSION_TEXT.sub("<session>", text)
    text = email_sub(lambda m: m.group(0) if EMAIL_OK.fullmatch(m.group(0)) else "<email>", text)
    text = text.strip()
    if len(text) > limit:
        cut = limit
        for m in AGENT_TEXT_MARKS.finditer(text, max(0, limit - 16), limit + 16):
            if m.start() < cut < m.end():
                cut = m.start()
        text = text[:cut].rstrip() + f"\n[cut: {len(text) - cut} more characters in {where}]"
    return text


def _fence_opening(line: str) -> tuple[str, int] | None:
    """A CommonMark opening line's (character, length), else None."""
    m = FENCE_OPEN.match(line)
    if m and not (m.group(1)[0] == "`" and "`" in m.group(2)):
        return m.group(1)[0], len(m.group(1))
    return None


def _fence_closes(line: str, fence: tuple[str, int]) -> bool:
    m = FENCE_CLOSE.match(line)
    return bool(m) and m.group(1)[0] == fence[0] and len(m.group(1)) >= fence[1]


def _fences_closed(lines: list[str], first: bool) -> list[bool]:
    """For each line, whether a fence it opens is closed. With `first`: the
    first later line that starts like a fence of its character with at
    least as many markers (FENCE_OPEN, any info string) is a closing line
    (FENCE_CLOSE). Without: some later line closes it. One pass from the
    end, each line pushed and popped at most once."""
    out = [False] * len(lines)
    later: dict[str, list[tuple[int, bool]]] = {"`": [], "~": []}   # (markers, closing line), nearest last
    longest = {"`": 0, "~": 0}                                      # the longest closing line so far
    for i in range(len(lines) - 1, -1, -1):
        m = FENCE_OPEN.match(lines[i])
        if not m:
            continue
        c, k = m.group(1)[0], len(m.group(1))
        closing = bool(FENCE_CLOSE.match(lines[i]))
        if first:
            stack = later[c]
            while stack and stack[-1][0] < k:   # too short for this line, so for any line before it
                stack.pop()
            out[i] = bool(stack) and stack[-1][1]
            stack.append((k, closing))
        else:
            out[i] = longest[c] >= k
            if closing:
                longest[c] = max(longest[c], k)
    return out


def _fence_read(lines: list[str], heading: re.Pattern | None, first: bool) -> list[bool]:
    """fenced_lines without the wrapper rule."""
    closed = _fences_closed(lines, first) if heading is not None else None
    out: list[bool] = []
    fence: tuple[str, int] | None = None
    held = True                 # the open fence keeps its `## ` lines inside it
    for i, line in enumerate(lines):
        if fence and not held and heading.match(line):
            fence = None
        if fence:
            out.append(True)
            if _fence_closes(line, fence):
                fence = None
            continue
        fence = _fence_opening(line)
        held = closed is None or closed[i]
        out.append(fence is not None)
    return out


def fenced_lines(lines: list[str], heading: re.Pattern | None = None, first: bool = True) -> list[bool]:
    """GOO-824: for each line, whether it is in a code fence, the fence's
    own opening and closing lines included (FENCE_OPEN, FENCE_CLOSE).
    Without `heading`: CommonMark's reading.

    With `heading` (a draft's `## ` line), each fence is one of two kinds,
    decided once, at its opening line (_fences_closed):
    - a closed fence is read as CommonMark reads it: every line up to its
      closing line is inside it, a line `heading` matches too;
    - any other fence ends at its closing line or at the next line
      `heading` matches, whichever comes first; that line is outside it.
    `first` says which fences are closed:
    - True, the section reading: the first later line that starts like a
      fence of the same character with at least as many markers is a
      closing line. A line of the other character, or with fewer markers
      (a code block inside a longer or a tilde fence), cannot close the
      fence and does not count. A line with an info string does: it opens a
      later code block, so the fence was left open, and that block's
      closing line must not close it.
    - False, the first GOO-824 reading, kept for the flag read: some later
      line closes it.
    The section reading also reads a draft wrapped whole in one fence (its
    first non-blank line opens the fence, and that fence first closes on
    its last non-blank line), as the agent file shows the template, inside
    the fence: the two fence lines are fenced, the lines between them are
    read as a draft of their own."""
    if heading is not None and first:
        filled = [i for i, x in enumerate(lines) if x.strip()]
        fence = _fence_opening(lines[filled[0]]) if filled else None
        if fence:
            a = filled[0]
            end = next((j for j in range(a + 1, len(lines)) if _fence_closes(lines[j], fence)), None)
            if end == filled[-1]:
                return ([False] * a + [True] + _fence_read(lines[a + 1:end], heading, first)
                        + [True] + [False] * (len(lines) - end - 1))
    return _fence_read(lines, heading, first)


def _container_lines(lines: list[str]) -> list[str]:
    """Original nested flag reading, independent of the container scan.
    Keep section fences intact. Stripping only a nested closer's indent
    can make it an opener when the section fence hid the nested marker.
    Advance offsets over prefixes so each line is copied only once."""
    out, indent = [], 0
    for line, fenced in zip(lines, fenced_lines(lines, DRAFT_HEADING)):
        if fenced or not line.strip():
            out.append(line)
            continue
        pos = 0
        while m := CONTAINER_QUOTE.match(line, pos):
            pos = m.end()
        if indent and line[pos:pos + indent].isspace():
            pos += indent
        else:
            indent = 0
        while m := CONTAINER_ITEM.match(line, pos):
            indent += m.end() - pos
            pos = m.end()
        out.append(line[pos:])
    return out


def _item_fences(lines: list[str], *, unwrap: bool = False,
                 wrapped: bool = False) -> tuple[list[bool | None], list[bool]]:
    """A separate, conservative reading of a prefix of the draft.

    Return code membership (None from the first uncertain line on) and
    the only rows eligible for subtraction from the original flag reads.
    Those are inside a fence cut short by its container or the following
    block whose opener could have been taken for that fence's closer.
    Exclusions are provisional until the next visible section heading or
    EOF. Never use the draft's heading recovery to establish either span.
    """
    code: list[bool | None] = [None] * len(lines)
    examples = [False] * len(lines)
    if any("\r" in line for line in lines):
        return code, examples  # a direct caller may have unnormalised newlines
    if unwrap:
        # Only the flags read a whole-draft wrapper from the inside.
        filled = [i for i, x in enumerate(lines) if x.strip(" \t")]
        top = _fence_opening(lines[filled[0]]) if filled else None
        if top:
            a = filled[0]
            end = next((j for j in range(a + 1, len(lines)) if _fence_closes(lines[j], top)), None)
            if end == filled[-1]:
                code[a + 1:end], examples[a + 1:end] = _item_fences(lines[a + 1:end], wrapped=True)
                return code, examples

    section = 0

    def uncertain():
        # The original readings may see only the example and miss a real
        # finding after the scan stops. Keep their flags in this section.
        examples[section:] = [False] * (len(lines) - section)
        return code, examples

    stack: list[int] = []   # -1 for a quote, otherwise the item's width
    start = 0               # opening row of the current fence
    fence = pending = None   # current fence and the last one cut short
    paragraph = empty_item = paired = False
    # A wrapper alone cannot expose an example. Only add findings inside
    # it after a complete paired block has shown the container error.
    prose = None if wrapped else False
    for i, line in enumerate(lines):
        if fence and not stack:
            # Nothing, including an info string, HTML or a heading, can
            # interrupt a top-level fence before its actual closing line.
            code[i] = True
            if _fence_closes(line, fence):
                if paired:
                    prose = False
                fence = None
            elif DRAFT_HEADING.match(line) or FENCE_LINE.match(line):
                # The per-section reading can expose later lines for a
                # reason independent of the container. Keep those flags.
                paired = False
            else:
                examples[i] = paired
            continue
        if "\t" in line:
            return uncertain()  # do not guess partial tabs in container prefixes
        pos = depth = 0
        for width in stack:
            if width < 0:
                quote = CONTAINER_QUOTE.match(line, pos)
                if not quote:
                    break
                pos = quote.end()
            elif line.startswith(" " * width, pos):
                pos += width
            elif not line[pos:].strip(" "):
                # A blank continues list items, but not an unmarked quote.
                # Bound nesting below so this also costs constant time.
                pass
            else:
                break
            depth += 1
        rest = line[pos:]
        blank = not rest.strip(" ")
        if empty_item and blank:
            return uncertain()  # an empty item followed by a second blank
        empty_item = False
        if fence:
            if depth == len(stack):
                code[i] = True
                if _fence_closes(rest, fence):
                    fence = None
                continue
            # The first unprefixed line belongs to the enclosing block.
            # Do not consume it as a closer, even if it looks like one.
            examples[start:i] = [True] * (i - start)
            pending, fence = fence, None
        if depth < len(stack) and paragraph and not blank:
            # Plain prose can lazily continue a paragraph. An outdented
            # fence or ATX heading interrupts it. Leave other cases alone.
            if re.match(r" {0,3}[a-zA-Z]", rest):
                code[i] = prose
                continue
            if not (_fence_opening(rest) or DRAFT_HEADING.match(rest)):
                return uncertain()
        del stack[depth:]
        if blank:
            code[i] = prose
            paragraph = False
            continue

        # Accept only unambiguous markers. The bound also keeps us inside
        # the CommonMark oracle's nesting limit (two levels per list).
        while len(stack) < 8:
            quote = CONTAINER_QUOTE.match(line, pos)
            if quote:
                stack.append(-1)
                pos = quote.end()
            else:
                item = ITEM_MARK_AT.match(line, pos)
                if not item:
                    break
                if len(item[2]) > 4 or ITEM_BREAK_AT.match(line, pos):
                    return uncertain()
                empty_item = item.end() == len(line)
                if paragraph and (empty_item or item[1] not in (None, "1")):
                    return uncertain()
                if empty_item and item[2]:
                    return uncertain()
                stack.append(item.end() - pos + int(empty_item))
                pos = item.end()
            paragraph = False
        else:
            return uncertain()
        rest = line[pos:]
        marks = _fence_opening(rest)
        if marks:
            start, fence = i, marks
            paired = not stack and pending is not None and _fence_closes(line, pending)
            pending = None
            paragraph = False
            code[i] = True
        elif not rest.strip(" ") or re.match(r"^ {0,3}#{1,6}(?: |$)", rest):
            paragraph = False
            code[i] = prose
            if DRAFT_HEADING.match(line):
                section = i + 1
                pending = None
            if REPRODUCTION_END.match(line):
                # Track Reproduction even before a wrapper permits additions.
                code[i] = False
        elif re.match(r"^ {0,3}(?:[(`]|(?:\*\*|_)?[a-zA-Z0-9])", rest):
            paragraph = True
            code[i] = prose
        elif not stack and (re.fullmatch(r"<!--[^<>]*-->", rest)
                            or (re.fullmatch(r"</?(?:details|summary|div|p)>", rest, re.I)
                                and i + 1 < len(lines) and not lines[i + 1])):
            # A complete comment or a one-line block ends here. Never
            # remove individual fence or heading markers from HTML.
            paragraph = False
            pending = None
            code[i] = True
        else:
            return uncertain()  # HTML, references, ambiguous indentation, etc.
    if fence and stack:  # EOF ends the item too
        examples[start:] = [True] * (len(lines) - start)
    return code, examples


ITEM_BREAK_AT = re.compile(r" {0,3}(?:(?:\* *){3,}|(?:- *){3,}|(?:_ *){3,})$")
ITEM_MARK_AT = re.compile(r" {0,3}(?:[-*+]|([0-9]{1,9})[.)])( +|$)")


def _example_offsets(lines: list[str], examples: list[bool]) -> bytearray:
    """Include stripped section starts and splitlines() within a code row."""
    excluded = bytearray()
    for line, example in zip(lines, examples):
        excluded.extend((b"\1" if example else b"\0") * (len(line) + 1))
    return excluded


def draft_fences(lines: list[str], first: bool = True, nested: bool = False) -> list[bool]:
    """Keep the original fence pairings, even when the extra read disagrees."""
    return fenced_lines(_container_lines(lines) if nested else lines, DRAFT_HEADING, first)


def draft_parts(text: str, first: bool = True,
                nested: bool = False) -> list[tuple[str | None, list[tuple[str, bool, int]]]]:
    """The draft in one pass (GOO-824): split at each `## ` line outside a
    code fence, each line with whether it is fenced and where it starts in
    the text. The first part, titled None, holds the lines before the first
    section. Before GOO-824 every `## ` line split, a fenced one too, and
    each section read its fences on its own: a DIFF-FINDING line after a
    fenced `## ` line and the fence's closing line read as fenced, gave no
    flag and still reached the notes. `first` picks the reading
    (fenced_lines): the section reading, which the sections come from, or
    the first GOO-824 one, which only the flag read still uses. `nested`
    (the flag read only) reads the lines from _container_lines. The lines
    and section headings themselves stay as written."""
    # Split at \n only, as section() and markdown do: splitlines() would also
    # break at \x0c or U+2028 and let such a character hide a `## ` line
    # from the flag read (1.4.1 review minor).
    lines = text.split("\n")
    parts: list[tuple[str | None, list[tuple[str, bool, int]]]] = [(None, [])]
    pos = 0
    for line, fenced in zip(lines, draft_fences(lines, first, nested)):
        m = None if fenced else DRAFT_HEADING.match(line)
        if m:
            parts.append((m.group(1).strip(), []))
        else:
            parts[-1][1].append((line, fenced, pos))
        pos += len(line) + 1
    return parts


def draft_sections(text: str) -> tuple[str, list[tuple[str, str]]]:
    """A draft split at its `## ` lines (spec 1.4.1): the text before the
    first one, and each section's (title, body) in draft order, stripped,
    a title as written (`## Findings (diff)` is not `Findings`). Every
    `## ` line outside a code fence opens a section (draft_parts)."""
    parts = draft_parts(text)
    return ("\n".join(x[0] for x in parts[0][1]).strip(),
            [(t or "", "\n".join(x[0] for x in b).strip()) for t, b in parts[1:]])


def _empty_note(text: str) -> bool:
    return text.strip().lower() in ("", "-", "none", "none.")


def unheaded(text: str) -> str:
    """Agent text the review shows unquoted (the Reproduction): a line that
    would open a markdown heading outside a code fence gets a `\\` before
    its `#` (spec 1.4.1: a heading in the draft never opens one in the
    review). GOO-824: a `## ` line inside a fence can reach here now
    (draft_sections splits only outside fences), and gets one too:
    `section()` reads the review's `## ` lines without fences."""
    lines = text.splitlines()
    out = []
    for line, fenced in zip(lines, fenced_lines(lines)):
        if (not fenced and re.match(r" {0,3}#", line)) or DRAFT_HEADING.match(line):
            line = re.sub(r"^( {0,3})#", r"\1\\#", line)
        out.append(line)
    return "\n".join(out)


def draft_named(draft: dict, title: str) -> str | None:
    """Every `## <title>` section of the draft (exactly that title), joined
    in draft order; None when there is none (spec 1.4.1: a second
    `## Findings` is read too). An empty or `None.` one adds nothing."""
    secs = [b for t, b in draft_sections(draft.get("text") or "")[1] if t == title]
    if not secs:
        return None
    return "\n\n".join(b for b in secs if not _empty_note(b)) or secs[0]


def draft_diff_findings(draft: dict) -> list[str]:
    """The draft's `DIFF-FINDING:` lines (the requirement and what the head
    does), cleaned and clipped; at most VERIFY_DIFF_MAX. Spec 1.4.1: read
    from every section but `## Reproduction` (any title, every same-named
    one) and from the lines before the first section, so a line under
    `## Findings (diff)` still flags. A line without both parts is not the
    form, nor a line inside a code fence (an example), nor the template
    line copied with its two `<...>` placeholders.

    Keep all four original readings independent. Only after they have
    chosen their sections and fence pairs can the container scan exclude
    a known example or contribute an additional finding.
    """
    text = draft.get("text") or ""
    if "DIFF-FINDING:" not in text:
        return []
    rows = text.split("\n")
    code, examples = _item_fences(rows, unwrap=True)
    excluded = _example_offsets(rows, examples)
    extra: dict[int, str] = {}
    after_reproduction: dict[int, str] = {}
    found: dict[int, str] = {}

    def record(target: dict[int, str], pos: int, line: str):
        if pos in found:
            return
        m = VERIFY_DIFF_LINE.match(line)
        if not m:
            return
        req, sep, what = m.group(1).partition(": ")
        if not sep or not req.strip() or not what.strip():
            return
        if PLACEHOLDER.fullmatch(req.strip()) and PLACEHOLDER.match(what.strip()):
            return
        target[pos] = f"{req.strip()}: {what.strip()}"

    def record_line(target: dict[int, str], pos: int, line: str):
        # Only LF starts a Markdown line. As before, splitlines() can
        # still expose a finding after a form feed or Unicode separator.
        for part in line.splitlines(True):
            record(target, pos, part.splitlines()[0])
            pos += len(part)

    for first, nested in ((True, False), (False, False), (True, True)):
        for title, lines in draft_parts(text, first, nested):
            if title == "Reproduction":
                continue
            for line, fenced, pos in lines:
                if not fenced:
                    record_line(found, pos, line)
    for pos, line in _section_reading(text, include_examples=True):
        record(found, pos, line)

    has_examples = any(examples)
    unread: dict[int, str] = {}
    pos = 0
    additions: dict[int, str] | None = extra
    for line, fenced in zip(rows, code):
        if fenced is False:
            heading = DRAFT_HEADING.match(line)
            if heading:
                additions = None if heading[1].strip() == "Reproduction" else extra
            elif additions is None and REPRODUCTION_END.match(line):
                additions = after_reproduction
            elif additions is not None:
                record_line(additions, pos, line)
        elif fenced is None and has_examples and "DIFF-FINDING:" in line:
            # A later section can have its own fence mismatch. Lines no
            # reading saw can veto an exclusion, never add a finding.
            record_line(unread, pos, line)
        pos += len(line) + 1

    # A real duplicate keeps the example's place at the cap, but appears
    # at the real line's position. Never reserve space for an example alone.
    # The list holds cleaned text, so an example and a real line are the
    # same finding when they clean to the same text, whatever the raw
    # lines hold. Repeated copies need only one scrub.
    cleaned: dict[str, str] = {}

    def clean(raw: str) -> str:
        if raw not in cleaned:
            cleaned[raw] = agent_text(raw, VERIFY_DIFF_LINE_MAX).replace("\n", " ")
        return cleaned[raw]

    visible: dict[str, int] = {}
    if has_examples:
        for reading in (found, extra):
            for pos, raw in reading.items():
                if not excluded[pos]:
                    value = clean(raw)
                    visible[value] = min(pos, visible.get(value, pos))

    # Preserve a possible match, or all the original flags if removing
    # the examples would leave an unread finding with no flag at all.
    unresolved = {clean(raw) for raw in unread.values()}
    keep_originals = bool(unresolved and not visible)
    # A heading that only ends Reproduction for flags cannot reserve an
    # example's place above or displace a finding the scan already saw.
    chosen: dict[str, int] = {}
    for reading in (found, extra, after_reproduction):
        for pos in sorted(reading):
            drop = excluded[pos] and not keep_originals
            if drop and not visible and not unresolved:
                continue  # nothing it could match: no scrub needed
            value = clean(reading[pos])
            if drop:
                if value in visible:
                    pos = visible[value]
                elif value not in unresolved:
                    continue
            chosen[value] = min(pos, chosen.get(value, pos))
            if len(chosen) == VERIFY_DIFF_MAX:
                break
        if len(chosen) == VERIFY_DIFF_MAX:
            break
    return sorted(chosen, key=chosen.get)


def _section_reading(text: str, *, include_examples: bool = False):
    """Spec 1.4.1's flag read, which GOO-824's whole-draft reads add to:
    the draft split at every `## ` line (a fenced one too), each section
    but `## Reproduction` stripped and its fences read on their own
    (FENCE_LINE), its lines split by splitlines(). Yields (where the line
    starts in the text, the line) for each line outside a fence. The
    combined flag read defers exclusions until it has all four readings."""
    excluded = None
    if not include_examples:
        rows = text.split("\n")
        excluded = _example_offsets(rows, _item_fences(rows, unwrap=True)[1])
    spans, title, start, pos = [], None, 0, 0
    for line in text.split("\n"):
        m = DRAFT_HEADING.match(line)
        if m:
            spans.append((title, start, max(start, pos - 1)))
            title, start = m.group(1).strip(), pos + len(line) + 1
        pos += len(line) + 1
    spans.append((title, start, len(text)))
    for title, a, b in spans:
        if title == "Reproduction":
            continue
        body = text[a:b]
        pos = a + len(body) - len(body.lstrip())
        fence = None
        for part in body.strip().splitlines(True):
            line, at, pos = part.splitlines()[0], pos, pos + len(part)
            f = FENCE_LINE.match(line)
            if f:
                fence = None if fence == f.group(1) else (fence or f.group(1))
            elif not fence and (excluded is None or not excluded[at]):
                yield at, line


def verify_flags(v: dict, draft: dict) -> list[str]:
    """Flags of a result (spec 1.4): `diff-finding` on a PASS whose draft
    names a requirement the head breaks. Never changes the verdict."""
    return [VERIFY_DIFF_FLAG] if v.get("verdict") == "PASS" and draft_diff_findings(draft) else []


def verifier_notes(draft: dict, v: dict) -> list[str]:
    """The `## Verifier notes from the diff (not proven by a run)` section
    (spec 1.4, R3-1): the draft's Findings and Notes, cleaned, each line
    quoted (`> `) so the copy can open no section, fence or header line of
    its own. A CHANGES claim the runs do not support is named as such.
    Spec 1.4.1: every same-named section is read, and each other `## `
    section of the draft (at most VERIFY_EXTRA_MAX) is copied the same way,
    named by its cleaned title inside a `From the draft's section` line."""
    body = draft.get("text") or ""
    out = [f"## {VERIFY_NOTES_HEADING}"]
    diff = draft_diff_findings(draft)
    if diff:
        if v.get("verdict") == "PASS":
            out.append(f"Flag `{VERIFY_DIFF_FLAG}` (the `FLAG:` line above): the draft names a "
                       "requirement the head breaks, read in the diff. No run tested it, so this "
                       "PASS is not a clean PASS: a human reads the lines below.")
        else:
            out.append("The draft names a requirement the head breaks, read in the diff:")
        out += [f"- DIFF-FINDING: {x}" for x in diff]   # one line each: no heading, fence or header
    copied = False
    for title in ("Findings", "Notes"):
        text = draft_named(draft, title)
        if text is None or _empty_note(text):
            continue
        clean = agent_text(text, VERIFY_NOTE_MAX)
        lead = ("The draft's finding, not supported by the runs:"
                if title == "Findings" and draft.get("claim") == "CHANGES" and v["verdict"] != "CHANGES"
                else None)
        out += ["", f"From the draft's {title}:" + (f" {lead}" if lead else "")]
        out += [f"> {x}".rstrip() for x in clean.splitlines()]
        copied = True
    # Spec 1.4.1: any other `## ` section of the draft is copied too, named
    # by its title (cleaned, one line, inside a sentence: never a heading).
    other = [(t, b) for t, b in draft_sections(body)[1] if t not in DRAFT_OWN]
    for title, text in other[:VERIFY_EXTRA_MAX]:
        name = " ".join(agent_text(title, VERIFY_TITLE_MAX).split()).replace('"', "'") or "(untitled)"
        clean = agent_text(text, VERIFY_NOTE_MAX) or "(empty)"
        out += ["", f'From the draft\'s section "{name}":']
        out += [f"> {x}".rstrip() for x in clean.splitlines()]
        copied = True
    if len(other) > VERIFY_EXTRA_MAX:
        out += ["", f"From the draft's other sections: {len(other) - VERIFY_EXTRA_MAX} more, "
                    "not copied (see the draft)."]
    if not copied and not diff:
        out.append("None.")
    return out + [""]


# `{observes}` is repro.json's, through observes_line (GOO-910 (4)): cleaned
# as agent_text cleans, cut after it and on one line, so it opens no line
# of its own in the review's `## Findings`.
NO_COMMITTED_TEST = ("The change has no committed regression test. Add one to the repo that "
                     "fails without the fix and passes with it. The verifier's reproduction is "
                     "`{where}{path}`; it asserts: `{observes}`.")


def verify_copy_where(key) -> str:
    """Where the copies of a result live, relative to the job folder; a
    backtest keeps them in its own folder (build step 5)."""
    return "" if str(key) == VERIFY_BACKTEST_KEY else f"verify/round-{key}/"


VERIFY_ENV_BLOCKED = "env-blocked"   # spec 1.3 (F2): the `why` prefix; never a RETRY


def env_blocked_what(rec: dict) -> str | None:
    """Spec 1.3 (F2): what voided the attempt, when every red-phase run of
    it was voided by a call blocked outside every test (the counted
    result's `env_blocked`, set by classify_pytest and classify_vitest);
    else None. One red run whose results carry no such call is enough for
    None: the agent's own reproduction may then be at fault."""
    reds = [r for r in rec.get("runs") or [] if isinstance(r, dict) and r.get("phase") == "red"]
    if not reds or any(r.get("outcome") != "not red" for r in reds):
        return None
    what = None
    for run in reds:
        # Review minor (1.3): every result of the run must be voided; one
        # clean result means the reproduction itself may be at fault.
        results = run.get("results") or []
        hits = [x.get("env_blocked") if isinstance(x, dict) else None for x in results]
        if not hits or not all(isinstance(h, str) and h for h in hits):
            return None
        what = what or hits[0]
    return what


def attempt_costs(rec: dict, tokens: int | None, agent_secs: int | None) -> tuple[list, int | None, int | None]:
    """Spec 1.3 (F3): the per-attempt costs (the ones a RETRY kept on the
    record, then this attempt's) and their sums; a sum is None when no
    attempt gave that number."""
    costs = [c for c in rec.get("attempt_costs") or [] if isinstance(c, dict)]
    costs.append({"attempt": rec.get("attempts"), "tokens": tokens, "agent_secs": agent_secs})

    def total(k):
        vals = [c[k] for c in costs if isinstance(c.get(k), int) and not isinstance(c.get(k), bool)]
        return sum(vals) if vals else None
    return costs, total("tokens"), total("agent_secs")


def verify_verdict(rec: dict) -> dict:
    """The final verdict from the counted results (table of section 4.6).
    The draft never enters it."""
    pin = rec.get("pin") or {}
    conf = rec.get("confirm") or {}
    runs = rec.get("runs") or []
    if rec.get("state") == "tampered" or conf.get("tampered") or any(
            r.get("outcome") == "tampered" for r in runs):
        return {"verdict": "INCONCLUSIVE", "why": "tampered", "row": 1, "flips": [], "failing": []}
    if not conf.get("results"):
        why = conf.get("none") or "no-run"
        eb = env_blocked_what(rec) if why == "base-not-reproduced" else None
        if eb:
            # Spec 1.3 (F2): the base did not fail for the reproduction's
            # reasons; the environment voided every red run.
            return {"verdict": "INCONCLUSIVE", "why": f"{VERIFY_ENV_BLOCKED}: {eb}", "row": 2,
                    "flips": [], "failing": [],
                    "detail": "every red run was voided by a call blocked outside every test"}
        return {"verdict": "INCONCLUSIVE", "why": why if why == "base-not-reproduced" else "no-run",
                "row": 1 if why != "base-not-reproduced" else 2, "flips": [], "failing": []}
    red, green = agent_counted(rec)
    if not green:
        # Section 4.5: the counted head results are the agent's green phase
        # and the confirmation's. Without a green phase half are missing, so
        # the confirmation alone never makes a PASS (fix round 1).
        return {"verdict": "INCONCLUSIVE", "why": "no-run", "row": 1, "flips": [], "failing": [],
                "detail": "the agent never ran the green phase of the frozen reproduction"}
    base = red + conf["results"]["base"]
    headr = green + conf["results"]["head"]
    v = verdict_rows(base, headr)
    out = {"row": v["row"], "flips": v.get("flips") or [], "failing": (v.get("failing") or [])[:5]}
    if v["row"] in (2, 3, 6):
        return {**out, "verdict": "INCONCLUSIVE", "why": v["why"], "detail": v.get("detail")}
    if v["row"] == 4:
        return {**out, "verdict": "CHANGES", "why": "still-fails",
                "finding": f"the reproduction still fails on the head: `{v.get('line') or v['test']}`"}
    if v["row"] == 5:
        return {**out, "verdict": "CHANGES", "why": "regression",
                "finding": f"`{v['test']}` passes on the base and fails on the head: "
                           f"`{v.get('line') or '-'}`"}
    # Row 7: the flip holds only with the side rules (7.: the runner, 6.: screenshots).
    if pin.get("proof") == "playwright" and rec.get("runner") != "playwright":
        return {**out, "verdict": "INCONCLUSIVE", "why": "runner-downgrade", "row": 7}
    if rec.get("runner") == "playwright" and not visible_difference(conf.get("shots") or {}):
        # Flip rule 6 (4.5): one state with an image on both sides, the two
        # differ, and the base invocation's health rows were clean.
        return {**out, "verdict": "INCONCLUSIVE", "why": "no-visible-difference", "row": 7,
                "detail": shots_detail(conf.get("shots") or {})}
    ctl = conf.get("controls") or {}
    if str(ctl.get("fix_only") or "").startswith("fails"):
        return {**out, "verdict": "INCONCLUSIVE", "why": "depends-on-test-files", "row": 7,
                "detail": f"fix-only tree {ctl['fix_only']}"}
    killed = int(ctl.get("mutants_killed") or 0)
    if str(ctl.get("fix_only") or "").startswith("not run") or (not killed and (
            ctl.get("mutants") == "not run: time"
            or any(isinstance(r, dict) and r.get("result") == "not run: time"
                   for r in ctl.get("mutant_rows") or []))):
        # GOO-863 (3): a control dropped at the confirm wall (or that could
        # not be set up) proves nothing.
        return {**out, "verdict": "INCONCLUSIVE", "why": "controls-not-run", "row": 7,
                "detail": f"fix-only tree: {ctl.get('fix_only') or '-'}; mutants: {ctl.get('mutants') or '-'}"}
    if VERIFY_MUTANT_GATE and int(ctl.get("mutant_candidates") or 0) > 0 and not killed:
        # 8.4: a PASS needs one killed mutant whenever one exists (D11; on
        # since GOO-863).
        return {**out, "verdict": "INCONCLUSIVE", "why": "no-mutant-killed", "row": 7,
                "detail": f"mutants: {ctl.get('mutants') or '-'}"}
    committed = (conf.get("committed") or {}).get("files") or []
    if not committed:
        path = (rec.get("targets") or ["repro"])[0]
        return {**out, "verdict": "CHANGES", "why": "no-committed-test", "row": 8, "flip": True,
                "finding": NO_COMMITTED_TEST.format(where=verify_copy_where(rec["key"]), path=f"repro/{path}",
                                                    observes=observes_line(rec.get("observes"), "repro.json"))}
    if VERIFY_COMMITTED_FLIP and pin.get("kind") == "bug" and not any(
            row.get("flip") for row in ((conf.get("committed") or {}).get("rows") or {}).values()):
        return {**out, "verdict": "CHANGES", "why": "no-committed-test", "row": 8, "flip": True,
                "finding": "No committed test of the change fails on the base by assertion and "
                           "passes on the head."}
    if rec.get("runner") == "playwright" and not VERIFY_PW_EVIDENCE_TRUSTED:
        # GOO-1076: the screenshot pair and the clean health rows that flip
        # rule 6 rests on are the test's own files.
        return {**out, "verdict": "INCONCLUSIVE", "why": "untrusted-evidence", "row": 7,
                "detail": "a Playwright run's screenshots and health and network rows are written "
                          "where the test can write them, so they cannot prove a PASS (GOO-1076)"}
    return {**out, "verdict": "PASS", "why": "flip", "row": 9, "flip": True}


def visible_difference(shots: dict) -> bool:
    return any(isinstance(s.get("diff"), (int, float)) and s["diff"] > 0 and s.get("base_clean")
               for s in shots.values())


def shots_detail(shots: dict) -> str:
    if not shots:
        return "no state has a screenshot on both sides"
    return "; ".join(f"{k}: " + ("base page not clean" if not s.get("base_clean") else
                                 f"difference {s.get('diff')}") for k, s in sorted(shots.items()))


def _cell(s: str | None) -> str:
    return (s or "-").replace("|", "\\|").replace("\n", " ")[:200]


def runs_table(rec: dict) -> list[str]:
    conf = rec.get("confirm") or {}
    rows = ["| Run | Side | Command | Exit | Result | Failure line |", "|---|---|---|---|---|---|"]
    cmd = f"`{conf.get('argv') or '-'}`"

    def summary(r: dict) -> tuple[str, str]:
        if r.get("invalid"):
            return f"wrong-fail: {r['invalid']}", "-"
        ts = r.get("tests") or {}
        bad = [(t, x) for t, x in ts.items() if x["status"] != "pass"]
        if not bad:
            return f"pass: {len(ts)} test(s)", "-"
        t, x = bad[0]
        name = t.split("::")[-1]
        what = x["status"] + (f" ({x['why']})" if x["status"] == "wrong-fail" and x.get("why") else "")
        return f"{what}: {name}", f"`{x.get('line')}`" if x.get("line") else "-"

    if conf.get("results"):
        counts = {"base": 0, "head": 0}
        order = []
        b, h = list(conf["results"]["base"]), list(conf["results"]["head"])
        while b or h:
            if b:
                order.append(("base", b.pop(0)))
            if h:
                order.append(("head", h.pop(0)))
        first = True
        for side, r in order:
            counts[side] += 1
            res, line = summary(r)
            label = side + (f" ({counts[side]})" if counts[side] > 1 else "")
            rows.append(f"| confirm | {label} | {cmd if first else 'same'} | {r.get('exit')} | "
                        f"{_cell(res)} | {_cell(line)} |")
            first = False
    for run in reversed(rec.get("runs") or []):
        rs = run.get("results") or []
        side = "base" if run["phase"] == "red" else "head"
        res, line = summary(rs[-1]) if rs else ("-", "-")
        same = "same" if run["repro_sha"] == rec.get("red_sha") else "same, other files"
        exits = ", ".join(str(r.get("exit")) for r in rs) or "-"
        res = f"{run.get('outcome')}: {run.get('why')}" if run.get("outcome") != "red" else res
        rows.append(f"| {run['n']} (agent, {run['phase']}) | {side} x{len(rs)} | {same} | {exits} | "
                    f"{_cell(res)} | {_cell(line)} |")
    return rows


def render_verify_review(rec: dict, v: dict, draft: dict, d: dict, mode_line: str) -> str:
    store = verify_store(rec["job"], str(rec["key"]))
    files = repro_files(store) if (store / "repro").is_dir() else []
    # GOO-908: the review shows scrubbed copies of the record and the
    # verdict; the caller computed the verdict from the raw record.
    rec, v = scrub_agent_value(rec), scrub_agent_value(v)
    conf = rec.get("confirm") or {}
    pin = rec.get("pin") or {}
    lines = [f"VERDICT: {v['verdict']}", f"HEAD: {rec['head']}", f"BASE: {rec['base']}",
             f"MODE: {mode_line}", f"PROOF: {pin.get('proof') or 'none'}",
             f"REPRO-SHA: {rec.get('red_sha') or 'none'}", f"WHY: {v['why']}",
             f"CLAIMED: {draft.get('claim') or '-'}",
             "OBSERVES: " + (observes_line(draft["observes"]) if draft.get("observes")
                             else observes_line(rec.get("observes"), "repro.json")),
             *[f"FLAG: {f}" for f in verify_flags(v, draft)], "",
             "## Runs", *runs_table(rec), ""]
    if v.get("flips"):
        lines += ["Flip: " + ", ".join(f"`{t.split('::')[-1]}`" for t in v["flips"])
                  + " fails on the base by assertion and passes on the head.", ""]
    elif v.get("detail"):
        lines += [f"Detail: {v['detail']}", ""]
    ctrl = conf.get("controls") or {}
    lines += ["## Controls", f"Fix-only tree: {ctrl.get('fix_only') or 'not run: no confirmation'}",
              f"Mutants: {ctrl.get('mutants') or 'not run: no confirmation'}"]
    for m in ctrl.get("mutant_rows") or []:
        lines.append(f"- `{m.get('file')}:{m.get('line')}` `{_cell(m.get('op'))}`: {_cell(m.get('result'))}")
    lines.append("")
    com = conf.get("committed") or {}
    lines += ["## Committed regression tests"]
    if com.get("rows"):
        for t, row in com["rows"].items():
            lines.append(f"{t}: " + ("fails on the base by assertion, passes on the head."
                                     if row.get("flip") else
                                     f"base {row.get('base')}, head {row.get('head')}."))
    elif com.get("files"):
        lines.append(", ".join(com["files"]) + f": {com.get('note') or 'not run by this runner'}.")
    else:
        lines.append("None in the change.")
    lines.append("")
    soft = list(dict.fromkeys((rec.get("soft") or []) + (conf.get("soft") or [])))
    lines += ["## Lint flags, revisions, similarity", *(soft or ["None."]),
              "Revised after the head was shown: " + ("yes, once; diff below." if rec.get("revisions")
                                                      else "no")]
    for diff in rec.get("revision_diffs") or []:
        lines += ["```diff", diff.rstrip(), "```"]
    lines += [f"Similarity to a test file of the change: {similarity_line(conf.get('similarity'))}.", ""]
    findings = [v["finding"]] if v.get("finding") else []
    # Spec 1.4 (R3-1): the draft's Findings and Notes, for every verdict,
    # under their own heading; they never change VERDICT.
    # Review minor (1.4): the agent's Reproduction text is scrubbed like the notes.
    # Spec 1.4.1: every `## Reproduction` of the draft, joined.
    repro = unheaded(agent_text(draft_named(draft, "Reproduction") or "-", VERIFY_NOTE_MAX).strip() or "-")
    lines += ["## Reproduction", repro, "",
              "## Findings", *([f"{i}. {f}" for i, f in enumerate(findings, 1)] or ["None."]), "",
              *verifier_notes(draft, v), "## Reproduction files"]
    for f in files:
        text = (store / "repro" / f).read_text(errors="replace")
        lines += [f"### {f}", "```" + ("python" if f.endswith(".py") else "ts"), text.rstrip(), "```"]
    if not files:
        lines.append("None: no reproduction was frozen.")
    vers = conf.get("versions") or {}
    lines += ["", "## Re-run", f"Base {rec['base']}, head {rec['head']}. Runner versions: "
              f"python {vers.get('python') or '-'}, pytest {vers.get('pytest') or '-'}, "
              f"node {vers.get('node') or '-'}, vitest {vers.get('vitest') or '-'}, "
              f"playwright {vers.get('playwright') or '-'}.",
              f"Plugin sha256 {conf.get('plugin_sha') or '-'}, template sha256 "
              + (", ".join(f"{k} {v}" for k, v in sorted((conf.get('templates_sha') or {}).items()))
                 or "-") + ".",
              *([("Helper files sha256: " + ", ".join(f"{k} {v}" for k, v in sorted(conf["lib_sha"].items()))
                  + ".")] if conf.get("lib_sha") else []),
              *(["Before the command, copy the helper's lib/verify_vitest_reporter.mjs to "
                 "frontend/verify-vitest-reporter.mjs (the helper writes it for each invocation "
                 "and removes it after); lib/ is the helper's own folder."]
                if vers.get("vitest") else []),
              f"Command (worktree root as the cwd, under sandbox-exec): `{conf.get('argv') or '-'}`",
              "Environment:", "```json", json.dumps(conf.get("env") or {}, indent=1, sort_keys=True),
              "```", "A reader can rebuild the files from this document, check REPRO-SHA, and run "
              "the command by hand on either Mac. A command that does it is v2.", "",
              "## Evidence", f"- {verify_copy_where(rec['key'])}evidence/ (logs, reporter files; on "
              "the job's home Mac)"]
    shots = conf.get("shots") or {}
    sdir = "screenshots/" if str(rec["key"]) == VERIFY_BACKTEST_KEY else "verify/screenshots/"
    for s in sorted(shots):
        lines.append(f"- {sdir}{s}-before.png, {sdir}{s}-after.png "
                     f"(differing pixels: {shots[s].get('diff')})")
    lines.append("")
    return "\n".join(lines)


def copy_verify_files(rec: dict, dest: Path) -> None:
    """The reproduction, repro.json, draft.md, runs.jsonl and the evidence,
    copied from the private store and the agent's folder into `dest` (a
    job's verify/round-<N>/, or a backtest's folder)."""
    job, key = rec["job"], str(rec["key"])
    folder = Path(rec["folder"])
    if dest.exists():
        shutil.rmtree(dest)
    dest.mkdir(parents=True)
    store = verify_store(job, key)
    if (store / "repro").is_dir():
        shutil.copytree(store / "repro", dest / "repro")
    for name in ("repro.json", "draft.md", "runs.jsonl"):
        if (folder / name).exists():
            shutil.copyfile(folder / name, dest / name)
    if (store / "evidence").is_dir():
        shutil.copytree(store / "evidence", dest / "evidence")


def last_run_why(rec: dict) -> str | None:
    """Spec 1.3 (F2): what the attempt's last verify-run said, as its
    last-run.json showed it, read from the helper's record (which the agent
    cannot edit): its last counted run, else its last refusal
    (`last_refused`, which run_refuse keeps; fix round 1 of the 1.3
    review: never read back from the agent's folder). One line: colour
    codes and runs of whitespace are collapsed."""
    def one_line(text: str) -> str:
        return scrub_agent_value(re.sub(r"\s+", " ", ANSI.sub("", text)).strip())[:600]   # GOO-908
    runs = [r for r in rec.get("runs") or [] if isinstance(r, dict)]
    if runs:
        r = runs[-1]
        text = f"run {r.get('n')} ({r.get('phase')}): {r.get('outcome')}: {r.get('why') or '-'}"
        if r.get("detail"):
            text += f" ({r['detail']})"
        return one_line(text)
    if isinstance(rec.get("last_refused"), str) and rec["last_refused"].strip():
        return one_line(f"refused: {rec['last_refused']}")
    return None


def collect_retry(job: str, key: str, rec: dict, v: dict, gate: bool,
                  tokens: int | None = None, agent_secs: int | None = None) -> None:
    """Section 4.6, one repair attempt: an INCONCLUSIVE in agent mode on the
    first attempt (not a by-design attempt; outside gate mode only while the
    budget says GO) is not recorded. The first attempt's files are kept for
    prior/, the env is removed, the first stdout line is `RETRY`, exit 2.

    Spec 1.3: an `env-blocked` verdict is never retried (F2: a second agent
    cannot change it); prior/why.txt adds what the last run said (F2); the
    attempt's --tokens and --agent-secs stay on the record (`attempt_costs`)
    for the collect that ends the round (F3)."""
    first = int(rec.get("attempts") or 1) < VERIFY_ATTEMPTS and not rec.get("by_design")
    if str(v.get("why") or "").startswith(VERIFY_ENV_BLOCKED + ":"):
        return
    if not (v["verdict"] == "INCONCLUSIVE" and first and (gate or budget_state().get("go"))):
        return
    folder = Path(rec["folder"])
    prior = verify_store(job, key) / "prior"
    shutil.rmtree(prior, ignore_errors=True)
    prior.mkdir(parents=True)
    if (folder / "repro").is_dir():
        shutil.copytree(folder / "repro", prior / "repro")
    for name in ("repro.json", "draft.md"):
        if (folder / name).exists():
            shutil.copyfile(folder / name, prior / name)
    said = last_run_why(rec)
    shown = scrub_agent_value(v)   # GOO-908: `detail` can quote a reporter
    (prior / "why.txt").write_text(f"The first attempt ended INCONCLUSIVE: {shown['why']}"
                                   + (f" ({shown['detail']})" if shown.get("detail") else "") + "\n"
                                   + (f"Its last verify-run said: {said}\n" if said else ""))
    costs = attempt_costs(rec, tokens, agent_secs)[0]
    verify_remove_env(job, key)
    rec_update(job, key, lambda r: r.update(state="retry", retry_why=v["why"], attempt_costs=costs))
    print("RETRY")
    print(f"VERIFY: RETRY {shown['why']}")
    sys.exit(2)


def collect_backtest(job: str, tokens: int | None, agent_secs: int | None) -> None:
    """`verify-collect <job> backtest` (section 8.1): the verdict as for a
    round, with the repair attempt; then one row appended to
    VERIFY_BACKTEST and the review file, reproduction and evidence kept in
    `verify-backtest/<job>-<head9>-<time>/`. No lease, no Linear, no shared
    state. The owner fills in `owner_verdict` and `owner_note` by hand."""
    key = VERIFY_BACKTEST_KEY
    rec = rec_read(job, key)
    if not rec or rec.get("state") in VERIFY_DEAD:
        print(json.dumps({"collected": False, "why": "nothing to collect"}))
        sys.exit(1)
    verify_kill_groups(job, key)
    draft = read_draft(Path(rec["folder"]))
    v = verify_verdict(rec)
    collect_retry(job, key, rec, v, False, tokens, agent_secs)
    costs, tokens, agent_secs = attempt_costs(rec, tokens, agent_secs)
    conf = rec.get("confirm") or {}
    secs = round(sum(r.get("secs") or 0 for r in rec.get("runs") or []) + (conf.get("secs") or 0), 1)
    name = f"{job}-{rec['head'][:9]}-{dt.datetime.now().strftime('%Y%m%d-%H%M%S')}"
    out = backtest_dir() / name
    text = render_verify_review(rec, v, draft, {}, "agent")
    copy_verify_files(rec, out)
    (out / "review-verify.md").write_text(text)
    copy_verify_shots(job, conf.get("shots") or {}, verify_store(job, key) / "evidence" / "confirm",
                      dest=out / "screenshots")
    claimed = draft.get("claim")
    expect = rec.get("expect")
    flags = verify_flags(v, draft)
    row = {"job": job, "head": rec["head"], "base": rec["base"],
           "proof": (rec.get("pin") or {}).get("proof"), "runner": rec.get("runner"),
           "verdict": v["verdict"], "why": v["why"], "flip": bool(v.get("flip")),
           "failing": [t.split("::")[-1] for t in v.get("failing") or []][:5],
           "controls": controls_state(conf.get("controls")),
           "similarity": (conf.get("similarity") or {}).get("ratio"),
           "secs": secs, "agent_secs": agent_secs, "tokens": tokens, "attempt_costs": costs,
           "runs": len(rec.get("runs") or []), "attempts": rec.get("attempts"),
           "revised": bool(rec.get("revisions")), "claimed": claimed,
           "overclaim": ("PASS" if claimed == "PASS" and v["verdict"] != "PASS" else
                         "CHANGES" if claimed == "CHANGES" and v["verdict"] != "CHANGES" else None),
           "flags": flags, "expect": expect, "match": backtest_match(v["verdict"], expect, flags),
           "head_from": rec.get("head_from"),
           "review": f"{backtest_dir().name}/{name}/review-verify.md",
           "review_sha": hashlib.sha256(text.encode()).hexdigest(),
           "at": stamp(), "owner_verdict": None, "owner_note": None}
    row = scrub_agent_value(row)   # GOO-908
    VERIFY_BACKTEST.parent.mkdir(parents=True, exist_ok=True)
    with VERIFY_BACKTEST.open("a") as fh:
        fh.write(json.dumps(row) + "\n")
    verify_remove_env(job, key)
    rec_update(job, key, lambda r: r.update(state="collected", collected_at=now()))
    tail = "" if expect is None else (f"; expected {expect}: " + BACKTEST_MATCH_WORDS.get(row["match"], "no match"))
    flag_note = "".join(f", flag {f}" for f in flags)
    print(f"VERIFY: {row['verdict']} (backtest, {row['why']}, {secs}s{flag_note}){tail}")


# What the `VERIFY:` line of a backtest says for each `match` value.
BACKTEST_MATCH_WORDS = {"flagged": "flagged", "flagged-pass": "match, but flagged", True: "match",
                        False: "no match"}


def backtest_match(verdict: str, expect: str | None, flags: list) -> bool | str | None:
    """A backtest row's `match` (spec 1.4, R3-1): None with no expectation;
    "flagged" for a PASS with the `diff-finding` flag where CHANGES was
    expected (the verifier saw the defect but no run proved it: a human
    reads it); "flagged-pass" (spec 1.4.1) for such a PASS where PASS was
    expected: the verdict is right, but in gate mode the flag costs a human
    waiver, a false alarm `F stats` counts apart; else whether the verdict
    is the expected one. A reader tests `is True` for a clean match, never
    truthiness: both strings are truthy."""
    if expect is None:
        return None
    if verdict == "PASS" and VERIFY_DIFF_FLAG in (flags or []):
        if expect == "CHANGES":
            return "flagged"
        if expect == "PASS":
            return "flagged-pass"
    return verdict == expect


def copy_verify_shots(job: str, shots: dict, ev: Path, dest: Path | None = None) -> int:
    """`<job>/verify/screenshots/<state>-before.png` (base) and
    `-after.png` (head) of the latest round (section 7): the folder is
    emptied first, so a round without pairs leaves none behind. A backtest
    passes its own `dest`."""
    dest = dest or JOBS / job / "verify" / "screenshots"
    if dest.is_dir():
        shutil.rmtree(dest)
    n = 0
    for state, s in sorted(shots.items()):
        a, b = ev / s["before"], ev / s["after"]
        if a.is_file() and b.is_file():
            dest.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(a, dest / f"{state}-before.png")
            shutil.copyfile(b, dest / f"{state}-after.png")
            n += 1
    return n


def cmd_verify_collect(job: str, argv: list[str]) -> None:
    """Turn the runs into the verdict, the review file and the state entry
    (section 6.3). Exit 0 collected, 1 nothing to collect, 2 RETRY: the first
    stdout line is exactly `RETRY` (usage errors go to stderr)."""
    if not argv or not (argv[0].isdigit() or argv[0] == VERIFY_BACKTEST_KEY):
        die("usage: verify-collect <job> <round | backtest> [--tokens <n>] [--agent-secs <n>]")
    key = argv[0]
    rest = argv[1:]
    tokens, agent_secs = flag(rest, "--tokens"), flag(rest, "--agent-secs")
    for name, val in (("--tokens", tokens), ("--agent-secs", agent_secs)):
        if val is not None and not val.isdigit():
            die(f"{name} needs a whole number")
    if [a for i, a in enumerate(rest) if a.startswith("--") and a not in ("--tokens", "--agent-secs")]:
        die("usage: verify-collect <job> <round | backtest> [--tokens <n>] [--agent-secs <n>]")
    tokens = int(tokens) if tokens else None
    agent_secs = int(agent_secs) if agent_secs else None
    if key == VERIFY_BACKTEST_KEY:
        collect_backtest(job, tokens, agent_secs)
        return
    d = load(job)
    if d.get("phase") in ACTIVE:
        take_lease(d)
    rec = rec_read(job, key)
    if not rec or rec.get("state") in ("collected", "removed", "retry"):
        print(json.dumps({"collected": False, "why": "nothing to collect"}))
        sys.exit(1)
    verify_kill_groups(job, key)
    mode = rec.get("mode") if rec.get("mode") in ("shadow", "gate") else "shadow"
    folder = Path(rec["folder"])
    draft = read_draft(folder)
    v = verify_verdict(rec)
    collect_retry(job, key, rec, v, mode == "gate", tokens, agent_secs)
    costs, tokens, agent_secs = attempt_costs(rec, tokens, agent_secs)
    rnd = key
    secs = round(sum(r.get("secs") or 0 for r in rec.get("runs") or [])
                 + ((rec.get("confirm") or {}).get("secs") or 0), 1)
    reason = rec.get("by_design")
    claimed = draft.get("claim")
    bydesign_flip = bool(reason) and v.get("flip")
    if reason and not v.get("flip"):
        dd = d
        entry = write_bydesign(dd, rnd, mode, reason, rec["head"],
                               {"claimed": claimed, "runs": len(rec.get("runs") or []),
                                "attempts": rec.get("attempts"), "secs": secs,
                                "agent_secs": agent_secs, "tokens": tokens, "attempt_costs": costs,
                                "repro_sha": rec.get("red_sha")}, draft=draft)
        text_v = entry
    else:
        text = render_verify_review(rec, v, draft, d, "agent")
        name = "review-verify.md" if mode == "gate" else "shadow-verify.md"
        out = JOBS / job / f"round-{rnd}" / name
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(text)
        n_tests = len(v.get("flips") or [])
        overclaim = ("PASS" if claimed == "PASS" and v["verdict"] != "PASS" else
                     "CHANGES" if claimed == "CHANGES" and v["verdict"] != "CHANGES" else None)
        flags = verify_flags(v, draft)
        conf = rec.get("confirm") or {}
        text_v = {"verdict": v["verdict"], "why": v["why"], "head": rec["head"], "base": rec["base"],
                  "mode": "agent", "proof": (rec.get("pin") or {}).get("proof"),
                  "runner": rec.get("runner"), "flip": bool(v.get("flip")),
                  "repro_sha": rec.get("red_sha"),
                  "review_sha": hashlib.sha256(text.encode()).hexdigest(),
                  "spec_sha": (rec.get("pin") or {}).get("spec_sha"),
                  "failing": [t.split("::")[-1] for t in v.get("failing") or []][:5],
                  "revised": bool(rec.get("revisions")), "controls": controls_state(conf.get("controls")),
                  "overclaim": overclaim, "bydesign_reproduced": bydesign_flip, "secs": secs,
                  "agent_secs": agent_secs, "tokens": tokens, "attempt_costs": costs,
                  "runs": len(rec.get("runs") or []), "attempts": rec.get("attempts"),
                  "shots": len(conf.get("shots") or {}), "flags": flags,
                  "pr_line": (verify_pr_line(base=rec["base"], head=rec["head"],
                                             runner=rec.get("runner"), tests=n_tests)
                              if v["verdict"] == "PASS" else None)}
        text_v = scrub_agent_value(text_v)   # GOO-908: `why` and `failing` can quote a reporter
        verify_entries(d, mode)[rnd] = text_v
    # The job folder's copies (machine-local; never committed).
    copy_verify_files(rec, JOBS / job / "verify" / f"round-{rnd}")
    copy_verify_shots(job, (rec.get("confirm") or {}).get("shots") or {},
                      verify_store(job, key) / "evidence" / "confirm")
    save(d)
    verify_remove_env(job, key)
    rec_update(job, key, lambda r: r.update(state="collected", collected_at=now()))
    flag_note = "".join(f", flag {f}" for f in text_v.get("flags") or [])
    print(f"VERIFY: {text_v['verdict']} ({mode}, {text_v['why']}, {secs}s{flag_note})")


def cmd_verify_run_entry(argv: list[str]) -> None:
    if len(argv) != 1:
        die("usage: verify-run <token>")
    cmd_verify_run(argv[0])


VERIFY_FIREWALL = "/usr/libexec/ApplicationFirewall/socketfilterfw"


def verify_inbound_blocked() -> bool | None:
    """Review r1, blocker (risk R15): whether the macOS application firewall
    blocks every incoming connection (`--getglobalstate` on and
    `--getblockall` on). Only then can no LAN peer reach a listener a
    Playwright run opens on the LAN address, which its sandbox cannot
    refuse. None when the firewall tool gives no answer. Read-only: turning
    it on needs the owner (an admin password)."""
    if sys.platform != "darwin":
        return None

    def ask(flag: str) -> str | None:
        try:
            res = subprocess.run([VERIFY_FIREWALL, flag], capture_output=True, text=True, timeout=10)
        except (OSError, subprocess.TimeoutExpired):
            return None
        return (res.stdout or "").lower() if res.returncode == 0 else None
    state, block = ask("--getglobalstate"), ask("--getblockall")
    if state is None or block is None:
        return None
    on = "enabled" in state or "state = 1" in state or "state = 2" in state
    return on and "enabled" in block and "disabled" not in block


def verify_doctor() -> dict:
    """The verifier's half of `F doctor` (sections 6.7, 8.0, 8.2): this
    Mac's mode and gate date, the tools the runs need, and what earlier
    runs left behind. Reads no job and changes nothing; `problems` names
    each missing tool. The exit code of doctor stays Linear's: a missing
    tool stops only the runs that need it (D14, verify-prep). A verify.mode
    that cannot be read is one of the problems (mode None), not a stop."""
    (mode, since), mode_problem = verify_mode_read()
    if mode_problem:
        mode = None
    node = node_version()
    tools = {
        "uv": shutil.which("uv") is not None,
        "corepack": shutil.which("corepack", path=VERIFY_PATH) is not None,
        "sandbox_exec": Path(VERIFY_SANDBOX).exists(),
        "node": node,
        "node_24": bool(node and node.split(".")[0] == "24"),
        "chromium": not chromium_missing(),
        "tiktoken_cache": (VERIFY_TIKTOKEN_CACHE / VERIFY_TIKTOKEN_FILE).exists(),
        "sandbox_check": _sandbox_check() is not None,
    }
    problems = [mode_problem] if mode_problem else []
    for k, why in (("uv", "uv is not on PATH (venv builds)"),
                   ("corepack", "corepack is not on VERIFY_PATH (Node installs)"),
                   ("sandbox_exec", f"{VERIFY_SANDBOX} is missing: no test runs"),
                   ("node_24", "Node 24 is not first on VERIFY_PATH"),
                   ("chromium", "Chromium is not in the Playwright cache (Playwright proofs)"),
                   ("tiktoken_cache", "the tiktoken cache is not seeded yet (verify-prep seeds it)"),
                   ("sandbox_check", "sandbox_check is not available: a run's left processes are not reaped")):
        if not tools[k]:
            problems.append(why)
    wts = sorted(p.name for p in CTX.WORKTREES.iterdir()
                 if VERIFY_WT_NAME.fullmatch(p.name)) if CTX.WORKTREES.is_dir() else []
    folders = sorted(p.name for p in VERIFY_DIR.iterdir()
                     if p.is_dir() and VERIFY_TOKEN_NAME.fullmatch(p.name)) if VERIFY_DIR.is_dir() else []
    # A killed verify-confirm leaves its env's private folder too (gc
    # removes both; fix round 1 of step 5).
    priv_envs = VERIFY_PRIV / VERIFY_ENVS
    private = sorted(p.name for p in priv_envs.iterdir()
                     if p.is_dir() and VERIFY_TOKEN_NAME.fullmatch(p.name)) if priv_envs.is_dir() else []
    open_envs, live_groups = [], 0
    for rf in sorted(VERIFY_PRIV.glob("*/*.json")) if VERIFY_PRIV.is_dir() else []:
        try:
            rec = json.loads(rf.read_text())
        except (OSError, ValueError):
            continue
        if not isinstance(rec, dict):
            continue
        if rec.get("state") not in VERIFY_DEAD:
            open_envs.append(f"{rec.get('job')} {rec.get('key')} ({rec.get('state')})")
        live_groups += sum(1 for g in rec.get("groups") or []
                           if isinstance(g, dict) and isinstance(g.get("pgid"), int)
                           and group_alive(g["pgid"]))
    # Review r1, blocker: what the sandbox cannot enforce on this Mac, for
    # the owner (risks R15 and R16). Not a problem: no run stops on it.
    blocked = verify_inbound_blocked()
    residuals = {}
    if blocked is not True:
        residuals["inbound"] = ("the macOS firewall does not block incoming connections" if blocked is False
                                else "the macOS firewall state is unknown") + \
            ": while a Playwright run runs, Node code the preload does not cover (a native addon, a Node " \
            "child without NODE_OPTIONS) can serve the LAN and the tailnet (Tailscale) over IPv4; IPv6 " \
            "and every program other than Node are refused (risk R15)"
    residuals["procargs"] = ("a test can read the environment of every process of this user, the "
                             "agent's shell and Claude Code included (risk R16)")
    # Review r2, major: processes left in a verify sandbox by a helper that
    # is gone (read-only here; `F gc --apply` kills them).
    orphans = verify_orphan_sandboxed()
    if orphans:
        problems.append(f"{len(orphans)} process(es) left in a verify sandbox by a helper that is gone "
                        "(F gc --apply kills them)")
    return {"mode": mode, "since": since, "tools": tools, "problems": problems,
            "inbound_blocked": blocked, "residuals": residuals,
            "leftovers": {"worktrees": wts, "env_folders": folders, "private_env_folders": private,
                          "open_envs": open_envs,
                          "live_groups": live_groups, "sandboxed_orphans": orphans}}
