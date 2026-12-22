# The helper's leases (GOO-882): who drives a job, the lease store (one git
# ref per repo profile on origin; lease-store), and the commands claim,
# handoff, release, who and active.
#
# A part of bin/factory, not a module: the helper runs this file in its own
# namespace when it loads its parts (HELPER_PARTS), as if the text stood
# there. Every name here is a name of the helper (F.<name>), and the code
# here calls any other part's names directly. Run the helper, not this file.
from __future__ import annotations

import hashlib
import hmac
import json
import math
import os
import re
import shlex
import signal
import subprocess
import sys
import termios
import threading
import time
from pathlib import Path


# ---------------------------------------------------------------- leases --
# lease = {session, host, since, beat, expires}. A lease lapses at `expires`;
# every mutating call by its holder renews it. On the holder's own Mac, file
# activity in the job folder or worktree also counts as life. An active job is
# pinned to its `home` Mac (where its worktree is): the other Mac never takes
# it over silently, only through `adopt`.

# Environment a Claude Code session gives every command it runs. Any one of
# them, even empty, marks the caller as a session.
CLAUDE_ENV = ("CLAUDE_CODE_SESSION_ID", "CLAUDECODE", "CLAUDE_CODE_ENTRYPOINT", "CLAUDE_PID")
# The Claude Code CLI as `ps -o comm=` names it (checked 2026-11-24).
CLAUDE_COMM = ("claude",)
# The desktop app runs Claude Code and its session server from this folder.
CLAUDE_REMOTE_DIR = "/.claude/remote/"
CODEX_ENV = ("CODEX_THREAD_ID", "CODEX_SESSION_ID", "CODEX_CI", "CODEX_INTERNAL_ORIGINATOR_OVERRIDE")
CODEX_COMM = ("codex", "codex-app-server")


def process_ancestor(commands: tuple[str, ...]) -> int | None:
    """The PID of the nearest ancestor matching `commands`, up to 64 levels.
    A search for `claude` includes the desktop app's versioned CLI.
    Returns None when the walk fails or reaches init (pid 1)."""
    pid, seen = os.getppid(), 0
    while pid > 1 and seen < 64:
        seen += 1
        try:
            res = subprocess.run(["ps", "-o", "ppid=,comm=", "-p", str(pid)],
                                 capture_output=True, text=True, errors="replace", timeout=5)
        except (OSError, subprocess.TimeoutExpired):
            return None
        parts = res.stdout.strip().split(None, 1)
        if res.returncode != 0 or len(parts) < 2 or not parts[0].isdigit():
            return None
        comm = parts[1].strip()
        if (os.path.basename(comm).lower() in commands
                or ("claude" in commands and CLAUDE_REMOTE_DIR in comm)):
            return pid
        pid = int(parts[0])
    return None


def claude_ancestor() -> int | None:
    """The PID of the nearest Claude Code CLI ancestor, or None.
    Used even when the session drops its env vars or allocates a terminal,
    since the CLI always remains in the process tree."""
    return process_ancestor(CLAUDE_COMM)


def session_id() -> str | None:
    """The calling Factory session. None means a terminal that looks like the
    owner's (owner_terminal): it holds no lease, and only after the owner
    authenticates (is_owner) does it override another session's lease or the
    job's home Mac (take_lease, F release). A caller that is not such a
    terminal but carries no session id (it removed it, or launchd) gets a
    synthetic id, so leases and the home-Mac check still apply to it."""
    sid = os.environ.get("CLAUDE_CODE_SESSION_ID")
    thread = os.environ.get("CODEX_THREAD_ID") or os.environ.get("CODEX_SESSION_ID") or ""
    valid_thread = re.fullmatch(r"[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}", thread)
    if any(k in os.environ for k in CODEX_ENV) and any(k in os.environ for k in CLAUDE_ENV):
        # Nested CLIs inherit both identities. Use the nearest host. An
        # indeterminate process chain must never borrow either parent's lease.
        nearest = process_ancestor(CLAUDE_COMM + CODEX_COMM)
        if nearest is not None and nearest == claude_ancestor():
            return sid or f"anon-{host()}-{nearest}"
        if nearest is None or not valid_thread:
            return f"anon-{host()}-{os.getppid()}"
    if valid_thread:
        return "codex-" + thread.lower()
    if sid:
        return sid
    if owner_terminal():
        return None
    return f"anon-{host()}-{claude_ancestor() or os.getppid()}"


def owner_terminal() -> bool:
    """A terminal that looks like the owner's: no agent session marker in
    the environment, even an empty one, no Claude or Codex process among the
    ancestors, and a terminal on stdin. Background processes have no
    terminal. Over ssh, use `ssh -t`. Never under --read-only (fix round 4,
    design review D-g): a read-only run takes no owner step.
    GOO-907: this is not the owner. A session can open a new Terminal window
    (`open -a Terminal`, osascript `do script`) that runs a command a little
    later and passes every one of these checks. Owner-only steps use
    is_owner, which also has the OS authenticate the person."""
    if READ_ONLY:
        return False
    if any(k in os.environ for k in CLAUDE_ENV + CODEX_ENV) or not sys.stdin.isatty():
        return False
    return claude_ancestor() is None and process_ancestor(CODEX_COMM) is None


OWNER_SUDO = "/usr/bin/sudo"
OWNER_TTY = "/dev/tty"
OWNER_AUTH_TIMEOUT = 60   # seconds the owner has to answer one prompt
# GOO-827: the job whose owner-only steps this process may run with no new
# prompt. Set only by `F resolve`, after is_owner authenticated the owner for
# that command, and cleared when it ends; nothing is written or cached.
_OWNER_GRANT: dict = {"job": None}


def is_owner(d: dict | None = None, *lines: str) -> bool:
    """The owner, for one owner-only step (reopening a SENSITIVE escalation,
    waivers, owner fields, adopt, the per-Mac modes, overriding a lease):
    owner_terminal() and, right now, an OS authentication of the person at
    that terminal for this command (GOO-907). Call it only once the command
    knows that it needs the owner: at such a terminal a refused, failed or
    unanswered authentication exits 1, and Ctrl-C exits 130, before the
    command changes anything. Sessions and other callers get False with no
    prompt, and their own refusals apply. Nothing is cached or written: the
    next command asks again. The prompt names the command (this process's
    arguments), the job `d` as this command read it (phase, revision, head)
    and `lines`: what else the step acts on, each read before the prompt
    (the PR head a waiver names, the note a reopen records). The command
    acts on exactly that state: save() refuses (exit 5) when Linear changed
    since. GOO-827: inside `F resolve`, which authenticated the owner once
    for its whole run, the owner-only steps it runs on that job (its
    reopen) ask nothing more (_OWNER_GRANT, held only for that run)."""
    if not owner_terminal():
        return False
    if d and _OWNER_GRANT["job"] is not None and d.get("id") == _OWNER_GRANT["job"]:
        return True
    request = ["factory " + shlex.join(sys.argv[1:])]
    if d:
        state = f"job {d.get('id')}: phase {d.get('phase')}, revision {d.get('rev', 0)}"
        if d.get("pushed_head"):
            state += f", pushed head {d['pushed_head']}"
        request.append(state)
    request += [line for line in lines if line]
    if not _owner_authenticate(request):
        die("this step is the owner's, and the OS did not authenticate you; nothing changed", 1)
    return True


def _owner_authenticate(request: list[str]) -> bool:
    """Have the OS authenticate the person at this terminal for one request
    (GOO-907): sudo validates the user's password (or Touch ID, when the
    owner enabled it for sudo) and runs no command. `-k` ignores any cached
    sudo credential and caches none, so no earlier sudo counts and nothing
    is left for another process. The request goes to the terminal, where
    sudo asks, and its first line into sudo's prompt. Refused, with the
    reason on stderr: no sudo, a root caller, sudo that validates with no
    person (NOPASSWD), no answer within OWNER_AUTH_TIMEOUT, or a failed
    authentication. Ctrl-C exits 130. The terminal's settings (echo) are
    restored however sudo ends."""
    def refused(why: str) -> bool:
        print(f"factory: owner authentication refused: {why}", file=sys.stderr)
        return False
    if os.geteuid() == 0:
        return refused("the helper runs as root; run it as yourself")
    if not os.access(OWNER_SUDO, os.X_OK):
        return refused(f"{OWNER_SUDO} is missing")
    env = {k: v for k, v in os.environ.items() if k not in ("SUDO_ASKPASS", "SUDO_PROMPT")}
    try:
        probe = subprocess.run([OWNER_SUDO, "-n", "-k", "-v"], stdin=subprocess.DEVNULL,
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, env=env,
                               timeout=10)
    except (OSError, subprocess.TimeoutExpired) as e:
        return refused(f"sudo did not answer ({type(e).__name__})")
    if probe.returncode == 0:
        return refused("sudo validates this user without a password (NOPASSWD), so it cannot "
                       "tell a person from a program")
    # Control characters are shown escaped: no argument or job field redraws
    # the request the owner reads. sudo expands % escapes in its prompt.
    shown = ["".join(c if c.isprintable() else repr(c)[1:-1] for c in line) for line in request]
    head = shown[0] if len(shown[0]) <= 120 else shown[0][:117] + "..."
    prompt = f"Owner authorization for `{head.replace('%', '%%')}`; password for %p: "
    text = "SWE Factory owner authorization, for this command only:\n  " + "\n  ".join(shown) + "\n"
    try:
        tty = os.open(OWNER_TTY, os.O_RDWR | os.O_NOCTTY)
    except OSError:
        tty = None
    saved = None
    try:
        if tty is not None:
            try:
                saved = termios.tcgetattr(tty)
            except termios.error:
                pass
            os.write(tty, text.encode())
        else:
            print(text, end="", file=sys.stderr)
        proc = subprocess.Popen([OWNER_SUDO, "-k", "-p", prompt, "-v"], stdout=subprocess.DEVNULL,
                                env=env)
        try:
            code = proc.wait(timeout=OWNER_AUTH_TIMEOUT)
        except subprocess.TimeoutExpired:
            _owner_stop(proc)
            return refused(f"no answer within {OWNER_AUTH_TIMEOUT}s")
        except KeyboardInterrupt:
            _owner_stop(proc)
            die("owner authentication cancelled; nothing changed", 130)
    except OSError as e:
        return refused(f"sudo did not run ({e})")
    finally:
        if saved is not None:
            try:
                termios.tcsetattr(tty, termios.TCSANOW, saved)
            except termios.error:
                pass
        if tty is not None:
            os.close(tty)
    if code != 0:
        return refused("sudo did not authenticate you")
    return True


def _owner_stop(proc) -> None:
    """End the prompting sudo: SIGINT, then SIGTERM, a second each, then
    SIGKILL."""
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            proc.send_signal(sig)
            proc.wait(timeout=1)
            return
        except subprocess.TimeoutExpired:
            continue
        except OSError:
            return
    proc.kill()
    proc.wait()


def last_activity(d: dict) -> float:
    """Newest sign of life on this Mac: the lease heartbeat, a file in the job
    folder, or a changed file in the worktree. A file time in the future
    counts as now."""
    t = float((d.get("lease") or {}).get("beat") or 0)
    cap = time.time()
    folder = JOBS / d["id"]
    if folder.is_dir():
        for p in folder.rglob("*"):
            try:
                if p.is_file() and p.name != "job.json":
                    t = max(t, min(p.stat().st_mtime, cap))
            except OSError:
                pass
    wt = Path(d.get("worktree") or "/nonexistent")
    if wt.is_dir():
        res = subprocess.run(["git", "status", "--porcelain", "-z"], cwd=wt,
                             capture_output=True, text=True, env=ro_call_env(wt))
        for e in res.stdout.split("\0"):
            if len(e) > 3:
                try:
                    t = max(t, min((wt / e[3:]).stat().st_mtime, cap))
                except OSError:
                    pass
    return t


def lease_expiry(d: dict) -> float:
    """The Unix timestamp at which the job's lease lapses.
    On this Mac the lease is extended by file activity in the job folder or
    worktree, up to LEASE_ACTIVITY_MAX past the last heartbeat beat.
    A handed-off lease counts only its recorded `expires` field."""
    lease = d.get("lease") or {}
    if lease.get("handoff"):
        # Nobody works under a handed-over lease: only its own clock counts.
        return float(lease.get("expires") or 0)
    beat = float(lease.get("beat") or 0)
    exp = float(lease.get("expires") or (beat + LEASE_STALE))
    if lease.get("host") in (None, host()):
        # Any process's files count as activity, not only the holder's: they
        # extend the lease up to LEASE_ACTIVITY_MAX past the holder's beat.
        exp = max(exp, min(last_activity(d), beat + LEASE_ACTIVITY_MAX) + LEASE_STALE)
    return exp


def lease_state(d: dict) -> str:
    """free, mine, stale (lapsed, takeable here: this session's own lapsed
    lease too), remote (lapsed or free, but the job lives on another Mac:
    `adopt` it) or other (held)."""
    holder = (d.get("lease") or {}).get("session")
    away = d.get("phase") in ACTIVE and d.get("home") not in (None, host())
    if holder and holder == session_id() and not away:
        # A lapsed lease is held by nobody: is_running counts it out and
        # mode on may give its slot away, so it is taken again (claim and
        # admit), never just refreshed. Before `expires` it is live, with no
        # look at the files.
        t = time.time()
        live = t < float((d.get("lease") or {}).get("expires") or 0) or t < lease_expiry(d)
        return "mine" if live else "stale"
    if holder and time.time() < lease_expiry(d):
        return "other"
    if away:
        return "remote"
    return "stale" if holder else "free"


def is_handoff(d: dict) -> bool:
    """A live lease that F handoff passed on from this Mac, waiting for the
    job's own session to claim it."""
    lease = d.get("lease") or {}
    return (d.get("home") in (None, host()) and bool(lease.get("handoff")) and lease.get("host") == host()
            and time.time() < lease_expiry(d))


# ---------------------------------------------------------- lease store --
# GOO-883: Linear has no conditional write, so two writers could both take
# one lease or claim. With the lease store on (`F lease-store on`, per Mac)
# leases and parallel claims also live in one git ref per repo profile, on
# the repo's origin, and every change to them is a compare-and-swap: `git
# push --force-with-lease=<ref>:<id read>`, which the server checks under
# the ref lock. Linear keeps its copy, so a helper without the store (an
# older version, or the store off) still sees every lease and claim.
# LINEAR-STATE-DESIGN.md, section 3a.

STORE_REF = "refs/factory-state/store"
STORE_FILE = "store.json"
STORE_TRIES = 3          # lost races of one change before exit 5
STORE_RENEW_S = 15 * 60  # a held lease is written to the store again after this long
STORE_CLAIM_KEYS = ("spec_sha", "predicted", "implied", "single", "wide", "ui", "exclusive",
                    "claimed_at")
# Each repo profile's store as the last decision of this process read it
# (all_jobs(store=True)): the expected value of that decision's write.
_STORE_SNAP: dict[str, tuple] = {}
# The jobs whose store lease this process took or renewed: a save that
# leaves such a job without a lease (a park) drops it from the store.
_STORE_HELD: set[str] = set()
# The jobs whose store lease this process took (not a renewal) and whose
# Linear save has not landed yet: run() drops them from the store when the
# process ends first (a take whose Linear write failed holds nothing).
_STORE_PENDING: dict[str, str] = {}
# Variables that would point git at another repository or ref namespace.
_STORE_GIT_ENV_DROP = ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_OBJECT_DIRECTORY",
                       "GIT_ALTERNATE_OBJECT_DIRECTORIES", "GIT_NAMESPACE", "GIT_COMMON_DIR")


class LeaseStoreError(Exception):
    """The store could not be read or written: GitHub unreachable or slow, a
    push refused for another reason than a lost race, a malformed store."""


class _StoreMalformed(LeaseStoreError):
    """The store holds a document this helper does not read (hand-edited, or
    written by a newer format): exit 5 until the owner runs `F lease-store
    reset`. `oid`: the malformed commit, the reset's expected value."""

    def __init__(self, msg: str, oid: str):
        super().__init__(msg)
        self.oid = oid


class _StoreRefused(Exception):
    """The store's current state forbids the change (another session's live
    lease): exit 3."""


class _StoreMoved(Exception):
    """Another write changed what a decision read: exit 5, run again."""


def lease_store_on() -> bool:
    """This Mac uses the lease store: FACTORY/lease-store reads `on`. Never
    under --read-only (a read command writes no lease)."""
    if READ_ONLY:
        return False
    try:
        return (FACTORY / "lease-store").read_text().split() == ["on"]
    except (OSError, ValueError):
        return False


_STORE_KEYS: dict[str, bytes] = {}


def _store_key() -> bytes:
    """This Mac's secret for the store's hashes, FACTORY/lease-store.key
    (made on first use, mode 600). A public repo's refs are public, and a
    plain hash of a host name or a session id is reversed by guessing.
    Only this Mac computes its own hashes; other Macs only compare them."""
    path = FACTORY / "lease-store.key"
    if str(path) in _STORE_KEYS:
        return _STORE_KEYS[str(path)]
    try:
        if not path.exists():
            # Made at most once: a tmp file of this caller's own (process,
            # thread, random), complete on disk, then linked to the key's
            # name, which fails when another caller's key is there already.
            # Every caller then uses the key read back from disk, never the
            # bytes it made: a second key would turn a session's own store
            # lease into another session's.
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_name(f"{path.name}.{os.getpid()}.{threading.get_ident()}."
                                 f"{os.urandom(4).hex()}.tmp")
            try:
                fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
                with os.fdopen(fd, "w") as fh:
                    fh.write(os.urandom(32).hex() + "\n")
                    fh.flush()
                    os.fsync(fh.fileno())
                try:
                    os.link(tmp, path)
                except FileExistsError:
                    pass
            finally:
                tmp.unlink(missing_ok=True)
        key = path.read_text().strip()
    except OSError as e:
        raise LeaseStoreError(f"{path} could not be read or made: {e}") from None
    if not re.fullmatch(r"[0-9a-f]{64}", key):
        raise LeaseStoreError(f"{path} holds no key; the owner deletes it (a new one is made)")
    _STORE_KEYS[str(path)] = key.encode()
    return _STORE_KEYS[str(path)]


def _store_hash(x: str) -> str:
    return hmac.new(_store_key(), x.encode(), hashlib.sha256).hexdigest()[:24]


def _store_who(sid: str, at: str | None = None) -> str:
    """Session `sid` on this Mac (or Mac `at`), as the store names a lease's holder."""
    return _store_hash(f"session\0{at or host()}\0{sid}")


def _store_token(job: str) -> str:
    """The hand-off of `job` from this Mac: any session here (the one that
    handed it over, or the job's own session) knows it, no other Mac does."""
    return _store_hash(f"handoff\0{host()}\0{job}")


def _store_mine(lease) -> bool:
    sid = session_id()
    return isinstance(lease, dict) and bool(sid) and lease.get("session") == _store_who(sid)


def _store_handed_here(lease, job: str) -> bool:
    return isinstance(lease, dict) and isinstance(lease.get("handoff"), str) and \
        hmac.compare_digest(lease["handoff"], _store_token(job))


def _store_live(lease, t: float) -> bool:
    return isinstance(lease, dict) and t < _num(lease.get("expires"))


def _store_num(x) -> bool:
    return isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(x)


def _store_wellformed(doc) -> bool:
    """The store document this helper writes: every lease a dict with
    numeric since, beat and expires, a string (or null) session and a
    string hand-off token or none; every claim a dict with a numeric
    claimed_at. Anything else is
    read as malformed (exit 5), never used: a hand-edited entry must not
    crash a decision (exit 6) or count as a lease."""
    if not (isinstance(doc, dict) and doc.get("v") == 1 and isinstance(doc.get("leases"), dict)
            and isinstance(doc.get("claims"), dict)):
        return False
    issues = doc.get("issues", {})
    if not isinstance(issues, dict):
        return False
    for key, entry in issues.items():
        if not (isinstance(key, str) and re.fullmatch(r"[0-9a-f]{64}", key)
                and isinstance(entry, dict) and isinstance(entry.get("init_id"), str)
                and re.fullmatch(r"[0-9a-f]{32}", entry["init_id"])
                and ("prepare_until" not in entry or _store_num(entry["prepare_until"]))):
            return False
    for x in doc["leases"].values():
        if not (isinstance(x, dict) and all(_store_num(x.get(k)) for k in ("since", "beat", "expires"))
                and all(x.get(k) is None or isinstance(x.get(k), str) for k in ("session", "handoff"))):
            return False
    return all(isinstance(c, dict) and _store_num(c.get("claimed_at")) for c in doc["claims"].values())


def _store_run(args: list[str], net: bool = False, input: str | None = None) -> subprocess.CompletedProcess:
    """git in the current repo profile's checkout, never prompting. A call
    that talks to GitHub runs in its own process group, killed after
    PAR_GIT_TIMEOUT. Any failure to run is LeaseStoreError."""
    env = {k: v for k, v in os.environ.items() if k not in _STORE_GIT_ENV_DROP}
    env.update(GIT_TERMINAL_PROMPT="0", GIT_AUTHOR_NAME="factory", GIT_AUTHOR_EMAIL="factory@localhost",
               GIT_COMMITTER_NAME="factory", GIT_COMMITTER_EMAIL="factory@localhost")
    try:
        p = subprocess.Popen(["git", *args], cwd=str(CTX.REPO), env=env, text=True, errors="replace",
                             stdin=subprocess.PIPE if input is not None else subprocess.DEVNULL,
                             stdout=subprocess.PIPE, stderr=subprocess.PIPE, start_new_session=net)
    except OSError as e:
        raise LeaseStoreError(f"git {args[0]} could not run in {CTX.REPO_NAME}'s checkout: {e}") from None
    try:
        out, err = p.communicate(input=input, timeout=PAR_GIT_TIMEOUT)
    except BaseException as e:
        try:
            os.killpg(p.pid, signal.SIGKILL) if net else p.kill()
        except OSError:
            pass
        try:
            p.communicate(timeout=5)
        except BaseException:
            pass
        if isinstance(e, subprocess.TimeoutExpired):
            raise LeaseStoreError(f"git {args[0]}: no answer in {PAR_GIT_TIMEOUT}s") from None
        raise
    return subprocess.CompletedProcess(["git", *args], p.returncode, out, err)


def _store_ref() -> str | None:
    """The store ref's commit id on origin now (None: no ref). One ls-remote."""
    r = _store_run(["ls-remote", "origin", STORE_REF], net=True)
    if r.returncode != 0:
        raise LeaseStoreError(f"git ls-remote: {r.stderr.strip()[-200:] or 'failed'}")
    oid = next((ln.split("\t")[0] for ln in r.stdout.splitlines() if ln.endswith("\t" + STORE_REF)), None)
    if oid is not None and not re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", oid):
        raise LeaseStoreError(f"git ls-remote named no commit for {STORE_REF}")
    return oid


def store_read() -> tuple[str | None, dict]:
    """The current repo profile's store: (commit id, document), or (None,
    an empty document) when the ref does not exist yet. One ls-remote, and
    a fetch (objects only, no ref, no FETCH_HEAD) when this checkout lacks
    the commit."""
    for _ in range(STORE_TRIES):
        oid = _store_ref()
        if oid is None:
            return None, {"v": 1, "leases": {}, "claims": {}}
        have = _store_run(["cat-file", "-e", f"{oid}^{{commit}}"]).returncode == 0
        if not have:
            f = _store_run(["fetch", "--quiet", "--no-tags", "--no-write-fetch-head", "--no-recurse-submodules",
                            "origin", STORE_REF], net=True)
            if f.returncode != 0:
                raise LeaseStoreError(f"git fetch: {f.stderr.strip()[-200:] or 'failed'}")
            have = _store_run(["cat-file", "-e", f"{oid}^{{commit}}"]).returncode == 0
        if have:
            break
    else:
        raise LeaseStoreError(f"{STORE_REF} kept moving while it was read")
    blob = _store_run(["cat-file", "blob", f"{oid}:{STORE_FILE}"])
    try:
        doc = json.loads(blob.stdout) if blob.returncode == 0 else None
    except ValueError:
        doc = None
    if not _store_wellformed(doc):
        raise _StoreMalformed(f"{STORE_REF} at {oid[:12]} is malformed; the owner runs "
                              "`F lease-store reset`", oid)
    return oid, doc


def _store_push(expect: str | None, doc: dict) -> str | None:
    """Make `doc` the store if the ref still is `expect` (None: it must not
    exist). The new commit id, or None when another write landed first. The
    nonce makes every commit new: git answers `up to date`, exit 0, for a
    push of the ref's own value whatever the expected value. A push that
    does not report success is decided by the ref itself, read again, not
    by the wording of git's or the server's refusal: moved, another write
    landed first (a lost race); our commit, the push landed; unchanged, it
    failed (exit 5)."""
    body = json.dumps({**doc, "v": 1, "at": now(), "nonce": os.urandom(8).hex()},
                      sort_keys=True, separators=(",", ":"))
    blob = _store_run(["hash-object", "-w", "--stdin"], input=body)
    tree = (_store_run(["mktree"], input=f"100644 blob {blob.stdout.strip()}\t{STORE_FILE}\n")
            if blob.returncode == 0 else blob)
    commit = (_store_run(["commit-tree", "--no-gpg-sign", tree.stdout.strip(), "-m", "factory lease store"])
              if tree.returncode == 0 else tree)
    new = commit.stdout.strip()
    if commit.returncode != 0 or not re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", new):
        raise LeaseStoreError(f"git could not make the store commit: {commit.stderr.strip()[-200:]}")
    r = _store_run(["push", "--porcelain", "--no-verify", "--recurse-submodules=no", "origin",
                    f"--force-with-lease={STORE_REF}:{expect or ''}", f"{new}:{STORE_REF}"], net=True)
    line = next((ln for ln in r.stdout.splitlines() if ln.split("\t")[1:2] == [f"{new}:{STORE_REF}"]), "")
    if r.returncode == 0 and line[:1] in ("*", "+", " "):
        return new
    there = _store_ref()
    if there == new:
        return new
    if there != (expect or None):
        return None
    raise LeaseStoreError(f"git push: {(line or r.stderr).strip()[-200:] or 'failed'}")


def _store_facts(doc: dict, mine: str | None, t: float) -> str:
    """What a decision reads in the store, leaving out the job it decides
    on: each other job's holder, hand-off flag and liveness, and its claim.
    A renewal changes none of it."""
    leases = {j: [x.get("session"), x.get("handoff"), _store_live(x, t)]
              for j, x in doc["leases"].items() if j != mine and isinstance(x, dict)}
    claims = {j: c for j, c in doc["claims"].items() if j != mine}
    return json.dumps([leases, claims], sort_keys=True)


def store_update(change, *, based_on: tuple | None = None, mine: str | None = None) -> str | None:
    """Read, change, push: one compare-and-swap on the current repo
    profile's store. `change(doc)` returns the new document, None when there
    is nothing to write, or raises _StoreRefused. A lost race reads again
    and calls `change` again, up to STORE_TRIES times. `based_on`: the (id,
    document) a decision read; a write that landed after it is accepted
    only when it changed nothing that decision read about jobs other than
    `mine` (_StoreMoved otherwise). Returns the store's id afterwards."""
    t = time.time()
    cur = based_on if based_on is not None else store_read()
    for _ in range(STORE_TRIES):
        oid, doc = cur
        new = change(json.loads(json.dumps(doc)))
        if new is None:
            return oid
        got = _store_push(oid, new)
        if got is not None:
            return got
        cur = store_read()
        if based_on is not None and _store_facts(cur[1], mine, t) != _store_facts(based_on[1], mine, t):
            raise _StoreMoved(f"another write changed {STORE_REF} while this command decided")
    raise LeaseStoreError(f"{STORE_TRIES} writes to {STORE_REF} lost to other writers")


def store_change(change, *, repo: str, based_on: tuple | None = None, mine: str | None = None,
                 best_effort: bool = False, what: str = "the change") -> bool:
    """store_update on repo profile `repo`, with the exits the skills know:
    3 for a refusal, 5 for an unreachable or moved store (run again). A
    best-effort change (a release) warns instead and returns False: holding
    longer is the safe side."""
    try:
        with repo_ctx(repo):
            store_update(change, based_on=based_on, mine=mine)
        return True
    except (_StoreRefused, _StoreMoved, LeaseStoreError) as e:
        if best_effort:
            print(f"factory: lease store: {e}; {what} is left as it is", file=sys.stderr)
            return False
        if isinstance(e, _StoreRefused):
            die(str(e), 3)
        if isinstance(e, _StoreMoved):
            die(f"{e}; run the command again", 5)
        die(f"lease store unreachable ({e}); run again later", 5)
    return False


# Every profile can target the same Linear issue. Coordinate through the
# default origin, including when the job's own lease lives in another repo.
ISSUE_PREPARE_SECONDS = 15 * 60


def issue_key(linear: str) -> str:
    try:
        return hashlib.sha256(STORE.issue_id(linear).encode()).hexdigest()
    except StoreError as e:
        store_fail(e)


def reserve_issue(linear: str, jobs: list[dict]) -> str:
    """Reserve before worktree creation. An interrupted preparation can
    be replaced because publish_issue must still win a second CAS. Once
    published, only a matching terminal document permits replacement."""
    key = issue_key(linear)
    init_id = os.urandom(16).hex()
    finished = {d["init_id"] for d in jobs
                if d.get("phase") in DONE and isinstance(d.get("init_id"), str)}

    def change(doc):
        issues = doc.setdefault("issues", {})
        old = issues.get(key)
        if old and old["init_id"] not in finished:
            if "prepare_until" not in old or old["prepare_until"] > now():
                print(json.dumps(with_next({"linear": linear, "init_id": old["init_id"],
                                            "pending": True}, "hold")))
                raise _StoreRefused(f"issue {linear} reserved; reconcile its registration before retrying")
        issues[key] = {"init_id": init_id, "prepare_until": now() + ISSUE_PREPARE_SECONDS}
        return doc

    store_change(change, repo=DEFAULT_REPO, what="the issue reservation")
    return init_id


def publish_issue(linear: str, init_id: str) -> None:
    """Fence a slow preparer before its first Linear write. Never time out
    a write that may already have reached Linear."""
    key = issue_key(linear)

    def change(doc):
        entry = doc.get("issues", {}).get(key)
        if not entry or entry["init_id"] != init_id:
            raise _StoreRefused(f"issue {linear} reservation changed; stop this init")
        entry.pop("prepare_until", None)
        return doc

    store_change(change, repo=DEFAULT_REPO, what="the issue registration")


def cancel_preparation(linear: str, init_id: str) -> None:
    key = issue_key(linear)

    def change(doc):
        entry = doc.get("issues", {}).get(key)
        if entry and entry["init_id"] == init_id and "prepare_until" in entry:
            del doc["issues"][key]
            return doc
        return None

    store_change(change, repo=DEFAULT_REPO, best_effort=True, what="the issue reservation")


def _store_take(d: dict, st: str, lease: dict, acquire: bool) -> None:
    """take_lease with the store on: write this session's lease to the store
    (compare-and-swap), or exit 3 when the store holds another session's
    live lease that is not a hand-off this call may take. A lease this
    session wrote to the store under STORE_RENEW_S ago is renewed in Linear
    only: nobody may take a store lease that far from its expiry."""
    t = now()
    mark = (d.get("lease") or {}).get("store") if st == "mine" else None
    if isinstance(mark, dict) and 0 <= t - _num(mark.get("at")) < STORE_RENEW_S and _num(mark.get("expires")) > t:
        lease["store"] = mark
        _STORE_HELD.add(d["id"])
        return
    expires = t + LEASE_STALE

    def change(doc: dict) -> dict:
        cur = doc["leases"].get(d["id"])
        # A hand-off from this Mac is taken by the job's own session
        # (handed), or by the session that handed it over when that hand-off
        # never reached Linear (mine).
        if _store_live(cur, t) and not _store_mine(cur) and not (
                st in ("handed", "mine") and _store_handed_here(cur, d["id"])):
            raise _StoreRefused(
                f"job {d['id']} is leased by another session in the lease store (it lapses in "
                f"{int(_num(cur.get('expires')) - t)}s). Do not drive it.")
        doc["leases"][d["id"]] = {"session": _store_who(lease["session"]),
                                  "since": _num(lease["since"]) or t, "beat": t, "expires": expires}
        return doc

    repo = job_repo(d)
    based = _STORE_SNAP.get(repo) if acquire and par_mode()[0] == "on" else None
    store_change(change, repo=repo, based_on=based, mine=d["id"], what="the lease")
    lease["store"] = {"at": t, "expires": expires}
    _STORE_HELD.add(d["id"])
    if st != "mine":
        _STORE_PENDING[d["id"]] = repo   # until its Linear save lands


def store_release(d: dict, *, force: bool = False, best_effort: bool = True) -> None:
    """Drop the job's store lease when it is this session's, a hand-off from
    this Mac, or lapsed (any lease when `force`: the owner's F release).
    Another session's live lease is kept: best effort, nothing to do; else
    exit 3."""
    job, t = d["id"], now()

    def change(doc: dict) -> dict | None:
        cur = doc["leases"].get(job)
        if cur is None:
            return None
        if not (force or _store_mine(cur) or _store_handed_here(cur, job) or not _store_live(cur, t)):
            if best_effort:
                return None
            raise _StoreRefused(f"the lease of {job} belongs to another live session (lease store)")
        del doc["leases"][job]
        return doc

    store_change(change, repo=job_repo(d), best_effort=best_effort, what=f"the lease of {job}")
    _STORE_HELD.discard(job)
    _STORE_PENDING.pop(job, None)


def store_lease_held(d: dict) -> bool:
    """The lease store holds a live lease on the job that is not this
    caller's and not a hand-off from this Mac: store_release keeps it unless
    forced. Exit 5 when the store cannot be read."""
    try:
        with repo_ctx(job_repo(d)):
            cur = store_read()[1]["leases"].get(d["id"])
        return (_store_live(cur, now()) and not _store_mine(cur)
                and not _store_handed_here(cur, d["id"]))   # reads the store key
    except LeaseStoreError as e:
        die(f"lease store unreachable ({e}); run again later", 5)


def store_release_pending() -> None:
    """run(), as the process ends: drop from the store each lease this
    process took whose Linear save never landed (exit 3, 4 or 5 after the
    take, or a crash), best effort. Left there, it would hold the job until
    it lapses, with Linear showing no lease."""
    for job, repo in sorted(_STORE_PENDING.items()):
        if lease_store_on():
            print(f"factory: lease store: the lease of {job} never reached Linear; dropping it",
                  file=sys.stderr)
            try:
                store_release({"id": job, "repo": repo})
            except Exception as e:   # the exit code already given stays
                print(f"factory: lease store: {job} kept ({type(e).__name__}: {e})", file=sys.stderr)
    _STORE_PENDING.clear()


def store_claim(d: dict, *, shadow: bool = False) -> None:
    """F files: write the job's claim (its files' claim keys) to the store
    before Linear, as a compare-and-swap on the store the claim decision
    read (all_jobs(store=True)). No-op with the store off. `shadow` (mode
    shadow, which decides nothing and never exits in F files): any store,
    best effort."""
    if not lease_store_on():
        return
    f = d.get("files") if isinstance(d.get("files"), dict) else {}
    entry = {**{k: f[k] for k in STORE_CLAIM_KEYS if k in f}, "claimed_at": _num(f.get("claimed_at")) or now()}

    def change(doc: dict) -> dict:
        doc["claims"][d["id"]] = entry
        return doc

    repo = job_repo(d)
    store_change(change, repo=repo, based_on=None if shadow else _STORE_SNAP.get(repo), mine=d["id"],
                 best_effort=shadow, what="the claim")


def store_unclaim(d: dict) -> None:
    """Drop the job's claim from the store (a park at F files), best effort:
    a claim kept longer only holds more."""
    if not lease_store_on():
        return

    def change(doc: dict) -> dict | None:
        if d["id"] not in doc["claims"]:
            return None
        del doc["claims"][d["id"]]
        return doc

    store_change(change, repo=job_repo(d), best_effort=True, what=f"the claim of {d['id']}")


def store_overlay(jobs: list[dict]) -> list[dict]:
    """all_jobs(store=True), for a decision (admission, F files): read the
    store of each repo profile with an active job, or the current one, and
    lay it over the Linear copy. An active job with no live lease in
    Linear takes the store's live lease (a take whose Linear write has not
    landed); a newer store claim replaces the Linear one. Another session's
    live store lease on a job Linear shows not active (F wake before its
    save) counts as running (`store_running`), and one on a job Linear does
    not know yet (F init before its save) adds a stand-in job, in no phase,
    homed on no Mac, that only counts as running. The id read is kept in
    _STORE_SNAP: the decision's write expects it. Never saved."""
    names = {job_repo(j) for j in jobs if j.get("phase") in ACTIVE} | {CTX.REPO_NAME}
    t = time.time()
    for name in sorted(names):
        with repo_ctx(name):
            if not CTX.REPO.is_dir():
                continue
            snap = store_read()
        _STORE_SNAP[name] = snap
        mine = {d["id"]: d for d in jobs if job_repo(d) == name}
        for d in mine.values():
            if d.get("phase") in ACTIVE:
                _store_overlay_one(d, snap[1], t)
        for job, sl in sorted(snap[1]["leases"].items()):
            if not _store_live(sl, t) or _store_mine(sl):
                continue
            d = mine.get(job)
            if d is None:
                jobs.append({"id": job, "repo": name, "phase": None, "home": "", "store_running": True})
            elif d.get("phase") not in ACTIVE:
                d["store_running"] = True
    return jobs


def _store_overlay_one(d: dict, doc: dict, t: float) -> None:
    # The caller's own store lease is left out: its take goes through
    # take_lease, which finds it in the store (a Linear write that failed
    # after the store write must not turn the job into one it cannot take).
    sl = doc["leases"].get(d.get("id"))
    lin = d.get("lease") if isinstance(d.get("lease"), dict) else {}
    if (_store_live(sl, t) and not _store_mine(sl)
            and (not lin.get("session") or t >= lease_expiry(d))):
        here = _store_handed_here(sl, d["id"])
        holder = "handoff" if here else f"store:{sl.get('session') or 'handoff'}"
        d["lease"] = {"session": holder, "host": host() if here else "another session (lease store)",
                      "since": _num(sl.get("since")), "beat": _num(sl.get("beat")),
                      "expires": _num(sl.get("expires")),
                      **({"handoff": True} if here else {})}
    sc = doc["claims"].get(d.get("id"))
    f = d.get("files") if isinstance(d.get("files"), dict) else {}
    if isinstance(sc, dict) and _num(sc.get("claimed_at")) > _num(f.get("claimed_at")):
        d["files"] = {**f, **{k: sc[k] for k in STORE_CLAIM_KEYS if k in sc}}


def gc_store(jobs: list[dict], since: float, apply: bool, acts: list[str]) -> None:
    """F gc: drop the store entries no job needs, one write per repo: a
    lapsed lease; the lease of a job that Linear shows not active or does
    not know, written over 10 minutes before this gc read Linear (`since`:
    F wake and F init write the store before Linear); a claim of a finished
    job; and a claim of a job Linear does not know, written over 10 minutes
    before."""
    if not lease_store_on():
        return
    for name in profile_names():
        by = {d["id"]: d for d in jobs if job_repo(d) == name}

        def stale(doc: dict, t: float) -> tuple[list, list]:
            leases = [j for j, x in doc["leases"].items()
                      if not _store_live(x, t) or ((j not in by or by[j].get("phase") not in ACTIVE)
                                                   and _num(x.get("beat")) < since - 600)]
            claims = [j for j, c in doc["claims"].items()
                      if (j in by and by[j].get("phase") in DONE)
                      or (j not in by and isinstance(c, dict) and _num(c.get("claimed_at")) < since - 600)]
            return leases, claims

        try:
            with repo_ctx(name):
                if not CTX.REPO.is_dir():
                    continue
                _, doc = store_read()
        except LeaseStoreError as e:
            acts.append(f"keep the lease store of {name}: {e}")
            continue
        leases, claims = stale(doc, time.time())
        if not leases and not claims:
            continue
        acts.append(f"prune the lease store of {name}: leases {', '.join(leases) or '-'}; "
                    f"claims {', '.join(claims) or '-'}")
        if apply:
            def change(doc: dict) -> dict | None:
                ls, cs = stale(doc, time.time())
                if not ls and not cs:
                    return None
                for j in ls:
                    del doc["leases"][j]
                for j in cs:
                    del doc["claims"][j]
                return doc
            store_change(change, repo=name, best_effort=True, what="the prune")


LEASE_STORE_USAGE = "usage: lease-store [off | on | reset]"


def cmd_lease_store(argv: list[str]) -> None:
    """Print whether this Mac uses the lease store, or (the owner, at their
    own terminal) turn it on or off. `on` first writes the store of every
    repo profile checked out on this Mac once (creating it), so a Mac that
    cannot read it or push to it is refused (exit 5) before it depends on
    it. The setting is per Mac; off, the helper behaves as before GOO-883.
    `reset` (the owner) replaces a malformed store with an empty one, a
    compare-and-swap on the malformed commit; a well-formed store is kept.
    Linear still holds every lease and claim, so nothing is freed by it."""
    if argv and argv not in (["on"], ["off"], ["reset"]):
        die(LEASE_STORE_USAGE)
    path = FACTORY / "lease-store"
    if argv == ["reset"]:
        if not is_owner():
            die("only the owner resets the lease store, from their own terminal", 1)
        done = {"reset": [], "kept": []}
        for name in profile_names():
            with repo_ctx(name):
                if not CTX.REPO.is_dir():
                    continue
                try:
                    store_read()
                    done["kept"].append(name)
                    continue
                except _StoreMalformed as e:
                    bad = e.oid
                except LeaseStoreError as e:
                    die(f"lease store of {name} unreachable ({e}); run again later", 5)
                try:
                    got = _store_push(bad, {"v": 1, "leases": {}, "claims": {}})
                except LeaseStoreError as e:
                    die(f"lease store of {name} unreachable ({e}); run again later", 5)
            if got is None:
                die(f"the lease store of {name} changed while it was reset; run the command again", 5)
            done["reset"].append(name)
        print(json.dumps({"lease_store_reset": done["reset"], "kept": done["kept"], "ref": STORE_REF}))
        return
    if argv:
        if not is_owner():
            die("only the owner turns the lease store on or off, from their own terminal", 1)
        probed = []
        if argv == ["on"]:
            for name in profile_names():
                with repo_ctx(name):
                    if not CTX.REPO.is_dir():
                        continue
                store_change(lambda doc: doc, repo=name, what="the probe")
                probed.append(name)
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
        tmp.write_text(argv[0] + "\n")
        tmp.replace(path)
        print(json.dumps({"lease_store": argv[0], "ref": STORE_REF,
                          **({"probed": probed} if argv == ["on"] else {})}))
        return
    print(json.dumps({"lease_store": "on" if lease_store_on() else "off", "ref": STORE_REF,
                      "host": host()}))


def take_lease(d: dict, acquire: bool = False, handoff: bool = False, owner: bool = False) -> None:
    """Claim or refresh this session's lease. Exit 3 when another live session
    holds it, or when the job lives on another Mac: one job, one driver.
    `handoff` (F claim only): a lease handed over on this Mac (F handoff) is
    taken as it is, with no admission: its slot was admitted before.

    Parallel mode on (build step 6, spec 5.1): only F init, F active,
    F claim and F wake acquire a lease (`acquire`, after admit under
    parallel.lock); any other caller that finds it free or stale exits 3.
    A terminal (no session id) holds none. `owner`, for a terminal only
    (GOO-907): another session's live lease, or the job's home on another
    Mac, is no refusal for it. Callers pass is_owner()'s answer, or (F set)
    owner_terminal() when they ask is_owner() themselves before anything
    changes. Without it a terminal exits 3 there."""
    sid = session_id()
    if not sid:
        st = lease_state(d)
        if not owner and st in ("other", "remote"):
            die(f"job {d['id']} is driven by another session or lives on another Mac "
                f"({d.get('home')}); only the owner overrides that, after authenticating: "
                f"F release {d['id']}, or F adopt {d['id']} on this Mac", 3)
        return
    st = lease_state(d)
    if st in ("free", "stale") and not acquire and par_mode()[0] == "on":
        die(f"job {d['id']} has no live lease: F claim {d['id']} takes it when there is room", 3)
    if st == "other" and handoff and is_handoff(d):
        print(f"factory: taking the lease handed over on {d['id']}", file=sys.stderr)
        st = "handed"
    if st == "other":
        idle = int(time.time() - float((d.get("lease") or {}).get("beat") or 0))
        die(f"job {d['id']} is leased by another session on "
            f"{(d.get('lease') or {}).get('host') or '?'} (last beat {idle}s ago). Do not drive "
            f"it; the lease lapses after {LEASE_STALE // 3600}h without activity.", 3)
    if st == "remote":
        die(f"job {d['id']} lives on {d.get('home')}; drive it there. Only the owner moves a "
            "job between Macs, from their own terminal.", 3)
    if st == "stale":
        print(f"factory: taking over the stale lease on {d['id']}", file=sys.stderr)
    since = (d.get("lease") or {}).get("since") if st == "mine" else None
    lease = {"session": sid, "host": host(), "since": since or now(), "beat": now(),
             "expires": now() + LEASE_STALE}
    if lease_store_on():
        _store_take(d, st, lease, acquire)   # GOO-883: exit 3 or 5 before anything changes
    d["lease"] = lease
    d.setdefault("home", host())
    note_session(d, sid)


# Claude Code's per-process session files (<pid>.json): sessionId, and
# bridgeSessionId while Remote Control is on. Only those two fields are read;
# the .key files beside them never are.
CLAUDE_SESSIONS = HOME / ".claude" / "sessions"
SESSIONS_KEEP = 20  # sessions remembered per job, newest last
RC_ID = re.compile(r"session_[A-Za-z0-9]{8,64}")
_RC_CACHE: dict[str, str | None] = {}


def remote_control_id(sid: str) -> str | None:
    """The Remote Control id (session_...) of the live session `sid`, or None
    when no session file on this Mac names it or Remote Control is off."""
    if sid in _RC_CACHE:
        return _RC_CACHE[sid]
    found = None
    try:
        names = sorted(os.listdir(CLAUDE_SESSIONS))
    except OSError:
        names = []
    for name in names:
        if not re.fullmatch(r"\d{1,10}\.json", name):
            continue
        try:
            with open(CLAUDE_SESSIONS / name, encoding="utf-8") as fh:
                meta = json.loads(fh.read(65536))
        except (OSError, ValueError):
            continue
        if isinstance(meta, dict) and meta.get("sessionId") == sid:
            rc = meta.get("bridgeSessionId")
            found = rc if isinstance(rc, str) and RC_ID.fullmatch(rc) else None
            break
    _RC_CACHE[sid] = found
    return found


def note_session(d: dict, sid: str) -> None:
    """Remember on the job each Claude Code session that drove it, with its
    Remote Control id when it has one. The lease is cleared when the job
    parks; this list stays, so the UI can link to the sessions afterwards.
    Synthetic ids (anon-...) are not sessions and are left out."""
    if sid.startswith("anon-"):
        return
    rows = [r for r in (d.get("sessions") or []) if isinstance(r, dict) and r.get("session")]
    row = next((r for r in rows if r["session"] == sid), None)
    if row is None:
        row = {"session": sid, "host": host(), "since": now()}
        rows.append(row)
    rc = None if sid.startswith("codex-") else remote_control_id(sid)
    if rc:
        row["rc"] = rc
    d["sessions"] = rows[-SESSIONS_KEEP:]


def resume_lease(d: dict, **options) -> None:
    if d.get("home") in (None, host()):
        check_saved_answers(d)
    take_lease(d, **options)


def cmd_claim(job: str) -> None:
    """Take or refresh this session's lease. Parallel mode on (build step
    6), a free or stale lease and a session caller: under parallel.lock the
    job is loaded again and `admit` decides; a refusal is exit 3, `no room
    to drive <job> now: <reason>`. Every other case: today's body."""
    d = load(job)
    if d.get("phase") not in ACTIVE:
        die(f"job is {d.get('phase')}; only active jobs take a lease", 1)
    # GOO-906: after the home-Mac check (take_lease, exit 3) for a job
    # homed elsewhere.
    why = codex_writers_problem(d) if d.get("home") in (None, host()) else None
    if why:
        die(why, 1)
    mode, slots, _ = par_mode()
    if mode == "on" and session_id() and lease_state(d) in ("free", "stale"):
        with par_lock():
            d = load(job)
            if d.get("phase") not in ACTIVE:
                die(f"job is {d.get('phase')}; only active jobs take a lease", 1)
            if lease_state(d) in ("free", "stale"):
                ok, why = admit(d, all_jobs(store=True), False, slots, session_id())
                if not ok:
                    die(f"no room to drive {job} now: {why}", 3)
                timing_event("eligible", d, admitted_from=d.get("lease_generation", 0))
            resume_lease(d, acquire=True)
            save(d)
        print(json.dumps({"id": job, "lease": lease_state(d)}))
        return
    resume_lease(d, handoff=True)
    save(d)
    print(json.dumps({"id": job, "lease": lease_state(d)}))


def cmd_handoff(job: str) -> None:
    """F handoff <job>: pass this session's lease to the job's own session
    (factory-job-session open). The lease stays held, by nobody, for
    HANDOFF_TTL: F active hands the job to no one, and in parallel mode on
    it keeps its slot. The next F claim on this Mac takes it with no
    admission. Unclaimed, it lapses and F active hands the job out again.
    Exit 3 when the caller does not hold the lease; 1 when the job is not
    active; 2 for the owner, who holds no lease."""
    sid = session_id()
    if not sid:
        die("only a session hands a job over: the owner holds no lease", 2)
    d = load(job)
    if d.get("phase") not in ACTIVE:
        die(f"job is {d.get('phase')}; only an active job is handed over", 1)
    if lease_state(d) != "mine":
        die(f"job {job}: this session does not hold the lease; nothing handed over", 3)
    t = now()
    d["lease"] = {"session": "handoff", "host": host(), "since": t, "beat": t,
                  "expires": t + HANDOFF_TTL, "handoff": True}
    if lease_store_on():
        # GOO-883: the store's lease becomes the hand-off too, over this
        # session's own, or over this Mac's hand-off of the job when an
        # earlier F handoff wrote the store and not Linear (exit 3 when the
        # store holds another live one).
        def change(doc: dict) -> dict:
            cur = doc["leases"].get(job)
            if _store_live(cur, t) and not _store_mine(cur) and not _store_handed_here(cur, job):
                raise _StoreRefused(f"job {job}: the lease store holds another session's lease; "
                                    "nothing handed over")
            doc["leases"][job] = {"session": None, "since": t, "beat": t,
                                  "expires": t + HANDOFF_TTL, "handoff": _store_token(job)}
            return doc
        store_change(change, repo=job_repo(d), mine=job, what="the hand-off")
        d["lease"]["store"] = {"at": t, "expires": t + HANDOFF_TTL}
        _STORE_HELD.discard(job)
    save(d)
    print(json.dumps({"id": job, "lease": "handoff", "expires_in_s": HANDOFF_TTL}))


def let_go(d: dict) -> None:
    """GOO-899: drop this session's own live lease on job `d`, a job the
    loop now skips (its repo folder is not on this Mac): it would rank
    first again on every pass, and in mode on fill a slot, until it lapsed.
    `d["lease"]` is cleared too, for the caller's list."""
    if not session_id() or lease_state(d) != "mine":
        return
    cur = load(d["id"])
    if lease_state(cur) == "mine":
        if lease_store_on():
            store_release(cur)
        cur["lease"] = None
        save(cur)
    d["lease"] = None


def cmd_release(job: str) -> None:
    """F release <job>: clear the job's lease. The owner (a terminal, after
    is_owner) may force-clear any lease, including a live remote one. A
    session may release only a lease it holds or one that has lapsed, and a
    terminal releases those with no prompt; exit 3 when another live
    session holds the lease here, or when the lease belongs to a session on
    the job's home Mac (release it there). With the lease store on, the store
    entry is dropped before the Linear write (GOO-883)."""
    d = load(job)
    st, holder = lease_state(d), (d.get("lease") or {}).get("session")
    owner = False
    if not session_id():
        # GOO-907: a terminal is asked for the owner only when the release
        # clears a lease that is not free: a live one, one held on the job's
        # home Mac, or one only the lease store holds (Linear shows none).
        held = st == "other" or (st == "remote" and holder) or (
            lease_store_on() and store_lease_held(d))
        owner = bool(held) and is_owner(d)
    if st == "other" and not owner:
        die("the lease belongs to another live session", 3)
    if st == "remote" and holder and holder != session_id() and not owner:
        # This Mac sees only `expires`; on the job's home Mac its holder's
        # file activity may still keep the lease live. The owner may clear it.
        die(f"the lease belongs to a session on {d.get('home')}, where the job lives: "
            "release it there", 3)
    if lease_store_on():
        store_release(d, force=owner, best_effort=False)   # GOO-883
    d["lease"] = None
    save(d)
    print(json.dumps({"id": job, "lease": "free"}))


def cmd_who(job: str) -> None:
    """F who <job>: who drives the job, read-only. One JSON object: `state`
    as this caller sees the lease (free, mine, stale, remote, other), the
    holder (session, host, since, seconds since its last beat, seconds until
    it lapses), the job's home Mac and phase, and `drivable`: whether this
    caller may drive it now (free, mine or stale; `F claim` takes it). A
    loop that acts on a factory job or its PR (swe-review, nous-merge-loop)
    leaves a job whose state is `other` or `remote` alone."""
    d = load(job)
    lease = d.get("lease") or {}
    st = lease_state(d)
    t = time.time()
    holder = None
    if lease.get("session"):
        holder = {"session": lease.get("session"), "host": lease.get("host"),
                  "since": lease.get("since"),
                  "beat_age_s": int(t - float(lease.get("beat") or 0)) if lease.get("beat") else None,
                  "lapses_in_s": max(0, int(lease_expiry(d) - t))}
    print(json.dumps(with_next({"id": job, "phase": d.get("phase"), "state": st, "holder": holder,
                                "home": d.get("home"), "drivable": st in ("free", "mine", "stale")},
                               "continue" if st in ("free", "mine", "stale") else "hold")))


ACTIVE_USAGE = "usage: active [--slot K]"


def cmd_active(argv: list[str] | None = None) -> None:
    """The unfinished job this Mac should drive. Jobs that live on another Mac
    are listed under `elsewhere` and never block this one. Exit 0 hands the
    caller the job's lease, so a second session gets exit 3.

    `--slot K` (build step 5): K 1 is today's answer. K of 2 or more first
    hands back a job whose lease is this session's (appendix 2), in every
    mode; else it is idle, exit 1. Any other argument is ignored, as today.

    Parallel mode on and a session caller (build step 6): _active_on, under
    parallel.lock: this session's job first, then the queued jobs that pass
    `admit`; exit 3 also means this Mac runs its full number of jobs."""
    k = 1
    if argv and "--slot" in argv:
        # Step 5 review 3, nit 1: only `--slot K` is read; any other
        # argument is ignored, as today.
        i = argv.index("--slot")
        k = _slot_k(argv[i:i + 2], ACTIVE_USAGE)
    if par_mode()[0] == "on" and session_id():
        _active_on(k)
        return
    if k >= 2:
        _active_extra(k)
        return
    rows, elsewhere, manual, skipped = [], [], [], []
    for d in all_jobs():
        if d.get("phase") not in ACTIVE:
            continue
        if d.get("home") not in (None, host()):
            elsewhere.append(f"{d['id']} ({d.get('home')})")
            continue
        if lease_state(d) != "other" and not autonomous_ok(job_repo(d)):
            # GOO-879: never handed out. One that another session drives
            # still holds this Mac (below), as any job does.
            manual.append(d["id"])
            continue
        missing = folder_skip(d)
        if missing:
            # GOO-899: its session cannot open here; never handed out, and
            # this session's own lease on it is let go.
            let_go(d)
            skipped.append({"id": d["id"], "why": missing})
            continue
        codex = lease_state(d) in ("free", "stale") and codex_writers_problem(d)
        if codex:  # GOO-906: F claim would refuse it
            skipped.append({"id": d["id"], "why": codex})
            continue
        rows.append({"id": d["id"], "phase": d["phase"], "round": d.get("round"),
                     "linear": d.get("linear"), "pr": d.get("pr"),
                     "lease": lease_state(d),
                     "idle_s": int(time.time() - last_activity(d))})
    if not rows:
        print(json.dumps(with_next({**({"elsewhere": elsewhere} if elsewhere else {}),
                                    **({"manual": manual} if manual else {}),
                                    **({"skipped": skipped} if skipped else {})}, "none")))
        sys.exit(1)
    rank = {"mine": 0, "free": 1, "stale": 2, "other": 3}
    rows.sort(key=lambda r: (rank[r["lease"]], r["id"]))
    top = rows[0]
    held = [r for r in rows if r["lease"] == "other"]
    if top["lease"] in ("free", "stale") and held and session_id():
        # One job at a time per Mac outside parallel mode on: while another
        # session drives a job here, no second one is handed out (each job
        # runs in its own session, so the loop would only take and drop it).
        top = held[0]
        rows = [top] + [r for r in rows if r is not top]
    if top["lease"] != "other" and session_id():
        d = load(top["id"])
        resume_lease(d)  # exits 3 if another session took it meanwhile
        save(d)
        top["lease"] = "mine"
    print(json.dumps(with_next({**top, "others": [r["id"] for r in rows[1:]], "elsewhere": elsewhere,
                                **({"manual": manual} if manual else {}),
                                **({"skipped": skipped} if skipped else {})},
                               "hold" if top["lease"] == "other" else "continue")))
    sys.exit(3 if top["lease"] == "other" else 0)


def _active_row(d: dict, lease: str | None = None) -> dict:
    """The JSON row for a job returned by cmd_active and _active_on. `lease`
    overrides the computed lease state (passed as "mine" after take_lease)."""
    return {"id": d["id"], "phase": d["phase"], "round": d.get("round"), "linear": d.get("linear"),
            "pr": d.get("pr"), "lease": lease or lease_state(d), "idle_s": int(time.time() - last_activity(d))}


def _active_on(k: int) -> None:
    """`F active [--slot K]` in mode on for a session (plan step 6): under
    parallel.lock, one all_jobs(). This session's own job first, in every
    slot, with no admit (appendix 2). Then K above max(slots, 1) is idle
    (exit 1). Then the free and stale jobs homed here in today's order
    (rank, id): the first that passes `admit` gets the lease, exit 0. Else
    exit 3 when max(slots, 1) jobs run here, exit 1 otherwise. The JSON
    adds `running` and `deferred` ({id, why})."""
    _, slots, _ = par_mode()
    sid = session_id()
    with par_lock():
        jobs = all_jobs(store=True)
        rows, elsewhere, skipped = [], [], []
        for d in jobs:
            if d.get("phase") not in ACTIVE:
                continue
            if not _here(d):
                elsewhere.append(f"{d['id']} ({d.get('home')})")
                continue
            missing = loop_skip(d)  # GOO-904: admit's `drive <job> first` uses it too
            if missing:
                if autonomous_ok(job_repo(d)):
                    # GOO-899 (folder_skip, not one another session drives):
                    # its session cannot open here: never handed out, and
                    # this session's own lease on it is let go.
                    let_go(d)
                    skipped.append({"id": d["id"], "why": missing})
                continue  # GOO-879: never handed out; running, it still fills a slot
            rows.append(d)
        rank = {"mine": 0, "free": 1, "stale": 2, "other": 3}
        rows.sort(key=lambda d: (rank[lease_state(d)], d["id"]))
        mine = [d for d in rows if lease_state(d) == "mine"]
        if mine:
            d = load(mine[0]["id"])
            resume_lease(d)  # exits 3 if another session took it meanwhile
            save(d)
            print(json.dumps(with_next({**_active_row(d, "mine"), "others": [r["id"] for r in rows if r["id"] != d["id"]],
                                        "elsewhere": elsewhere, "running": [r["id"] for r in running_here(jobs)],
                                        "deferred": [], **({"skipped": skipped} if skipped else {})},
                                       "continue")))
            return
        if k > max(slots, 1):
            print(json.dumps(with_next({"idle": "no such slot"}, "none")))
            sys.exit(1)
        cache: dict = {}
        deferred = []
        for d in rows:
            if lease_state(d) not in ("free", "stale"):
                continue
            codex = codex_writers_problem(d)
            if codex:  # GOO-906: F claim would refuse it
                deferred.append({"id": d["id"], "why": codex})
                continue
            ok, why = admit(d, jobs, False, slots, sid, cache=cache)
            if not ok:
                deferred.append({"id": d["id"], "why": why})
                continue
            d = load(d["id"])
            timing_event("eligible", d, admitted_from=d.get("lease_generation", 0))
            resume_lease(d, acquire=True)
            save(d)
            print(json.dumps(with_next({**_active_row(d, "mine"), "others": [r["id"] for r in rows if r["id"] != d["id"]],
                                        "elsewhere": elsewhere, "running": [r["id"] for r in running_here(jobs)],
                                        "deferred": deferred, **({"skipped": skipped} if skipped else {})},
                                       "continue")))
            return
        run = running_here(jobs)
        out = {"running": [r["id"] for r in run], "deferred": deferred, "elsewhere": elsewhere,
               **({"skipped": skipped} if skipped else {})}
        if run:
            out = {**_active_row(run[0]), **out}
        print(json.dumps(with_next(out, "hold" if len(run) >= max(slots, 1) else "none")))
        sys.exit(3 if len(run) >= max(slots, 1) else 1)


def _active_extra(k: int) -> None:
    """`F active --slot K`, K of 2 or more (appendix 2): this session's own
    job first, its lease refreshed, with no admission; else idle, exit 1."""
    mode, slots, _ = par_mode()
    mine = sorted((d for d in all_jobs() if d.get("phase") in ACTIVE and _here(d)
                   and session_id() and lease_state(d) == "mine" and autonomous_ok(job_repo(d))),
                  key=lambda d: d["id"])
    skipped = []
    for d in mine:
        missing = folder_skip(d)
        if missing:
            let_go(d)   # GOO-899: its session cannot open here
            skipped.append({"id": d["id"], "why": missing})
    mine = [d for d in mine if d["id"] not in {x["id"] for x in skipped}]
    if mine:
        d = load(mine[0]["id"])
        resume_lease(d)  # exits 3 if another session took it meanwhile
        save(d)
        print(json.dumps(with_next({"id": d["id"], "phase": d["phase"], "round": d.get("round"),
                                    "linear": d.get("linear"), "pr": d.get("pr"), "lease": "mine",
                                    "idle_s": int(time.time() - last_activity(d)), "others": [],
                                    "elsewhere": []}, "continue")))
        return
    # Modes off and shadow only: mode on with a session is _active_on, and
    # the owner (no session) holds no job of their own.
    why = "parallel off" if mode != "on" else ("no such slot" if k > max(slots, 1) else "the owner holds no job")
    print(json.dumps(with_next({"idle": why, **({"skipped": skipped} if skipped else {})}, "none")))
    sys.exit(1)
