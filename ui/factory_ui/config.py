"""Fixed settings. Nothing here is read from the environment or a request."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

# The factory directory. Tests pass another root to make_server and Runner;
# no environment variable and no request parameter changes it.
FACTORY_ROOT = Path.home() / ".claude" / "factory"

HOST = "127.0.0.1"
DEFAULT_PORT = 9417

# Link base for a job's Linear issue. GOO-891: a job's PR link comes from
# its repo profile (readers.profiles), NOUS's too; with no nous.json, NOUS's
# is the helper's built-in one (GOO-899).
LINEAR_ISSUE_URL = "https://linear.app/goodwiinz/issue/"


def port_refusal(port: int, rules: Mapping[str, Any] | None) -> str | None:
    """Why `port` may not be used, or None when it may. `rules`: the
    helper's port constants (readers.constants: job_ports, verify_ports,
    verify_deny_ports); the UI keeps no copy of them. Without them only
    DEFAULT_PORT may be used."""
    if port < 1024 or port > 49151:
        return "port must be between 1024 and 49151"
    rules = rules or {}
    jobs, verify, deny = (rules.get(k) for k in ("job_ports", "verify_ports", "verify_deny_ports"))
    if jobs is None or verify is None or deny is None:
        if port == DEFAULT_PORT:
            return None
        return f"the helper's port rules could not be read: only the default port {DEFAULT_PORT} may be used"
    if jobs[0] <= port <= jobs[1]:
        return f"port {jobs[0]}-{jobs[1]} belongs to factory jobs"
    if verify[0] <= port <= verify[1]:
        return f"port {verify[0]}-{verify[1]} belongs to verify runs"
    if port in deny:
        return "port belongs to a local service the factory protects (the app's dev servers included)"
    return None


READ_CAP = 2 * 1024 * 1024
STDOUT_CAP = 1024 * 1024
STDERR_CAP = 2000
LOG_ROWS = 200
TITLE_CHARS = 100


@dataclass(frozen=True)
class Policy:
    """Cache TTL, minimum interval between runs and timeout, in seconds.
    `serve_stale`: answer with the old result while a refresh runs, and
    wait for a run at most `wait` seconds: past that the request answers
    with the old result, or "loading" when there is none yet, and the run
    goes on for a later request. Without serve_stale a request waits for
    the run, up to its timeout."""

    ttl: float
    min_interval: float
    timeout: float
    serve_stale: bool
    wait: float = 2


COMMANDS = {
    "doctor": Policy(ttl=300, min_interval=60, timeout=120, serve_stale=True, wait=2),
    "budget": Policy(ttl=15, min_interval=10, timeout=10, serve_stale=False),
    # Reads Linear: at most once a minute, whatever the tabs or clicks.
    "list": Policy(ttl=60, min_interval=60, timeout=30, serve_stale=True, wait=2),
    # Module values only: read again every 5 minutes, so a helper update is
    # picked up without a restart.
    "constants": Policy(ttl=300, min_interval=60, timeout=10, serve_stale=False),
}
# The PR checks (gh pr list, one per repo): GitHub's API, at most once a
# minute per repo.
CHECKS = Policy(ttl=60, min_interval=60, timeout=30, serve_stale=True, wait=2)
# Why a failing Actions job failed (two gh api reads per job): an answer is
# kept for good (a finished job does not change), an error for 5 minutes;
# at most 10 jobs per repo read at a time, 500 answers kept.
FAILURES_RETRY = 300
FAILURES_PER_REFRESH = 10
FAILURES_CAP = 500
