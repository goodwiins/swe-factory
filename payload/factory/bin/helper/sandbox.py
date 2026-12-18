# The helper's verifier runs, the machinery (GOO-882): the run constants,
# records, tokens and locks, process groups, the child environment and the
# sandbox, the session's secrets, the clean check, git in a worktree a run
# could write, venvs and installs (verify-prep), worktrees, one invocation
# and one phase, and the helper's own writes into folders a run could reach.
#
# A part of bin/factory, not a module: the helper runs this file in its own
# namespace when it loads its parts (HELPER_PARTS), as if the text stood
# there. Every name here is a name of the helper (F.<name>), and the code
# here calls any other part's names directly. Run the helper, not this file.
from __future__ import annotations

import fcntl
import hashlib
import hmac
import json
import os
import re
import signal
import shutil
import stat
import subprocess
import sys
import threading
import time
import unicodedata
from pathlib import Path


# ------------------------------------------------------- verifier runs --
# The verify env, the runs, the confirmation and the collect
# (VERIFIER-SPEC.md sections 4 to 7). The agent writes a reproduction in its
# verify folder; the helper runs it, in throwaway worktrees, in a sandbox,
# with an environment built from nothing, and computes the verdict itself.
#
# Private record VERIFY_PRIV/<job>/<key>.json (the agent never learns where):
#   token, job, key, round, head, base, proof, mode (the verify mode when the
#   env was made), by_design, folder, worktrees {base, head}, ports, started,
#   attempts, state (open | red | confirmed | tampered | retry | collected),
#   calls, runs, groups, pin, red_sha, targets, revisions, revision_diffs,
#   prep, confirm.
# Private store VERIFY_PRIV/<job>/<key>/: repro/ (the canonical frozen copy),
#   evidence/ (logs and reporter files), prior/ (a first attempt's files).

VERIFY_SANDBOX = "/usr/bin/sandbox-exec"
VERIFY_TOKEN_BYTES = 5          # 10 hex characters: the env folder stays under 90 characters
VERIFY_RUNNERS = ("pytest", "vitest", "playwright")
VERIFY_RUNNERS_BUILT = VERIFY_RUNNERS   # build step 4 added vitest and playwright
VERIFY_LANG = "en_US.UTF-8"
# Build step 4. The macOS ephemeral port range (sysctl net.inet.ip.portrange):
# Turbopack's loader workers connect back over loopback to such a port (M24),
# so the Node runners' sandbox allows it, port by port (section 6.3 profile).
VERIFY_EPHEMERAL = (49152, 65535)
VERIFY_PW_DROP = 1   # Playwright: the first repeat warms the dev server and is dropped (6.3)
VERIFY_NEXT_REGISTRY = ("registry.npmjs.org", "server/lib/start-server.js")   # Next's version check (4.5)
VERIFY_TS_MISSING = ("TS2305", "TS2307", "TS2459", "TS2460", "TS2614", "TS2724")   # 4.5 type check
VERIFY_SHOT_STATE = re.compile(r"^[a-z0-9][a-z0-9-]{0,60}$")   # the template's shot() names
VERIFY_SHOT_NAME_MAX = 61   # characters of a name VERIFY_SHOT_STATE accepts
VERIFY_VITEST_ENV = {   # fix round 1 of step 4: as the Playwright webServer (closed port 9)
    "NEXT_PUBLIC_SUPABASE_URL": "http://127.0.0.1:9",
    "NEXT_PUBLIC_API_BASE_URL": "http://127.0.0.1:9/api/v1",
    "BACKEND_URL": "http://127.0.0.1:9",
}
VERIFY_PYTEST_ENV = {   # repo:scripts/ci/run_local_ci.sh backend_pytest, plus closed ports (6.3)
    "ENVIRONMENT": "testing",
    "DATABASE_URL": "sqlite:///:memory:",
    "AZURE_OPENAI_CHAT_ENDPOINT": "https://example.invalid",
    "AZURE_OPENAI_CHAT_API_KEY": "test-key-not-real",
    "AZURE_OPENAI_CHAT_DEPLOYMENT_NAME": "test-deployment",
    "AZURE_OPENAI_CHAT_API_VERSION": "2024-02-01",
    "AZURE_OPENAI_ENDPOINT": "https://example.invalid",
    "AZURE_OPENAI_API_KEY": "test-key-not-real",
    "SUPABASE_JWT_SECRET": "ci-test-supabase-jwt-secret-not-for-prod-use",
    "NEXT_PUBLIC_SUPABASE_URL": "http://127.0.0.1:9",
    "REDIS_URL": "redis://127.0.0.1:9/15",
    "NEO4J_URI": "bolt://127.0.0.1:9",
    "TEST_PG_ADMIN_DSN": "postgresql://postgres:postgres@127.0.0.1:9/postgres",
    "TEST_PG_ASYNC_URL": "postgresql+asyncpg://postgres:postgres@127.0.0.1:9/postgres",
    # Background tracing threads look names up between tests (fix round 1 of
    # the lib step measured LangSmith on develop): switch them off.
    "LANGSMITH_TRACING": "false",
    "LANGCHAIN_TRACING_V2": "false",
}
VERIFY_TIKTOKEN_FILE = "9b5ad71b2ce5302211f9c61530b329a4922fc6a4"   # cl100k_base
VERIFY_PNPM = "pnpm@10.18.2"
# GOO-874: the Node runners' CLI files under node_modules, which node runs
# itself (section 6.3). `corepack pnpm exec` cannot start them: on macOS a
# Node parent passes its children no descriptor beyond stdio, so the report
# pipe would never reach the runner.
VERIFY_NODE_ENTRY = {"vitest": "vitest/vitest.mjs", "playwright": "@playwright/test/cli.js"}
# GOO-874: the copy of lib/verify_vitest_reporter.mjs a vitest invocation
# loads (vite loads no module outside the project); written before each
# invocation and removed after.
VERIFY_VITEST_REPORTER = "frontend/verify-vitest-reporter.mjs"
# GOO-888: the only folders under a worktree's node_modules the sandbox lets
# a run write (verify_profile).
VERIFY_NODE_MODULES_WRITE = ("/.vite-temp", "/.vite/vitest")
# GOO-888: the vitest pool every invocation runs in. In `threads` (and
# `vmThreads`) the test shares the runner's process, its pipe and the
# reporter's memory; the reporter reports the pools vitest resolved and the
# helper voids a run with any other.
VERIFY_VITEST_POOL = "forks"
VERIFY_VENV_EXTRAS = ("pytest-xdist", "respx>=0.22.0,<0.23", "hypothesis==6.112.2")
VERIFY_VENV_NEEDS = ("respx", "hypothesis", "xdist")
VERIFY_REQ_FILES = ("backend/requirements-cpu-lock.txt", "backend/requirements-ci.txt")
VERIFY_PLACES = {   # where a reproduction file may live (section 4.3)
    "pytest": re.compile(r"^backend/tests/(?:[\w.-]+/)*test_verify_[\w-]+\.py$"),
    "vitest": re.compile(r"^frontend/src/(?:[\w.@-]+/)*__tests__/(?:[\w.-]+/)*verify-[\w.-]+\.test\.tsx?$"),
    "playwright": re.compile(r"^frontend/e2e/verify/[\w.-]+\.spec\.ts$"
                             r"|^frontend/app/visual-test/verify-[\w-]+/(?:[\w.\[\]()-]+/)*[\w.\[\]()-]+\.(?:tsx?|css|json)$"),
}
VERIFY_COMMITTED_TEST = re.compile(r"(^|/)(test_[^/]*\.py|[^/]*_test\.py|[^/]*\.(test|spec)\.tsx?)$")
VERIFY_TEST_START = re.compile(r"^\s*(?:async\s+)?def\s+test_|^\s*(?:it|test)(?:\.each\b[^(]*\(.*?\))?\s*\(")
VERIFY_COMMITTED_MAX = 10
ANSI = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]")

_LIVE_GROUPS: list = []   # this process's running groups, for the signal handler
_LIVE_MARKS: list = []    # review r2: this process's running sandboxes (their nonces), for the same
_UNREAPED: list = []      # GOO-910 review (2): runs whose reap could not show their sandbox empty


# --- records, tokens, locks

def verify_rec_path(job: str, key: str) -> Path:
    return VERIFY_PRIV / job / f"{key}.json"


def verify_store(job: str, key: str) -> Path:
    return VERIFY_PRIV / job / str(key)


class _Locked:
    """An exclusive lock on one record, held only for a read-modify-write:
    verify-prep, verify-run and verify-confirm write the same record."""

    def __init__(self, job: str, key: str):
        self.path = VERIFY_PRIV / job / f"{key}.lock"

    def __enter__(self):
        import fcntl
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.fh = open(self.path, "a")
        fcntl.flock(self.fh, fcntl.LOCK_EX)
        return self

    def __exit__(self, *exc):
        self.fh.close()  # closing releases the lock
        return False


def verify_call_lock(job: str, key: str, wait: float = 0, during_wait=None):
    """The call lock of one record (fix round 2): a verify-run and a
    verify-confirm of one env never overlap, so neither kills the other's
    groups or removes the worktree the other runs in. Returns the open lock
    file (close it to release; the kernel releases it when the process dies)
    or None when another process still holds it after `wait` seconds.
    `during_wait` runs about once a second while waiting."""
    import fcntl
    path = VERIFY_PRIV / job / f"{key}.call.lock"
    path.parent.mkdir(parents=True, exist_ok=True)
    fh = open(path, "a")
    end = time.monotonic() + wait
    while True:
        try:
            fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return fh
        except OSError:
            if time.monotonic() >= end:
                fh.close()
                return None
        if during_wait is not None:
            during_wait()
        time.sleep(1)


VERIFY_REC_KEY = ".record-key"   # GOO-863 (6): VERIFY_PRIV/<this>, 32 random bytes, mode 0600
VERIFY_REC_MAC = "_mac"          # the record field that holds its HMAC-SHA256
_REC_KEYS: dict = {}             # VERIFY_PRIV -> its key, read once per process


def verify_rec_key() -> bytes:
    """The key that signs the private records (GOO-863 (6)). Made by the
    first helper that needs it, 0600, under verify-private, which the
    sandbox never lets a run read and the verifier agent is told never to
    read; never followed through a link. A key file that is not 32 bytes
    stops the command: no record can be trusted then."""
    where = str(VERIFY_PRIV)
    if where in _REC_KEYS:
        return _REC_KEYS[where]
    path = VERIFY_PRIV / VERIFY_REC_KEY
    VERIFY_PRIV.mkdir(parents=True, exist_ok=True)
    try:
        fd = os.open(str(path), os.O_RDONLY | os.O_NOFOLLOW)
    except FileNotFoundError:
        # Made aside and linked in: two helpers starting at once agree on one key.
        tmp = path.with_name(f"{VERIFY_REC_KEY}.{os.getpid()}.tmp")
        wfd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        with os.fdopen(wfd, "wb") as fh:
            fh.write(os.urandom(32))
        try:
            os.link(str(tmp), str(path))
        except FileExistsError:
            pass
        finally:
            tmp.unlink()
        fd = os.open(str(path), os.O_RDONLY | os.O_NOFOLLOW)
    except OSError as e:
        die(f"the verify record key cannot be read ({e.strerror or e})", 2)
    with os.fdopen(fd, "rb") as fh:
        key = fh.read(64)
    if len(key) != 32:
        die(f"the verify record key {path} is damaged: no verify record can be trusted", 2)
    _REC_KEYS[where] = key
    return key


def _rec_mac(rec: dict) -> str:
    body = json.dumps({k: v for k, v in rec.items() if k != VERIFY_REC_MAC}, sort_keys=True,
                      separators=(",", ":"))
    return hmac.new(verify_rec_key(), body.encode(), hashlib.sha256).hexdigest()


def rec_load(path: Path) -> dict | None:
    """A private record file, or None when it is missing, unreadable, or
    was changed outside the helper (no MAC, or a MAC that does not match:
    GOO-863 (6), refused with a note on stderr)."""
    try:
        rec = json.loads(Path(path).read_text())
    except (OSError, ValueError):
        return None
    if not isinstance(rec, dict):
        return None
    mac = rec.pop(VERIFY_REC_MAC, None)
    if not isinstance(mac, str) or not hmac.compare_digest(mac, _rec_mac(rec)):
        print(f"factory: verify record {Path(path).parent.name}/{Path(path).name} was changed "
              "outside the helper (its MAC does not match): refused", file=sys.stderr)
        return None
    return rec


def rec_read(job: str, key: str) -> dict | None:
    return rec_load(verify_rec_path(job, key))


def rec_write(rec: dict) -> None:
    p = verify_rec_path(rec["job"], str(rec["key"]))
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_name(p.name + f".{os.getpid()}.tmp")
    body = {k: v for k, v in rec.items() if k != VERIFY_REC_MAC}
    tmp.write_text(json.dumps({**body, VERIFY_REC_MAC: _rec_mac(body)}, indent=1) + "\n")
    tmp.replace(p)


def rec_update(job: str, key: str, fn) -> dict:
    """Apply fn to the record under its lock and write it back."""
    with _Locked(job, key):
        rec = rec_read(job, key)
        if rec is None:
            die(f"no verify record for {job} {key}", 2)
        fn(rec)
        rec_write(rec)
        return rec


def rec_by_token(token: str) -> dict | None:
    if not re.fullmatch(r"[0-9a-f]{6,32}", token or ""):
        return None
    for p in sorted(VERIFY_PRIV.glob("*/*.json")):
        rec = rec_load(p)
        if rec is None:
            continue
        if rec.get("token") == token and rec.get("state") not in ("collected", "removed", "retry"):
            return rec
    return None


def verify_token() -> str:
    return os.urandom(VERIFY_TOKEN_BYTES).hex()


# --- process groups (section 4.7: recorded groups and the recovery rule)

def proc_start(pid: int) -> str | None:
    """The start time of a live process, as `ps` prints it, or None."""
    try:
        res = subprocess.run(["ps", "-o", "lstart=", "-p", str(pid)], capture_output=True,
                             text=True, timeout=10)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return res.stdout.strip() or None


def group_members(pgid: int) -> list[tuple[int, str]]:
    """(pid, stat) of every process whose process group is pgid."""
    try:
        res = subprocess.run(["ps", "-A", "-o", "pid=,pgid=,stat="], capture_output=True,
                             text=True, timeout=10)
    except (OSError, subprocess.TimeoutExpired):
        return []
    out = []
    for line in res.stdout.splitlines():
        parts = line.split()
        if len(parts) >= 3 and parts[1] == str(pgid) and parts[0].isdigit():
            out.append((int(parts[0]), parts[2]))
    return out


def group_alive(pgid: int) -> bool:
    """Has the group a live member? EPERM from killpg(pgid, 0) counts as no:
    on macOS only an unreaped zombie leader is left then (M25)."""
    try:
        os.killpg(pgid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return False
    return any(not stat.startswith("Z") for _, stat in group_members(pgid))


def proc_table() -> list[tuple[int, int, int, str, str]]:
    """(pid, ppid, pgid, stat, command) of every process, one `ps` snapshot."""
    try:
        res = subprocess.run(["ps", "-axww", "-o", "pid=,ppid=,pgid=,stat=,command="],
                             capture_output=True, text=True, timeout=10, errors="replace")
    except (OSError, subprocess.TimeoutExpired):
        return []
    rows = []
    for line in res.stdout.splitlines():
        parts = line.split(None, 4)
        if len(parts) >= 4 and all(x.isdigit() for x in parts[:3]):
            rows.append((int(parts[0]), int(parts[1]), int(parts[2]), parts[3],
                         parts[4] if len(parts) > 4 else ""))
    return rows


def tree_groups(pgids, table=None) -> set[int]:
    """The given process groups plus the group of every descendant of their
    members (fix round 1 of step 4). Playwright starts its webServer
    (`next dev`) with `detached: true`, in a group and session of its own,
    so killpg on the runner's group alone leaves the server running. Take
    this snapshot before the kill: once the runner dies its children are
    reparented to launchd and the link is gone. Never the helper's own
    group, never 0 or 1."""
    table = proc_table() if table is None else table
    kids: dict = {}
    for pid, ppid, pg, _, _ in table:
        kids.setdefault(ppid, []).append((pid, pg))
    out = set(int(g) for g in pgids)
    todo = [pid for pid, _, pg, _, _ in table if pg in out]
    seen = set(todo)
    while todo:
        for pid, pg in kids.get(todo.pop(), []):
            if pid not in seen:
                seen.add(pid)
                todo.append(pid)
                out.add(pg)
    return {g for g in out if g > 1 and g != os.getpgrp()}


def kill_groups(pgids, grace: float = 5.0) -> set[int]:
    """SIGTERM to every group of the tree (tree_groups), wait up to `grace`
    seconds, then SIGKILL to the groups still alive. The tree is read again
    before each signal, so a child started in between is caught; a group
    seen once stays in the set after its parent died. Returns the groups."""
    groups = tree_groups(pgids)
    for sig in (signal.SIGTERM, signal.SIGKILL):
        groups |= tree_groups(groups)
        for g in sorted(groups):
            try:
                os.killpg(g, sig)
            except (ProcessLookupError, PermissionError):
                pass
        end = time.monotonic() + grace
        while time.monotonic() < end:
            if not groups_alive(groups):
                return groups
            time.sleep(0.1)
    return groups


def groups_alive(groups) -> bool:
    """Is a member of any of the groups still running? One `ps` snapshot;
    when `ps` gives no table at all (it failed or timed out), each group is
    probed with signal 0 instead, so a failed `ps` never reads as "all
    dead" and never skips the SIGKILL (fix round 1 of the final review)."""
    table = proc_table()
    if table:
        return any(pg in groups and not st.startswith("Z") for _, _, pg, st, _ in table)
    for g in groups:
        try:
            os.killpg(g, 0)
            return True
        except PermissionError:
            return True
        except ProcessLookupError:
            continue
    return False


def kill_group(pgid: int, grace: float = 5.0) -> None:
    """SIGTERM, wait up to `grace` seconds, then SIGKILL: the group and the
    groups of its descendants (kill_groups)."""
    kill_groups({pgid}, grace)


def _lsof() -> str:
    return "/usr/sbin/lsof" if Path("/usr/sbin/lsof").exists() else "lsof"


def port_listeners(ports) -> list[int]:
    """The pids listening on any of the loopback TCP ports."""
    ports = sorted(set(int(p) for p in ports or [] if int(p) > 0))
    if not ports:
        return []
    try:
        res = subprocess.run([_lsof(), "-nP", "-iTCP:" + ",".join(str(p) for p in ports),
                              "-sTCP:LISTEN", "-Fp"], capture_output=True, text=True, timeout=20)
    except (OSError, subprocess.TimeoutExpired):
        return []
    return sorted({int(x[1:]) for x in res.stdout.splitlines() if x[:1] == "p" and x[1:].isdigit()})


def proc_cwd(pid: int) -> str | None:
    try:
        res = subprocess.run([_lsof(), "-a", "-p", str(pid), "-d", "cwd", "-Fn"],
                             capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return next((x[1:] for x in res.stdout.splitlines() if x[:1] == "n"), None)


def _etime_secs(text: str) -> int | None:
    """`ps -o etime` ([[dd-]hh:]mm:ss) as seconds, or None."""
    try:
        days, _, rest = text.strip().rpartition("-")
        parts = [int(x) for x in rest.split(":")]
        while len(parts) < 3:
            parts.insert(0, 0)
        return int(days or 0) * 86400 + parts[-3] * 3600 + parts[-2] * 60 + parts[-1]
    except ValueError:
        return None


def procs_since(since: float) -> set[int]:
    """The pids of the processes started at or after `since` (epoch s)."""
    try:
        res = subprocess.run(["ps", "-axo", "pid=,etime="], capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.TimeoutExpired):
        return set()
    t, out = time.time(), set()
    for line in res.stdout.splitlines():
        parts = line.split()
        if len(parts) == 2 and parts[0].isdigit():
            secs = _etime_secs(parts[1])
            if secs is not None and t - secs >= since - 2:
                out.add(int(parts[0]))
    return out


def procs_cwd(pids) -> dict[int, str]:
    """{pid: cwd} of the given processes, one lsof call."""
    pids = sorted(set(int(p) for p in pids))
    if not pids:
        return {}
    try:
        res = subprocess.run([_lsof(), "-a", "-d", "cwd", "-Fpn", "-p", ",".join(map(str, pids))],
                             capture_output=True, text=True, timeout=20, errors="replace")
    except (OSError, subprocess.TimeoutExpired):
        return {}
    out, cur = {}, None
    for line in res.stdout.splitlines():
        if line[:1] == "p" and line[1:].isdigit():
            cur = int(line[1:])
        elif line[:1] == "n" and cur is not None:
            out[cur] = line[1:]
    return out


def procs_env(pids) -> dict[int, str]:
    """{pid: command and environment} (`ps -E`) of the given processes."""
    pids = sorted(set(int(p) for p in pids))
    if not pids:
        return {}
    try:
        res = subprocess.run(["ps", "-wwE", "-o", "pid=,command=", "-p", ",".join(map(str, pids))],
                             capture_output=True, text=True, timeout=20, errors="replace")
    except (OSError, subprocess.TimeoutExpired):
        return {}
    out = {}
    for line in res.stdout.splitlines():
        parts = line.strip().split(None, 1)
        if parts and parts[0].isdigit():
            out[int(parts[0])] = parts[1] if len(parts) > 1 else ""
    return out


def _born(p) -> float | None:
    try:
        st = os.lstat(str(p))
    except OSError:
        return None
    return float(getattr(st, "st_birthtime", st.st_ctime))


VERIFY_STRAY_SCAN_MAX = 400   # orphaned processes whose cwd and environment are read per reap


def verify_reap_strays(paths, ports, table=None) -> list[str]:
    """The backstop of fix round 1 (step 4): kill the orphaned process
    groups a verify run left behind, such as a `next dev` whose Playwright
    runner was killed before it could stop it.

    A group is a stray when a member's argv names one of `paths` (the env's
    worktrees and folders), or a member listens on one of `ports` with its
    cwd in one of `paths`; and the group is orphaned: every member's parent
    is launchd or another member. A group with a live parent outside it (a
    running verify command, the agent's own shell) is never touched.

    Fix round 2 of step 4: a detached daemon that names no path and holds
    no port is found too. Every orphaned group with a member started after
    the oldest of `paths` was made is a candidate; it is a stray when a
    member's cwd lies in one of `paths`, or its environment (`ps -E`; the
    run's HOME and TMPDIR are in the agent's folder) names one. A group
    that runs this helper is never a candidate."""
    # Fix round 3 of step 4: _real_under, never _real: a worktree a run
    # replaced with a link to `~` must not make every process there a stray.
    keys = sorted({k for p in paths or [] if p for k in (str(p).rstrip("/"), _real_under(p).rstrip("/"))
                   if len(k) > 1}, key=len, reverse=True)
    if not keys:
        return []
    table = proc_table() if table is None else table
    pat = re.compile(r"(?<![\w./-])(?:" + "|".join(re.escape(k) for k in keys) + r")(?=/|\s|$)")
    hit = {pg for pid, _, pg, st, cmd in table if not st.startswith("Z") and pat.search(cmd)}
    by_pid = {pid: pg for pid, _, pg, _, _ in table}
    for pid in port_listeners(ports):
        cwd = proc_cwd(pid)
        if pid in by_pid and cwd and pat.match(cwd.rstrip("/")):
            hit.add(by_pid[pid])
    members: dict = {}
    for pid, ppid, pg, st, cmd in table:
        if not st.startswith("Z"):
            members.setdefault(pg, []).append((pid, ppid, cmd))

    def orphaned(g: int) -> bool:
        ms = members.get(g) or []
        mine = {pid for pid, _, _ in ms}
        return bool(ms) and all(ppid == 1 or ppid in mine for _, ppid, _ in ms)

    born = [b for b in (_born(p) for p in paths or [] if p) if b is not None]
    if born:
        young = procs_since(min(born))
        me = str(Path(__file__).resolve())
        cands = [g for g, ms in members.items()
                 if g not in hit and g > 1 and g != os.getpgrp() and orphaned(g)
                 and any(pid in young for pid, _, _ in ms) and not any(me in c for _, _, c in ms)]
        pids = [pid for g in cands for pid, _, _ in members[g]][:VERIFY_STRAY_SCAN_MAX]
        if pids:
            cwds, envs = procs_cwd(pids), procs_env(pids)
            for g in cands:
                for pid, _, _ in members[g]:
                    cwd = cwds.get(pid)
                    if (cwd and pat.match(cwd.rstrip("/") + "/")) or pat.search(envs.get(pid, "")):
                        hit.add(g)
                        break
    acts = []
    for g in sorted(hit):
        if g <= 1 or g == os.getpgrp():
            continue
        if orphaned(g):
            kill_groups({g}, grace=3.0)
            acts.append(f"stray {g}: killed")
    return acts


_SBX: list = []   # [(sandbox_check, SANDBOX_CHECK_NO_REPORT)] or [None], once per process


def _sandbox_check():
    """libsystem_sandbox's sandbox_check, or None when it cannot be loaded.
    It is variadic: the fixed arguments are typed, the name is passed after
    them (arm64 passes variadic arguments on the stack)."""
    if not _SBX:
        try:
            import ctypes
            lib = ctypes.CDLL("/usr/lib/system/libsystem_sandbox.dylib", use_errno=True)
            fn = lib.sandbox_check
            fn.restype = ctypes.c_int
            fn.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int]
            _SBX.append((fn, ctypes.c_int.in_dll(lib, "SANDBOX_CHECK_NO_REPORT").value, ctypes.c_char_p))
        except (OSError, AttributeError, ValueError):
            _SBX.append(None)
    return _SBX[0]


def verify_sandboxed(pid: int, nonce: str | None = None) -> bool | None:
    """Is `pid` in a verify sandbox of this install (its sandbox allows
    verify_mark_any() and denies VERIFY_MARK_NONE), and with `nonce`, in that
    one invocation's?
    None when sandbox_check is not available."""
    if _sandbox_check() is None:
        return None
    return bool(verify_sandbox_answer(pid, nonce))


def verify_sandbox_answer(pid: int, nonce: str | None = None) -> bool | None:
    """verify_sandboxed, but None when the pid gives no answer (gone, or
    sandbox_check is not available). Targeted fix 2b: the reap checks such
    a pid again when it is listed again, and never takes it for "not ours"."""
    sbx = _sandbox_check()
    if sbx is None:
        return None
    fn, norep, cp = sbx

    def decides(name: str) -> int:
        return fn(int(pid), b"mach-lookup", 2 | norep, cp(name.encode()))   # 2: SANDBOX_FILTER_GLOBAL_NAME

    on = fn(int(pid), None, 0)
    if on != 1:   # 0: not sandboxed; -1: gone
        return False if on == 0 else None
    none, anyname = decides(VERIFY_MARK_NONE), decides(verify_mark_any())
    if -1 in (none, anyname):
        return None
    if none != 1 or anyname != 0:
        return False
    if nonce is None:
        return True
    run = decides(VERIFY_MARK_RUN + nonce)
    return None if run == -1 else run == 0


def all_pids() -> list[int]:
    """Every pid, from libproc (no `ps`, which a full process table or a
    failed fork could break), else from `ps`."""
    try:
        import ctypes
        lib = ctypes.CDLL("/usr/lib/libproc.dylib")
        n = lib.proc_listallpids(None, 0)
        if n > 0:
            buf = (ctypes.c_int * (n + 256))()
            n = lib.proc_listallpids(buf, ctypes.sizeof(buf))
            if n > 0:
                return sorted({int(p) for p in buf[:n] if p > 0})
    except (OSError, AttributeError):
        pass
    return [pid for pid, *_ in proc_table()]


def _verify_sandbox_pass(ours, me, stop: bool, until: float, fresh=None) -> list[int]:
    """Targeted fix 2b: one pass over the processes of a sandbox. The first
    listing checks every pid (about 19 ms for 900); each later listing
    (about 0.2 ms) checks only the pids this pass has not had an answer
    for, newest first. So a process that changes its pid is met under its
    new pid well under a millisecond after the kernel lists it, and, with
    `stop`, stopped at once (a stopped process cannot fork). A pid that
    gives no answer (gone) is checked again if it is listed again. The
    pass ends when VERIFY_REAP_QUIET s go by with no new match, or at
    `until`. `ours(pid)` answers True, False or None (no answer). Returns
    the matches in the order they were met (with `stop`, those stopped).
    `fresh`, when given, is called after each listing and before its pids
    are checked (gc reap race: the live marks are read again then)."""
    found: list[int] = []
    done = set(me)
    last = time.monotonic()
    while True:
        listed = all_pids()
        if fresh is not None:
            fresh()
        for p in reversed(listed):
            if p <= 1 or p in done:
                continue
            got = ours(p)
            if got is None:
                continue
            done.add(p)
            if not got:
                continue
            if stop:
                try:
                    os.kill(p, signal.SIGSTOP)
                except (ProcessLookupError, PermissionError):
                    continue
            found.append(p)
            last = time.monotonic()
        t = time.monotonic()
        if t - last >= VERIFY_REAP_QUIET or t >= until:
            return found


def verify_reap_sandbox(nonce: str | None, spare=()) -> tuple[list[str], bool]:
    """Review r2, major: end every process of one invocation's sandbox
    (`nonce`), or with None, of every verify sandbox whose nonce is not in
    `spare` (the gc backstop: invocations whose helper is gone).

    Targeted fix 2b: in passes (_verify_sandbox_pass). A pass stops every
    match the moment it meets it; then each stopped process is checked
    again (a pid freed and reused in between is continued, not killed) and
    killed. The reap repeats passes until one finds no process in the
    sandbox, at most VERIFY_REAP_PASSES passes or VERIFY_REAP_WALL s; when
    it stops at that limit with processes still being found, the last
    action says so. Returns (actions, ok); ok is False when sandbox_check
    is not available, and nothing is killed then.

    Targeted fix (gc reap race): `spare` is a list of nonces, or a callable
    that returns the current ones. A callable is called again after each
    listing and before each stopped process is checked again for the
    kill. An invocation registers its mark before its sandbox starts
    (verify_wrap), so the process of an invocation that began after the
    reap began is met with its mark already read, and spared."""
    if _sandbox_check() is None:
        return ["sandbox_check is not available: the run's sandbox was not reaped"], False
    names = [list(spare() if callable(spare) else spare)]

    def fresh() -> None:
        if nonce is None and callable(spare):
            names[0] = list(spare())

    def ours(pid: int) -> bool | None:
        got = verify_sandbox_answer(pid, nonce)
        if not got or nonce is not None:
            return got
        return not any(verify_sandboxed(pid, s) for s in names[0])

    me = {os.getpid(), os.getppid()}
    until = time.monotonic() + VERIFY_REAP_WALL
    acts: list[str] = []
    killed: set = set()
    clean = False
    for _ in range(VERIFY_REAP_PASSES):
        stopped = _verify_sandbox_pass(ours, me, True, until, fresh)
        if not stopped:
            clean = True
            break
        for p in stopped:
            try:
                fresh()
                if ours(p):
                    os.kill(p, signal.SIGKILL)
                    if p not in killed:
                        killed.add(p)
                        acts.append(f"sandboxed {p}: killed")
                else:
                    os.kill(p, signal.SIGCONT)
            except (ProcessLookupError, PermissionError):
                pass
        if time.monotonic() >= until:
            break
    if not clean:
        acts.append(f"{VERIFY_REAP_LIMIT}: processes were still being found after "
                    f"{VERIFY_REAP_PASSES} passes or {VERIFY_REAP_WALL:g} s")
    return acts, True


VERIFY_REAP_LIMIT = "sandbox reap limit"   # the action verify_reap_sandbox ends with at its limit


def verify_reap_note(part: dict) -> str:
    """The log line for what verify_reap_sandbox did after an invocation."""
    if "reaped" not in part:
        return ""
    got = part["reaped"]
    if got is None:
        return "\n--- helper\nsandbox_check is not available: processes the run left were not looked for\n"
    kills = [a for a in got if a.endswith(": killed")]
    limit = [a for a in got if a.startswith(VERIFY_REAP_LIMIT)]
    return (f"\n--- helper\nkilled {len(kills)} process(es) the run left in its sandbox\n"
            + "".join(f"{a}\n" for a in limit))


def verify_orphan_sandboxed() -> list[int] | None:
    """Read-only: the pids in a verify sandbox whose helper is gone (gc's dry
    run, doctor). None when sandbox_check is not available. Targeted fix
    2b: one pass of the reap without the stop (_verify_sandbox_pass), so a
    process that changes its pid is seen too, under each pid it was met
    with."""
    if _sandbox_check() is None:
        return None
    live, _ = verify_marks_live()
    me = {os.getpid(), os.getppid()}

    def ours(pid: int) -> bool | None:
        got = verify_sandbox_answer(pid)
        if not got:
            return got
        return not any(verify_sandboxed(pid, n) for n in live)

    return sorted(_verify_sandbox_pass(ours, me, False, time.monotonic() + VERIFY_REAP_WALL))


def verify_reap_orphan_sandboxes() -> list[str]:
    """The gc backstop: processes of a verify sandbox whose invocation's
    helper is gone (a helper killed with SIGKILL never ran its own reap).
    The marks of live helpers are spared; the dead ones' files go.
    Targeted fix (gc reap race): the reap reads the live marks again as it
    goes, so a mark registered after it began is spared too; `known` keeps
    each owner's answer, so each owner costs one `ps` for the whole reap."""
    known: dict = {}
    live, dead = verify_marks_live(known)
    acts, ok = verify_reap_sandbox(None, spare=lambda: verify_marks_live(known)[0])
    if ok:
        for n in dead:
            verify_mark_drop(n)
    return acts


def recover_group(g: dict) -> str:
    """The recovery rule of section 4.7 for one recorded group. Returns what
    it did: killed, reused (the leader pid now belongs to another process),
    or gone."""
    pgid = int(g["pgid"])
    live = [(pid, st) for pid, st in group_members(pgid) if not st.startswith("Z")]
    leader = next((st for pid, st in live if pid == pgid), None)
    if leader is not None:
        if g.get("start") and proc_start(pgid) != g["start"]:
            return "reused"
        kill_group(pgid)
        return "killed"
    if live:
        kill_group(pgid)  # no pid is reused while its process group exists
        return "killed"
    return "gone"


_VERIFY_ROLE = ["helper"]   # which command records the groups: prep, run, confirm
_SELF_START: list = []      # this process's start time, as proc_start prints it


def verify_role(name: str) -> None:
    _VERIFY_ROLE[0] = name


def self_start() -> str | None:
    if not _SELF_START:
        _SELF_START.append(proc_start(os.getpid()))
    return _SELF_START[0]


def owner_alive(g: dict) -> bool:
    """Is the helper process that recorded the group still running? Its pid
    and start time are in the entry (fix round 1); an old entry without
    them, or this same process, counts as no live owner."""
    owner = g.get("owner")
    if not owner or int(owner) == os.getpid() or not g.get("owner_start"):
        return False
    return proc_start(int(owner)) == g["owner_start"]


def verify_kill_groups(job: str, key: str, spare: str | None = "prep") -> list[str]:
    """The recovery rule over a record's groups: kill each one that is still
    alive and drop it from the record. Recorded ids only; never pkill.

    `spare` keeps groups whose owner is a live helper process:
    "prep" (verify-run, verify-confirm, verify-collect) keeps a running
    verify-prep's venv build, which those commands then wait for;
    "live" (gc on an env that is not finished) keeps every group of a live
    owner, so only orphans of a killed helper are killed; None (an env torn
    down) kills them all.

    Fix round 1 of step 4: each recorded group is killed with its
    descendants' groups (kill_groups), and then the orphaned groups that
    still name the env's worktrees or hold its ports are killed too
    (verify_reap_strays): a runner killed earlier leaves its detached
    `next dev` with no recorded group. A group with a live parent outside
    it is never a stray, so a kept group's tree is safe."""
    rec = rec_read(job, key)
    if not rec:
        return []
    acts, kept, seen = [], set(), set()
    for g in rec.get("groups") or []:
        seen.add(g.get("pgid"))
        if spare and owner_alive(g) and (spare == "live" or g.get("role") == "prep"):
            kept.add(g.get("pgid"))
            acts.append(f"{g['pgid']}: kept (owner {g.get('owner')} alive)")
            continue
        acts.append(f"{g['pgid']}: {recover_group(g)}")
        if g.get("mark"):
            # Review r2, major: the group's sandbox, also processes that left it.
            reaped, ok = verify_reap_sandbox(str(g["mark"]))
            acts += reaped
            if ok:
                verify_mark_drop(str(g["mark"]))
    if seen:
        rec_update(job, key, lambda r: r.update(groups=[
            g for g in r.get("groups") or [] if g.get("pgid") in kept or g.get("pgid") not in seen]))
    return acts + verify_reap_strays(verify_env_paths(rec), rec.get("ports") or [])


def verify_env_paths(rec: dict) -> list[str]:
    """The worktrees and folders of an env whose processes are its own: the
    agent's base and head worktrees, the confirm worktrees and env folder,
    the agent's folder (fix round 2 of step 4), and its private run folder,
    which holds the agent's runs' HOME and TMPDIR (GOO-910)."""
    folder = rec.get("folder")
    return [str(p) for p in list((rec.get("worktrees") or {}).values())
            + list((rec.get("confirm_env") or {}).values())
            + [folder, folder and verify_private_dir(Path(folder))] if p]


def _on_signal(signum, frame) -> None:
    for pgid in list(_LIVE_GROUPS):
        kill_group(pgid, grace=2.0)
    for nonce in list(_LIVE_MARKS):   # review r2: the runs' sandboxes too
        if verify_reap_sandbox(nonce)[1]:
            verify_mark_drop(nonce)
    sys.exit(1)


def verify_signals() -> None:
    signal.signal(signal.SIGTERM, _on_signal)
    signal.signal(signal.SIGINT, _on_signal)


def run_recorded(job: str, key: str, args: list[str], timeout: float, cwd: Path,
                 env: dict | None, partial: dict | None = None
                 ) -> tuple[subprocess.CompletedProcess | None, float, bool]:
    """run_group with the group recorded in the private record before the
    wait, and reaped after it: a member that outlived its leader is killed.
    Returns (result or None on a timeout, seconds, timed_out). On a timeout
    the output so far goes into `partial` (stdout, stderr) when one is given
    (fix round 1 of step 4: the log of a run that hung is not empty)."""
    entry: dict = {}
    nonce = verify_mark_of(args)
    if nonce:
        _LIVE_MARKS.append(nonce)

    def on_start(pgid: int) -> None:
        _LIVE_GROUPS.append(pgid)
        entry.update(pgid=pgid, start=proc_start(pgid), cmd=Path(args[0]).name, at=now(),
                     owner=os.getpid(), owner_start=self_start(), role=_VERIFY_ROLE[0])
        if nonce:
            entry["mark"] = nonce
        rec_update(job, key, lambda r: r.setdefault("groups", []).append(dict(entry)))

    t0 = time.monotonic()
    res, timed_out = None, False
    try:
        res = run_group(args, max(1, int(timeout)), cwd, env=env, on_start=on_start)
    except subprocess.TimeoutExpired as e:
        timed_out = True
        if partial is not None:
            for k in ("stdout", "stderr"):
                v = getattr(e, k, None)
                partial[k] = v.decode(errors="replace") if isinstance(v, bytes) else (v or "")
    finally:
        if entry:
            if group_alive(entry["pgid"]):
                kill_group(entry["pgid"])
        if nonce:
            # Review r2, major: every process of the run's sandbox ends with
            # the run, also one that left the group and the tree (setsid,
            # cwd /, an empty environment).
            reaped, ok = verify_reap_sandbox(nonce)
            if partial is not None and (reaped or not ok):
                partial["reaped"] = reaped if ok else None
            if not ok or any(a.startswith(VERIFY_REAP_LIMIT) for a in reaped):
                # GOO-910 review (2): a process of the run may still write;
                # verify-run then removes nothing of what the run left.
                _UNREAPED.append(nonce)
            if ok:
                verify_mark_drop(nonce)
            if nonce in _LIVE_MARKS:
                _LIVE_MARKS.remove(nonce)
        if entry:
            if entry["pgid"] in _LIVE_GROUPS:
                _LIVE_GROUPS.remove(entry["pgid"])
            rec_update(job, key, lambda r: r.update(
                groups=[g for g in r.get("groups") or [] if g.get("pgid") != entry["pgid"]]))
    return res, round(time.monotonic() - t0, 1), timed_out


# --- the child environment and the sandbox (section 6.3)

def _real(p) -> str:
    return os.path.realpath(os.path.expanduser(str(p)))


def _real_under(p) -> str:
    """The real path of `p`'s parent, which the helper owns, plus `p`'s own
    name. Fix round 3 of step 4: a folder the sandbox may write (a worktree,
    HOME, TMPDIR, an out folder) is never resolved, so a link a run planted
    there can never turn into an allow rule, a reap key or a path the
    helper uses."""
    s = os.path.expanduser(str(p)).rstrip("/") or "/"
    return os.path.join(_real(os.path.dirname(s) or "."), os.path.basename(s))


def _dirs_between(top: str, p: str) -> list[str]:
    """The folders strictly between `top` and `p` (`p` under `top`), the
    deepest first: for `top`/frontend/node_modules, `top`/frontend."""
    out, d = [], os.path.dirname(p)
    while d.startswith(top.rstrip("/") + "/"):
        out.append(d)
        d = os.path.dirname(d)
    return out


def verify_private_dir(envdir: Path) -> Path:
    """The private run folder of an env folder: the sandbox profiles and the
    pycache mirror, whose paths name the job's venv. It sits outside the
    agent's folder, so nothing there tells the agent the job or the side."""
    return VERIFY_PRIV / "envs" / Path(envdir).name


class VerifyTampered(Exception):
    """A folder a sandboxed run may write was replaced (fix round 3 of step
    4): the env ends as tampered, and nothing runs with it."""


def verify_write_roots(tree: Path, envdir: Path, out: Path | None = None) -> list[Path]:
    """The folders one invocation may write (6.3, fix round 2 of step 4):
    the worktree, the env folder's home, tmp and uploads, the private
    pycache and tsc folders, and the invocation's own out folder."""
    priv = verify_private_dir(envdir)
    return ([Path(tree)] + [Path(envdir) / d for d in VERIFY_ENV_WRITABLE]
            + [priv / d for d in ("pycache", VERIFY_PRIV_W)] + ([Path(out)] if out else []))


def _mkroot(p: Path) -> None:
    """Make the folder `p` when nothing is there; never follow or replace
    what is (fix round 3 of step 4: a link a run planted stays a link, and
    verify_roots_ready reports it)."""
    Path(p).parent.mkdir(parents=True, exist_ok=True)
    try:
        os.mkdir(str(p), 0o755)
    except FileExistsError:
        pass


def verify_roots_ready(tree: Path, envdir: Path, out: Path | None = None) -> None:
    """Before each invocation (fix round 3 of step 4): every folder the
    run may write is a real folder, not a link and not a file. Missing ones
    are made here, as the profile denies writes to the folders' own entries
    (a run can no longer make, remove or replace them). Raises
    VerifyTampered: a run could have replaced one with a link before the
    profile denied that, and the next profile must never allow its target."""
    for base in (Path(envdir), verify_private_dir(envdir)):
        base.mkdir(parents=True, exist_ok=True)
        if not stat.S_ISDIR(os.lstat(str(base)).st_mode):
            raise VerifyTampered(f"a folder of the env was replaced: {base.name}")
    for p in verify_write_roots(tree, envdir, out):
        if p != Path(tree):
            _mkroot(p)
        try:
            st = os.lstat(str(p))
        except FileNotFoundError:
            continue   # a worktree that is not there: nothing to follow, nothing allowed
        if not stat.S_ISDIR(st.st_mode):
            what = "the worktree" if p == Path(tree) else p.name
            raise VerifyTampered(f"a folder the run may write was replaced by a link or a file: {what}")


def verify_loopback_ports(ports) -> list[int]:
    """The loopback ports the pytest sandbox lets through: the env's two
    ports and the closed port 9. The plugin gets the same list, so a connect
    the sandbox refuses is recorded even when the code swallows the EPERM."""
    return sorted(set(int(p) for p in (ports or [])) | {9})


def verify_child_env(runner: str, envdir: Path, out: Path, tree: Path,
                     targets: list[str], port: int | None = None,
                     ports: list[int] | None = None, busy=None) -> dict:
    """The whole environment of a test process, built from nothing: no
    variable of the helper's own environment reaches it (M10)."""
    home, tmp = envdir / "home", envdir / "tmp"
    for p in (home, tmp):
        _mkroot(p)   # fix round 3 of step 4: a planted link to a file no longer crashes here
    env = {"PATH": VERIFY_PATH, "LANG": VERIFY_LANG, "TMPDIR": str(tmp) + "/", "HOME": str(home),
           "COREPACK_HOME": _real(VERIFY_COREPACK_HOME), "COREPACK_ENABLE_NETWORK": "0",
           "PLAYWRIGHT_BROWSERS_PATH": _real(VERIFY_PW_BROWSERS), "NEXT_TELEMETRY_DISABLED": "1",
           "AWS_CONFIG_FILE": "/dev/null", "AWS_SHARED_CREDENTIALS_FILE": "/dev/null",
           "AWS_EC2_METADATA_DISABLED": "true", "NO_COLOR": "1"}
    if runner == "pytest":
        env.update(VERIFY_PYTEST_ENV)
        env.update(PYTHONPATH=str(VERIFY_LIB), FACTORY_VERIFY_OUT=str(out),
                   FACTORY_VERIFY_TARGETS=os.pathsep.join(targets),
                   FACTORY_VERIFY_TREE=str(tree), FACTORY_VERIFY_FOREIGN=str(CTX.WORKTREES),
                   TIKTOKEN_CACHE_DIR=str(VERIFY_TIKTOKEN_CACHE),
                   PYTHONPYCACHEPREFIX=str(verify_private_dir(envdir) / "pycache"),
                   UPLOAD_DIR=str(envdir / "uploads"),
                   FACTORY_VERIFY_LOOPBACK_PORTS=",".join(str(p) for p in verify_loopback_ports(ports)))
        if runner in VERIFY_NO_LISTEN:
            # Review r1, blocker: the sandbox refuses every IP bind and
            # listen; the plugin records one, so a swallowed EPERM is never
            # an honest assertion.
            env["FACTORY_VERIFY_LISTEN"] = "deny"
    else:
        env.update(NODE_OPTIONS=f"--require {VERIFY_LIB / 'verify_net_guard.cjs'}",
                   VERIFY_NET_LOG=str(out.parent / "net.jsonl"),
                   # Build step 4: the preload also records a loopback connect
                   # the sandbox refuses, so a swallowed EPERM is never an
                   # honest assertion (the Node half of the s2 fix round 2 gap).
                   VERIFY_NET_LOOPBACK_OK=verify_node_loopback_spec(ports, busy, runner),
                   # Review r1, blocker: the preload refuses a listener that is
                   # not on loopback; for vitest (no IP listen in its sandbox)
                   # every IP listener.
                   VERIFY_NET_LISTEN="deny" if runner in VERIFY_NO_LISTEN else "loopback")
        if runner == "playwright":
            # GOO-874: the template's reporter is lib/verify_pw_reporter.mjs,
            # which sends the report down the helper's pipe (invoke_node).
            env.update(VERIFY_PORT=str(port or 0), VERIFY_OUT=str(out.parent),
                       VERIFY_REPORTER=str(VERIFY_LIB / "verify_pw_reporter.mjs"))
        else:
            # Fix round 1 of step 4: the service URLs point at the closed
            # port 9, as the Playwright webServer's do. The repo's
            # src/test/setup.ts would default Supabase to localhost:54321,
            # a denied port, which D2 turns into a wrong-fail.
            env.update(VERIFY_VITEST_ENV)
    return env


def verify_busy_ports() -> list[int] | None:
    """Fix round 3 of step 4: the TCP ports something on this Mac already
    listens on, from one `lsof` snapshot taken when an invocation's profile
    is built. None when lsof gives no answer."""
    try:
        res = subprocess.run([_lsof(), "-nP", "-iTCP", "-sTCP:LISTEN", "-Fn"], capture_output=True,
                             text=True, timeout=20, errors="replace")
    except (OSError, subprocess.TimeoutExpired):
        return None
    if res.returncode not in (0, 1):   # 1: no listener at all
        return None
    out = set()
    for line in res.stdout.splitlines():
        if line.startswith("n"):
            port = line[1:].rsplit(":", 1)[-1]
            if port.isdigit():
                out.add(int(port))
    return sorted(out)


def verify_node_loopback(ports, busy=None) -> list[tuple[int, int]]:
    """The loopback port ranges the Node runners' sandbox lets through: the
    env's two ports, the closed port 9, and the ephemeral range minus
    VERIFY_DENY_PORTS (Turbopack's workers use ephemeral ports, M24). Every
    other loopback port is refused: the other envs and jobs, and the local
    services.

    Fix round 3 of step 4: `busy` (verify_busy_ports, taken when the
    profile is built) are left out of the ephemeral range too: another
    session's local server there is refused. Turbopack's own workers open
    their ports after the snapshot, so they stay allowed. The env's two
    ports and port 9 are never left out."""
    lo, hi = VERIFY_EPHEMERAL
    own = set(int(p) for p in (ports or [])) | {9}
    out = [(p, p) for p in sorted(own) if not lo <= p <= hi]
    cur = lo
    holes = (set(VERIFY_DENY_PORTS) | set(int(p) for p in (busy or []))) - own
    for d in sorted(p for p in holes if lo <= p <= hi):
        if d > cur:
            out.append((cur, d - 1))
        cur = max(cur, d + 1)
    if cur <= hi:
        out.append((cur, hi))
    return out


def verify_node_loopback_spec(ports, busy=None, runner: str = "playwright") -> str:
    """verify_runner_loopback as the preload reads it: `4700,4701,9,49152-54320`."""
    return ",".join(str(a) if a == b else f"{a}-{b}" for a, b in verify_runner_loopback(runner, ports, busy))


def verify_runner_loopback(runner: str, ports, busy=None) -> list[tuple[int, int]]:
    """The loopback port ranges a runner's sandbox lets through. Review r1,
    minor 16 a: only VERIFY_EPHEMERAL_RUNNERS (Playwright, for `next dev`)
    get the ephemeral range; pytest, vitest and the type check get the env's
    two ports and port 9 (verify_loopback_ports), so a listener that starts
    after the busy-port snapshot (another Claude Code session) is out of
    their reach."""
    if runner in VERIFY_EPHEMERAL_RUNNERS:
        return verify_node_loopback(ports, busy)
    return [(p, p) for p in verify_loopback_ports(ports)]


_DARWIN_DIRS: dict = {}


def darwin_user_dir(name: str) -> str | None:
    """`getconf DARWIN_USER_TEMP_DIR` (or _CACHE_DIR) as a real path without
    the trailing slash, once per process; None when getconf gives none."""
    if name not in _DARWIN_DIRS:
        try:
            res = subprocess.run(["/usr/bin/getconf", name], capture_output=True, text=True, timeout=10)
            out = res.stdout.strip().rstrip("/") if res.returncode == 0 else ""
        except (OSError, subprocess.TimeoutExpired):
            out = ""
        _DARWIN_DIRS[name] = _real(out) if out.startswith("/") else None
    return _DARWIN_DIRS[name]


def _sb(p: str) -> str:
    return '"' + p.replace("\\", "\\\\").replace('"', '\\"') + '"'


def verify_read_rules(reads: list[str], denied: list[str], meta_extra=()) -> list[str]:
    """Review r2, major (owner data outside the home): the read rules of a
    sandbox, as an allow list. Everything is denied; the system roots
    (VERIFY_READ_SYSTEM, VERIFY_READ_LITERAL) are allowed, the data folders
    inside them (VERIFY_DENY_READ_SYSTEM) and `denied` (the home, the
    sessions' folder, the owner's T and C folders) are denied again, and
    `reads` (the run's own folders) are allowed back last, with
    `file-read-metadata` on each ancestor (Node's realpath, getcwd). Every
    rule is `file-read*`: a rule naming `file-read-data` would be decided
    before them all (see VERIFY_READ_LITERAL)."""
    reads = list(dict.fromkeys(reads))
    lines = ["(deny file-read*)",
             "(allow file-read* " + " ".join([f"(literal {_sb(p)})" for p in VERIFY_READ_LITERAL]
                                            + [f"(subpath {_sb(p)})" for p in VERIFY_READ_SYSTEM]) + ")",
             "(deny file-read* " + " ".join(f"(subpath {_sb(p)})" for p in VERIFY_DENY_READ_SYSTEM) + ")",
             "(allow file-read* " + " ".join(f"(subpath {_sb(p)})" for p in VERIFY_READ_SYSTEM_BACK) + ")"]
    for d in dict.fromkeys(denied):
        lines.append(f"(deny file-read* (subpath {_sb(d)}))")
    if reads:
        lines.append("(allow file-read* " + " ".join(f"(subpath {_sb(p)})" for p in reads) + ")")
    meta = list(meta_extra) + list(VERIFY_READ_META)
    for p in reads + list(VERIFY_READ_SYSTEM_BACK):
        cur = ""
        for part in p.strip("/").split("/")[:-1]:
            cur += "/" + part
            meta.append(cur)
    meta = [m for m in dict.fromkeys(meta) if m]
    if meta:
        lines.append("(allow file-read-metadata " + " ".join(f"(literal {_sb(p)})" for p in meta) + ")")
    return lines


def verify_listen_node() -> str | None:
    """The real path of the Node that VERIFY_PATH finds (what SBPL's
    `process-path` matches), or None."""
    p = shutil.which("node", path=VERIFY_PATH)
    return _real(p) if p else None


def verify_listen_rules() -> list[str]:
    """Targeted fix 2a: the listen rules of a runner that must listen
    (Playwright, for `next dev`): only VERIFY_PATH's Node may bind or listen
    at all, and nothing on IPv6 (see VERIFY_LISTEN_V6). With no Node found,
    no IP bind or listen at all."""
    node = verify_listen_node()
    first = (f"(deny network-inbound (require-not (process-path {_sb(node)})))" if node
             else '(deny network-inbound (local ip "*:*"))')
    return [first, VERIFY_LISTEN_V6]


def verify_profile(tree: Path, envdir: Path, venv: Path | None, ports: list[int],
                   runner: str = "pytest", out: Path | None = None, busy=None) -> str:
    """The sandbox profile of one invocation, rules in the order of 6.3:
    network, reads (nothing under the home but the allow list), and writes
    (only the allow list, the worktree, and since fix round 2 of step 4 the
    env folder's home, tmp and uploads, the invocation's `out` folder and
    the private pycache and tsc folders).

    Network. Section 6.3 allows all of loopback and then denies the other
    envs' and jobs' ports and the local services with `remote tcp` rules.
    Measured on this Mac (Darwin 27.2, build step 2): those deny rules hold
    for only about 45% of the ports, the same ports on every run of a given
    profile (Redis's 6379 among the leaks), while an allow list of single
    loopback ports leaked none. So pytest, which needs no ephemeral
    loopback port, gets loopback only to the env's two ports and to the
    closed port 9 (the code under test still sees ConnectionRefused there).
    The Node runners keep the section's form: `next dev` needs ephemeral
    loopback ports (M24).

    Build step 4 settles the Node runners the same way: an allow list of
    single loopback ports, the env's two, port 9 and the ephemeral range
    minus VERIFY_DENY_PORTS (verify_node_loopback). Measured on this Mac:
    about 16,400 rules compile in about 3 s per invocation, every listening
    port outside the list (other envs, jobs, 3000, 5432, 6379, 8080,
    54321-54322 and 40 random ports below 49152) got EPERM, and an ephemeral
    listener connected. The section's deny-list form is not used.

    Fix round 3 of step 4: the folders a run may write are named by the
    real path of their parent (which the helper owns) plus their own name,
    never by resolving them: a run could have replaced one with a link.
    verify_roots_ready checks them first (VerifyTampered), and the profile
    denies writes to each folder's own entry and to `<tree>/.git`, so a run
    can write inside them but never remove, rename or replace them, and
    never change the file that tells git where the worktree's repository
    is. `busy` (verify_busy_ports) leaves ports that already listen out of
    the Node runners' ephemeral range.

    Fix round 1 of the final review. Blocker 1: `open` of an app bundle the
    run wrote made LaunchServices start it outside the sandbox, and the
    pasteboard was readable. The profile denies `lsopen`,
    `appleevent-send` and `job-creation`, the pasteboard, LaunchServices
    and AppleEvents mach services (VERIFY_DENY_MACH, _PREFIX), and the exec
    of the tools of those routes (VERIFY_DENY_EXEC). Blocker 2: the owner's
    /private/var/folders is no longer writable (node-compile-cache there is
    code unsandboxed Node loads), and is denied by name as well; /dev is
    narrowed to the devices a run uses (no other terminal). Measured on this
    Mac with the live Playwright, vitest and pytest end-to-end runs: next
    dev and Chromium start, and no runner write was refused.

    Fix round 2 of the final review. The named mach denies of round 1 left
    every other daemon reachable, and a daemon acts outside the sandbox:
    cfprefsd read the owner's preferences and wrote new domains into
    ~/Library/Preferences, and hdiutil's daemons mounted a disk image over a
    folder the run may not write. mach-lookup is now denied by default; only
    VERIFY_ALLOW_MACH (measured: every service the live runs looked up,
    minus those they work without) is allowed, and the named denies follow.
    Signals reach only processes of the run's own sandbox, and no terminal
    device can be opened (the run has none of its own).

    Review r1 (fix round 2, continued). Blocker: a listener on the LAN
    address served a peer. No SBPL rule keeps a listener on loopback (see
    VERIFY_NO_LISTEN), so the runners that need none (pytest, vitest and the
    type check) get `(deny network-inbound (local ip "*:*"))`: no IP bind or
    listen at all. Playwright keeps listening for `next dev` (risk R15).
    Minor 16 a: only Playwright gets the ephemeral loopback range. Minor
    11 a: reads under /private/tmp/claude-<uid> and the owner's T and C
    folders are denied before the read allow list.

    Targeted fixes after review r3 (owner-approved). Fix 1: /Library is no
    longer a system root; only the measured parts are read
    (VERIFY_READ_LIBRARY, VERIFY_READ_LIBRARY_FILES). Fix 2a: under
    Playwright only Node may bind or listen, and nothing on IPv6
    (verify_listen_rules); the SBPL cannot name 127.0.0.1."""
    verify_roots_ready(tree, envdir, out)
    home = _real(HOME)
    lines = ["(version 1)", "(allow default)", "(deny network-outbound)"]
    lines += [f'(allow network-outbound (remote ip "localhost:{p}"))'
              for a, b in verify_runner_loopback(runner, ports, busy) for p in range(a, b + 1)]
    if runner in VERIFY_NO_LISTEN:
        lines.append('(deny network-inbound (local ip "*:*"))')
    else:
        lines += verify_listen_rules()
    priv = verify_private_dir(envdir)
    tree_r = _real_under(tree)
    reads = [_real(p) for p in VERIFY_ALLOW_READ] + [_real(VERIFY_LIB), _real(VERIFY_TIKTOKEN_CACHE),
                                                     tree_r, _real(envdir), _real(priv)]
    if venv is not None:
        reads.append(_real(venv))
    reads = list(dict.fromkeys(reads))
    others = [_real(VERIFY_DENY_READ_TMP.format(uid=os.getuid()))]
    others += [d for d in (darwin_user_dir(n) for n in VERIFY_DENY_READ_DARWIN) if d]
    # Review r2, major: reads are an allow list (verify_read_rules); the home,
    # the sessions' folder and the owner's T and C folders stay denied by
    # name, before the run's own folders are allowed back.
    lines += verify_read_rules(reads, [home] + others, ["/Users", home])
    # Fix round 2: the keychains. Their files, and the daemons that read them
    # for any caller (`security find-generic-password` goes through
    # securityd, which is outside the sandbox).
    lines.append("(deny file-read* " + " ".join(
        f"(subpath {_sb(p)})" for p in (home + "/Library/Keychains", "/Library/Keychains")) + ")")
    # Fix round 2 of the final review (blocker 1, at the root): mach-lookup
    # is denied by default; only the measured services are allowed, and the
    # named denies come after them, so they always win.
    lines.append("(deny mach-lookup)")
    lines.append("(allow mach-lookup " + " ".join(
        [f"(global-name {_sb(n)})" for n in VERIFY_ALLOW_MACH]
        + [f"(global-name-prefix {_sb(n)})" for n in VERIFY_ALLOW_MACH_PREFIX]) + ")")
    lines.append("(deny mach-lookup " + " ".join(
        [f"(global-name {_sb(n)})" for n in VERIFY_DENY_MACH]
        + [f"(global-name-prefix {_sb(n)})" for n in VERIFY_DENY_MACH_PREFIX]) + ")")
    # Fix round 1 of the final review (blocker 1): LaunchServices, AppleEvents
    # and launchd jobs start processes outside the sandbox.
    lines += [f"(deny {op})" for op in VERIFY_DENY_OPS]
    lines.append("(deny process-exec* " + " ".join(f"(literal {_sb(p)})" for p in VERIFY_DENY_EXEC) + ")")
    # Fix round 2 of the final review: no signal to a process outside this
    # run's sandbox (probe misc: `kill -STOP` of an owner process worked),
    # and no other terminal (probe ttyread).
    lines.append("(deny signal)")
    lines.append("(allow signal (target same-sandbox))")
    # Review r1, minor 11 a, and review r2: the metadata of every ancestor of
    # an allowed folder is in verify_read_rules.
    # Fix round 2 of step 4: the run may write the worktree, its own HOME,
    # TMPDIR and upload folder, this invocation's out folder, and the
    # private pycache and tsc folders; not the rest of the agent's folder
    # (evidence/, last-run.json, runs.jsonl, change.diff, committed/) and
    # not the private folder's profiles, which the helper writes outside
    # the sandbox: a link planted there would turn the helper's write into
    # a write anywhere.
    roots = list(dict.fromkeys(_real_under(p) for p in verify_write_roots(tree, envdir, out)))
    writes = [_real(p) for p in VERIFY_ALLOW_WRITE] + roots
    lines.append("(deny file-write*)")
    lines.append("(allow file-write* " + " ".join(f"(subpath {_sb(p)})"
                                                 for p in dict.fromkeys(writes)) + ")")
    # GOO-888: the runners' own code lives under the worktree's node_modules
    # (the root's, hoisted, or frontend's, which node_entry prefers when it
    # exists), and the next invocation runs it with the report pipe. The test
    # may write neither, nor create frontend/node_modules. Only the two
    # caches vite and vitest write there stay open: vite's bundled config
    # (.vite-temp, written anew and imported once per load) and vitest's
    # results cache (.vite/vitest, a write vitest ignores when it fails).
    nm = [tree_r + "/node_modules", tree_r + "/frontend/node_modules"]
    lines.append("(deny file-write* " + " ".join(f"(subpath {_sb(p)})" for p in nm) + ")")
    lines.append("(allow file-write* " + " ".join(f"(subpath {_sb(p + sub)})" for p in nm
                                                 for sub in VERIFY_NODE_MODULES_WRITE) + ")")
    # Fix round 3 of step 4: the roots' own entries and the worktree's .git.
    # Fix round 1 of the final review (blocker 2): the owner's Node compile
    # cache, by name, even though no allow above covers it.
    # Review of #64: the entry of every folder between the worktree and a
    # denied node_modules (frontend/). sandbox-exec checks only a rename's
    # two paths: a run that moved frontend/ away could write the copy's
    # node_modules and move it back.
    tdir = darwin_user_dir("DARWIN_USER_TEMP_DIR")
    cache = "".join(f" (subpath {_sb(tdir + '/' + n)})" for n in VERIFY_DENY_WRITE_TEMP) if tdir else ""
    above = [a for p in nm for a in _dirs_between(tree_r, p)]
    lines.append("(deny file-write* " + " ".join(f"(literal {_sb(p)})" for p in dict.fromkeys(roots + above))
                 + f" (subpath {_sb(tree_r + '/.git')}){cache})")
    # Fix round 2 of the final review: last, so no allow above reopens them.
    lines.append(f'(deny file-read* file-write* (regex #"{VERIFY_DENY_DEV}"))')
    return "\n".join(lines) + "\n"


def verify_wrap(argv: list[str], profile: str, envdir: Path) -> list[str]:
    """argv under /usr/bin/sandbox-exec, with the profile written into the
    env's private run folder (a file, so logs and records do not carry 800
    rules, and outside the agent's folder: the profile names the venv).

    Review r2, major: the profile ends with this invocation's marks
    (verify_mark_rules), and the mark is registered under VERIFY_PRIV/marks
    with this helper's pid and start time before the run starts, so gc
    knows which tagged processes still belong to a live invocation."""
    priv = verify_private_dir(envdir)
    priv.mkdir(parents=True, exist_ok=True)
    nonce = os.urandom(8).hex()
    f = priv / f"sandbox-{nonce}.sb"
    f.write_text(profile + "\n".join(verify_mark_rules(nonce)) + "\n")
    verify_mark_register(nonce)
    return [VERIFY_SANDBOX, "-f", str(f), *argv]


def verify_mark_any() -> str:
    """The mach name every sandbox of this install (VERIFY_PRIV) allows."""
    return VERIFY_MARK_ANY + hashlib.sha256(_real(VERIFY_PRIV).encode()).hexdigest()[:16]


def verify_mark_rules(nonce: str) -> list[str]:
    """The lines that tag a sandbox (VERIFY_MARK_*); last in the profile, so
    no rule before them decides these names."""
    return [f"(allow mach-lookup (global-name {_sb(verify_mark_any())}) (global-name {_sb(VERIFY_MARK_RUN + nonce)}))",
            f"(deny mach-lookup (global-name {_sb(VERIFY_MARK_NONE)}))"]


def verify_mark_of(args) -> str | None:
    """The nonce of a verify_wrap argv, or None for any other command."""
    if len(args) > 2 and args[0] == VERIFY_SANDBOX and args[1] == "-f":
        m = re.fullmatch(r"sandbox-([0-9a-f]{16})\.sb", Path(str(args[2])).name)
        return m.group(1) if m else None
    return None


def verify_mark_register(nonce: str) -> None:
    d = VERIFY_PRIV / VERIFY_MARKS
    d.mkdir(parents=True, exist_ok=True)
    (d / f"{nonce}.mark").write_text(json.dumps({"owner": os.getpid(), "owner_start": self_start(),
                                                 "at": now()}))


def verify_mark_drop(nonce: str) -> None:
    try:
        (VERIFY_PRIV / VERIFY_MARKS / f"{nonce}.mark").unlink()
    except OSError:
        pass


def verify_marks_live(known: dict | None = None, priv: Path | None = None) -> tuple[list[str], list[str]]:
    """(live, dead) registered nonces: live while the helper that registered
    the mark runs (same pid and start time). `known` (gc reap race) keeps
    the answer per (owner, owner_start) across calls: an owner found gone
    stays gone, and one found live stays spared for those calls (the next
    gc reaps it if it is gone by then). `priv` reads another install's
    marks (spec 1.3: the tests' live-path guard reads the live ones)."""
    live, dead = [], []
    d = (VERIFY_PRIV if priv is None else Path(priv)) / VERIFY_MARKS
    for f in sorted(d.glob("*.mark")) if d.is_dir() else []:
        try:
            g = json.loads(f.read_text())
        except (OSError, ValueError):
            g = {}
        nonce = f.name[:-5]
        own = isinstance(g, dict) and g.get("owner") and g.get("owner_start")
        key = (str(g["owner"]), str(g["owner_start"])) if own else None
        if key is not None and known is not None and key in known:
            alive = known[key]
        else:
            alive = bool(own) and (int(g["owner"]) == os.getpid() or proc_start(int(g["owner"])) == g["owner_start"])
            if key is not None and known is not None:
                known[key] = alive
        (live if alive else dead).append(nonce)
    return live, dead


# Runner startup code: pytest puts the ini file's addopts before the command
# line's, so a `-p` plugin the repo's pytest.ini names loaded before
# factory_verify_plugin and found the report pipe's descriptor and nonce in
# os.environ. The plugin is imported first instead, before pytest reads any
# ini file or loads any other plugin; it takes both variables out of the
# environment when it loads. The `-p` below then registers that module.
VERIFY_PYTEST_BOOT = "import factory_verify_plugin, sys, pytest; sys.exit(pytest.console_main())"


def pytest_argv(venv: Path, targets: list[str]) -> list[str]:
    return [str(venv / "bin" / "python"), "-P", "-c", VERIFY_PYTEST_BOOT, "-c", "backend/pytest.ini",
            "-p", "no:cacheprovider", "-p", "no:timeout", "--no-cov", "-p",
            "factory_verify_plugin", *targets]


def shown_argv(argv: list[str], venv: Path | None) -> str:
    """The command as reviews show it: `<venv>` for the venv, repo paths.
    An argument with a space (VERIFY_PYTEST_BOOT) is shell-quoted."""
    import shlex  # noqa: PLC0415
    out = []
    for a in argv:
        if venv is not None and a.startswith(str(venv)):
            a = "<venv>" + a[len(str(venv)):]
        out.append(shlex.quote(a) if re.search(r"\s", a) else a)
    return " ".join(out)


def shown_env(env: dict, envdir: Path, tree: Path) -> dict:
    """The child environment with local paths replaced by placeholders, for
    the review file's Re-run block."""
    reps = [(str(verify_private_dir(envdir)), "<priv>"), (str(envdir), "<env>"), (str(tree), "<tree>"),
            (str(VERIFY_LIB), "<lib>"),
            (str(VERIFY_TIKTOKEN_CACHE), "<tiktoken-cache>"), (str(CTX.WORKTREES), "<worktrees>"),
            (_real(HOME), "<home>"), (str(HOME), "<home>")]
    out = {}
    for k, v in sorted(env.items()):
        for a, b in reps:
            v = v.replace(a, b)
        out[k] = v
    return out


def cut_log(text: str) -> str:
    """At most VERIFY_LOG_MAX bytes: the middle is cut."""
    raw = text.encode(errors="replace")
    if len(raw) <= VERIFY_LOG_MAX:
        return text
    half = VERIFY_LOG_MAX // 2
    return (raw[:half].decode(errors="replace") + "\n[... cut by the helper ...]\n"
            + raw[-half:].decode(errors="replace"))


def _path_forms(p) -> set:
    """`p` as given and as its real path, each also with the home folder
    written `<HOME>`, the form the pytest plugin and verify_imports use."""
    out = {str(p), _real(p)}
    for h in {str(HOME), _real(HOME)}:
        for x in list(out):
            if x.startswith(h + "/"):
                out.add("<HOME>" + x[len(h):])
    return out


def scrub_log(text: str, venv: Path | None, envdir: Path) -> str:
    """A log the agent reads: the venv path (it names the job) becomes
    `<venv>` and the private run folder `<priv>` (sections 4.2, 6.3).

    Fix round 1 of the final review (minor): also their `<HOME>` forms
    (a collect error in the plugin's report.json), and any other venv
    (VENVS/<name>) or private store folder (VERIFY_PRIV/<name>): each names
    a job."""
    reps = [(x, "<priv>") for x in _path_forms(verify_private_dir(envdir))]
    if venv is not None:
        reps += [(x, "<venv>") for x in _path_forms(venv)]
    for a, b in sorted(set(reps), key=lambda x: -len(x[0])):
        text = text.replace(a, b)
    for root, mark in ((VENVS, "<venv>"), (VERIFY_PRIV, "<priv>")):
        for form in sorted(_path_forms(root), key=len, reverse=True):
            text = re.sub(re.escape(form) + r"/[^/\s\"'<>:]+", mark, text)
    return scrub_shapes(scrub_secrets(text))


# --- the session's secrets (review r1, major: procargs)

VERIFY_SECRETS: list = []        # values verify_clean_env removed from this process's environment
VERIFY_SECRET_MIN = 8            # shorter values (flags, "true") are not replaced
VERIFY_SCRUB_PIPE_MAX = 8192     # bytes handed to the re-exec through a pipe; under any pipe buffer


def verify_secret_names(env) -> list[str]:
    """The variables of `env` whose value is a secret: a secret-like name
    (VERIFY_SECRET_NAME, except a path: VERIFY_SECRET_KEEP), or a URL with a
    password under any name. CLAUDE_ENV names stay: owner_terminal() reads
    their presence."""
    out = []
    for k, v in env.items():
        if not v or k in CLAUDE_ENV:
            continue
        if (VERIFY_SECRET_NAME.search(k) and not VERIFY_SECRET_KEEP.search(k)) or VERIFY_SECRET_VALUE.search(v):
            out.append(k)
    return out


def verify_secret_values() -> list[str]:
    """Every secret value this process knows: those verify_clean_env
    removed, and any still in its environment. Longest first."""
    own = [os.environ[k] for k in verify_secret_names(os.environ)]
    return sorted({v for v in list(VERIFY_SECRETS) + own if len(v) >= VERIFY_SECRET_MIN},
                  key=len, reverse=True)


def scrub_secrets(text: str, values: list | None = None) -> str:
    """`text` with every secret value this process knows as `<secret>`;
    `values` is verify_secret_values(), read once by a caller that scrubs
    many strings (scrub_agent_value)."""
    for v in verify_secret_values() if values is None else values:
        if v in text:
            text = text.replace(v, "<secret>")
    return text


def scrub_secrets_bytes(data: bytes) -> bytes:
    for v in verify_secret_values():
        b = v.encode("utf-8", errors="replace")
        if b in data:
            data = data.replace(b, b"<secret>")
    return data


def scrub_shapes(text: str) -> str:
    """Review r2, minor: secrets by shape (VERIFY_SECRET_SHAPES, _ASSIGN,
    _URL), for values the helper never had (another process's token, read
    through procargs). Only on what the agent reads (logs, evidence
    copies), never on a report the helper parses: a test id such as
    `test_api_key.py::test_rotation_works` would read as an assignment."""
    text = shapes_sub(text)
    text = VERIFY_SECRET_ASSIGN.sub(lambda m: m.group(1) + "<secret>", text)
    return VERIFY_SECRET_URL.sub(lambda m: m.group(1) + "<secret>" + m.group(3), text)


def jwt_first(text: str, pos: int, limit: int) -> tuple:
    """(the first VERIFY_SECRET_JWT match that starts at pos to limit, or
    None; a position before which no start matches). GOO-910 (5): when a
    start fails, every later start in the same run of [A-Za-z0-9_-] fails
    too (its first part ends where this one's does, shorter), so the
    search goes on after that run. re's own search tried every start of a
    run such as `eyJa-eyJa-...`, each to the run's end: time that grew with
    the square of the run."""
    while True:
        s = VERIFY_SECRET_JWT_START.search(text, pos, limit + 3)
        if s is None:
            return None, pos
        m = VERIFY_SECRET_JWT.match(text, s.start())
        if m:
            return m, pos
        pos = VERIFY_SECRET_JWT_RUN.match(text, s.end()).end()


def shapes_sub(text: str) -> str:
    """What one re.sub with VERIFY_SECRET_JWT as the third alternative of
    VERIFY_SECRET_SHAPES gave (GOO-910 (5)): each match, leftmost first,
    becomes `<secret>`. At one start the JWT shape comes before every
    shape after it; the two before it start with `s`, never `e`. The JWT
    shape is tried only up to the next other match, and never twice in
    the same failed run, so the time is linear in the text."""
    out, pos, dead = [], 0, 0
    other = VERIFY_SECRET_SHAPES.search(text)
    while True:
        if other is not None and other.start() < pos:
            other = VERIFY_SECRET_SHAPES.search(text, pos)
        limit = other.start() if other is not None else len(text)
        jwt, dead = jwt_first(text, max(pos, dead), limit)
        m = jwt or other
        if m is None:
            break
        out += [text[pos:m.start()], "<secret>"]
        pos = m.end()
    return "".join(out) + text[pos:]


def _scrub_agent_keys(keys, values: list) -> dict:
    """Assign each distinct key a unique display name in insertion order."""
    names, used = {}, set()
    for key in keys:
        base = scrub_agent_value(key, values) if isinstance(key, str) else key
        shown, n = base, 2
        while shown in used:
            shown = f"{base} [{n}]"
            n += 1
        names[key] = shown
        used.add(shown)
    return names


def scrub_agent_value(value, values: list | None = None):
    """GOO-908: a copy of run data for what the verifier agent, a review or
    the job's state reads (last-run.json, runs.jsonl, the verify-run line,
    the review file, prior/why.txt, a backtest row, the state entry): every
    string in it, keys included, through scrub_secrets and scrub_shapes. A
    reporter's text is written by the code under test, which can read the
    secrets of other processes. The verdict is computed from the private
    record, which keeps the raw test ids; its free text (a failure line, a
    reason) is scrubbed where it is cut, so no cut splits a secret. Keys the
    scrub makes equal all stay, numbered ` [2]` as classify_vitest numbers
    equal test ids, so no result row is lost; so does a list item (a test id
    in `flips`, `failing`) that the scrub changed into one already in the
    list. Equal items the scrub did not change (statuses) stay as they are."""
    values = verify_secret_values() if values is None else values
    if isinstance(value, str):
        return scrub_shapes(scrub_secrets(value, values))
    if isinstance(value, (list, tuple)):
        items: list = []
        for v in value:
            got = scrub_agent_value(v, values)
            n, base = 2, got
            while isinstance(v, str) and got != v and got in items:
                got = f"{base} [{n}]"
                n += 1
            items.append(got)
        return items
    if isinstance(value, dict):
        names = _scrub_agent_keys(value, values)
        # Failure lines omit passing tests. Reserve their names first so a
        # failure always points to the same row in both maps (review of #85).
        ids = None
        if isinstance(value.get("tests"), dict) and isinstance(value.get("failure_lines"), dict):
            ids = _scrub_agent_keys(value["tests"] | value["failure_lines"], values)
        out = {}
        for k, v in value.items():
            if ids is not None and k in ("tests", "failure_lines"):
                out[names[k]] = {ids[t]: scrub_agent_value(row, values) for t, row in v.items()}
            else:
                out[names[k]] = scrub_agent_value(v, values)
        return out
    return value


def _interpreter_flags() -> list[str]:
    try:
        return list(subprocess._args_from_interpreter_flags())
    except Exception:   # a private CPython helper: never let it stop a run
        return []


def verify_clean_env(argv: list[str] | None = None) -> None:
    """Review r1, major (procargs). Any process of the owner can read the
    environment every other owner process was started with (sysctl
    KERN_PROCARGS2, `ps eww`); no sandbox rule stops it, and the agent's
    shell carries the session's tokens. The commands that start test or
    install code (VERIFY_CLEAN_CMDS) call this first: when the environment
    holds a secret (verify_secret_names), the helper re-execs itself (same
    pid, same interpreter and flags, same arguments) without those
    variables, so what a run reads of the helper's process names none. The
    values go to the new process through a pipe (never the environment or
    a file), for scrub_secrets. Processes above the helper (the agent's
    shell, Claude Code) still show them: risk R16."""
    fd = os.environ.pop("FACTORY_VERIFY_SCRUB_FD", None)
    if fd is not None:
        try:
            n, data = int(fd), b""
            while True:
                chunk = os.read(n, 65536)
                if not chunk:
                    break
                data += chunk
            os.close(n)
            got = json.loads(data.decode("utf-8", errors="replace"))
            VERIFY_SECRETS[:] = [s for s in got if isinstance(s, str)] if isinstance(got, list) else []
        except (OSError, ValueError):
            pass
    names = verify_secret_names(os.environ)
    if not names:
        return
    values = sorted({os.environ[k] for k in names}, key=len)
    VERIFY_SECRETS[:] = list(dict.fromkeys(list(VERIFY_SECRETS) + values))
    payload, size = [], 2
    for v in [x for x in VERIFY_SECRETS if len(x) >= VERIFY_SECRET_MIN]:
        size += len(json.dumps(v).encode()) + 2
        if size > VERIFY_SCRUB_PIPE_MAX:
            break   # the rest are not replaced in run output; never block on a full pipe
        payload.append(v)
    env = {k: v for k, v in os.environ.items() if k not in names}
    script = sys.argv[0] if sys.argv and os.path.isfile(sys.argv[0]) else __file__
    args = [sys.executable, *_interpreter_flags(), os.path.abspath(script),
            *(sys.argv[1:] if argv is None else argv)]
    r, w = os.pipe()
    try:
        os.write(w, json.dumps(payload).encode())
        os.close(w)
        os.set_inheritable(r, True)
        env["FACTORY_VERIFY_SCRUB_FD"] = str(r)
        sys.stdout.flush()
        sys.stderr.flush()
        os.execve(sys.executable, args, env)
    except OSError as e:
        # The run goes on: the values are still replaced in its output, and
        # the processes above the helper show them anyway (risk R16).
        print(f"factory: could not re-exec without the session's secrets ({e.strerror or e}); "
              "going on", file=sys.stderr)
        for n_ in (r, w):
            try:
                os.close(n_)
            except OSError:
                pass


# --- the clean check (section 6.3)

def ignored_ok(path: str) -> bool:
    """VERIFY_IGNORED_OK: an entry that starts with `/` is a folder at the
    worktree root only; another single-segment entry matches that folder at
    any depth; any other entry is a prefix of the repo-relative path."""
    for e in VERIFY_IGNORED_OK:
        if e.startswith("/"):
            root = e.strip("/")
            if path == root or path.startswith(root + "/"):
                return True
            continue
        seg = e.rstrip("/")
        if "/" not in seg:
            if path == seg or path.startswith(seg + "/") or ("/" + seg + "/") in ("/" + path) \
                    or path.endswith("/" + seg):
                return True
        elif path == e.rstrip("/") or path.startswith(e if e.endswith("/") else e + "/") or path == e:
            return True
    return False


# --- git in a worktree a sandboxed run could write (fix round 3 of step 4)
#
# The helper runs git outside the sandbox. Run plainly in a verify
# worktree, git would read `<tree>/.git` to find the repository, and from
# there a config the run could have written (core.fsmonitor, a filter
# driver, include.path, core.hooksPath): that command would then run as the
# owner. So every git call in a verify worktree first proves that `.git` is
# still the file `git worktree add` wrote (a plain file with one link, not
# a link, naming this worktree's folder under the repo's
# `.git/worktrees/`, whose `gitdir` file names this worktree back), and
# then runs with that folder given explicitly (`--git-dir`, `--work-tree`),
# with fsmonitor, hooks and submodule recursion off, the attributes taken
# from the commit (`--attr-source`), and every configured filter driver
# emptied. The profile also denies writes to `<tree>/.git`.

VERIFY_GIT_SAFE = ("-c", "core.fsmonitor=false", "-c", "core.hooksPath=/dev/null",
                   "-c", "core.untrackedCache=false", "-c", "submodule.recurse=false",
                   "-c", "diff.ignoreSubmodules=all", "-c", "status.submoduleSummary=false",
                   "-c", "protocol.allow=never")
VERIFY_GIT_ENV_DROP = ("GIT_DIR", "GIT_WORK_TREE", "GIT_COMMON_DIR", "GIT_INDEX_FILE",
                       "GIT_OBJECT_DIRECTORY", "GIT_ALTERNATE_OBJECT_DIRECTORIES", "GIT_EXTERNAL_DIFF",
                       "GIT_ATTR_SOURCE")
_GIT_COMMON: dict = {}
_GIT_ATTR_SOURCE: list = []


def git_common_dir() -> str | None:
    """The real path of the repo's common git folder (`<REPO>/.git`), from
    the repo itself, never from a worktree."""
    key = str(CTX.REPO)
    if key not in _GIT_COMMON:
        out = git("rev-parse", "--path-format=absolute", "--git-common-dir", cwd=CTX.REPO, check=False)
        _GIT_COMMON[key] = _real(out) if out and os.path.isabs(out) else None
    return _GIT_COMMON[key]


def git_attr_source_ok() -> bool:
    """git 2.40 and later take `--attr-source`."""
    if not _GIT_ATTR_SOURCE:
        m = re.search(r"(\d+)\.(\d+)", git("version", check=False) or "")
        _GIT_ATTR_SOURCE.append(bool(m) and (int(m.group(1)), int(m.group(2))) >= (2, 40))
    return _GIT_ATTR_SOURCE[0]


def _read_small(dir_fd: int, name: str, limit: int = 4096) -> str | None:
    """A plain file with one link, not a link, at most `limit` bytes."""
    try:
        fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW, dir_fd=dir_fd)
    except OSError:
        return None
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_nlink != 1 or st.st_size > limit:
            return None
        return os.read(fd, limit + 1).decode("utf-8", errors="replace")
    except OSError:
        return None
    finally:
        os.close(fd)


def verify_tree_gitdir(tree: Path) -> tuple[str | None, str | None]:
    """(this worktree's own folder under `<REPO>/.git/worktrees/`, None), or
    (None, why git must not run there). The worktree must be a real folder
    and its `.git` a plain file with one link that names that folder; the
    folder's `gitdir` file, which only git and the helper write, must name
    this worktree's `.git` back. Nothing here resolves a path the sandbox
    could write."""
    try:
        tfd = _dir_chain(Path(tree), [])
    except OSError:
        return None, "the worktree was replaced or removed"
    try:
        text = _read_small(tfd, ".git")
    finally:
        os.close(tfd)
    m = re.fullmatch(r"gitdir: ([^\n]+)\n?", text or "")
    common = git_common_dir()
    if not m or not common:
        return None, "the worktree's .git was replaced"
    tree_r = _real_under(tree)
    admin = os.path.normpath(os.path.join(tree_r, m.group(1)))
    name = os.path.basename(admin)
    if name in ("", ".", "..") or admin != os.path.join(common, "worktrees", name):
        return None, "the worktree's .git was replaced"
    try:
        afd = _dir_chain(Path(common), ["worktrees", name])
    except OSError:
        return None, "the worktree's .git was replaced"
    try:
        back = _read_small(afd, "gitdir")
    finally:
        os.close(afd)
    back = (back or "").strip()
    if not back or os.path.normpath(os.path.join(admin, back)) != os.path.join(tree_r, ".git"):
        return None, "the worktree's .git was replaced"
    return admin, None


def _git_filters_off(admin: str) -> list[str]:
    """`-c` options that empty every filter driver the config names, so no
    `.gitattributes` a run wrote can make git start one."""
    res = subprocess.run(["git", f"--git-dir={admin}", "config", "--name-only", "--get-regexp",
                          r"^filter\."], capture_output=True, text=True, errors="replace",
                         env=_git_env(), cwd=str(CTX.REPO))
    out: list[str] = []
    for key in sorted(set(res.stdout.split())):
        drv = key[len("filter."):].rsplit(".", 1)[0]
        if drv and "\n" not in drv and "=" not in drv:   # `-c a=b.clean=` would split at the first =
            for k, v in (("clean", ""), ("smudge", ""), ("process", ""), ("required", "false")):
                opt = f"filter.{drv}.{k}={v}"
                if opt not in out:
                    out += ["-c", opt]
    return out


def _git_env() -> dict:
    env = {k: v for k, v in os.environ.items() if k not in VERIFY_GIT_ENV_DROP}
    env.update(GIT_NO_LAZY_FETCH="1", GIT_TERMINAL_PROMPT="0")
    return env


def tree_git(tree: Path, sha: str | None = None):
    """A runner of git in a verify worktree, or (None, why) when git must
    not run there (verify_tree_gitdir). The runner takes git's arguments and
    subprocess.run's keywords, and returns the CompletedProcess."""
    admin, why = verify_tree_gitdir(tree)
    if why:
        return None, why
    pre = ["git", "--no-pager", f"--git-dir={admin}", f"--work-tree={tree}", *VERIFY_GIT_SAFE,
           *_git_filters_off(admin)]
    if sha and git_attr_source_ok():
        pre.append(f"--attr-source={sha}")
    env = _git_env()

    def run(args: list[str], **kw):
        kw.setdefault("capture_output", True)
        return subprocess.run(pre + list(args), cwd=str(tree), env=env, **kw)
    return run, None


def _no_link_on_the_way(tree: Path, rel: str) -> bool:
    """Every folder of `rel` under `tree` is a real folder, not a link."""
    try:
        os.close(_dir_chain(Path(tree), str(rel).split("/")[:-1]))
        return True
    except OSError:
        return False


def _link_in_path(tree: Path, rel: str) -> bool:
    """A symbolic link is one of the folders of `rel` under `tree` (lstat,
    no link followed; for telling a link from a file after an O_NOFOLLOW
    open failed)."""
    p = Path(tree)
    for part in str(rel).split("/")[:-1]:
        p = p / part
        try:
            if stat.S_ISLNK(os.lstat(p).st_mode):
                return True
        except OSError:
            return False
    return False


def tree_restore(tree: Path, sha: str, paths) -> str | None:
    """`git checkout -- <paths>` in a verify worktree, only through
    tree_git and only for paths with no link on the way. Returns why it did
    not run, or None."""
    g, why = tree_git(tree, sha)
    if why:
        return why
    ok = [p for p in paths if _no_link_on_the_way(tree, p)]
    if ok:
        g(["checkout", "--quiet", "--", *ok], text=True)
    bad = [p for p in paths if p not in ok]
    return f"a link on the way of a restored file ({bad[0]})" if bad else None


def tree_problems(tree: Path, sha: str, overlay: list[str] | tuple = (),
                  modified: list[str] | tuple = ()) -> list[str]:
    """What is wrong with a throwaway worktree: a moved HEAD, a tracked edit
    (assume-unchanged and skip-worktree included), or a file that is neither
    the overlay nor an allowed ignored folder. `modified` are tracked paths
    the helper itself set to another content for this run. Rewritten files
    (VERIFY_REWRITTEN) are restored first.

    Fix round 3 of step 4: git runs only through tree_git. A replaced
    `.git` (or worktree) is the only problem reported, and no git runs."""
    g, why = tree_git(tree, sha)
    if why:
        return [why]
    restore = [p for p in VERIFY_REWRITTEN if p not in modified]
    if restore:
        tree_restore(tree, sha, restore)
    probs = []
    h = g(["rev-parse", "HEAD"], text=True)
    if h.returncode != 0 or h.stdout.strip() != sha:
        probs.append(f"HEAD is {h.stdout.strip()[:9] or '?'}, not {sha[:9]}")
    cmd = ["diff", "--quiet", "--no-ext-diff", "--no-textconv", "--ignore-submodules=all", "HEAD"] + (
        ["--", ".", *[f":(exclude){m}" for m in modified]] if modified else [])
    if g(cmd).returncode != 0:
        probs.append("a tracked file differs from HEAD")
    flags = g(["ls-files", "-v"], text=True, errors="replace").stdout
    odd = [l[2:] for l in flags.splitlines() if l[:1].islower() or l[:1] == "S"]
    if odd:
        probs.append(f"hidden index flags on {odd[0]}" + (f" (+{len(odd) - 1})" if len(odd) > 1 else ""))
    st = g(["status", "--porcelain", "--ignored=matching", "--untracked-files=all",
            "--ignore-submodules=all", "-z"], text=True, errors="replace").stdout
    allowed = set(overlay) | set(modified)
    for e in st.split("\0"):
        if len(e) < 4:
            continue
        code, path = e[:2], e[3:]
        if code in ("??", "!!") and os.path.islink(str(tree / path.rstrip("/"))):
            # Fix round 2 of step 4: a link a run planted, even on an allowed
            # path (node_modules, tsconfig.verify.json), would make a later
            # unsandboxed write or install land outside the tree.
            probs.append(f"a link the run made: {path.rstrip('/')}")
            continue
        if code in ("??", "!!"):
            if path in allowed or ignored_ok(path):
                continue
            probs.append(f"unknown file {path}")
        elif path not in allowed:
            probs.append(f"changed file {path}")
    return list(dict.fromkeys(probs))


# --- venvs and installs (verify-prep)

def venv_has_extras(venv: Path) -> bool:
    if not (venv / "bin" / "python").exists():
        return False
    sites = list(venv.glob("lib/python3*/site-packages"))
    return bool(sites) and all(any((s / n).exists() for s in sites) for n in VERIFY_VENV_NEEDS)


def git_show(sha: str, path: str) -> str | None:
    res = subprocess.run(["git", "show", f"{sha}:{path}"], cwd=CTX.REPO, capture_output=True,
                         text=True, errors="replace")
    return res.stdout if res.returncode == 0 else None


def reqs_digest(sha: str) -> str:
    h = hashlib.sha256()
    for f in VERIFY_REQ_FILES:
        h.update(f.encode() + b"\0" + (git_show(sha, f) or "").encode() + b"\0")
    return h.hexdigest()


# The only options a head's changed requirement file may carry: where wheels
# come from. uv lets a `--no-binary <pkg>` line in a requirements file
# override `--no-build`, does not apply `--no-build` to `-e`, and `-r`/`-c`
# read a file not checked here; so any other option refuses the venv.
VERIFY_HEAD_REQ_OPTIONS = frozenset({"-i", "--index-url", "--extra-index-url", "--no-index",
                                     "-f", "--find-links", "--trusted-host", "--pre"})
VERIFY_REQ_PIN = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*(\[[A-Za-z0-9._, -]*\])? ?== ?[A-Za-z0-9._+!-]+")


def req_lines(text: str) -> list[str]:
    """A requirements file's physical lines with comments (a `#` at the
    start or after whitespace, as uv reads them) and blank lines dropped,
    whitespace collapsed. A continuation's next line stays its own line,
    so an option on it is still seen."""
    out = []
    for line in text.splitlines():
        line = " ".join(re.sub(r"(^|\s)#.*", "", line).rstrip("\\").split())
        if line:
            out.append(line)
    return out


def head_req_option(text: str) -> str | None:
    """The first option in a head's requirement file that is not a wheel
    source or a `--hash`, or None."""
    for line in req_lines(text):
        toks = line.split()
        for i, tok in enumerate(toks):
            if not tok.startswith("-") or tok == "-":
                continue
            name = tok.split("=", 1)[0] if tok.startswith("--") else tok[:2]
            if name == "--hash":   # a requirement's (or its continuation's)
                continue
            if name not in VERIFY_HEAD_REQ_OPTIONS or i > 0 and not toks[0].startswith("-"):
                return name
    return None


def base_equal_pins(head_text: str, base_text: str) -> str | None:
    """A requirements file of the head's plain `name==version` pins that the
    base pins the same way, with the base's index options, when the head's
    index options equal the base's; else None. Building these runs only
    what the base's own venv build runs."""
    h, b = req_lines(head_text), req_lines(base_text)
    opts = lambda ls: [x for x in ls if x.startswith("-") and not x.startswith("--hash")]  # noqa: E731
    bopts = opts(b)
    if opts(h) != bopts:
        return None
    base_pins = {x for x in b if VERIFY_REQ_PIN.fullmatch(x)}
    pins = [x for x in h if x in base_pins]
    return "\n".join(bopts + pins) + "\n" if pins else None


def build_verify_venv(job: str, key: str, venv: Path, sha: str, workdir: Path,
                      deadline: float | None = None, build: bool = True,
                      base: str | None = None) -> str | None:
    """The builder's recipe with the CI extras, from the side's requirement
    files at `sha`. Returns why it failed, or None. Reused when its stamp
    says it was built from the same files.

    The install runs outside the sandbox with the real HOME, and building a
    source distribution runs its code there (setup.py, a PEP 517 backend, a
    git or local-path requirement). `build=False` (requirement files the
    head changed, which the base never had) adds `--no-build`: wheels only,
    so no code the head's dependency changes name runs before the sandbox;
    a requirement that needs a build fails the venv instead. Its files may
    name no option but a wheel source (`head_req_option`). With `base`, the
    head's plain pins that the base pins the same way, from the same index,
    are installed first, with builds and `--no-deps`: the base's own venv
    builds those, so a head that leaves them alone still verifies."""
    digest = reqs_digest(sha)
    stamp_f = venv / ".factory-verify-reqs"
    if venv_has_extras(venv) and stamp_f.exists() and stamp_f.read_text().strip() == digest:
        return None
    swap = lambda t: re.sub(r"(?m)^torch\s*@\s*https?://\S+.*$", "torch==2.6.0", t)  # noqa: E731
    lock = git_show(sha, VERIFY_REQ_FILES[0])
    ci = git_show(sha, VERIFY_REQ_FILES[1])
    if lock is None:
        return f"{VERIFY_REQ_FILES[0]} missing at {sha[:9]}"
    lock = swap(lock)
    pins = None
    if not build:
        for f, text in zip(VERIFY_REQ_FILES, (lock, ci or "")):
            opt = head_req_option(text)
            if opt:
                return (f"venv build refused: the head's {f} differs from the base's and names "
                        f"`{scrub_agent_value(opt)[:40]}`, which could build a source "
                        "distribution outside the sandbox")
        if base:
            block = git_show(base, VERIFY_REQ_FILES[0])
            pins = base_equal_pins(lock + "\n" + (ci or ""),
                                   swap(block or "") + "\n" + (git_show(base, VERIFY_REQ_FILES[1]) or ""))
    workdir.mkdir(parents=True, exist_ok=True)
    lock_f, ci_f = workdir / f"lock-{sha[:9]}.txt", workdir / f"ci-{sha[:9]}.txt"
    pins_f = workdir / f"pins-{sha[:9]}.txt"
    lock_f.write_text(lock)
    ci_f.write_text(ci or "")
    if pins:
        pins_f.write_text(pins)
    if venv.exists():
        shutil.rmtree(venv, ignore_errors=True)
    venv.parent.mkdir(parents=True, exist_ok=True)
    env = dict(os.environ)  # installs run with the real HOME for their caches
    py = str(venv / "bin" / "python")
    for args in (["uv", "venv", "--quiet", "--python", "3.11", str(venv)],
                 *([["uv", "pip", "install", "--quiet", "--python", py, "--no-deps", "-r", str(pins_f)]]
                   if pins else []),
                 ["uv", "pip", "install", "--quiet", "--python", py,
                  *(() if build else ("--no-build",)),
                  "-r", str(lock_f), "-r", str(ci_f), *VERIFY_VENV_EXTRAS]):
        t = prep_budget(VERIFY_PREP_TIMEOUT["venv"], deadline)
        if t < 5:
            return "venv build: no time left before the confirm wall"
        res, secs, to = run_recorded(job, key, args, t, workdir, env)
        if to:
            return f"venv build timed out after {round(t)}s"
        if res is None or res.returncode != 0:
            tail = ((res.stderr or res.stdout or "") if res else "").strip().splitlines()[-1:] or ["?"]
            pre = "" if build else ("the head's requirement files differ from the base's, so only "
                                    "pins equal to the base's build outside the sandbox: ")
            return f"venv build failed: {pre}{scrub_agent_value(tail[0])[:200]}"   # GOO-908: scrubbed, then cut
    stamp_f.write_text(digest + "\n")
    return None


def choose_venvs(job: str, key: str, rec: dict,
                 deadline: float | None = None) -> tuple[dict | None, str | None]:
    """{base, head} venv paths. Equal requirement files: one venv for both
    sides, `<job>-verify`, which the helper builds from those files. Never
    the job's own (VENVS/<job>): the builder session makes that one, with
    whatever it chose to install (GOO-1071: the verifier runs only venvs the
    helper built from the base's or the head's requirement files).
    Different files: one `<job>-verify-<digest>` per side, named by its
    requirement files, never by its side, so a test cannot tell the base
    from the head by `sys.executable` (fix round 1)."""
    base, head_sha = rec["base"], rec["head"]
    bd, hd = reqs_digest(base), reqs_digest(head_sha)
    work = verify_store(job, key) / "venv-work"
    if bd == hd:
        v = VENVS / f"{job}-verify"
        why = build_verify_venv(job, key, v, head_sha, work, deadline)
        return (None, why) if why else ({"base": str(v), "head": str(v)}, None)
    out = {}
    for side, sha, dg in (("head", head_sha, hd), ("base", base, bd)):
        v = VENVS / f"{job}-verify-{dg[:8]}"
        # Only the base's requirement files (reviewed, merged) may build a
        # source distribution outside the sandbox; the head's changed ones
        # install wheels only, but for the pins the base has too.
        why = (build_verify_venv(job, key, v, sha, work, deadline) if side == "base"
               else build_verify_venv(job, key, v, sha, work, deadline, build=False, base=base))
        if why:
            return None, why
        out[side] = str(v)
    return {"base": out["base"], "head": out["head"]}, None


def seed_tiktoken(job: str, key: str, venv: Path, deadline: float | None = None) -> str | None:
    if (VERIFY_TIKTOKEN_CACHE / VERIFY_TIKTOKEN_FILE).exists():
        return None
    t = prep_budget(300, deadline)
    if t < 5:
        return "tiktoken cache: no time left before the confirm wall"
    VERIFY_TIKTOKEN_CACHE.mkdir(parents=True, exist_ok=True)
    if par_mode()[0] != "off":
        return _seed_tiktoken_atomic(job, key, venv, t)
    env = {**os.environ, "TIKTOKEN_CACHE_DIR": str(VERIFY_TIKTOKEN_CACHE)}
    res, _, to = run_recorded(job, key, [str(venv / "bin" / "python"), "-c",
                                         "import tiktoken; tiktoken.get_encoding('cl100k_base')"],
                              t, VERIFY_TIKTOKEN_CACHE, env)
    if to or res is None or res.returncode != 0 \
            or not (VERIFY_TIKTOKEN_CACHE / VERIFY_TIKTOKEN_FILE).exists():
        return "tiktoken cache could not be seeded"
    return None


def _seed_tiktoken_atomic(job: str, key: str, venv: Path, t: float) -> str | None:
    """Parallel modes shadow and on (spec 7): two sessions may seed at once,
    so each seeds into cache/tiktoken.<pid>.tmp/ and renames the file into
    place; a reader never sees half a file. The temp folder is removed."""
    tmp = VERIFY_TIKTOKEN_CACHE.parent / f"{VERIFY_TIKTOKEN_CACHE.name}.{os.getpid()}.tmp"
    shutil.rmtree(tmp, ignore_errors=True)
    tmp.mkdir(parents=True)
    try:
        env = {**os.environ, "TIKTOKEN_CACHE_DIR": str(tmp)}
        res, _, to = run_recorded(job, key, [str(venv / "bin" / "python"), "-c",
                                             "import tiktoken; tiktoken.get_encoding('cl100k_base')"],
                                  t, tmp, env)
        if not to and res is not None and res.returncode == 0 and (tmp / VERIFY_TIKTOKEN_FILE).exists():
            os.replace(tmp / VERIFY_TIKTOKEN_FILE, VERIFY_TIKTOKEN_CACHE / VERIFY_TIKTOKEN_FILE)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    if not (VERIFY_TIKTOKEN_CACHE / VERIFY_TIKTOKEN_FILE).exists():
        return "tiktoken cache could not be seeded"
    return None


def host_node_env(base: dict) -> dict:
    """The environment of a Node call the helper makes outside the sandbox
    (fix round 1 of the final review, blocker 2): Node's compile cache off,
    and TMPDIR a folder of the helper's own that no sandboxed run can write,
    so no V8 code a run planted is ever loaded as the owner."""
    tmp = VERIFY_PRIV / "host-tmp"
    if not READ_ONLY:  # read-only runs only `node --version`, which uses no TMPDIR
        tmp.mkdir(parents=True, exist_ok=True)
    env = {k: v for k, v in base.items() if k != "NODE_COMPILE_CACHE"}
    env.update(NODE_DISABLE_COMPILE_CACHE="1", TMPDIR=str(tmp) + "/")
    return env


# GOO-909: the only variables of the owner's environment the frozen install
# sees, with every LC_* variable: what corepack and pnpm need to run and to
# reach the registry (proxy and CA settings). A tree's .npmrc can name any
# variable as ${VAR}, and pnpm sends the value where the tree says (an
# _authToken for a registry host of the tree's choice), so no other variable
# of the owner's (a token, an API key) is ever there to expand.
INSTALL_ENV_KEEP = ("PATH", "HOME", "TMPDIR", "LANG", "TERM",
                    "HTTP_PROXY", "HTTPS_PROXY", "NO_PROXY", "http_proxy", "https_proxy", "no_proxy",
                    "NODE_EXTRA_CA_CERTS", "SSL_CERT_FILE")


def install_env(base: dict) -> dict:
    """The environment of the frozen install (GOO-909): the allowlist above
    from `base`, corepack's settings, then host_node_env. COREPACK_ENV_FILE=0:
    corepack never reads a `.corepack.env` file (in the tree or a folder
    above it), whose COREPACK_* lines would otherwise choose the pnpm it
    runs (COREPACK_HOME, COREPACK_NPM_REGISTRY, COREPACK_INTEGRITY_KEYS).
    COREPACK_HOME is the cache the sandboxed runners read."""
    env = {k: v for k, v in base.items() if k in INSTALL_ENV_KEEP or k.startswith("LC_")}
    env.update(COREPACK_ENV_FILE="0", COREPACK_HOME=_real(VERIFY_COREPACK_HOME))
    return host_node_env(env)


def pnpm_failure(res: subprocess.CompletedProcess | None) -> str:
    """Why a frozen install failed: pnpm's ERR_PNPM_ line when it printed
    one (the lines after it give advice that does not fit here), else the
    last line. A lockfile that records a pnpmfile checksum fails the install
    because the verifier does not load the tree's pnpmfile (GOO-909)."""
    out = ((res.stdout or "") + "\n" + (res.stderr or "")) if res else ""
    err = next((ln.strip() for ln in out.splitlines() if "ERR_PNPM_" in ln), None)
    if err and "ERR_PNPM_LOCKFILE_CONFIG_MISMATCH" in err and "pnpmfileChecksum" in err:
        return ("frozen install failed: ERR_PNPM_LOCKFILE_CONFIG_MISMATCH: the tree has a pnpmfile,"
                " which the verifier does not load")
    if not err:
        tail = ((res.stderr or res.stdout or "") if res else "").strip().splitlines()[-1:] or ["?"]
        err = tail[0]
    return f"frozen install failed: {scrub_agent_value(err)[:200]}"   # GOO-908: scrubbed, then cut


def node_install(job: str, key: str, tree: Path, deadline: float | None = None) -> str | None:
    """A frozen install in the worktree: always an install, never a link
    (M1, M2, M3). Runs outside the sandbox with the real HOME.

    GOO-909: so no code of the tree runs there. `--ignore-scripts` turns
    off every lifecycle script: the tree's own preinstall, install,
    postinstall and prepare, its workspace packages' and its dependencies'
    builds, whatever the tree's .npmrc or pnpm-workspace.yaml allow.
    `--ignore-pnpmfile` keeps pnpm from loading the tree's .pnpmfile.cjs (or
    a pnpmfile its settings or config dependencies name). A command-line
    flag wins over the tree's settings. A tree whose lockfile records a
    pnpmfile checksum then fails the install, which is the safe end. The
    pnpm that runs is VERIFY_PNPM from the corepack cache: install_env turns
    off corepack's `.corepack.env` file, which could name another one, and
    keeps the owner's secrets out of the ${VAR} a tree's .npmrc expands. NOUS
    needs none of this: no package of its workspace has a lifecycle script,
    and pnpm 10.18.2 builds no dependency of its lockfile anyway (it does not
    know the `allowBuilds` setting of NOUS's pnpm-workspace.yaml)."""
    if str(tree) in ((rec_read(job, key) or {}).get("sandboxed") or []):
        # Fix round 2 of step 4: never outside the sandbox in a tree that
        # ran sandboxed code (see ensure_install).
        return "frozen install: the worktree has run sandboxed code"
    t = prep_budget(VERIFY_PREP_TIMEOUT["install"], deadline)
    if t < 5:
        return "frozen install: no time left before the confirm wall"
    res, _, to = run_recorded(job, key, ["corepack", VERIFY_PNPM, "install", "--frozen-lockfile",
                                         "--prefer-offline", "--ignore-scripts", "--ignore-pnpmfile"],
                              t, tree, install_env(dict(os.environ)))
    if to:
        return f"frozen install timed out after {round(t)}s"
    if res is None or res.returncode != 0:
        return pnpm_failure(res)
    return None


def chromium_missing() -> bool:
    return not any(Path(_real(VERIFY_PW_BROWSERS)).glob("chromium*"))


def prep_budget(limit: float, deadline: float | None) -> float:
    """A preparation step's timeout: its own limit, cut to the time left
    before `deadline` (a monotonic time) when one is given."""
    return limit if deadline is None else min(limit, deadline - time.monotonic())


def prepare(job: str, key: str, rec: dict, runner: str, base_tree: Path | None,
            deadline: float | None = None) -> tuple[dict, str | None]:
    """What a runner needs before it runs: venvs and the tiktoken cache for
    pytest, a frozen install for Node runners, Chromium for Playwright.
    `deadline` bounds every step (verify-confirm's wall)."""
    out: dict = {}
    if runner == "pytest":
        venvs, why = choose_venvs(job, key, rec, deadline)
        if why:
            return out, why
        out["venvs"] = venvs
        why = seed_tiktoken(job, key, Path(venvs["base"]), deadline)
        if why:
            return out, why
    else:
        if runner == "playwright" and chromium_missing():
            return out, ("playwright chromium missing: the owner runs "
                         '"pnpm --dir frontend exec playwright install chromium" once')
        if base_tree is not None:
            why = node_install(job, key, base_tree, deadline)
            if why:
                return out, why
            record_install(job, key, base_tree)
    return out, None


def prep_now(job: str, key: str) -> dict:
    """The record's prep entry. A `running` prep whose process is gone (a
    SIGKILL, a reboot) is reported, and recorded, as failed: nothing would
    ever finish it."""
    prep = (rec_read(job, key) or {}).get("prep") or {}
    pid = prep.get("pid")
    if prep.get("state") == "running" and pid and int(pid) != os.getpid() \
            and proc_start(int(pid)) != prep.get("pstart"):
        why = "verify-prep stopped before it finished"

        def f(r):
            if (r.get("prep") or {}).get("state") == "running" and r["prep"].get("pid") == pid:
                r["prep"].update(state="failed", why=why)
        rec_update(job, key, f)
        prep = {**prep, "state": "failed", "why": why}
    return prep


def cmd_verify_prep(job: str, key: str) -> None:
    """Prepare what the agent's runs need, in the background (section 6.3).
    Local: no lease, no Linear. Exit 0 prepared, 1 failed (the reason is in
    the record; verify-run reports it)."""
    rec = rec_read(job, key)
    if not rec or rec.get("state") not in ("open", "red"):
        die(f"no open verify env for {job} {key}", 2)
    verify_signals()
    verify_role("prep")
    t0 = time.monotonic()
    rec_update(job, key, lambda r: r.update(prep={"state": "running", "why": None, "secs": 0,
                                                  "pid": os.getpid(), "pstart": self_start()}))
    runner = rec.get("proof") if rec.get("proof") in VERIFY_RUNNERS else "pytest"
    base_tree = Path(rec["worktrees"]["base"]) if (rec.get("worktrees") or {}).get("base") else None
    got, why = prepare(job, key, rec, runner, base_tree)
    secs = round(time.monotonic() - t0, 1)
    prep = {"state": "failed" if why else "done", "why": why, "secs": secs, "runner": runner,
            "pid": os.getpid(), "pstart": self_start(), **got}
    rec_update(job, key, lambda r: r.update(prep=prep))
    print(f"PREP: {'failed: ' + scrub_agent_value(why) if why else 'done'} ({secs}s)")   # GOO-908
    sys.exit(1 if why else 0)


# --- worktrees and files

def verify_worktree_add(path: Path, sha: str, timeout: float | None = None) -> bool:
    """`git worktree add --detach`. With `timeout` (fix round 2: a verify-run
    must end inside its call budget) the add runs in its own process group,
    which is killed at the timeout; a failed or killed add is removed and
    False comes back. Without it, a failure stops the helper as before."""
    CTX.WORKTREES.mkdir(parents=True, exist_ok=True)
    if timeout is None:
        git("worktree", "add", "--quiet", "--detach", str(path), sha, cwd=CTX.REPO)
        return True
    if timeout < 1:
        verify_worktree_remove(path)   # as before: nothing was started
        return False
    ok = False
    # Parallel Q4: this add writes the shared .git, so modes shadow and on
    # run it under git.lock (a no-op in mode off). The wait for the lock
    # comes out of the same budget; a lock busy for all of it is a failed
    # add, and nothing was added to remove.
    lk, t0 = git_lock(), time.monotonic()
    took = lk.acquire(wait=timeout, where="verify-add")
    if took is False:
        return False
    left = timeout if took is None else timeout - (time.monotonic() - t0)
    try:
        if left < 1:
            par_log("lock-busy", lock=Path(PAR_GIT_LOCK).name, waited=round(timeout, 1),
                    where="verify-add")
            return False               # the lock took the budget; nothing was started
        p = subprocess.Popen(["git", "worktree", "add", "--quiet", "--detach", str(path), sha],
                             cwd=CTX.REPO, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                             start_new_session=True)
        try:
            ok = p.wait(timeout=left) == 0
        except subprocess.TimeoutExpired:
            try:
                os.killpg(p.pid, signal.SIGKILL)
            except OSError:
                pass
            p.wait()
        if not ok:
            # Step 1-2 review minor: the cleanup runs while git.lock is still
            # held. The lock is re-entrant, so its remove and prune wait for
            # nothing and the add stays inside its budget.
            verify_worktree_remove(path)
    finally:
        lk.release(took)
    return ok


def verify_worktree_remove(path: str | Path | None) -> bool:
    """Remove one of the helper's own worktrees. A path whose name is not of
    the helper's form `verify-<token>-<4 hex>` is never touched. False only
    inside `F gc` (gc_git_soft) when git.lock was busy: the worktree is kept
    for the next run."""
    if not path:
        return True
    p = Path(path)
    if not VERIFY_WT_NAME.fullmatch(p.name):
        return True
    try:
        if p.exists():
            git("worktree", "remove", "--force", str(p), cwd=CTX.REPO, check=False)
        if os.path.lexists(str(p)):
            # GOO-910 review r2 (2): through fds, at any depth (remove_tree).
            remove_tree(p)
        git("worktree", "prune", cwd=CTX.REPO, check=False)
    except GitLockBusy:
        return False
    except Exception:
        pass   # GOO-910 review r2 (2): what is left stays for gc; the command goes on
    return True


VERIFY_WT_NAME = re.compile(r"verify-[0-9a-f]{%d}-[0-9a-f]{4}" % (2 * VERIFY_TOKEN_BYTES))
VERIFY_TOKEN_NAME = re.compile(r"[0-9a-f]{%d}" % (2 * VERIFY_TOKEN_BYTES))
VERIFY_DEAD = ("collected", "removed", "retry")   # record states of an env that is over
VERIFY_ENV_WRITABLE = ("home", "tmp", "uploads")   # fix round 2 of step 4: the agent folder's parts a run may write
VERIFY_PRIV_W = "tsc"   # fix round 2 of step 4: the private folder's part the type check writes
VERIFY_ENVS = "envs"   # VERIFY_PRIV/envs/<token>/: a run's profile and pycache, outside the agent's folder


def new_worktree_path(token: str) -> Path:
    return CTX.WORKTREES / f"verify-{token}-{os.urandom(2).hex()}"


def copy_overlay(src: Path, files: list[str], tree: Path) -> None:
    """Copy the reproduction into the worktree. Fix round 2 of step 4: the
    worktree is writable from the sandbox, so no link on the way is
    followed (safe_write); a link in the way raises OSError."""
    for f in files:
        safe_write(tree, f, (src / f).read_bytes())


def remove_overlay(files: list[str], tree: Path) -> None:
    """Remove the helper's overlay files and the folders it made for them,
    never through a link a sandboxed run planted (fix round 2 of step 4)."""
    for f in files:
        safe_unlink(tree, f, prune=True)


VERIFY_RM_OPEN = 24   # GOO-910 review r2 (2): folders _rm_at holds open at once


def _open_dir(dfd: int, name: str, st) -> int | None:
    """`name` in the folder open as `dfd`, opened with O_NOFOLLOW as the
    same folder `st` (its lstat) saw, and made writable for its owner so its
    entries can go. A folder a run made unreadable is opened up first (its
    own mode, never a link's target). None when that fails."""
    try:
        try:
            fd = os.open(name, _DIR_FLAGS, dir_fd=dfd)
        except PermissionError:
            os.chmod(name, 0o700, dir_fd=dfd, follow_symlinks=False)
            fd = os.open(name, _DIR_FLAGS, dir_fd=dfd)
    except (OSError, NotImplementedError):
        return None
    try:
        if os.path.samestat(st, os.fstat(fd)):
            try:
                os.fchmod(fd, 0o700)
            except OSError:
                pass
            return fd
    except OSError:
        pass
    os.close(fd)
    return None


def _empty_dir(top: int) -> bool:
    """Empty the folder open as `top`. GOO-910 review r2 (2): no recursion,
    and at most VERIFY_RM_OPEN folders open at once: a folder met deeper is
    first moved up into `top` under a new name (a rename between two fds of
    the same tree) and emptied from there, so no depth is too deep. Each
    folder is listed once, and once more when that list is done (for what
    was moved into it). True when `top` is empty."""
    stack: list = [[top, "", None]]   # [fd, its name in the folder below it, names left]
    moved = 0
    try:
        while stack:
            frame = stack[-1]
            fd = frame[0]
            if not frame[2]:
                frame[2] = os.listdir(fd)
                if not frame[2]:
                    stack.pop()
                    if stack:
                        os.close(fd)
                        os.rmdir(frame[1], dir_fd=stack[-1][0])
                    continue
            child = frame[2].pop()
            try:
                cst = os.stat(child, dir_fd=fd, follow_symlinks=False)
                if not stat.S_ISDIR(cst.st_mode):
                    os.unlink(child, dir_fd=fd)
                    continue
            except FileNotFoundError:
                continue
            if len(stack) >= VERIFY_RM_OPEN:
                while True:
                    new = f".verify-rm-{moved}"
                    moved += 1
                    try:
                        os.stat(new, dir_fd=top, follow_symlinks=False)
                    except FileNotFoundError:
                        break
                try:
                    os.rename(child, new, src_dir_fd=fd, dst_dir_fd=top)
                except PermissionError:
                    # a folder moved to another parent may need its own write bit
                    os.chmod(child, 0o700, dir_fd=fd, follow_symlinks=False)
                    os.rename(child, new, src_dir_fd=fd, dst_dir_fd=top)
                continue
            cfd = _open_dir(fd, child, cst)
            if cfd is None:
                return False
            stack.append([cfd, child, None])
    except (OSError, NotImplementedError):
        return False
    finally:
        for frame in stack[1:]:
            os.close(frame[0])
    return True


def _rm_at(dfd: int, name: str) -> bool:
    """Remove `name` in the folder open as `dfd`: a file or link is
    unlinked; a folder is opened with O_NOFOLLOW (the same folder the
    lstat saw), emptied through fds (_empty_dir) and removed. Every step
    goes through an fd, never a path string, so a folder swapped for a link
    meanwhile cannot send the delete outside (GOO-910 review). True when
    nothing is left."""
    try:
        st = os.stat(name, dir_fd=dfd, follow_symlinks=False)
    except FileNotFoundError:
        return True
    except OSError:
        return False
    if not stat.S_ISDIR(st.st_mode):
        try:
            os.unlink(name, dir_fd=dfd)
        except FileNotFoundError:
            pass
        except OSError:
            return False
        return True
    fd = _open_dir(dfd, name, st)
    if fd is None:
        return False
    try:
        ok = _empty_dir(fd)
    finally:
        os.close(fd)
    try:
        os.rmdir(name, dir_fd=dfd)
    except FileNotFoundError:
        pass
    except OSError:
        return False
    return ok


def remove_tree(path) -> bool:
    """Remove the folder, file or link `path` through fds from its parent
    (_rm_at): no link at or under it is followed, no depth is too deep, and
    nothing raises (GOO-910 review r2 (2): shutil.rmtree's recursion ends a
    command on a tree a run made deep). True when nothing is left."""
    p = Path(path)
    try:
        fd = os.open(str(p.parent), os.O_RDONLY | os.O_DIRECTORY)
    except OSError:
        return not os.path.lexists(str(p))
    try:
        return _rm_at(fd, p.name)
    except Exception:
        return False
    finally:
        os.close(fd)


def clear_run_folder(envdir: Path, token: str) -> bool:
    """GOO-910 (1): what a run may have written in its run folder (the
    HOME, TMPDIR and upload folders of VERIFY_ENV_WRITABLE, and an out
    folder an interrupted invocation left), removed after each verify-run
    call, so nothing the code under test wrote waits there for the agent.
    The sandbox profiles and the pycache and tsc folders stay.

    GOO-910 review (1): only the env's own private run folder,
    VERIFY_PRIV/envs/<token>, opened from VERIFY_PRIV with O_NOFOLLOW, and
    everything removed through fds (_rm_at): a run folder replaced by a
    link, or any other folder, is refused, and nothing is followed. Returns
    False when it refused or something was left."""
    if not VERIFY_TOKEN_NAME.fullmatch(str(token)) or Path(envdir) != VERIFY_PRIV / "envs" / str(token):
        return False
    try:
        fd = _dir_chain(VERIFY_PRIV, ["envs", str(token)])
    except OSError:
        return False
    ok = True
    try:
        for name in os.listdir(fd):
            if name in VERIFY_ENV_WRITABLE or name.startswith("out-"):
                ok = _rm_at(fd, name) and ok
    except OSError:
        ok = False
    finally:
        os.close(fd)
    return ok


def _nfc(s: str) -> str:
    return unicodedata.normalize("NFC", s)


def _case_blind(top: int) -> bool:
    """GOO-910 review r2 (1): whether the tree's names match without regard
    to case: the volume finds the worktree's `.git` as `.GIT` (APFS's
    default). Review r3 (2): the volume alone decides, not git's
    core.ignorecase: set to true on a volume that tells case apart, it would
    keep run output (`AGENTS.MD`) beside a tracked file (`AGENTS.md`)."""
    try:
        return os.path.samestat(os.stat(".git", dir_fd=top, follow_symlinks=False),
                                os.stat(".GIT", dir_fd=top, follow_symlinks=False))
    except OSError:
        return False


def clear_tree_output(tree: Path, sha: str, keep: list[str] | tuple = ()) -> list[str] | None:
    """GOO-910 (1): every file and folder git does not track in a verify
    worktree (frontend/.next/, frontend/test-results/, __pycache__/,
    .pytest_cache/, a node_modules/ folder the run made, ...), removed
    after each verify-run call. The code under test wrote them and nothing
    scrubs them; the agent reads only the worktree's tracked files.

    GOO-910 review (2), (4), (5): the tree is walked through fds (no link
    followed) and compared with `git ls-files`, so output git never lists
    goes too: the files of a nested `.git/` folder, anything in a
    submodule's folder. Every delete goes through an fd (_rm_at). `keep`
    are the frozen install's node_modules/ folders (install_dirs); each
    stays while it is a real folder, with all it holds but the caches a
    run may write there (review r2 (5), _clear_caches). Only a verify
    worktree (another is left alone, []), and git only through tree_git.
    Returns the paths removed, or None when the tree could not be cleared
    (git refused it, or a path was left): the caller then removes it.

    Review r2 (1): on a volume that ignores case (r3 (2): the volume alone
    decides, not core.ignorecase), names are compared case-folded: two
    tracked paths that differ only in case (`.Jules/a.md`, `.jules/b.md`)
    share one folder on disk, and both files stay."""
    if not VERIFY_WT_NAME.fullmatch(Path(tree).name):
        return []
    g, why = tree_git(tree, sha)
    if why:
        return None
    ls = g(["ls-files", "--stage", "-z"], text=True, errors="surrogateescape")
    if ls.returncode != 0:
        return None
    try:
        top = _dir_chain(Path(tree), [])
    except OSError:
        return None
    blind = _case_blind(top)

    def key(p: str) -> str:
        return _nfc(p).casefold() if blind else _nfc(p)
    files, links, dirs = set(), set(), set()
    for e in ls.stdout.split("\0"):
        meta, tab, path = e.partition("\t")
        if not tab:
            continue
        path = key(path)
        (links if meta.startswith("160000 ") else files).add(path)
        parts = path.split("/")
        dirs.update("/".join(parts[:i]) for i in range(1, len(parts)))
    kept = {key(k) for k in keep}
    removed: list[str] = []
    left = []

    def walk(fd: int, rel: str) -> None:
        for name in sorted(os.listdir(fd)):
            r = f"{rel}/{name}" if rel else name
            n = key(r)
            if (not rel and name == ".git") or n in files:
                continue
            try:
                st = os.stat(name, dir_fd=fd, follow_symlinks=False)
            except FileNotFoundError:
                continue
            if stat.S_ISDIR(st.st_mode) and n in kept:
                # Review r2 (5): the install's folder stays, but not the
                # caches the profile lets a run write in it.
                _clear_caches(fd, name, st, r, removed, left)
                continue
            if stat.S_ISDIR(st.st_mode) and (n in dirs or n in links):
                # A tracked folder: its untracked entries go. A submodule's
                # folder (a gitlink): everything in it goes, the folder stays.
                sub = os.open(name, _DIR_FLAGS, dir_fd=fd)
                try:
                    if os.path.samestat(st, os.fstat(sub)):
                        walk(sub, r)
                    else:
                        left.append(r)
                finally:
                    os.close(sub)
                continue
            (removed if _rm_at(fd, name) else left).append(r)
    try:
        walk(top, "")
    except (OSError, RecursionError):
        return None
    finally:
        os.close(top)
    return None if left else removed


def _clear_caches(dfd: int, name: str, st, rel: str, removed: list, left: list) -> None:
    """GOO-910 review r2 (5): in the install's node_modules folder `name`
    (in the folder open as `dfd`, `st` its lstat), the folders the profile
    lets a run write (VERIFY_NODE_MODULES_WRITE: `.vite-temp`,
    `.vite/vitest`) go, through fds (_rm_at); the folder and the rest of it
    stay. A cache that is not there is fine; one that cannot be reached or
    removed goes into `left`."""
    try:
        nm = os.open(name, _DIR_FLAGS, dir_fd=dfd)
    except OSError:
        left.append(rel)
        return
    try:
        if not os.path.samestat(st, os.fstat(nm)):
            left.append(rel)
            return
        for w in VERIFY_NODE_MODULES_WRITE:
            parts = w.strip("/").split("/")
            opened: list[int] = []
            try:
                cur = nm
                for part in parts[:-1]:
                    cur = os.open(part, _DIR_FLAGS, dir_fd=cur)
                    opened.append(cur)
                os.stat(parts[-1], dir_fd=cur, follow_symlinks=False)
                ok = _rm_at(cur, parts[-1])
            except FileNotFoundError:
                continue
            except OSError:
                ok = False
            finally:
                for fd in opened:
                    os.close(fd)
            (removed if ok else left).append(f"{rel}/{'/'.join(parts)}")
    finally:
        os.close(nm)


def install_dirs(tree: Path) -> list[str]:
    """GOO-910 review (5): the node_modules/ folders a frozen install made
    in `tree`, recorded right after it (no sandboxed code has run there
    yet): each real folder `node_modules` beside a package.json git tracks.
    clear_tree_output keeps these and removes any other."""
    g, why = tree_git(tree)
    if why:
        return []
    ls = g(["ls-files", "-z", "--", "package.json", "*/package.json"], text=True,
           errors="surrogateescape")
    out = []
    for p in ls.stdout.split("\0") if ls.returncode == 0 else []:
        if p == "package.json" or p.endswith("/package.json"):
            rel = p[:-len("package.json")] + "node_modules"
            try:
                fd = _dir_chain(Path(tree), rel.split("/"))
            except OSError:
                continue
            os.close(fd)
            out.append(rel)
    return sorted(out)


def install_keep(rec: dict, tree: Path) -> list[str]:
    """The node_modules/ folders clear_tree_output keeps in `tree`: those
    its install recorded; for an install recorded before GOO-910's review,
    the root's and frontend/'s, the two the profile keeps the run from
    writing."""
    got = (rec.get("install_dirs") or {}).get(str(tree))
    if got is None and str(tree) in (rec.get("installs") or []):
        return ["node_modules", "frontend/node_modules"]
    return list(got or [])


def owner_answers(job: str) -> str:
    """Only the text under each `## The owner answered` heading of the job's
    answers files: never the factory's question or its Why (4.1)."""
    parts = []
    for f in sorted((JOBS / job).glob("answers*.md")):
        body = section(f.read_text(errors="replace"), "The owner answered")
        if body:
            parts.append(body)
    return ("## The owner answered\n\n" + "\n\n".join(parts) + "\n") if parts else ""


def change_files(base: str, head_sha: str) -> list[str]:
    out = git("diff", "--name-only", f"{base}...{head_sha}", cwd=CTX.REPO, check=False)
    return [f for f in out.splitlines() if f]


def write_change(folder: Path, base: str, head_sha: str) -> None:
    """change.diff without test and instruction files, and change-files.txt
    with every changed path, the left-out ones marked."""
    files = change_files(base, head_sha)
    kept, lines = [], []
    for f in files:
        if VERIFY_INSTRUCTION_FILES.search(f):
            lines.append(f"{f}\t(left out: instruction file)")
        elif TEST_FILE.search(f) or VERIFY_TEST_INFRA.search(f):
            lines.append(f"{f}\t(left out: test file)")
        else:
            kept.append(f)
            lines.append(f)
    diff = git("diff", f"{base}...{head_sha}", "--", *kept, cwd=CTX.REPO, check=False) if kept else ""
    safe_write(folder, "change.diff", diff + ("\n" if diff else ""))
    safe_write(folder, "change-files.txt", "\n".join(lines) + ("\n" if lines else ""))


# --- one invocation and one phase

def run_import_check(job: str, key: str, rec: dict, venv: Path, tree: Path, envdir: Path,
                     targets: list[str], ev: Path,
                     deadline: float | None = None) -> tuple[dict, str | None]:
    """verify_imports.py in the side's venv, same env and sandbox as pytest.
    Returns ({file: [missing names]}, soft flag or None)."""
    # GOO-910 review r2 (4): the run folder and the folders a run may write
    # are checked before verify_child_env makes HOME and TMPDIR in them.
    verify_roots_ready(tree, envdir)
    env = verify_child_env("pytest", envdir, envdir / "imports.json", tree, targets,
                           ports=rec.get("ports"))
    argv = [str(venv / "bin" / "python"), "-P", str(VERIFY_LIB / "verify_imports.py"),
            "--root", "backend", *targets]
    argv = verify_wrap(argv, verify_profile(tree, envdir, venv, rec.get("ports") or []), envdir)
    timeout = VERIFY_CHECK_TIMEOUT
    if deadline is not None:
        timeout = max(1, min(timeout, deadline - time.monotonic()))
    res, secs, to = run_recorded(job, key, argv, timeout, tree, env)
    text = (res.stdout if res else "") or ""
    (ev / "imports.jsonl").write_text(cut_log(scrub_log(text, venv, envdir)))
    missing: dict[str, list[str]] = {}
    done = False
    for line in text.splitlines():
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if row.get("done"):
            done = True
        elif row.get("kind") in ("missing-module", "missing-name"):
            name = row.get("module") or "?"
            if row.get("name"):
                name += "." + row["name"]
            f = row.get("file") or ""
            missing.setdefault(os.path.relpath(f, tree) if os.path.isabs(f) else f, []).append(name)
    soft = None
    if to:
        soft = f"import check timed out after {VERIFY_CHECK_TIMEOUT}s"
    elif res is None or res.returncode != 0 or not done:
        soft = f"import check gave no result (exit {res.returncode if res else '?'})"
    return missing, soft


class OutFileBad(Exception):
    """A file a sandboxed run left that the helper will not use: a link, not
    a regular file, or over its size cap (fix round 2 of step 4)."""


def out_file(p: Path, root_real: str, limit: int | None = None, strict: bool = False,
             scrub: bool = True) -> bytes | None:
    """The bytes of a file a sandboxed run wrote under its out folder, or
    None (fix round 1 of step 4). The helper runs outside the sandbox, so it
    never follows a symlink a test planted there: the path must not be a
    link, its real location must be inside `root_real` (the out folder's
    real path, taken before the run), it is opened with O_NOFOLLOW, and it
    must be a regular file with one link.

    Fix round 2: at most `limit` bytes are read. With `strict`, a file that
    is there but unusable (a link, not a regular file, over the cap) raises
    OutFileBad instead of reading as missing, so the caller can fail the
    invocation closed: a test that swaps net.jsonl for a link must not hide
    its blocked connects."""
    limit = VERIFY_OUT_MAX if limit is None else limit

    def bad(why: str):
        if strict:
            raise OutFileBad(f"{p.name}: {why}")
        return None
    if not os.path.lexists(str(p)):
        return None
    try:
        root = root_real.rstrip("/")
        if p.is_symlink() or not _real(p).startswith(root + "/"):
            return bad("a link")
        # Fix round 3 of step 4: opened folder by folder from the out
        # folder with O_NOFOLLOW, so a link swapped in after the check above
        # is never followed either.
        parts = _real(p)[len(root) + 1:].split("/")
        dfd = _dir_chain(Path(root), parts[:-1])
        try:
            fd = os.open(parts[-1], os.O_RDONLY | os.O_NOFOLLOW, dir_fd=dfd)
        finally:
            os.close(dfd)
    except OSError:
        return bad("cannot be opened")
    try:
        st = os.fstat(fd)
        if (st.st_mode & 0o170000) != 0o100000 or st.st_nlink != 1:
            return bad("not a plain file")
        if st.st_size > limit:
            return bad(f"over {limit} bytes")
        chunks, got = [], 0
        while True:
            b = os.read(fd, 1 << 20)
            if not b:
                break
            got += len(b)
            if got > limit:
                return bad(f"over {limit} bytes")
            chunks.append(b)
        # Review r1, major (procargs): a run can read the session's secrets
        # from any owner process; their values never reach the evidence.
        return scrub_secrets_bytes(b"".join(chunks)) if scrub else b"".join(chunks)
    except OSError:
        return bad("cannot be read")
    finally:
        os.close(fd)


# --- the helper's own writes into folders a sandboxed run could reach
# (fix round 2 of step 4). The helper runs outside the sandbox, so a plain
# write would follow a link a test planted (tsconfig.verify.json, an
# overlay folder). These walk the path one folder at a time with
# O_NOFOLLOW from a root the sandbox cannot replace (a worktree, the agent's
# folder), remove whatever is at the leaf, and create it with O_EXCL.

_DIR_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW


def _dir_chain(root: Path, parts: list[str], create: bool = False) -> int:
    """An fd of root/parts..., each folder opened with O_NOFOLLOW: a link
    anywhere on the way raises OSError instead of being followed. `create`
    makes missing folders."""
    fd = os.open(str(root), _DIR_FLAGS)
    try:
        for part in parts:
            if part in ("", ".", ".."):
                raise OSError(22, f"bad path part {part!r}")
            if create:
                try:
                    os.mkdir(part, 0o755, dir_fd=fd)
                except FileExistsError:
                    pass
            nfd = os.open(part, _DIR_FLAGS, dir_fd=fd)
            os.close(fd)
            fd = nfd
    except BaseException:
        os.close(fd)
        raise
    return fd


def safe_write(root: Path, rel: str, data, append: bool = False) -> None:
    """Write root/rel (str or bytes) without following a link: folders are
    made as needed; the leaf is removed and created anew (O_EXCL), or with
    `append` kept only when it is a plain file with one link."""
    parts = str(rel).split("/")
    raw = data.encode() if isinstance(data, str) else data
    fd = _dir_chain(root, parts[:-1], create=True)
    try:
        name = parts[-1]
        flags = os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW
        keep = False
        if append:
            try:
                st = os.stat(name, dir_fd=fd, follow_symlinks=False)
                keep = (st.st_mode & 0o170000) == 0o100000 and st.st_nlink == 1
            except FileNotFoundError:
                pass
        if not keep:
            try:
                os.unlink(name, dir_fd=fd)
            except FileNotFoundError:
                pass
            flags |= os.O_EXCL
        f = os.open(name, flags | (os.O_APPEND if append else 0), 0o644, dir_fd=fd)
    finally:
        os.close(fd)
    with os.fdopen(f, "wb") as fh:
        fh.write(raw)


def safe_unlink(root: Path, rel: str, prune: bool = False) -> None:
    """Remove root/rel without following a link on the way; with `prune`,
    then the folders above it that are empty, up to `root`. A link in the
    path stops it: nothing outside `root` is touched."""
    parts = str(rel).split("/")
    fds = []
    try:
        fds.append(os.open(str(root), _DIR_FLAGS))
        for part in parts[:-1]:
            fds.append(os.open(part, _DIR_FLAGS, dir_fd=fds[-1]))
        try:
            os.unlink(parts[-1], dir_fd=fds[-1])
        except FileNotFoundError:
            pass
        if prune:
            for i in range(len(parts) - 1, 0, -1):
                try:
                    os.rmdir(parts[i - 1], dir_fd=fds[i - 1])
                except OSError:
                    break
    except OSError:
        pass
    finally:
        for fd in fds:
            os.close(fd)


def safe_copytree(src: Path, root: Path, rel: str) -> None:
    """shutil.copytree(src, root/rel, dirs_exist_ok=True) for the helper's
    own private evidence, written with safe_write: no link at the
    destination is followed. Links in `src` are skipped."""
    for dirpath, dirnames, filenames in os.walk(str(src)):
        d = Path(dirpath)
        sub = d.relative_to(src).as_posix()
        for name in sorted(filenames):
            p = d / name
            if p.is_symlink() or not p.is_file():
                continue
            safe_write(root, "/".join(x for x in (rel, "" if sub == "." else sub, name) if x),
                       p.read_bytes())


def invoke(job: str, key: str, rec: dict, runner: str, side: str, tree: Path, envdir: Path,
           venv: Path | None, targets: list[str], ev: Path, label: str,
           imports: dict | None, deadline: float | None = None) -> dict:
    """One sandboxed test invocation, classified. `label` names its evidence
    files (never base or head). Returns a counted result."""
    # GOO-910 review (1): the run folder is checked before the helper makes
    # anything in it, so a run folder replaced by a link gets nothing.
    verify_roots_ready(tree, envdir)
    out_dir = envdir / f"out-{os.urandom(4).hex()}"
    out_dir.mkdir(parents=True, exist_ok=True)
    report_f = out_dir / "report.json"
    env = verify_child_env(runner, envdir, report_f, tree, targets, ports=rec.get("ports"))
    # GOO-863 (report forgery): the run may write out_dir, so the report no
    # longer comes from there. The plugin writes it to a pipe this process
    # holds, with a nonce only the plugin was given (it takes both out of
    # the environment when it loads); report.json is never read.
    argv = pytest_argv(venv, targets)
    timeout = VERIFY_TIMEOUT[runner]
    if deadline is not None:
        timeout = max(1, min(timeout, deadline - time.monotonic()))
    out_real = _real_under(out_dir)
    part: dict = {}
    pipe = report_pipe_open(env)
    try:
        full = verify_wrap(argv, verify_profile(tree, envdir, venv, rec.get("ports") or [], out=out_dir),
                           envdir)
        res, secs, to = run_recorded(job, key, full, timeout, tree, env, partial=part)
    finally:
        report_pipe_close(pipe)
    o, e = ((res.stdout or ""), (res.stderr or "")) if res else (part.get("stdout", ""), part.get("stderr", ""))
    log = ANSI.sub("", (o + "\n" + e) if (res or o or e) else "") + verify_reap_note(part)
    (ev / f"{label}.log").write_text(cut_log(scrub_log(log, venv, envdir)))
    report, forged, data = report_pipe_read(pipe)
    if data:
        # Fix round 1 of the final review (minor): the evidence copy, which
        # the agent's folder receives, goes through scrub_log; the verdict
        # is computed from `report`, read here.
        (ev / f"{label}.json").write_text(scrub_log(data.decode("utf-8", errors="replace"), venv, envdir))
    data = out_file(Path(str(report_f) + ".partial"), out_real)
    if data is not None:
        (ev / f"{label}.partial.json").write_text(scrub_log(data.decode("utf-8", errors="replace"),
                                                            venv, envdir))
    remove_tree(out_dir)   # the run writes it (GOO-910 review r2 (2))
    if not isinstance(report, dict):
        report = None
    try:
        r = classify_pytest(report, res.returncode if res else None, to, targets, imports)
    except (TypeError, ValueError, KeyError, AttributeError, IndexError):
        # Fix round 2 of step 4: the report is written inside the sandbox.
        r = {"exit": res.returncode if res else None, "tests": {},
             "invalid": "malformed run output (report row)"}
    if forged and not to:
        r.update(tests={}, invalid=f"forged or damaged report: {forged}")
    r.update(secs=secs, side=side, log=f"{label}.log",
             versions={"python": (report or {}).get("python"), "pytest": (report or {}).get("pytest")})
    return r


def report_pipe_open(env: dict) -> dict:
    """The report pipe of one verify invocation (GOO-863; vitest and
    playwright since GOO-874): its write end and a fresh nonce go into the
    child's `env` (run_group passes those fds and no other), and a thread
    drains the read end from now on, so a large report never stalls the
    run. The plugin or reporter takes both variables out of the environment
    when it loads, and writes one JSON document carrying the nonce.

    Runner startup code: the nonce itself is never in the child's
    environment, where `ps -wwE` of the process shows it for the whole run
    whatever the process later removes. FACTORY_VERIFY_NONCE_FD names the
    read end of a second pipe that holds the nonce and is already closed
    for writing; the first code of the run (the pytest plugin, which the
    helper imports before pytest starts, or the Node preload) reads it and
    closes it."""
    nonce = os.urandom(16).hex()
    nr, nw = os.pipe()
    try:
        os.write(nw, nonce.encode())
    finally:
        os.close(nw)
    rfd, wfd = os.pipe()
    env.update(FACTORY_VERIFY_REPORT_FD=str(wfd), FACTORY_VERIFY_NONCE_FD=str(nr))
    chunks: list[bytes] = []
    reader = threading.Thread(target=_drain_fd, args=(rfd, chunks, VERIFY_OUT_MAX), daemon=True)
    reader.start()
    return {"wfd": wfd, "nfd": nr, "nonce": nonce, "chunks": chunks, "reader": reader}


def report_pipe_close(pipe: dict) -> None:
    """The helper's copies of the write end and of the nonce pipe, closed
    once the run is over, so the reader sees the end of the pipe when the
    run's copies are gone."""
    for key in ("wfd", "nfd"):
        try:
            os.close(pipe[key])
        except (KeyError, OSError):
            pass


def report_pipe_read(pipe: dict) -> tuple[dict | None, str | None, bytes]:
    """(report, why it is refused, raw bytes) from a closed report pipe. No
    bytes at all is no report (the run crashed or was killed), never a
    pass. A document over VERIFY_OUT_MAX, more than one document, or one
    without this run's nonce is refused: something other than the plugin or
    reporter wrote to the pipe. A pipe still held open 10 s after the run
    (a process the run left behind) gives no bytes."""
    reader = pipe["reader"]
    reader.join(timeout=10)
    data = b"".join(pipe["chunks"]) if not reader.is_alive() else b""
    if len(data) > VERIFY_OUT_MAX:
        return None, "the report is over its size cap", b""
    if not data:
        return None, None, data
    try:
        got = json.loads(data.decode("utf-8", errors="replace"))
    except ValueError as exc:
        return None, f"the pipe held no single report ({str(exc)[:80]})", data
    # GOO-874: compared as bytes; compare_digest raises on a str with a
    # character outside ASCII, which a forged nonce may hold.
    if isinstance(got, dict) and hmac.compare_digest(str(got.pop("nonce", "")).encode(),
                                                     pipe["nonce"].encode()):
        return got, None, data
    return None, "the report does not carry this run's nonce", data


def _drain_fd(fd: int, chunks: list, cap: int) -> None:
    """Read the report pipe to its end (GOO-863), keeping one byte over
    `cap` at most, so a run cannot fill the pipe and stall, nor the helper's
    memory."""
    size = 0
    try:
        while True:
            b = os.read(fd, 65536)
            if not b:
                break
            if size <= cap:
                chunks.append(b[:cap + 1 - size])
                size += len(chunks[-1])
    except OSError:
        pass
    finally:
        os.close(fd)


def vitest_pool_problem(report: dict) -> str | None:
    """GOO-888: why a vitest report's pools void the run, or None. The
    reporter lists every pool vitest resolved (root config, projects,
    poolMatchGlobs); only VERIFY_VITEST_POOL keeps the test out of the
    runner's process."""
    pools = report.get("pools") if isinstance(report, dict) else None
    if not isinstance(pools, list) or not pools:
        return "vitest pool unknown: the reporter could not read it"
    other = sorted({str(p) for p in pools} - {VERIFY_VITEST_POOL})
    if other:
        return (f"vitest pool {', '.join(other)} refused: the test would share the runner's "
                f"process; run it in pool {VERIFY_VITEST_POOL}")
    return None


def node_entry(runner: str, tree: Path | None) -> str:
    """The runner's CLI file, relative to `<worktree>/frontend`: under
    frontend/node_modules, else under the workspace root's node_modules
    (the repo uses pnpm node-linker=hoisted, so the runners live there)."""
    rel = VERIFY_NODE_ENTRY[runner]
    if tree is not None and not (tree / "frontend" / "node_modules" / rel).is_file() \
            and (tree / "node_modules" / rel).is_file():
        return f"../node_modules/{rel}"
    return f"node_modules/{rel}"


def node_argv(runner: str, targets: list[str], repeat_each: int | None = None,
              tree: Path | None = None) -> list[str]:
    """The vitest and playwright argv of section 6.3 (cwd `<worktree>/frontend`).
    GOO-874: node runs the runner's CLI itself, so the report pipe reaches
    the runner's process; the report comes from the helper's reporter
    (lib/verify_vitest_reporter.mjs, copied to VERIFY_VITEST_REPORTER; for
    playwright the template names lib/verify_pw_reporter.mjs through
    VERIFY_REPORTER), never from a file."""
    entry = node_entry(runner, tree)
    if runner == "vitest":
        return ["node", entry, "run",
                *[t[len("frontend/"):] if t.startswith("frontend/") else t for t in targets],
                f"--pool={VERIFY_VITEST_POOL}", "--reporter=default", "--reporter=./" + VERIFY_VITEST_REPORTER[len("frontend/"):]]
    return ["node", entry, "test", "--config=playwright.verify.config.ts",
            f"--repeat-each={repeat_each or VERIFY_REPEAT + VERIFY_PW_DROP}"]


def verify_pw_port(rec: dict) -> int:
    """The dev server's port: the first of the env's pair that is free."""
    ports = [int(p) for p in rec.get("ports") or []]
    return next((p for p in ports if port_free(p)), ports[0] if ports else 0)


def ensure_install(job: str, key: str, tree: Path, deadline: float | None,
                   role: str | None = None) -> tuple[Path, str | None]:
    """The frozen install of a worktree, once: the record lists the trees
    already installed (verify-prep installs the base tree for a Node pin; a
    repro.json runner that differs from the pin, or the head worktree, is
    installed here). Returns (the tree to run in, why it failed or None).

    Fix round 2 of step 4: the install runs outside the sandbox with the
    real HOME, so it never runs in a tree that has run sandboxed code (the
    record's `sandboxed` list): a test there could have planted
    `node_modules` as a link to any folder, and pnpm would write into it or
    remove it. Such a tree (a pytest pin's base, then a vitest repro.json)
    is replaced by a fresh worktree of the same commit first; `role` names
    it in the record's worktrees."""
    rec = rec_read(job, key) or {}
    if str(tree) in (rec.get("installs") or []):
        return tree, None
    if str(tree) in (rec.get("sandboxed") or []):
        if role not in ("base", "head") or (rec.get("worktrees") or {}).get(role) != str(tree):
            return tree, "frozen install: the worktree has run sandboxed code"
        sha = rec["base"] if role == "base" else rec["head"]
        fresh = new_worktree_path(rec["token"])
        t = None if deadline is None else deadline - time.monotonic()
        if t is not None and t < 5:
            return tree, "frozen install: no time left before the confirm wall"
        if not verify_worktree_add(fresh, sha, timeout=t):
            late = deadline is not None and time.monotonic() >= deadline - 1
            return tree, ("frozen install: no time left before the confirm wall" if late
                          else "frozen install: a fresh worktree could not be added")
        rec_update(job, key, lambda r: r["worktrees"].update({role: str(fresh)}))
        verify_worktree_remove(tree)
        tree = fresh
    why = node_install(job, key, tree, deadline)
    if not why:
        record_install(job, key, tree)
    return tree, why


def record_install(job: str, key: str, tree: Path) -> None:
    """A tree's frozen install is done: the record lists the tree, and
    (GOO-910 review (5)) the node_modules/ folders the install made, which
    clear_tree_output keeps."""
    dirs = install_dirs(tree)

    def f(r: dict) -> None:
        r.setdefault("installs", []).append(str(tree))
        r.setdefault("install_dirs", {})[str(tree)] = dirs
    rec_update(job, key, f)


def install_refusal(why: str) -> str:
    return ("environment still preparing: call again" if "no time left" in why or "timed out" in why
            else f"environment: {why}")


def typecheck_files(targets: list[str], files=None) -> list[str]:
    """The reproduction files the type check covers and counts (4.5: every
    reproduction file, fix round 1 of step 4): the targets and every other
    TypeScript file of the reproduction under frontend/."""
    out = list(dict.fromkeys(t for t in targets if t.startswith("frontend/")))
    for f in files or []:
        if f.startswith("frontend/") and f.endswith((".ts", ".tsx", ".mts", ".cts")) and f not in out:
            out.append(f)
    return out


def run_type_check(job: str, key: str, rec: dict, tree: Path, envdir: Path, targets: list[str],
                   ev: Path, deadline: float | None = None,
                   files: list[str] | None = None) -> tuple[dict, str | None]:
    """The vitest type check of 4.5 on the base: a generated
    `frontend/tsconfig.verify.json` (removed after), tsc in the sandbox.
    Returns ({repo path: ["<code> <message>"]}, soft flag or None). Every
    reproduction file is checked and counted, not only the targets."""
    verify_roots_ready(tree, envdir)   # GOO-910 review r2 (4): before anything is made in them
    counted = typecheck_files(targets, files)
    fe = tree / "frontend"
    priv = verify_private_dir(envdir)
    priv.mkdir(parents=True, exist_ok=True)
    tw = priv / VERIFY_PRIV_W
    # Fix round 2 of step 4: the worktree is writable from the sandbox, and
    # an earlier run there could have planted the config's path as a link to
    # any file; safe_write removes what is there and creates the file anew,
    # never through a link.
    cfg_rel = "frontend/tsconfig.verify.json"
    try:
        safe_write(tree, cfg_rel, json.dumps({
            "extends": "./tsconfig.vitest.json",
            "compilerOptions": {"noEmit": True, "incremental": True,
                                "tsBuildInfoFile": str(tw / "tsc.tsbuildinfo"), "pretty": False},
            "files": [t[len("frontend/"):] for t in counted],
            "include": []}, indent=1) + "\n")
    except OSError as e:
        return {}, f"type check gave no result: the config could not be written ({e.strerror or e})"
    try:
        busy = verify_busy_ports()
        env = verify_child_env("vitest", envdir, tw / "tsc-out" / "report.json", tree, targets,
                               ports=rec.get("ports"), busy=busy)
        argv = ["corepack", VERIFY_PNPM, "exec", "tsc", "--noEmit", "-p", "tsconfig.verify.json",
                "--pretty", "false"]
        argv = verify_wrap(argv, verify_profile(tree, envdir, None, rec.get("ports") or [], "vitest",
                                                busy=busy), envdir)
        timeout = VERIFY_CHECK_TIMEOUT
        if deadline is not None:
            timeout = max(1, min(timeout, deadline - time.monotonic()))
        res, secs, to = run_recorded(job, key, argv, timeout, fe, env)
    finally:
        safe_unlink(tree, cfg_rel)
    out, err = ((res.stdout or ""), (res.stderr or "")) if res else ("", "")
    (ev / "typecheck.log").write_text(cut_log(scrub_log(ANSI.sub("", out + ("\n--- stderr\n" + err
                                                                              if err else "")), None, envdir)))
    if to:
        return {}, f"type check timed out after {round(timeout)}s"
    if res is None:
        return {}, "type check gave no result"
    missing, soft = parse_typecheck(out, counted, tree)
    if res.returncode != 0 and not any(TSC_DIAG.match(x) for x in ANSI.sub("", out).splitlines()):
        # GOO-863 (5): tsc failed with no diagnostic of a file (its config,
        # its install): it checked nothing, whatever parse_typecheck noted.
        tail = scrub_agent_value((err.strip().splitlines() or ["?"])[-1])[:200]   # GOO-908: scrubbed, then cut
        soft = f"type check gave no result (exit {res.returncode}): {soft or tail}"
    return missing, soft


def check_gave_no_result(soft: str | None) -> bool:
    """GOO-863 (5): the import check's or the type check's flag says it
    found nothing because it did not run to the end (a timeout, a crash, a
    config error), not because nothing is missing. Its side is then
    invalid. An unparsable line beside tsc's diagnostics stays a note."""
    return bool(soft) and str(soft).startswith(
        ("import check", "type check timed out", "type check gave no result", "type check failed"))


SHOT_DIFF = r"""
import json, sys
from PIL import Image, ImageChops
Image.MAX_IMAGE_PIXELS = int(sys.argv[2])   # a bomb error at twice this
out = {}
for state, a, b in json.loads(sys.argv[1]):
    try:
        x = Image.open(a, formats=["PNG"]).convert("RGB")
        y = Image.open(b, formats=["PNG"]).convert("RGB")
        if x.size != y.size:
            out[state] = 1.0
            continue
        d = ImageChops.difference(x, y).convert("L").point(lambda v: 255 if v else 0)
        out[state] = round(d.histogram()[255] / float(x.size[0] * x.size[1]), 6)
    except Exception as e:
        out[state] = "error: " + type(e).__name__
print(json.dumps(out))
"""


# Review r1, minor 11 c: the base interpreter under uv's environment for
# Pillow, and the cached site-packages Pillow is in, so the comparison itself
# can run sandboxed. uv's environment is a temporary folder it removes on
# exit; the interpreter and its cache archive stay.
SHOT_PROBE = ("import json, os, sys, PIL; print(json.dumps([os.path.realpath(getattr(sys, '_base_executable', "
              "None) or os.path.join(sys.base_prefix, 'bin', 'python3')), os.path.realpath(sys.base_prefix), "
              "os.path.dirname(os.path.dirname(os.path.realpath(PIL.__file__)))]))")


def shot_profile(reads: list[str]) -> str:
    """Review r1, minor 11 c: Pillow decodes pictures a sandboxed run wrote,
    so it runs in a sandbox of its own: no network, no write but /dev/null,
    no fork, no mach-lookup, no signal out, and no read under the home,
    /private/tmp/claude-<uid> or the owner's T and C folders except its own
    interpreter and packages and the pictures' folders (`reads`), with
    metadata on their ancestors. Review r2: no read outside the system roots
    either (verify_read_rules)."""
    home = _real(HOME)
    denied = [home, _real(VERIFY_DENY_READ_TMP.format(uid=os.getuid()))]
    denied += [d for d in (darwin_user_dir(n) for n in VERIFY_DENY_READ_DARWIN) if d]
    denied = list(dict.fromkeys(denied))
    reads = list(dict.fromkeys(_real(r) for r in reads))
    lines = ["(version 1)", "(allow default)", "(deny network*)", "(deny file-write*)",
             '(allow file-write* (literal "/dev/null"))', "(deny process-fork)", "(deny mach-lookup)",
             "(deny signal)", "(allow signal (target same-sandbox))"]
    # Review r2, major: reads are the same allow list as a run's.
    lines += verify_read_rules(reads, denied)
    lines.append("(deny file-read* " + " ".join(f"(subpath {_sb(p)})" for p in (home + "/Library/Keychains",
                                                                              "/Library/Keychains")) + ")")
    return "\n".join(lines) + "\n"


def shot_diffs(pairs: list[tuple[str, Path, Path]],
               deadline: float | None = None) -> tuple[dict, str | None]:
    """The share of differing pixels per state, with Pillow (as sheets.py),
    run through uv: the helper's own python may lack Pillow. Returns
    ({state: share | "error: ..."}, soft flag or None). Fix round 3 of step
    4: it ends by `deadline` (verify-confirm's wall); a timeout is the soft
    flag, and the pictures then count as no visible difference.

    Review r1, minor 11 c: the pictures come from a sandboxed run, and a
    crafted PNG is input to Pillow's decoders. uv now only names the
    interpreter (SHOT_PROBE, outside the sandbox: it may fetch Pillow into
    its cache), and the comparison runs that interpreter under
    shot_profile, with Pillow's cached site-packages first on its path. A
    comparison that gives no answer there is the soft flag; it never falls
    back to an unsandboxed decode."""
    if not pairs:
        return {}, None
    arg = json.dumps([[s, str(a), str(b)] for s, a, b in pairs])
    end = time.monotonic() + 300 if deadline is None else deadline
    cwd = str(FACTORY if FACTORY.is_dir() else HOME)
    try:
        res = subprocess.run(["uv", "run", "-q", "--no-project", "--with", "pillow", "python", "-I",
                              "-c", SHOT_PROBE], capture_output=True, text=True,
                             timeout=max(1, min(300, end - time.monotonic())), cwd=cwd)
        exe, base, site = json.loads(res.stdout.strip().splitlines()[-1])
        reads = [base, site, os.path.dirname(exe)] + [str(Path(p).parent) for _, a, b in pairs for p in (a, b)]
        code = f"import sys\nsys.path.insert(0, {site!r})\n" + SHOT_DIFF
        res = subprocess.run([VERIFY_SANDBOX, "-p", shot_profile(reads), exe, "-I", "-c", code, arg,
                              str(VERIFY_SHOT_PIXELS)], capture_output=True, text=True,
                             timeout=max(1, min(300, end - time.monotonic())), cwd="/", env={"PATH": "/usr/bin:/bin"})
        return json.loads(res.stdout.strip().splitlines()[-1]), None
    except (OSError, ValueError, IndexError, TypeError, subprocess.TimeoutExpired) as e:
        return {}, f"screenshot comparison failed: {type(e).__name__}"


def shot_names(stems: list[str]) -> dict[str, str]:
    """GOO-910 (2): the name each screenshot keeps in the evidence, the
    agent's folder, the job's verify/screenshots/ and the review, for each
    name of `stems`. A run writes its out folder, so the code under test
    can name a picture there too. A name the scrub leaves as it is
    (scrub_agent_value) stays. A name it changes (a session secret, a
    secret shape) becomes the scrub's form with each `<secret>` written
    `secret`, then `-` and 8 hex characters of a hash of the name keyed by
    the session's secrets: no file name carries a secret.

    GOO-910 review (7): the new name depends on that name alone, not on the
    other names, so a state's base and head pictures pair even when the two
    sides took different sets. Only a clash (two names with the same new
    name, or a new name the run itself used) is numbered `-2`, `-3`, ..."""
    values = verify_secret_values()
    key = "\0".join(sorted(values)).encode()
    shown = {s: scrub_agent_value(s, values) for s in stems}
    out = {s: s for s in stems if shown[s] == s}
    used = set(out.values())
    for s in stems:
        if s in out:
            continue
        base = shown[s].replace("<secret>", "secret")
        if not VERIFY_SHOT_STATE.fullmatch(base):
            base = "secret"
        tag = "-" + hmac.new(key, s.encode(), hashlib.sha256).hexdigest()[:8]
        name, n = base[:VERIFY_SHOT_NAME_MAX - len(tag)] + tag, 2
        while name in used:
            tail = f"{tag}-{n}"
            name = base[:VERIFY_SHOT_NAME_MAX - len(tail)] + tail
            n += 1
        out[s] = name
        used.add(name)
    return out


def invoke_node(job: str, key: str, rec: dict, runner: str, side: str, tree: Path, envdir: Path,
                targets: list[str], ev: Path, label: str, typecheck: dict | None,
                deadline: float | None, repeat: int) -> list[dict]:
    """One sandboxed vitest or playwright invocation, classified (4.5).
    vitest gives one counted result; playwright runs `--repeat-each` with
    the first repeat dropped and gives `repeat` counted results.

    GOO-874 (report forgery): the run may write out_dir, so the report no
    longer comes from there. The helper's reporter writes it to a pipe this
    process holds, with a nonce only the reporter was given, as the pytest
    plugin does (GOO-863); a report.json in out_dir is never read."""
    # GOO-910 review (1): the run folder is checked before the helper makes
    # anything in it, so a run folder replaced by a link gets nothing.
    verify_roots_ready(tree, envdir)
    out_dir = envdir / f"out-{os.urandom(4).hex()}"
    out_dir.mkdir(parents=True, exist_ok=True)
    report_f = out_dir / "report.json"
    port = verify_pw_port(rec) if runner == "playwright" else None
    busy = verify_busy_ports()   # fix round 3 of step 4: one snapshot for the preload and the profile
    env = verify_child_env(runner, envdir, report_f, tree, targets, port=port, ports=rec.get("ports"),
                           busy=busy)
    n = repeat + VERIFY_PW_DROP if runner == "playwright" else None
    counted = max(0, (n or 1) - VERIFY_PW_DROP) if runner == "playwright" else 1
    argv = node_argv(runner, targets, n, tree)
    timeout = VERIFY_TIMEOUT[runner]
    if deadline is not None:
        timeout = max(1, min(timeout, deadline - time.monotonic()))
    full = verify_wrap(argv, verify_profile(tree, envdir, None, rec.get("ports") or [], runner,
                                            out=out_dir, busy=busy), envdir)
    out_real = _real_under(out_dir)
    part: dict = {}
    if runner == "vitest":
        # vite loads no module from outside the project, so the reporter is
        # copied into frontend/ for this invocation. The worktree is writable
        # from the sandbox: safe_write removes what is there and creates the
        # file anew, never through a link.
        try:
            safe_write(tree, VERIFY_VITEST_REPORTER, (VERIFY_LIB / "verify_vitest_reporter.mjs").read_bytes())
        except OSError as e:
            safe_unlink(tree, VERIFY_VITEST_REPORTER)
            remove_tree(out_dir)
            why = f"the vitest reporter could not be written ({e.strerror or e})"
            (ev / f"{label}.log").write_text(why + "\n")
            return [{"exit": None, "tests": {}, "invalid": why, "secs": 0, "side": side,
                     "log": f"{label}.log", "versions": {"vitest": None}}]
    pipe = report_pipe_open(env)
    try:
        res, secs, to = run_recorded(job, key, full, timeout, tree / "frontend", env, partial=part)
    finally:
        report_pipe_close(pipe)
        if runner == "vitest":
            safe_unlink(tree, VERIFY_VITEST_REPORTER)
    # Fix round 1 of step 4: a server the runner started detached (next dev)
    # and left orphaned is killed here, so the env's ports are free again.
    strays = verify_reap_strays([tree, envdir], rec.get("ports") or [])
    if res:
        stdout, stderr = (res.stdout or ""), (res.stderr or "")
    else:
        stdout, stderr = part.get("stdout", ""), part.get("stderr", "")
    log = ANSI.sub("", stdout + ("\n--- stderr\n" + stderr if stderr else ""))
    if strays:
        log += "\n--- helper\nkilled process groups the run left behind: " + ", ".join(strays) + "\n"
    log += verify_reap_note(part)
    (ev / f"{label}.log").write_text(cut_log(scrub_log(log, None, envdir)))
    # Fix round 2 of step 4: these files are written inside the sandbox. One
    # that is there but unusable (a link, not a plain file, over
    # VERIFY_OUT_MAX) makes the invocation invalid: a swapped net.jsonl must
    # not hide a blocked connect. A malformed row never crashes the helper.
    unusable: list[str] = []

    def take(name: str) -> bytes | None:
        try:
            return out_file(out_dir / name, out_real, strict=True)
        except OutFileBad as e:
            unusable.append(str(e))
            return None
    report, forged, data = report_pipe_read(pipe)
    # GOO-908: the evidence copies, which the agent's folder receives, go
    # through scrub_log as pytest's report copy does (the session's secrets
    # too, and a byte that is not UTF-8 no longer leaves a file unscrubbed);
    # the verdict is computed from `report`, `net` and `health`, read here.
    if data:
        (ev / f"{label}.json").write_text(scrub_log(data.decode("utf-8", errors="replace"), None, envdir))
    data = take("net.jsonl")
    net = net_rows_parse(data.decode("utf-8", errors="replace")) if data is not None else []
    if data is not None:
        (ev / f"{label}.net.jsonl").write_text(scrub_log(data.decode("utf-8", errors="replace"), None, envdir))
    code = res.returncode if res else None
    malformed = "malformed run output (report, health or net row)"
    if runner == "vitest":
        m = re.search(r"(?m)^\s*RUN\s+v(\S+)", ANSI.sub("", stdout))
        versions = {"vitest": m.group(1) if m else None}
        try:
            results = [classify_vitest(report, code, to, stdout, stderr, targets, tree, typecheck, net)]
        except (TypeError, ValueError, KeyError, AttributeError, IndexError):
            results = [{"exit": code, "tests": {}, "invalid": malformed}]
    else:
        data = take("health.jsonl")
        h_text = data.decode("utf-8", errors="replace") if data is not None else ""
        if data is not None:
            (ev / f"{label}.health.jsonl").write_text(scrub_log(h_text, None, envdir))
        health = health_read(h_text)
        cfg = (report or {}).get("config")
        versions = {"playwright": cfg.get("version") if isinstance(cfg, dict) else None}
        try:
            results = classify_playwright(report, code, to, log, health, net, targets, tree,
                                          rec.get("pin"), side, n)
            last = [row for (t, rep), row in health.items() if rep == (n or 1) - 1]
            clean = bool(last) and not any(health_problems(row, rec.get("pin"), side) for row in last)
        except (TypeError, ValueError, KeyError, AttributeError, IndexError):
            results = [{"exit": code, "tests": {}, "invalid": malformed} for _ in range(counted)]
            clean = False
        shots: dict = {}
        sdir = out_dir / "shots"
        if sdir.is_dir() and not sdir.is_symlink() and _real(sdir) == os.path.join(out_real, "shots"):
            dest = ev / f"{label}.shots"
            # Fix round 2 of step 4: at most VERIFY_SHOTS_MAX pictures of at
            # most VERIFY_SHOT_MAX bytes each, and only real PNG files reach
            # the unsandboxed Pillow.
            pngs = sorted(sdir.glob("*.png"))[:VERIFY_SHOTS_MAX]
            # GOO-910 (2): the run writes this folder, so the code under
            # test can name a picture too; each keeps the name shot_names
            # gives it, never one the scrub would change.
            names = shot_names([p.stem for p in pngs if VERIFY_SHOT_STATE.fullmatch(p.stem)])
            for p in pngs:
                data = (out_file(p, out_real, VERIFY_SHOT_MAX, scrub=False)
                        if p.stem in names else None)
                if data is not None and data.startswith(PNG_MAGIC):
                    dest.mkdir(parents=True, exist_ok=True)
                    name = names[p.stem]
                    (dest / f"{name}.png").write_bytes(data)
                    shots[name] = file_sha(dest / f"{name}.png")
        if results:
            results[-1].update(shots=shots, shots_dir=f"{label}.shots" if shots else None,
                               shots_clean=clean)
    if forged and not to:
        for r in results:
            r.update(tests={}, invalid=f"forged or damaged report: {forged}")
    elif runner == "vitest" and report is not None:
        why = vitest_pool_problem(report)
        if why:
            for r in results:
                r.update(tests={}, invalid=why)
    if unusable:
        for r in results:
            r["invalid"] = r.get("invalid") or f"unusable run output: {unusable[0]}"
    for r in results:
        r.update(secs=secs, side=side, log=f"{label}.log", versions=versions)
    remove_tree(out_dir)   # the run writes it (GOO-910 review r2 (2))
    return results


VERIFY_NO_BASE_SHOT = ("no base screenshot: call shot() before the assertion that fails on the base; "
                       "with no base image a Playwright proof ends INCONCLUSIVE no-visible-difference")


def phase_worst(runner: str) -> int:
    """The longest one phase of verify-run can take: pytest and vitest run
    VERIFY_REPEAT invocations after the import or type check; playwright
    runs one invocation per phase (--repeat-each, section 6.3)."""
    if runner == "playwright":
        return VERIFY_TIMEOUT["playwright"]
    return VERIFY_REPEAT * VERIFY_TIMEOUT[runner] + VERIFY_CHECK_TIMEOUT


def run_side(job: str, key: str, rec: dict, runner: str, side: str, tree: Path, src: Path,
             files: list[str], targets: list[str], venv: Path | None, envdir: Path, ev: Path,
             repeat: int, check_imports, deadline: float | None,
             modified: list[str] | tuple = ()) -> tuple[list[dict], str | None, str | None]:
    """Copy the overlay, clean check, (import check), `repeat` invocations
    with a clean check after each, remove the overlay. Returns (results,
    tampered reason or None, soft flag or None). `check_imports` is True to
    run the import check here, or a dict to fill with its result / reuse a
    result of an earlier base run of the same files."""
    sha = rec["head"] if side == "head" else rec["base"]
    # Fix round 2 of step 4: the tree has run sandboxed code from now on, so
    # no unsandboxed install may run in it again (ensure_install).
    cur = rec_read(job, key)
    if cur is not None and str(tree) not in (cur.get("sandboxed") or []):
        rec_update(job, key, lambda r: r.setdefault("sandboxed", []).append(str(tree)))
    try:
        copy_overlay(src, files, tree)
    except OSError as e:
        remove_overlay([f for f in files if f not in modified], tree)
        return [], f"a link or folder in the way of the reproduction: {e.strerror or e}", None
    results: list[dict] = []
    soft = None
    try:
        probs = tree_problems(tree, sha, files, modified)
        if probs:
            return [], "; ".join(probs), None
        imports = None
        if isinstance(check_imports, dict) and check_imports.get("done"):
            imports = check_imports["missing"]
        elif check_imports is not False and runner in ("pytest", "vitest"):
            # The import check (pytest) or the type check (vitest), on the base.
            if runner == "pytest":
                imports, soft = run_import_check(job, key, rec, venv, tree, envdir, targets, ev,
                                                 deadline)
            else:
                imports, soft = run_type_check(job, key, rec, tree, envdir, targets, ev, deadline,
                                               files)
            # GOO-863 (5): a check with no result is not reused, and it
            # voids this side's results (void, below).
            if isinstance(check_imports, dict) and not check_gave_no_result(soft):
                check_imports.update(done=True, missing=imports)

        def void(got: list[dict]) -> list[dict]:
            if check_gave_no_result(soft):
                for r in got:
                    if isinstance(r, dict) and not r.get("invalid"):
                        r["invalid"] = soft
            return got
        if runner != "pytest":
            # Node runners: vitest once per counted result; playwright once
            # per side with --repeat-each (section 6.3).
            calls = 1 if runner == "playwright" else repeat
            for i in range(calls):
                results += void(invoke_node(job, key, rec, runner, side, tree, envdir, targets, ev,
                                            f"result-{len(list(ev.glob('result-*.log'))) + 1}", imports,
                                            deadline, repeat))
                probs = tree_problems(tree, sha, files, modified)
                if probs:
                    return results, "; ".join(probs), soft
            return results, None, soft
        for i in range(repeat):
            results += void([invoke(job, key, rec, runner, side, tree, envdir, venv, targets, ev,
                                    f"result-{len(list(ev.glob('result-*.log'))) + 1}", imports,
                                    deadline)])
            probs = tree_problems(tree, sha, files, modified)
            if probs:
                return results, "; ".join(probs), soft
        return results, None, soft
    except VerifyTampered as e:
        # Fix round 3 of step 4: a folder the run may write was replaced
        # (verify_roots_ready); nothing more runs in this env.
        return results, str(e), soft
    finally:
        remove_overlay([f for f in files if f not in modified], tree)
