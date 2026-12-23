"""Per-command result cache with a minimum interval between runs.

The limits hold whatever the caller: any number of requests, tabs or
refresh clicks start at most one run per minimum interval, and never two
runs of one command at a time. A failure is cached like a result.
The interval counts from the helper's launch: `produce` calls the
`launch` callback it is given just before it starts the helper, so slow
work before the launch (the Budget view's usage scan) cannot use it up.

A run goes on a thread of its own. With the policy's serve_stale a request
waits for it at most `wait` seconds, then answers with the old result, or
with status "loading" when there is none yet: a first read never holds a
request for the command's whole timeout. Every answer says whether a run
is going (`running`), so the page knows to ask again.
"""

from __future__ import annotations

import sys
import threading
from collections.abc import Callable
from typing import Any

from .config import Policy


class CommandCache:
    def __init__(
        self,
        policy: Policy,
        clock: Callable[[], float],
        wall: Callable[[], float],
    ) -> None:
        self._policy = policy
        self._clock = clock
        self._wall = wall
        self._cond = threading.Condition()
        self._running = False
        self._result: dict[str, Any] | None = None
        self._result_at: float | None = None
        self._last_start: float | None = None
        self._next_wall = 0.0

    def get(
        self,
        produce: Callable[[Callable[[], None]], dict[str, Any]],
        refresh: bool = False,
    ) -> dict[str, Any]:
        """Return the latest result, starting a background run when needed.

        `produce(launch)` is called on a daemon thread; it should call `launch`
        just before the helper process starts so the min-interval counts from
        then, not from slow pre-work. `refresh=True` forces a new run even
        when a fresh result exists. With serve_stale the caller waits at most
        `policy.wait` seconds, then gets the previous result (or status
        "loading" on the very first call). Every answer carries `running` and
        `next_refresh_at` so the page knows whether to poll again."""
        with self._cond:
            now = self._clock()
            fresh = (
                self._result_at is not None and now - self._result_at < self._policy.ttl
            )
            may_run = (
                self._last_start is None
                or now - self._last_start >= self._policy.min_interval
            )
            if self._running:
                if self._result is not None and self._policy.serve_stale:
                    return self._stamped()
            elif self._result is not None and ((fresh and not refresh) or not may_run):
                return self._stamped()
            else:
                self._running = True
                self._last_start = now
                self._next_wall = self._wall() + self._policy.min_interval
                try:
                    threading.Thread(target=self._run, args=(produce,), daemon=True).start()
                except (RuntimeError, OSError):
                    # No worker will signal completion. Keep any prior answer
                    # and retry after the minimum interval, even within its TTL.
                    self._running = False
                    self._result_at = None
                    self._cond.notify_all()
                    if self._result is None:
                        self._result = {"status": "error", "as_of": self._wall()}
                    self._result["error"] = "Could not start the refresh worker."
                    return self._stamped()
            self._cond.wait_for(
                lambda: not self._running,
                self._policy.wait if self._policy.serve_stale else None,
            )
            if self._result is None:
                return {"status": "loading", "as_of": None, "next_refresh_at": self._next_wall, "running": True}
            return self._stamped()

    def _run(self, produce: Callable[[Callable[[], None]], dict[str, Any]]) -> None:
        result: dict[str, Any] = {"status": "error", "error": "internal error"}
        try:
            result = produce(self._launch)
        except Exception as e:  # noqa: BLE001 - cached as a failure, like any other
            sys.stderr.write(f"factory-ui: run: {type(e).__name__}\n")
        finally:
            with self._cond:
                result["as_of"] = self._wall()
                self._result = result
                self._result_at = self._clock()
                self._running = False
                self._cond.notify_all()

    def _launch(self) -> None:
        with self._cond:
            self._last_start = self._clock()
            self._next_wall = self._wall() + self._policy.min_interval

    def _stamped(self) -> dict[str, Any]:
        assert self._result is not None
        return {**self._result, "next_refresh_at": self._next_wall, "running": self._running}
