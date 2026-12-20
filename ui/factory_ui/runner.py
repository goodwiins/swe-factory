"""The only module that starts a process: four fixed helper commands, one
fixed `gh pr list` read per repo for the PR checks, and two fixed `gh api`
reads per failed Actions job.

Each helper command runs under the helper's `--read-only` flag, which
refuses every write (see README.md, "Allowlist"). The command name comes
from the server's route table, never from request text, and run() refuses
any other name before it spawns anything. The gh reads take only a repo
slug that matched readers.profiles' owner/repo pattern and a job id made
of digits.
"""

from __future__ import annotations

import os
import re
import signal
import subprocess
import threading
import time
from collections import OrderedDict
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import IO, Any

from . import config
from .cache import CommandCache
from .readers import budget, checks, failures, live, loads, profiles

# The arguments after the helper's path. Every one starts with --read-only:
# the helper then refuses any write, so a command that would change state
# exits 2 instead. Every one prints one JSON object (GOO-886: `list --json`
# in place of list's text lines; `constants` in place of the copies of the
# helper's budget limits, reading ages and port rules the UI once kept).
ALLOWED: dict[str, tuple[str, ...]] = {
    "doctor": ("--read-only", "doctor"),
    "budget": ("--read-only", "budget"),
    "list": ("--read-only", "list", "--json"),
    "constants": ("--read-only", "constants"),
}
# The exits that carry an answer. F list exits 4 when Linear is down and it
# printed this Mac's cache instead: the server reads that cache itself.
ANSWER_EXITS: dict[str, tuple[int, ...]] = {
    "doctor": (0, 1),
    "budget": (0, 1),
    "list": (0,),
    "constants": (0,),
}

CHILD_ENV_NAMES = ("HOME", "PATH", "LANG", "LC_ALL", "TMPDIR", "USER", "LOGNAME")
SESSION_RE = re.compile(r"^[A-Za-z0-9_-]{1,80}$")
TERM_GRACE = 5

# GOO-828: every child still running. Each leads its own process group, so
# the Ctrl-C that stops the server never reaches it: stop_all() does.
_LIVE: set[subprocess.Popen[bytes]] = set()
_LIVE_LOCK = threading.Lock()
_STOPPING = False


def stop_all() -> None:
    """Stop every helper and gh run still going, as the server stops:
    SIGTERM to each group, SIGKILL to those still there TERM_GRACE s later."""
    global _STOPPING
    with _LIVE_LOCK:
        _STOPPING = True
        procs = list(_LIVE)
    for proc in procs:
        _signal(proc, signal.SIGTERM)
    deadline = time.monotonic() + TERM_GRACE
    for proc in procs:
        try:
            proc.wait(timeout=max(0.0, deadline - time.monotonic()))
        except subprocess.TimeoutExpired:
            _signal(proc, signal.SIGKILL)


def argv_for(name: str, root: Path) -> tuple[str, ...]:
    """The fixed argv of an allowed command, with the helper under `root`."""
    if name not in ALLOWED:
        raise ValueError(f"command not allowed: {name!r}")
    return (str(root / "bin" / "factory"), *ALLOWED[name])


def child_env(name: str, session_id: str | None) -> dict[str, str]:
    """The child's environment, built from scratch. Only `budget` gets a
    session id, and only one that matches SESSION_RE."""
    if name not in ALLOWED:
        raise ValueError(f"command not allowed: {name!r}")
    env = {k: os.environ[k] for k in CHILD_ENV_NAMES if k in os.environ}
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    if session_id is not None:
        if name != "budget" or not SESSION_RE.fullmatch(session_id):
            raise ValueError("session id refused")
        env["CLAUDE_CODE_SESSION_ID"] = session_id
    return env


def _status(name: str, code: int) -> str:
    if code in ANSWER_EXITS[name]:
        return "answer"
    if code == 6:
        return "helper bug"
    return "error"


def _json(name: str, text: str) -> dict[str, Any]:
    """The command's one JSON object. Raises ValueError with the reason."""
    try:
        data = loads(text)
    except ValueError:
        if name == "list":
            # A helper older than `list --json` ignores the flag and prints
            # its text lines.
            raise ValueError("list output is not JSON (a helper older than the UI?)") from None
        raise ValueError("output is not JSON") from None
    if not isinstance(data, dict):
        raise ValueError("output is not a JSON object")
    return data


def _parse(name: str, text: str) -> dict[str, Any]:
    """The command's output as a dict; for F list the trusted rows
    (readers.live). Raises ValueError with the reason."""
    data = _json(name, text)
    if name == "list":
        reason = live.offline_reason(data)
        if reason:
            # An offline list is this Mac's cache, never the live answer.
            raise ValueError(reason)
        parsed = live.parse_list(data)
        if not parsed["rows"] and parsed["skipped"]:
            # Jobs, none of the known shape: the format drifted. Not an
            # answer, so the view falls back to the cache and says why.
            raise ValueError("list output not understood")
        return parsed
    return data


def run(
    name: str,
    root: Path = config.FACTORY_ROOT,
    session_id: str | None = None,
    timeout: float | None = None,
) -> dict[str, Any]:
    """Run one allowed command and describe its outcome. Never raises for
    the child's behaviour: a timeout, a crash or bad output is a result."""
    argv = argv_for(name, root)
    env = child_env(name, session_id)
    if timeout is None:
        timeout = config.COMMANDS[name].timeout
    out, text = _spawn(argv, env, timeout, "the helper")
    if out["status"] == "timeout" or out["exit"] is None or out["error"]:
        return out
    if out["exit"] == 6:
        # A helper crash prints its traceback to stderr and often nothing,
        # or half an answer, on stdout: it is a helper bug whatever stdout
        # holds.
        out["status"] = "helper bug"
        return out
    if text is None:
        out["error"] = "output larger than 1 MB"
        return out
    if name == "list" and out["exit"] not in ANSWER_EXITS[name]:
        # Offline (exit 4) the helper says why in `offline`; the cache it
        # prints in `jobs` is read from the files by the server instead.
        try:
            out["error"] = live.offline_reason(_json(name, text))
        except ValueError:
            out["error"] = None
        return out
    try:
        data = _parse(name, text)
    except ValueError as e:
        out["error"] = str(e)
        return out
    out["data"] = data
    out["status"] = _status(name, out["exit"])
    return out


def _spawn(
    argv: tuple[str, ...], env: dict[str, str], timeout: float, what: str
) -> tuple[dict[str, Any], str | None]:
    """Start `argv` with no shell, no stdin and `env`, in its own process
    group, and wait at most `timeout` s. Returns the outcome (status
    "timeout" or "error" so far, exit, stderr, error) and stdout's text,
    None when it went over the cap."""
    out: dict[str, Any] = {
        "status": "error",
        "exit": None,
        "data": None,
        "stderr": "",
        "error": None,
    }
    try:
        # stdout and stderr as pipes (capture_output=True), drained by
        # threads with bounded buffers, so a timeout or an oversize output
        # can stop the whole process group the child leads.
        # Starting and registering must be atomic with the shutdown snapshot.
        with _LIVE_LOCK:
            if _STOPPING:
                out["error"] = "server is stopping"
                return out, None
            proc = subprocess.Popen(
                argv,
                shell=False,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                env=env,
                start_new_session=True,
            )
            _LIVE.add(proc)
    except OSError as e:
        out["error"] = f"could not start {what}: {e.strerror or type(e).__name__}"
        return out, None
    try:
        return _wait(proc, out, timeout)
    finally:
        with _LIVE_LOCK:
            _LIVE.discard(proc)


def _wait(
    proc: subprocess.Popen[bytes], out: dict[str, Any], timeout: float
) -> tuple[dict[str, Any], str | None]:
    """_spawn's wait for a started child: drains its pipes, stops it on a
    timeout or an oversize output, and fills in `out`."""
    assert proc.stdout is not None and proc.stderr is not None
    kill: list[threading.Timer] = []

    def on_over() -> None:
        # GOO-828: SIGTERM, then SIGKILL after TERM_GRACE s, so a child
        # that ignores SIGTERM does not hold the request to the timeout.
        _signal(proc, signal.SIGTERM)
        timer = threading.Timer(TERM_GRACE, _signal, (proc, signal.SIGKILL))
        timer.daemon = True
        kill.append(timer)
        timer.start()

    stdout = _Drain(proc.stdout, config.STDOUT_CAP, on_over)
    stderr = _Drain(proc.stderr, config.STDERR_CAP * 4, None)
    timed_out = False
    try:
        proc.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        _stop_group(proc)
        timed_out = True
    _finish(proc, stdout, stderr)
    for timer in kill:
        timer.cancel()  # the drains are done: no more on_over
    # GOO-828: an output already over the cap reads as oversized (stdout
    # None below), not as a timeout.
    if timed_out and not stdout.over:
        out["status"] = "timeout"
        out["error"] = f"no answer within {timeout:g} s"
        return out, None
    out["exit"] = proc.returncode
    out["stderr"] = stderr.text()[: config.STDERR_CAP]
    return out, None if stdout.over else stdout.text()


# gh's environment on top of the helper's: no prompt, no update check, no
# colour, so it never waits on a terminal or writes its state file.
GH_ENV = {"GH_PROMPT_DISABLED": "1", "GH_NO_UPDATE_NOTIFIER": "1", "NO_COLOR": "1", "GH_SPINNER_DISABLED": "1"}
GH_ENV_NAMES = ("GH_TOKEN", "GITHUB_TOKEN", "GH_CONFIG_DIR", "XDG_CONFIG_HOME")


def _gh_env() -> dict[str, str]:
    env = {k: os.environ[k] for k in CHILD_ENV_NAMES + GH_ENV_NAMES if k in os.environ}
    env.update(GH_ENV)
    return env


def gh_argv(gh: str, slug: str) -> tuple[str, ...]:
    """The fixed read of one repo's open PRs and their checks."""
    if not isinstance(slug, str) or not profiles.SLUG.fullmatch(slug):
        raise ValueError(f"repo refused: {slug!r}")
    return (
        gh, "pr", "list", "--repo", slug, "--state", "open", "--limit", str(checks.PR_LIMIT),
        "--json", "number,headRefOid,statusCheckRollup",
    )


def run_checks(gh: str, slug: str, timeout: float) -> dict[str, Any]:
    """The checks of `slug`'s open PRs: {"status", "exit", "data", "stderr",
    "error"}; data is {pr number (str): summary} (readers.checks)."""
    argv = gh_argv(gh, slug)
    env = _gh_env()
    out, text = _spawn(argv, env, timeout, "gh")
    if out["status"] == "timeout" or out["exit"] is None or out["error"]:
        return out
    if text is None:
        # Checked before the exit: the drain stops an oversize child.
        out["error"] = "output larger than 1 MB"
        return out
    if out["exit"] != 0:
        # gh's first stderr line says why; it reaches the page, so it names
        # no file path (as the helper's stderr).
        first = (out["stderr"].strip().splitlines() or ["gh failed"])[0]
        out["error"] = budget.scrub(first, None)[:200]
        return out
    try:
        out["data"] = checks.summarize(loads(text))
    except ValueError as e:
        out["error"] = str(e)
        return out
    out["status"] = "answer"
    return out


_JOB_ID = re.compile(r"^[0-9]{1,20}$")
_API_PATHS = {
    "annotations": "repos/{slug}/check-runs/{job}/annotations?per_page=100",
    "job": "repos/{slug}/actions/jobs/{job}",
}


def gh_api_argv(gh: str, slug: str, kind: str, job: str) -> tuple[str, ...]:
    """One of the two fixed reads of a failed Actions job."""
    if not isinstance(slug, str) or not profiles.SLUG.fullmatch(slug):
        raise ValueError(f"repo refused: {slug!r}")
    if not isinstance(job, str) or not _JOB_ID.fullmatch(job):
        raise ValueError(f"job id refused: {job!r}")
    if kind not in _API_PATHS:
        raise ValueError(f"api read refused: {kind!r}")
    return (gh, "api", _API_PATHS[kind].format(slug=slug, job=job))


def _gh_json(argv: tuple[str, ...], timeout: float) -> tuple[Any, str | None, bool]:
    """(parsed answer, None, False) or (None, error, whether it timed out)."""
    out, text = _spawn(argv, _gh_env(), timeout, "gh")
    if out["error"]:
        return None, out["error"], out["status"] == "timeout"
    if text is None:
        # Checked before the exit: the drain stops an oversize child.
        return None, "output larger than 1 MB", False
    if out["exit"] != 0:
        first = (out["stderr"].strip().splitlines() or ["gh failed"])[0]
        return None, failures.clean(budget.scrub(first, None), 200), False
    try:
        return loads(text), None, False
    except ValueError as e:
        return None, str(e)[:200], False


def run_failure(gh: str, slug: str, job: str, timeout: float) -> dict[str, Any]:
    """Why job `job` of `slug` failed (readers.failures.summary), or
    {"error"} when neither read gave an answer. When only one read gave an
    answer the summary has "partial": True, so Failures reads it again. A
    timeout on the first read skips the second, so a job costs at most one
    timeout."""
    ann, ann_err, timed_out = _gh_json(gh_api_argv(gh, slug, "annotations", job), timeout)
    if timed_out:
        return {"error": ann_err}
    data, job_err, _ = _gh_json(gh_api_argv(gh, slug, "job", job), timeout)
    messages: list[str] | None = None
    if ann_err is None:
        try:
            messages = failures.annotations(ann)
        except ValueError as e:
            ann_err = str(e)
    steps: tuple[str | None, int] | None = None
    if job_err is None:
        try:
            steps = failures.steps(data)
        except ValueError as e:
            job_err = str(e)
    if messages is None and steps is None:
        return {"error": ann_err or job_err or "no answer"}
    res = failures.summary(messages or [], steps)
    if messages is None or steps is None:
        res["partial"] = True
    return res


class _Drain(threading.Thread):
    """Reads a pipe to its end and keeps at most `cap` bytes. When more
    arrive it sets `over` and calls `on_over` once; the rest is discarded."""

    def __init__(
        self, pipe: IO[bytes], cap: int, on_over: Callable[[], None] | None
    ) -> None:
        super().__init__(daemon=True)
        self._fd = pipe.fileno()
        self._cap = cap
        self._on_over = on_over
        self._chunks: list[bytes] = []
        self._size = 0
        self.over = False
        self.start()

    def run(self) -> None:
        while True:
            try:
                data = os.read(self._fd, 65536)
            except OSError:
                return
            if not data:
                return
            keep = data[: max(0, self._cap - self._size)]
            if keep:
                self._chunks.append(keep)
                self._size += len(keep)
            if len(keep) < len(data) and not self.over:
                self.over = True
                if self._on_over:
                    self._on_over()

    def text(self) -> str:
        return b"".join(self._chunks).decode("utf-8", errors="replace")


def _signal(proc: subprocess.Popen[bytes], sig: int) -> None:
    try:
        os.killpg(proc.pid, sig)
    except (ProcessLookupError, PermissionError):
        pass


def _stop_group(proc: subprocess.Popen[bytes]) -> None:
    """SIGTERM to the process group the server started; SIGKILL when it is
    still there after TERM_GRACE seconds, so no run blocks the next one."""
    for sig in (signal.SIGTERM, signal.SIGKILL):
        _signal(proc, sig)
        try:
            proc.wait(timeout=TERM_GRACE)
            return
        except subprocess.TimeoutExpired:
            continue


def _finish(proc: subprocess.Popen[bytes], *drains: _Drain) -> None:
    """Wait for both pipes to close. A process the child left behind that
    still holds them open is stopped with the rest of the group."""
    for d in drains:
        d.join(TERM_GRACE)
    if any(d.is_alive() for d in drains):
        _signal(proc, signal.SIGTERM)
        for d in drains:
            d.join(TERM_GRACE)
    if any(d.is_alive() for d in drains):
        _signal(proc, signal.SIGKILL)
        for d in drains:
            d.join(TERM_GRACE)
    for pipe in (proc.stdout, proc.stderr):
        if pipe is not None:
            pipe.close()


class Runner:
    """Cached, rate-limited access to the allowed commands."""

    def __init__(
        self,
        root: Path = config.FACTORY_ROOT,
        clock: Callable[[], float] = time.monotonic,
        wall: Callable[[], float] = time.time,
        policies: Mapping[str, config.Policy] | None = None,
    ) -> None:
        self.root = root
        pol = dict(policies or config.COMMANDS)
        self._caches = {n: CommandCache(pol[n], clock, wall) for n in ALLOWED}
        self._timeouts = {n: pol[n].timeout for n in ALLOWED}

    def get(
        self,
        name: str,
        refresh: bool = False,
        session_id: Callable[[], str | None] | None = None,
    ) -> dict[str, Any]:
        """The cached result of `name`; a new run only when the cache and
        the minimum interval allow it. `session_id` is asked for the
        session only when a run starts; the result keeps it under
        `session` for the server, which shows only a shortened form."""
        if name not in ALLOWED:
            raise ValueError(f"command not allowed: {name!r}")

        def produce(launch: Callable[[], None]) -> dict[str, Any]:
            sid = session_id() if session_id else None
            launch()
            res = run(name, self.root, sid, self._timeouts[name])
            res["session"] = sid
            return res

        return self._caches[name].get(produce, refresh)


class Failures:
    """Why each failing Actions job failed, read once per job in the
    background (run_failure) and kept. get() never waits for a read: a job
    being read is {"pending": True} until a later call. `gh` None turns it
    off. `fetch` and `start` are for tests."""

    def __init__(
        self,
        gh: str | None,
        clock: Callable[[], float] = time.monotonic,
        fetch: Callable[[str, str, str, float], dict[str, Any]] = run_failure,
        start: Callable[[Callable[[], None]], None] | None = None,
    ) -> None:
        self.gh = gh
        self._clock = clock
        self._fetch = fetch
        self._start = start or (lambda fn: threading.Thread(target=fn, daemon=True).start())
        self._done: OrderedDict[tuple[str, str], tuple[float, dict[str, Any]]] = OrderedDict()
        self._busy: set[tuple[str, str]] = set()
        self._lock = threading.Lock()

    def get(self, slug: str, jobs: list[str]) -> dict[str, dict[str, Any]]:
        """{job id: summary, {"error"} or {"pending": True}}. An error or
        a partial summary is read again after FAILURES_RETRY; a partial one
        is still shown while that read runs."""
        if self.gh is None:
            return {}
        out: dict[str, dict[str, Any]] = {}
        new: list[str] = []
        with self._lock:
            busy = sum(1 for s, _ in self._busy if s == slug)
            for job in dict.fromkeys(jobs):
                key = (slug, job)
                hit = self._done.get(key)
                retry = hit is not None and ("error" in hit[1] or hit[1].get("partial"))
                if hit and (not retry or self._clock() - hit[0] < config.FAILURES_RETRY):
                    self._done.move_to_end(key)  # least recently used is dropped first
                    out[job] = hit[1]
                    continue
                if key not in self._busy and busy < config.FAILURES_PER_REFRESH:
                    self._busy.add(key)
                    busy += 1
                    new.append(job)
                out[job] = hit[1] if hit and "error" not in hit[1] else {"pending": True}
        for job in new:
            try:
                self._start(lambda job=job: self._read(slug, job))
            except Exception as e:  # no thread (e.g. too many): an error, retried later
                self._store(slug, job, {"error": type(e).__name__})
        return out

    def _read(self, slug: str, job: str) -> None:
        assert self.gh is not None
        res: dict[str, Any] = {"error": "read stopped"}
        try:
            res = self._fetch(self.gh, slug, job, config.CHECKS.timeout)
        except Exception as e:  # a bug in a read must not kill the thread silently
            res = {"error": type(e).__name__}
        finally:
            self._store(slug, job, res)

    def _store(self, slug: str, job: str, res: dict[str, Any]) -> None:
        """Keeps `res` as the answer for the job and frees its read slot."""
        with self._lock:
            self._busy.discard((slug, job))
            self._done[(slug, job)] = (self._clock(), res)
            self._done.move_to_end((slug, job))
            while len(self._done) > config.FAILURES_CAP:
                self._done.popitem(last=False)


class Checks:
    """Cached, rate-limited PR checks, one cache per repo slug. `gh` is
    the gh binary; None turns the checks off (no gh on this Mac, tests).
    `failures` (a Failures on the same gh) says why a failing Actions job
    failed."""

    def __init__(
        self,
        gh: str | None,
        clock: Callable[[], float] = time.monotonic,
        wall: Callable[[], float] = time.time,
        policy: config.Policy | None = None,
        failures: Failures | None = None,
    ) -> None:
        self.gh = gh
        self._clock = clock
        self._wall = wall
        self._policy = policy or config.CHECKS
        self._caches: dict[str, CommandCache] = {}
        self._lock = threading.Lock()
        self.failures = failures or Failures(gh, clock)

    def get(self, slugs: list[str], refresh: bool = False) -> dict[str, dict[str, Any]]:
        """{slug: result} for each slug, the repos read in parallel."""
        if self.gh is None:
            return {}
        gh = self.gh
        out: dict[str, dict[str, Any]] = {}

        def one(slug: str) -> None:
            with self._lock:
                cache = self._caches.get(slug)
                if cache is None:
                    cache = self._caches[slug] = CommandCache(self._policy, self._clock, self._wall)

            def produce(launch: Callable[[], None]) -> dict[str, Any]:
                launch()
                return run_checks(gh, slug, self._policy.timeout)

            out[slug] = cache.get(produce, refresh)

        threads = [threading.Thread(target=one, args=(s,), daemon=True) for s in slugs if profiles.SLUG.fullmatch(s)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        return out
