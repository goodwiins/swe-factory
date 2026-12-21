"""Parallel jobs v1, build step 7: the watchdog `bin/factory-up` and the
second loop `factory-2` (PARALLEL-SPEC.md 5.6, 8.5; PARALLEL-PLAN.md step 7).

herdr and the helper calls are faked at the module's `subprocess`; no real
herdr, Claude agent or Linear call is made. One test runs the real helper in
a subprocess, with HOME set to a tmp folder and the sandbox fake bin first
on PATH (sandbox_guard), to read the mode files. The
reference is `tests/reference/factory-up.pre-parallel`, the watchdog as it was before
this layer (md5 65599ce4...): with the mode absent or off, the new watchdog
must start, prompt and write exactly what the old one does.

Run: cd ~/.claude/factory/tests && uv run -q --no-project --with pytest python -m pytest -q
"""
from __future__ import annotations

import datetime as dt
import json
import os
import re
import subprocess
import sys
import types
from pathlib import Path

import pytest

import sandbox_guard
from test_factory import BIN, load_module

UP_PATH = BIN / os.environ.get("FACTORY_UP_BIN", "factory-up")
UP0_PATH = BIN.parent / "tests" / "reference" / "factory-up.pre-parallel"
# GOO-911: the watchdog runs the helper's file itself (its first line pins
# the interpreter); the reference watchdog ran it with its own python.
UP_HELPER = str(UP_PATH.resolve().parent / "factory")
REAL_FACTORY = os.path.realpath(os.path.expanduser("~/.claude/factory"))
EXTRA_PROMPT = "/loop /swe-factory next --slot 2"
OLD_LOOPS = ("factory", "merge", "review")
# The watchdog's clock in run_up (final minors round): one fixed time for
# the old and the new module, so both write the same `since` whatever the
# wall clock does between the two runs. Not a whole number (close-out
# round, review parfinal-1 nit W1): a watchdog that cut `since` to an int
# would then differ from today's.
T_UP = 1_800_000_000.25
_n = [0]


def _load(path: Path):
    _n[0] += 1
    return load_module(f"factory_up_{_n[0]}", path)


def _off_live(p: Path) -> bool:
    r = os.path.realpath(str(p))
    return not (r == REAL_FACTORY or r.startswith(REAL_FACTORY + os.sep))


class World:
    """A fake herdr server plus the two helper calls the watchdog makes
    (`factory parallel`, `factory gc`). `parallel` is the helper's answer:
    a dict (printed as JSON, exit 0), or ("rc", n, stdout), or "timeout",
    or "oserror". Every call is recorded in `calls`."""

    def __init__(self, agents=None, workspaces=None, down=False, parallel=None, gc_out="",
                 chat_pending=None, answers=None, job_sessions=None, session_out=None):
        self.agents = {k: dict(v) for k, v in (agents or {}).items()}
        self.workspaces = [dict(w) for w in (workspaces or [])]
        self.down = down
        self.parallel = parallel if parallel is not None else {"mode": "off", "slots": None}
        self.gc_out = gc_out
        # Owner answers from chat (2026-11-30): `factory chat-pending` is
        # (exit, stdout) or "timeout"; nothing waits by default. `answers`
        # maps a job id to its `factory answers` results, one per call:
        # (exit, stdout[, stderr]) or "timeout".
        self.chat_pending = chat_pending if chat_pending is not None else (1, "")
        self.answers = {k: list(v) for k, v in (answers or {}).items()}
        # The sessions of finished jobs (`factory-job-session close-finished`):
        # (exit, stdout[, stderr]), "timeout" or "oserror"; silent by default.
        self.job_sessions = job_sessions if job_sessions is not None else (0, "")
        # Any other `factory-job-session` command (`label`, `status`): its answer, in
        # the same form; silent by default.
        self.session_out = dict(session_out or {})
        self.calls: list[list[str]] = []
        self.timeouts: list = []

    def ns(self):
        return types.SimpleNamespace(run=self.run, TimeoutExpired=subprocess.TimeoutExpired,
                                     SubprocessError=subprocess.SubprocessError,
                                     CompletedProcess=subprocess.CompletedProcess)

    @staticmethod
    def _ok(obj, rc=0):
        return subprocess.CompletedProcess([], rc, json.dumps(obj) if obj is not None else "", "")

    def run(self, argv, **kw):
        argv = [str(a) for a in argv]
        self.calls.append(argv)
        self.timeouts.append(kw.get("timeout"))
        if argv[0] == "herdr":
            return self.herdr(argv[1:])
        if argv[1].endswith("/factory-job-session"):
            assert argv[2:] in (["close-finished"], ["close-finished", "--dry-run"],
                                ["label"], ["label", "--dry-run"], ["status", "--strays"]), argv
            answer = self.job_sessions if argv[2] == "close-finished" else self.session_out.get(argv[2], (0, ""))
            if answer == "timeout":
                raise subprocess.TimeoutExpired(argv, kw.get("timeout"))
            if answer == "oserror":
                raise OSError("no such file")
            rc, out, *err = answer
            return subprocess.CompletedProcess(argv, rc, out, err[0] if err else "")
        h = argv[1:] if argv[0] == sys.executable else argv   # the reference's form
        if h[0].endswith("/factory") and h[1:] == ["parallel"]:
            p = self.parallel
            if p == "timeout":
                raise subprocess.TimeoutExpired(argv, kw.get("timeout"))
            if p == "oserror":
                raise OSError("no such file")
            if isinstance(p, tuple):
                return subprocess.CompletedProcess(argv, p[1], p[2], p[3] if len(p) > 3 else "")
            return subprocess.CompletedProcess(argv, 0, json.dumps(p) + "\n", "")
        if h[0].endswith("/factory") and h[1] == "gc":
            if self.gc_out == "no exec bit":   # GOO-911: the helper's file at 0644
                raise PermissionError(13, "Permission denied")
            return subprocess.CompletedProcess(argv, 0, self.gc_out, "")
        if h[0].endswith("/factory") and h[1:] == ["chat-pending"]:
            if self.chat_pending == "timeout":
                raise subprocess.TimeoutExpired(argv, kw.get("timeout"))
            rc, out, *err = self.chat_pending
            return subprocess.CompletedProcess(argv, rc, out, err[0] if err else "")
        if h[0].endswith("/factory") and h[1] == "answers" and (len(h) == 3 or h[3:] == ["--cleanup"]):
            got = self.answers[h[2]].pop(0)
            if got == "timeout":
                raise subprocess.TimeoutExpired(argv, kw.get("timeout"))
            rc, out, *err = got
            return subprocess.CompletedProcess(argv, rc, out, err[0] if err else "")
        raise AssertionError(f"unexpected call {argv}")

    def herdr(self, a):
        if self.down:
            return subprocess.CompletedProcess(a, 1, "", "no server")
        if a[:2] == ["workspace", "list"]:
            return self._ok({"result": {"workspaces": self.workspaces}})
        if a[:2] == ["agent", "get"]:
            got = self.agents.get(a[2])
            return self._ok({"result": {"agent": got}}) if got else self._ok({"error": {"code": "agent_not_found"}}, 1)
        if a[:2] == ["pane", "list"]:
            ws = next(w for w in self.workspaces if w["workspace_id"] == a[3])
            return self._ok({"result": {"panes": ws.get("panes", [])}})
        if a[:2] == ["workspace", "create"]:
            label = a[a.index("--label") + 1]
            pane = f"p-{label}"
            self.workspaces.append({"workspace_id": f"w-{label}", "label": label,
                                    "panes": [{"pane_id": pane}]})
            return self._ok({"result": {"root_pane": {"pane_id": pane}}})
        if a[:2] == ["agent", "start"]:
            self.agents[a[2]] = {"state_change_seq": 1, "agent_status": "working"}
            return self._ok({"result": {}})
        if a[:2] == ["agent", "prompt"]:
            return self._ok({"result": {}})
        raise AssertionError(f"unexpected herdr call {a}")

    def herdr_calls(self):
        return [c[1:] for c in self.calls if c[0] == "herdr"]

    def acts(self):
        """The calls that change something: create, start, prompt."""
        return [c for c in self.herdr_calls()
                if c[:2] in (["workspace", "create"], ["agent", "start"], ["agent", "prompt"])]


def run_up(path: Path, tmp: Path, world: World, monkeypatch, capsys, dry=False, state=None, tag="new"):
    """One watchdog run of the file at `path` against `world`, its clock
    fixed at T_UP; returns the log lines without their timestamps and the
    state file afterwards."""
    mod = _load(path)
    if path == UP0_PATH:
        # GOO-866 moved the reference out of bin/; its `gc` runs the
        # `factory` beside its own file, so it runs as if it still sat there.
        monkeypatch.setattr(mod, "__file__", str(UP_PATH.resolve().parent / UP0_PATH.name))
    folder = tmp / tag
    folder.mkdir(exist_ok=True)
    monkeypatch.setattr(mod, "STATE", folder / "up-state.json")
    monkeypatch.setattr(mod, "LOCK", folder / ".up.lock")
    monkeypatch.setattr(mod, "DRY", dry)
    monkeypatch.setattr(mod, "subprocess", world.ns())
    monkeypatch.setattr(mod, "time", types.SimpleNamespace(time=lambda: T_UP))
    assert _off_live(mod.STATE) and _off_live(mod.LOCK)
    if state is not None:
        mod.STATE.write_text(json.dumps(state, indent=2) + "\n")
    capsys.readouterr()
    mod.main()
    out = capsys.readouterr().out
    lines = [ln.split(" ", 1)[1] for ln in out.splitlines()]
    assert not mod.LOCK.exists()
    st = mod.STATE.read_text() if mod.STATE.exists() else None
    return lines, st


def alive_world(**kw):
    """The three loops exist, each with a state_change_seq."""
    agents = {n: {"state_change_seq": 7, "agent_status": "idle"} for n in OLD_LOOPS}
    agents.update(kw.pop("extra_agents", {}))
    return World(agents=agents, **kw)


def stale_state(names, seq=7, hours=3):
    since = T_UP - hours * 3600
    return {n: {"seq": seq, "since": since} for n in names}


def on(slots):
    return {"mode": "on", "slots": slots, "since": "2026-11-27", "host": "mini", "version": 1}


MODES = {
    "absent": {"mode": "off", "slots": None, "since": None, "host": "mini", "version": 1},
    "off": {"mode": "off", "slots": None, "since": None, "host": "mini", "version": 1},
    "shadow": {"mode": "shadow", "slots": None, "since": None, "host": "mini", "version": 1},
    "on 0": on(0),
    "on 1": on(1),
    "on 2": on(2),
}


# ------------------------------------------------------------ the plan's tests --

@pytest.mark.parametrize("mode", list(MODES))
def test_second_loop_starts_only_when_on_with_two_slots(tmp_path, monkeypatch, capsys, mode):
    """Plan step 7: absent, off, shadow, on 0 and on 1 start nothing new;
    on 2 starts `factory-2` once, with the exact prompt."""
    w = World(parallel=MODES[mode])
    lines, _ = run_up(UP_PATH, tmp_path, w, monkeypatch, capsys)
    started = [c[2] for c in w.acts() if c[:2] == ["agent", "start"]]
    prompts = [c[2:] for c in w.acts() if c[:2] == ["agent", "prompt"]]
    if mode == "on 2":
        assert started == list(OLD_LOOPS) + ["factory-2"]
        assert [c[-5:] for c in w.acts() if c[:3] == ["agent", "start", "factory-2"]] == [
            ["--", "--name", "Factory - Dispatch 2", "--effort", "low"]]
        assert prompts[-1] == ["factory-2", EXTRA_PROMPT]
        assert [p for p in prompts if p[0] == "factory-2"] == [["factory-2", EXTRA_PROMPT]]
        assert ["workspace", "create", "--label", "factory-2"] == \
            [c for c in w.acts() if c[:2] == ["workspace", "create"]][-1][:4]
        assert f"factory-2: sent {EXTRA_PROMPT!r}" in lines
    else:
        assert started == list(OLD_LOOPS)
        assert all(p[0] != "factory-2" for p in prompts)
        assert not any("factory-2" in c for c in w.herdr_calls() if c[:2] != ["agent", "get"])
        assert not any(ln.startswith("factory-2") for ln in lines)


def test_second_loop_is_never_started_twice(tmp_path, monkeypatch, capsys):
    """The agent exists: no `agent start` and no workspace in two runs in a
    row; the second run only records it as alive or unchanged."""
    w = alive_world(parallel=MODES["on 2"],
                    extra_agents={"factory-2": {"state_change_seq": 3, "agent_status": "working"}})
    lines1, st1 = run_up(UP_PATH, tmp_path, w, monkeypatch, capsys)
    lines2, _ = run_up(UP_PATH, tmp_path, w, monkeypatch, capsys,
                       state=json.loads(st1), tag="new2")
    assert w.acts() == []
    assert "factory-2: alive (working)" in lines1
    assert any(ln.startswith("factory-2: working, unchanged") for ln in lines2)


def test_second_loop_is_re_prompted_when_on_and_its_loop_is_lost(tmp_path, monkeypatch, capsys):
    """With the mode on and 2 slots, factory-2 is kept alive like the other
    loops: idle and unchanged for over 2 h gets the exact prompt again."""
    w = alive_world(parallel=MODES["on 2"],
                    extra_agents={"factory-2": {"state_change_seq": 7, "agent_status": "idle"}})
    lines, st = run_up(UP_PATH, tmp_path, w, monkeypatch, capsys,
                       state=stale_state(OLD_LOOPS + ("factory-2",)))
    assert ["agent", "prompt", "factory-2", EXTRA_PROMPT] in w.acts()
    assert "factory-2" in json.loads(st)


@pytest.mark.parametrize("mode", ["absent", "off", "shadow", "on 0", "on 1"])
def test_second_loop_is_left_alone_when_the_mode_is_off(tmp_path, monkeypatch, capsys, mode):
    """Present and idle for over 2 h, with the mode not on with 2 slots: no
    start, no re-prompt, one log line, and no state kept for it (so a later
    switch to on starts its idle clock afresh)."""
    w = alive_world(parallel=MODES[mode],
                    extra_agents={"factory-2": {"state_change_seq": 7, "agent_status": "idle"}})
    state = stale_state(("factory-2",))
    lines, st = run_up(UP_PATH, tmp_path, w, monkeypatch, capsys, state=state)
    assert not any("factory-2" in c for c in w.acts())
    word = MODES[mode]["mode"] if MODES[mode]["mode"] != "on" else f"on --slots {MODES[mode]['slots']}"
    assert [ln for ln in lines if ln.startswith("factory-2")] == [f"factory-2: parallel is {word}; left alone"]
    assert "factory-2" not in json.loads(st)


@pytest.mark.parametrize("rc", [1, 2, 6])
def test_a_failed_exit_is_off_even_with_valid_on_json(tmp_path, monkeypatch, capsys, rc):
    """Spec 5.6: an exit other than 0 counts as off, whatever stdout says
    (review par-s7-1, minor 2: kills U01, the exit checked only when stdout
    is not JSON, and U29, exit 1 accepted)."""
    mod = _load(UP_PATH)
    w = World(parallel=("rc", rc, json.dumps(on(2)) + "\n"))
    monkeypatch.setattr(mod, "subprocess", w.ns())
    assert mod.parallel_slots() == ("off", 0)
    w2 = World(parallel=("rc", rc, json.dumps(on(2)) + "\n"))
    lines, _ = run_up(UP_PATH, tmp_path, w2, monkeypatch, capsys, dry=True)
    assert [ln for ln in lines if ln.startswith("factory-2")] == \
        [f"factory-2: parallel is unreadable (exit {rc}), read as off; not started"]
    assert not any("factory-2" in c for c in w2.acts())


@pytest.mark.parametrize("answer, why", [
    (("rc", 6, "factory: INTERNAL ERROR\n"), "exit 6"),
    (("rc", 2, "usage: ...\n"), "exit 2"),
    (("rc", 0, "not json\n"), "bad JSON"),
    (("rc", 0, "[1, 2]\n"), "bad JSON"),
    (("rc", 0, json.dumps({"mode": "on"}) + "\n"), "bad JSON"),
    (("rc", 0, json.dumps({"mode": "on", "slots": "2"}) + "\n"), "bad JSON"),
    (("rc", 0, json.dumps({"mode": "on", "slots": True}) + "\n"), "bad JSON"),
    (("rc", 0, json.dumps({"mode": "on", "slots": -2}) + "\n"), "bad JSON"),
    (("rc", 0, json.dumps({"mode": "bogus", "slots": 2}) + "\n"), "bad JSON"),
    ("timeout", "timeout"),
    ("oserror", "no such file"),
])
def test_a_failed_parallel_read_means_no_second_loop(tmp_path, monkeypatch, capsys, answer, why):
    """Exit 6, a usage error (an older helper), bad JSON, a timeout: read
    as ("off", 0). The read has the 20 s timeout. A real run says nothing
    new when factory-2 does not exist; a dry run names the reason."""
    mod = _load(UP_PATH)
    w = World(parallel=answer)
    monkeypatch.setattr(mod, "subprocess", w.ns())
    assert mod.parallel_slots() == ("off", 0)
    assert w.timeouts == [20]
    lines, _ = run_up(UP_PATH, tmp_path, World(parallel=answer), monkeypatch, capsys)
    assert not any(ln.startswith("factory-2") for ln in lines)
    w2 = alive_world(parallel=answer,
                     extra_agents={"factory-2": {"state_change_seq": 7, "agent_status": "idle"}})
    lines, _ = run_up(UP_PATH, tmp_path, w2, monkeypatch, capsys, dry=True,
                      state=stale_state(("factory-2",)), tag="dry")
    f2 = [ln for ln in lines if ln.startswith("factory-2")]
    assert len(f2) == 1 and f2[0].startswith("factory-2: parallel is unreadable (") and why in f2[0]
    assert f2[0].endswith("), read as off; left alone")
    assert not any("factory-2" in c for c in w2.acts())


def test_two_watchdog_runs_do_not_overlap(tmp_path, monkeypatch, capsys):
    """The `.up.lock` folder: a run that finds a fresh one returns at once,
    with no herdr call and no parallel read; the lock stays for its owner."""
    mod = _load(UP_PATH)
    w = World(parallel=MODES["on 2"])
    monkeypatch.setattr(mod, "STATE", tmp_path / "up-state.json")
    monkeypatch.setattr(mod, "LOCK", tmp_path / ".up.lock")
    monkeypatch.setattr(mod, "subprocess", w.ns())
    mod.LOCK.mkdir()
    mod.main()
    assert w.calls == [] and mod.LOCK.is_dir() and not mod.STATE.exists()
    assert capsys.readouterr().out == ""


def test_the_parallel_read_comes_after_herdr_is_reachable(tmp_path, monkeypatch, capsys):
    """herdr down: today's one line and nothing else, no parallel read. The
    one other call is the answers step (2026-11-30), which needs no herdr."""
    w = World(down=True, parallel=MODES["on 2"])
    lines, st = run_up(UP_PATH, tmp_path, w, monkeypatch, capsys)
    assert lines == ["herdr server not reachable; nothing to do until it runs"]
    assert [c[1:] for c in w.calls if c[0] != "herdr"] == [["chat-pending"]] and st is None


def test_parallel_read_runs_the_sibling_helper_file_itself(tmp_path, monkeypatch):
    mod = _load(UP_PATH)
    w = World(parallel=MODES["on 2"])
    monkeypatch.setattr(mod, "subprocess", w.ns())
    assert mod.parallel_slots() == ("on", 2)
    assert w.calls == [[UP_HELPER, "parallel"]]


@pytest.mark.parametrize("text, want", [
    (None, ("off", 0)),
    ("off\n", ("off", 0)),
    ("shadow\n", ("shadow", 0)),
    ("on 0 {d}\n", ("on", 0)),
    ("on 1 {d}\n", ("on", 1)),
    ("on 2 {d}\n", ("on", 2)),
    ("on 2 notadate\n", ("off", 0)),
    ("garbage\n", ("off", 0)),
])
def test_parallel_read_through_the_real_helper(tmp_path, monkeypatch, text, want):
    """The watchdog never parses the mode file itself: it asks the helper
    beside it. Run for real with HOME in a tmp folder, so the helper reads
    that folder's `parallel.mode` (and nothing under the live home)."""
    if not (UP_PATH.resolve().parent / "factory").exists():
        pytest.skip("no helper beside the watchdog")
    # Close-out round: a real helper process, so the sandbox fake bin goes
    # first on PATH and is checked before the run (sandbox_guard).
    fake = sandbox_guard.make_fake_bin(tmp_path / "fakebin")
    monkeypatch.setenv("PATH", f"{fake}{os.pathsep}{os.environ.get('PATH', '')}")
    monkeypatch.setenv(sandbox_guard.ENV, str(fake))
    assert sandbox_guard.problems() == []
    home = tmp_path / "home"
    fac = home / ".claude" / "factory"
    fac.mkdir(parents=True)
    if text is not None:
        (fac / "parallel.mode").write_text(text.format(d=dt.date.today().isoformat()))
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("PYTHONDONTWRITEBYTECODE", "1")
    mod = _load(UP_PATH)
    assert mod.parallel_slots() == want
    assert sorted(p.name for p in fac.iterdir()) == ([] if text is None else ["parallel.mode"])


# ------------------------------------------------ dry run: the decision shown --

@pytest.mark.parametrize("mode, line", [
    ("absent", "factory-2: parallel is off; not started"),
    ("shadow", "factory-2: parallel is shadow; not started"),
    ("on 1", "factory-2: parallel is on --slots 1; not started"),
    ("on 2", "factory-2: parallel is on --slots 2; kept alive as a fourth loop"),
])
def test_dry_run_shows_the_decision(tmp_path, monkeypatch, capsys, mode, line):
    w = World(parallel=MODES[mode])
    lines, st = run_up(UP_PATH, tmp_path, w, monkeypatch, capsys, dry=True)
    f2 = [ln for ln in lines if ln.startswith("factory-2")]
    assert f2[0] == line
    if mode == "on 2":
        assert f2[1:] == ["factory-2: no agent", "factory-2: would create workspace factory-2"]
    else:
        assert f2 == [line]
    assert w.acts() == [] and st is None


# ---------------------------------- the mode-off differential (old watchdog) --

def _worlds():
    """Situations of the three old loops, each with and without a
    factory-2 agent: none exist; all alive; all lost (idle > 2 h, re-prompt);
    one blocked, one busy, one lost; workspaces with a shell pane; and an
    agent gone while up-state.json still has its entry, which check() drops
    when it starts the loop again (review par-s7-1, minor 2: kills U30)."""
    f2 = {"factory-2": {"state_change_seq": 7, "agent_status": "idle"}}
    ws = [{"workspace_id": f"w-{n}", "label": n,
           "panes": [{"pane_id": f"p-{n}", "agent": None, "agent_status": None}]} for n in OLD_LOOPS]
    mixed = {"factory": {"state_change_seq": 7, "agent_status": "blocked"},
             "merge": {"state_change_seq": 7, "agent_status": "working"},
             "review": {"state_change_seq": 7, "agent_status": "done"}}
    out = []
    for extra in (False, True):
        e = f2 if extra else {}
        sfx = "+f2" if extra else ""
        out += [
            ("none" + sfx, dict(agents=dict(e)), None),
            ("alive" + sfx, dict(agents={**{n: {"state_change_seq": 9, "agent_status": "idle"}
                                            for n in OLD_LOOPS}, **e}), stale_state(OLD_LOOPS)),
            ("lost" + sfx, dict(agents={**{n: {"state_change_seq": 7, "agent_status": "idle"}
                                           for n in OLD_LOOPS}, **e}),
             stale_state(OLD_LOOPS + (("factory-2",) if extra else ()))),
            ("mixed" + sfx, dict(agents={**mixed, **e}), stale_state(OLD_LOOPS)),
            ("panes" + sfx, dict(agents=dict(e), workspaces=ws), None),
            ("gc-lines" + sfx, dict(agents=dict(e), gc_out="closed GOO-1\nfreed 2 venvs\n"), None),
            ("orphan-state" + sfx, dict(agents={"merge": {"state_change_seq": 7, "agent_status": "idle"}, **e}),
             stale_state(OLD_LOOPS + (("factory-2",) if extra else ()))),
        ]
    return out


WORLDS = _worlds()


@pytest.mark.parametrize("mode", ["absent", "off", "garbled"])
@pytest.mark.parametrize("dry", [False, True], ids=["real", "dry"])
@pytest.mark.parametrize("name, wkw, state", WORLDS, ids=[w[0] for w in WORLDS])
def test_mode_off_watchdog_is_todays(tmp_path, monkeypatch, capsys, mode, dry, name, wkw, state):
    """Goal 3 for the watchdog: with the mode absent, off or unreadable, the
    new factory-up makes the same herdr calls that change something (create,
    start, prompt), the same gc call, the same state file and, on a real run
    with no factory-2 agent, byte-equal log lines as factory-up.pre-parallel.
    Its only new calls are three reads: `factory parallel`, `herdr agent get
    factory-2` and `factory chat-pending` (2026-11-30; nothing waits here),
    and `factory-job-session close-finished` (2026-12-01: the sessions of
    finished jobs; `--dry-run` in a dry run; nothing is recorded here, so it
    is silent), then `factory-job-session label` (2026-12-11: the sessions'
    sidebar tokens, display only; `--dry-run` in a dry run; also silent),
    then `factory-job-session status --strays` (2026-12-11: what drifted
    in herdr; read-only, the same in a dry run; silent when nothing did).
    Its only new lines start with `factory-2:`: one decision line
    in a dry run, and one `left alone` line when a factory-2 agent exists.
    Both modules run on one fixed clock (run_up), so the state files are
    compared exactly (final minors round: rounding two wall-clock reads
    failed across a .5 s boundary)."""
    answer = MODES["off"] if mode != "garbled" else ("rc", 0, "garbage\n")
    w0, w1 = World(parallel=answer, **wkw), World(parallel=answer, **wkw)
    l0, s0 = run_up(UP0_PATH, tmp_path, w0, monkeypatch, capsys, dry=dry, state=state, tag="old")
    l1, s1 = run_up(UP_PATH, tmp_path, w1, monkeypatch, capsys, dry=dry, state=state, tag="new")
    norm = lambda s: None if s is None else json.loads(s)
    has_f2 = "factory-2" in wkw.get("agents", {})
    s0n = norm(s0)
    if s0n is not None and not dry:
        s0n.pop("factory-2", None)   # the old watchdog never wrote it; a leftover is dropped
    assert norm(s1) == s0n
    # Keep the title and effort changes scoped to new Claude launches.
    # Compare all original arguments, including loop identity and prompt.
    titles = {"factory": "Factory - Dispatch 1", "review": "Factory - Review", "merge": "Factory - Merge"}

    def named(c):
        if c[:2] != ["agent", "start"]:
            return c
        effort = ["--effort", "low"] if c[2] == "factory" else []
        return c + ["--", "--name", titles[c[2]], *effort]

    assert w1.acts() == [named(c) for c in w0.acts()]
    helper = UP_HELPER
    # GOO-911: the same helper calls, now without the watchdog's python.
    old_calls = [c[1:] if c[:2] == [sys.executable, helper] else c for c in w0.calls]
    old_calls = [["herdr", *named(c[1:])] if c[0] == "herdr" else c for c in old_calls]
    new = [c for c in w1.calls if c not in old_calls]
    assert [c for c in old_calls if c not in w1.calls] == []
    assert sorted(map(tuple, new)) == sorted(
        [("herdr", "agent", "get", "factory-2"), (helper, "parallel"),
         # 2026-11-30: the owner's answers from chat (nothing waits here)
         (helper, "chat-pending"),
         # 2026-12-01: the sessions of finished jobs (none recorded here)
         (sys.executable, helper + "-job-session", "close-finished") + (("--dry-run",) if dry else ()),
         # 2026-12-11: the job sessions' sidebar tokens (display only)
         (sys.executable, helper + "-job-session", "label") + (("--dry-run",) if dry else ()),
         # 2026-12-11: what drifted in herdr (read-only, so no --dry-run)
         (sys.executable, helper + "-job-session", "status", "--strays")])
    assert [c for c in w1.calls if c not in new] == old_calls
    old_lines = [ln for ln in l1 if not ln.startswith("factory-2:")]
    assert old_lines == l0
    f2 = [ln for ln in l1 if ln.startswith("factory-2:")]
    if not dry and not has_f2:
        assert l1 == l0
    else:
        assert len(f2) == 1
        assert f2[0].endswith("; left alone" if has_f2 else "; not started")
        # the new line sits just before the gc lines, after the three loops
        assert l1.index(f2[0]) == len([ln for ln in l0 if not ln.startswith("gc:")])


def test_reference_watchdog_is_the_one_before_this_layer():
    import hashlib
    assert hashlib.md5(UP0_PATH.read_bytes()).hexdigest() == "65599ce465fb3b4756d89a94d434466d"


def test_watchdog_parses_with_python_3_9_grammar():
    import ast
    ast.parse(UP_PATH.read_text(), feature_version=(3, 9))
    ast.parse(Path(__file__).read_text(), feature_version=(3, 9))


def test_watchdog_still_kills_nothing():
    """No signal, kill or terminate call in the watchdog (up:6-7), and no
    herdr close of its own. Its children with a timeout are its own
    `factory parallel`, `factory chat-pending`, `factory answers` and
    `factory-job-session close-finished` runs; a timeout ends that child,
    which for `answers` may be mid-post (a rerun posts nothing twice).
    2026-12-01, the one exception: `factory-job-session close-finished`
    closes the workspaces of finished jobs' sessions; its own rules are in
    test_job_session.py."""
    src = UP_PATH.read_text()
    code = re.sub(r'"""[\s\S]*?"""', "", src)
    for word in ("os.kill", "killpg", ".kill(", ".terminate(", "signal", "pkill", "killall",
                 '"agent", "stop"', '"agent", "kill"', '"pane", "close"', '"workspace", "close"'):
        assert word not in code, word


# ===== 2026-11-30 (the owner's decision): the watchdog posts the owner's
# answers from chat that wait, so posting does not depend on a loop.

def _pending(*ids):
    return (0, json.dumps({"pending": [{"id": i, "linear": "GOO-1", "phase": "escalated",
                                        "here": True, "records": 1} for i in ids]}) + "\n")


def _answers_out(new=0, rejected=(), rc=0, accepted=None):
    chat = {"new": new, "accepted": new if accepted is None else accepted, "label_removed": bool(new),
            "rejected": [{"file": "x.jsonl", "line": n + 1, "why": w} for n, w in enumerate(rejected)]}
    return (rc, json.dumps({"answers": [], "file": None, "chat": chat}) + "\n")


def _answer_calls(w):
    return [c[1:] for c in w.calls if c[0] == UP_HELPER and c[1] in ("chat-pending", "answers")]


def test_watchdog_posts_nothing_when_nothing_waits(tmp_path, monkeypatch, capsys):
    w = alive_world()
    lines, _ = run_up(UP_PATH, tmp_path, w, monkeypatch, capsys)
    assert _answer_calls(w) == [["chat-pending"]]
    assert not [ln for ln in lines if ln.startswith("answers:")]


def test_watchdog_retries_only_label_cleanup(tmp_path, monkeypatch, capsys):
    pending = (0, json.dumps({"pending": [{"id": "j", "cleanup": True}]}))
    w = alive_world(chat_pending=pending, answers={"j": [(5, ""), (0, '{"removed": true}')]})
    run_up(UP_PATH, tmp_path, w, monkeypatch, capsys)
    assert _answer_calls(w) == [["chat-pending"]] + [["answers", "j", "--cleanup"]] * 2


def test_watchdog_posts_each_waiting_job_and_logs_what_it_posted(tmp_path, monkeypatch, capsys):
    w = alive_world(chat_pending=_pending("j1", "j2"),
                    answers={"j1": [_answers_out(new=2)], "j2": [_answers_out(rc=1)]})
    lines, _ = run_up(UP_PATH, tmp_path, w, monkeypatch, capsys)
    assert _answer_calls(w) == [["chat-pending"], ["answers", "j1"], ["answers", "j2"]]
    assert [ln for ln in lines if ln.startswith("answers:")] == ["answers: j1: posted 2 to Linear"]
    # the answers step runs after gc, each with its own timeout
    helper_calls = [c[1] for c in w.calls if c[0] == UP_HELPER]
    assert helper_calls.index("chat-pending") > helper_calls.index("gc")


def test_watchdog_logs_a_rejection_once_until_its_reasons_change(tmp_path, monkeypatch, capsys):
    why = "a process the host does not start sessions through ('herdr') between the session"
    older = "the answer is to an older question"
    # Second review of 2026-11-30: a new record rejected for a reason
    # already logged is logged too (run 3).
    runs = [[why], [why], [why, why], [why, older], []]
    seen = []
    for n, rej in enumerate(runs):
        w = alive_world(chat_pending=_pending("j1"), answers={"j1": [_answers_out(rejected=rej, rc=1)]})
        lines, _ = run_up(UP_PATH, tmp_path, w, monkeypatch, capsys)
        seen.append([ln for ln in lines if ln.startswith("answers:")])
    assert seen[0] == [f"answers: j1: rejected 1: {why}"]
    assert seen[1] == []
    assert seen[2] == [f"answers: j1: rejected 2: {why}"]
    assert seen[3] == [f"answers: j1: rejected 2: {why}; {older}"]
    assert seen[4] == []
    # kept beside the state file, in the test's own folder
    assert json.loads((tmp_path / "new" / "up-answers.json").read_text()) == {}


def test_watchdog_runs_answers_again_once_on_exit_5(tmp_path, monkeypatch, capsys):
    """The helper posts before the write that exits 5, so the rerun finds
    the record posted: new 0, accepted 1 (second review of 2026-11-30)."""
    w = alive_world(chat_pending=_pending("j1"),
                    answers={"j1": [(5, "", "concurrent write"), _answers_out(accepted=1)]})
    lines, _ = run_up(UP_PATH, tmp_path, w, monkeypatch, capsys)
    assert _answer_calls(w) == [["chat-pending"], ["answers", "j1"], ["answers", "j1"]]
    assert [ln for ln in lines if ln.startswith("answers:")] == [
        "answers: j1: exit 5, then on the rerun 1 accepted, 0 new (posted by the first try "
        "or an earlier run)"]
    w = alive_world(chat_pending=_pending("j1"),
                    answers={"j1": [(5, "", "concurrent write"), _answers_out(new=1)]})
    lines, _ = run_up(UP_PATH, tmp_path, w, monkeypatch, capsys)
    assert "answers: j1: posted 1 to Linear" in lines
    w = alive_world(chat_pending=_pending("j1"),
                    answers={"j1": [(5, "", "concurrent write"), (5, "", "concurrent write")]})
    lines, _ = run_up(UP_PATH, tmp_path, w, monkeypatch, capsys)
    assert _answer_calls(w) == [["chat-pending"], ["answers", "j1"], ["answers", "j1"]]
    assert "answers: j1: exit 5: concurrent write" in lines


@pytest.mark.parametrize("pending,answers,want", [
    ((4, ""), {}, "answers: chat-pending exit 4: "),
    ("timeout", {}, "answers: chat-pending failed: timed out after 60 s"),
    ((0, "not json"), {}, "answers: chat-pending printed no job list"),
    (_pending("j1"), {"j1": [(4, "", "factory: Linear failing\n")]},
     "answers: j1: exit 4: factory: Linear failing"),
    (_pending("j1"), {"j1": ["timeout"]}, "answers: j1: failed: timed out after 300 s"),
])
def test_watchdog_logs_answer_failures_and_goes_on(tmp_path, monkeypatch, capsys, pending,
                                                   answers, want):
    w = alive_world(chat_pending=pending, answers=answers)
    lines, st = run_up(UP_PATH, tmp_path, w, monkeypatch, capsys)
    assert any(ln.startswith(want) for ln in lines), lines
    assert st is not None  # the loops' state was still written
    # each helper run has its own timeout: 60 s to list, 300 s per job
    got = [(c[1], t) for c, t in zip(w.calls, w.timeouts)
           if c[0] == UP_HELPER and c[1] in ("chat-pending", "answers")]
    assert got == [("chat-pending", 60)] + [("answers", 300)] * len(answers.get("j1", []))


def test_watchdog_dry_run_names_the_jobs_and_posts_nothing(tmp_path, monkeypatch, capsys):
    w = alive_world(chat_pending=_pending("j1", "j2"))
    lines, _ = run_up(UP_PATH, tmp_path, w, monkeypatch, capsys, dry=True)
    assert _answer_calls(w) == [["chat-pending"]]
    assert "answers: would post for j1, j2" in lines


def test_watchdog_posts_while_herdr_is_down(tmp_path, monkeypatch, capsys):
    """Second review of 2026-11-30: posting needs no herdr (answers from the
    desktop app or the phone), so it runs when herdr is down too."""
    w = World(down=True, chat_pending=_pending("j1"), answers={"j1": [_answers_out(new=1)]})
    lines, st = run_up(UP_PATH, tmp_path, w, monkeypatch, capsys)
    assert _answer_calls(w) == [["chat-pending"], ["answers", "j1"]]
    assert lines == ["herdr server not reachable; nothing to do until it runs",
                     "answers: j1: posted 1 to Linear"]
    assert st is None


def test_watchdog_posts_when_a_step_before_fails(tmp_path, monkeypatch, capsys):
    """An exception in gc (or a loop check) still ends with the answers
    step and the lock removed; the exception itself still ends the run."""
    mod = _load(UP_PATH)
    w = alive_world(chat_pending=_pending("j1"), answers={"j1": [_answers_out(new=1)]})
    monkeypatch.setattr(mod, "STATE", tmp_path / "up-state.json")
    monkeypatch.setattr(mod, "LOCK", tmp_path / ".up.lock")
    monkeypatch.setattr(mod, "DRY", False)
    monkeypatch.setattr(mod, "subprocess", w.ns())

    def boom():
        raise RuntimeError("gc broke")
    monkeypatch.setattr(mod, "gc", boom)
    with pytest.raises(RuntimeError, match="gc broke"):
        mod.main()
    assert _answer_calls(w) == [["chat-pending"], ["answers", "j1"]]
    assert "answers: j1: posted 1 to Linear" in capsys.readouterr().out
    assert not mod.LOCK.exists()


@pytest.mark.parametrize("where", ["gc", "post_answers"])
def test_watchdog_stops_on_ctrl_c_and_frees_the_lock(tmp_path, monkeypatch, capsys, where):
    """Third review of 2026-11-30: Ctrl-C (or an exit) in a step before the
    answers step posts nothing; in the answers step itself it still frees
    the lock."""
    mod = _load(UP_PATH)
    w = alive_world(chat_pending=_pending("j1"), answers={"j1": [_answers_out(new=1)]})
    monkeypatch.setattr(mod, "STATE", tmp_path / "up-state.json")
    monkeypatch.setattr(mod, "LOCK", tmp_path / ".up.lock")
    monkeypatch.setattr(mod, "DRY", False)
    monkeypatch.setattr(mod, "subprocess", w.ns())

    def stop():
        raise KeyboardInterrupt
    monkeypatch.setattr(mod, where, stop)
    with pytest.raises(KeyboardInterrupt):
        mod.main()
    assert _answer_calls(w) == []
    assert not mod.LOCK.exists()


def test_watchdog_logs_a_failing_answers_step_and_ends_the_run(tmp_path, monkeypatch, capsys):
    mod = _load(UP_PATH)
    w = alive_world()
    monkeypatch.setattr(mod, "STATE", tmp_path / "up-state.json")
    monkeypatch.setattr(mod, "LOCK", tmp_path / ".up.lock")
    monkeypatch.setattr(mod, "subprocess", w.ns())

    def boom():
        raise ValueError("bad")
    monkeypatch.setattr(mod, "post_answers", boom)
    mod.main()
    assert capsys.readouterr().out.splitlines()[-1].endswith("answers: failed: ValueError: bad")
    assert not mod.LOCK.exists() and mod.STATE.exists()


def test_watchdog_forgets_rejections_when_nothing_waits(tmp_path, monkeypatch, capsys):
    """Second review of 2026-11-30: chat-pending exit 1 clears the kept
    reasons, so a job that waits again later is logged again."""
    why = "the answer is to an older question"
    for pending, ans, want in [
            (_pending("j1"), [_answers_out(rejected=[why], rc=1)], [f"answers: j1: rejected 1: {why}"]),
            ((1, ""), [], []),
            (_pending("j1"), [_answers_out(rejected=[why], rc=1)], [f"answers: j1: rejected 1: {why}"])]:
        w = alive_world(chat_pending=pending, answers={"j1": ans})
        lines, _ = run_up(UP_PATH, tmp_path, w, monkeypatch, capsys)
        assert [ln for ln in lines if ln.startswith("answers:")] == want
    assert (tmp_path / "new" / "up-answers.json").exists()
    w = alive_world()
    run_up(UP_PATH, tmp_path, w, monkeypatch, capsys, dry=True)
    assert (tmp_path / "new" / "up-answers.json").exists()   # a dry run keeps it
    run_up(UP_PATH, tmp_path, alive_world(), monkeypatch, capsys)
    assert not (tmp_path / "new" / "up-answers.json").exists()


def test_watchdog_keeps_a_jobs_rejections_over_a_failed_run(tmp_path, monkeypatch, capsys):
    """Second review of 2026-11-30: a job whose `answers` run fails keeps
    its logged reasons, so the next good run does not log them again."""
    why = "the answer is to an older question"
    for ans, want in [
            (_answers_out(rejected=[why], rc=1), [f"answers: j1: rejected 1: {why}"]),
            ((4, "", "factory: Linear failing\n"), ["answers: j1: exit 4: factory: Linear failing"]),
            (_answers_out(rejected=[why], rc=1), [])]:
        w = alive_world(chat_pending=_pending("j1"), answers={"j1": [ans]})
        lines, _ = run_up(UP_PATH, tmp_path, w, monkeypatch, capsys)
        assert [ln for ln in lines if ln.startswith("answers:")] == want


# ===== GOO-911: the helper refuses (its files are not what factory-sync
# installed). Its exit 1 then is no answer: each read logs the refusal.
REFUSAL = ("factory: refused: the helper's own files are not what factory-sync installed: "
           "~/.claude/factory/bin/helper/chat.py (changed). Fix: from the owner's terminal, run "
           "`/usr/bin/python3 -I <plugin folder>/scripts/factory-sync --force "
           ".claude/factory/bin/helper/chat.py`. --read-only commands and doctor still run.")


def test_a_refused_chat_pending_is_logged_and_keeps_the_rejections(tmp_path, monkeypatch, capsys):
    """chat-pending exit 1 is "none pending" only without the refusal: a
    refused one is logged, and up-answers.json (the logged rejections)
    stays, so they are not logged again once the helper answers."""
    why = "the answer is to an older question"
    w = alive_world(chat_pending=_pending("j1"), answers={"j1": [_answers_out(rejected=[why], rc=1)]})
    lines, _ = run_up(UP_PATH, tmp_path, w, monkeypatch, capsys)
    assert f"answers: j1: rejected 1: {why}" in lines
    kept = (tmp_path / "new" / "up-answers.json").read_text()
    w = alive_world(chat_pending=(1, "", REFUSAL + "\n"))
    lines, _ = run_up(UP_PATH, tmp_path, w, monkeypatch, capsys)
    assert [ln for ln in lines if ln.startswith("answers:")] == [f"answers: chat-pending {REFUSAL}"]
    assert (tmp_path / "new" / "up-answers.json").read_text() == kept
    w = alive_world(chat_pending=_pending("j1"), answers={"j1": [_answers_out(rejected=[why], rc=1)]})
    lines, _ = run_up(UP_PATH, tmp_path, w, monkeypatch, capsys)
    assert not [ln for ln in lines if ln.startswith("answers:")]


def test_a_refused_answers_run_is_logged_and_keeps_the_jobs_rejections(tmp_path, monkeypatch, capsys):
    why = "the answer is to an older question"
    for ans, want in [
            (_answers_out(rejected=[why], rc=1), [f"answers: j1: rejected 1: {why}"]),
            ((1, "", REFUSAL + "\n"), [f"answers: j1: {REFUSAL}"]),
            (_answers_out(rejected=[why], rc=1), [])]:
        w = alive_world(chat_pending=_pending("j1"), answers={"j1": [ans]})
        lines, _ = run_up(UP_PATH, tmp_path, w, monkeypatch, capsys)
        assert [ln for ln in lines if ln.startswith("answers:")] == want


def test_a_refused_parallel_read_is_off_and_logged(tmp_path, monkeypatch, capsys):
    mod = _load(UP_PATH)
    w = World(parallel=("rc", 1, "", REFUSAL + "\n"))
    monkeypatch.setattr(mod, "subprocess", w.ns())
    capsys.readouterr()
    assert mod.parallel_slots() == ("off", 0)
    assert [ln.split(" ", 1)[1] for ln in capsys.readouterr().out.splitlines()] == [f"parallel: {REFUSAL}"]
    w = World(parallel=("rc", 1, "", "factory: something else\n"))
    monkeypatch.setattr(mod, "subprocess", w.ns())
    assert mod.parallel_slots() == ("off", 0) and capsys.readouterr().out == ""


def test_a_helper_without_its_exec_bit_is_one_gc_line(tmp_path, monkeypatch, capsys):
    """GOO-911: the watchdog runs the helper's file itself; at 0644 that is
    a PermissionError, logged as one line, and the run goes on."""
    w = alive_world(gc_out="no exec bit", chat_pending=_pending("j1"), answers={"j1": [_answers_out(new=1)]})
    lines, st = run_up(UP_PATH, tmp_path, w, monkeypatch, capsys)
    assert [ln for ln in lines if ln.startswith("gc:")] == [
        f"gc: cannot run {UP_HELPER}: PermissionError: Permission denied"]
    assert "answers: j1: posted 1 to Linear" in lines and st is not None


# ===== 2026-12-01 (the owner's decision): one session per job. The watchdog
# closes the sessions of finished jobs through `factory-job-session
# close-finished`, after gc; the script's own rules are in test_job_session.py.

def _session_calls(w):
    return [c[2:] for c in w.calls if c[0] == sys.executable and c[1].endswith("/factory-job-session")]


def test_watchdog_closes_finished_job_sessions_after_gc(tmp_path, monkeypatch, capsys):
    w = alive_world(job_sessions=(0, "closed fjob-a-1234 (job 2026-12-01-a, merged)\n"))
    lines, _ = run_up(UP_PATH, tmp_path, w, monkeypatch, capsys)
    assert _session_calls(w) == [["close-finished"], ["label"], ["status", "--strays"]]
    assert "job-sessions: closed fjob-a-1234 (job 2026-12-01-a, merged)" in lines
    ran = [c[1] if c[0] == UP_HELPER else c[2] for c in w.calls if c[0] in (UP_HELPER, sys.executable)]
    assert ran.index("gc") < ran.index("close-finished") < ran.index("chat-pending")
    script = [c[1] for c in w.calls if c[0] == sys.executable and c[2] == "close-finished"]
    assert script == [str(UP_PATH.resolve().parent / "factory-job-session")]
    # only close-finished waits for agents to leave; the side steps get less,
    # so the three steps stay well under the watchdog's 900 s stale-lock age
    assert [(c[2:], t) for c, t in zip(w.calls, w.timeouts) if c[0] == sys.executable
            and c[1].endswith("/factory-job-session")] == [
        (["close-finished"], 300), (["label"], 120), (["status", "--strays"], 120)]


def test_watchdog_dry_run_closes_no_job_session(tmp_path, monkeypatch, capsys):
    w = alive_world(job_sessions=(0, "would close fjob-a-1234 (job 2026-12-01-a, merged)\n"))
    lines, _ = run_up(UP_PATH, tmp_path, w, monkeypatch, capsys, dry=True)
    assert _session_calls(w) == [["close-finished", "--dry-run"], ["label", "--dry-run"],
                                 ["status", "--strays"]]
    assert "job-sessions: would close fjob-a-1234 (job 2026-12-01-a, merged)" in lines


def test_watchdog_labels_job_sessions_after_closing(tmp_path, monkeypatch, capsys):
    line = "not labelled fjob-a-1234 (job 2026-12-01-a): herdr workspace report-metadata failed"
    w = alive_world(session_out={"label": (0, line + "\n")})
    lines, _ = run_up(UP_PATH, tmp_path, w, monkeypatch, capsys)
    assert _session_calls(w) == [["close-finished"], ["label"], ["status", "--strays"]]
    assert f"job-sessions: {line}" in lines
    w = alive_world()
    run_up(UP_PATH, tmp_path, w, monkeypatch, capsys, dry=True, tag="dry")
    assert _session_calls(w) == [["close-finished", "--dry-run"], ["label", "--dry-run"],
                                 ["status", "--strays"]]


def test_watchdog_logs_strays(tmp_path, monkeypatch, capsys):
    w = alive_world(session_out={"status": (0, "duplicate label merge: w7, w8\n")})
    lines, _ = run_up(UP_PATH, tmp_path, w, monkeypatch, capsys)
    assert _session_calls(w) == [["close-finished"], ["label"], ["status", "--strays"]]
    assert "job-sessions: duplicate label merge: w7, w8" in lines
    w = alive_world()
    run_up(UP_PATH, tmp_path, w, monkeypatch, capsys, dry=True, tag="dry")
    assert _session_calls(w)[-1] == ["status", "--strays"]    # read-only: the same in a dry run


def test_watchdog_says_nothing_when_no_job_session_is_finished(tmp_path, monkeypatch, capsys):
    lines, _ = run_up(UP_PATH, tmp_path, alive_world(), monkeypatch, capsys)
    assert not [ln for ln in lines if ln.startswith("job-sessions:")]
    # GOO-1069: nothing printed and nothing kept writes no up-sessions.json
    # (the process differential compares the files a run adds).
    assert not list(tmp_path.rglob("up-sessions.json"))


@pytest.mark.parametrize("answer, want", [
    ((4, "herdr is not reachable; nothing closed\n"), "job-sessions: herdr is not reachable; nothing closed"),
    ((1, "", "Traceback\nValueError: bad\n"), "job-sessions: close-finished: exit 1: ValueError: bad"),
    ("timeout", "job-sessions: close-finished: timed out after 300 s"),
    ("oserror", "job-sessions: close-finished: failed: OSError"),
])
def test_watchdog_logs_a_failing_close_step_and_goes_on(tmp_path, monkeypatch, capsys, answer, want):
    w = alive_world(job_sessions=answer, chat_pending=_pending("j1"),
                    answers={"j1": [_answers_out(new=1)]})
    lines, st = run_up(UP_PATH, tmp_path, w, monkeypatch, capsys)
    assert want in lines
    assert "answers: j1: posted 1 to Linear" in lines and st is not None


@pytest.mark.parametrize("answer, want", [
    ((1, "", "Traceback\nValueError: bad\n"), "job-sessions: label: exit 1: ValueError: bad"),
    ("timeout", "job-sessions: label: timed out after 120 s"),
    ("oserror", "job-sessions: label: failed: OSError"),
])
def test_watchdog_names_a_failing_label_step_and_goes_on(tmp_path, monkeypatch, capsys, answer, want):
    w = alive_world(session_out={"label": answer}, chat_pending=_pending("j1"),
                    answers={"j1": [_answers_out(new=1)]})
    lines, st = run_up(UP_PATH, tmp_path, w, monkeypatch, capsys)
    assert [ln for ln in lines if ln.startswith("job-sessions:")] == [want]
    assert "answers: j1: posted 1 to Linear" in lines and st is not None


# ---------------------------------------------------------------------------
# Two workspaces with one loop's label (herdr organization, 2026-12-11).

def test_a_loop_starts_in_the_labelled_workspace_that_has_a_shell(tmp_path, monkeypatch, capsys):
    """Two workspaces are labelled `merge`; the first has no free shell
    pane. The loop starts in the second, no third workspace is made, and
    one line names the duplicates."""
    ws = [{"workspace_id": "w7", "label": "merge",
           "panes": [{"pane_id": "w7:p1", "agent": "claude", "agent_status": "idle"}]},
          {"workspace_id": "w8", "label": "merge",
           "panes": [{"pane_id": "w8:p1", "agent": None, "agent_status": None}]}]
    agents = {n: {"state_change_seq": 7, "agent_status": "idle"} for n in ("factory", "review")}
    w = World(agents=agents, workspaces=ws)
    lines, _ = run_up(UP_PATH, tmp_path, w, monkeypatch, capsys)
    assert not [c for c in w.acts() if c[:2] == ["workspace", "create"]]
    assert ["agent", "start", "merge", "--kind", "claude", "--pane", "w8:p1",
            "--timeout", "120000", "--", "--name", "Factory - Merge"] in w.acts()
    assert "merge: 2 workspaces are labelled merge (w7, w8); using w8" in lines


@pytest.mark.parametrize("free, pane, want", [
    ((False, False), "p-merge", "none has a free shell pane"),
    ((True, True), "w7:p1", "using w7"),
], ids=["both-busy", "first-free"])
def test_duplicate_labelled_workspaces_other_branches(tmp_path, monkeypatch, capsys, free, pane, want):
    """Both `merge` workspaces busy: one new workspace, as before. The first
    free: the loop starts there and the second is never read."""
    ws = [{"workspace_id": wid, "label": "merge",
           "panes": [{"pane_id": f"{wid}:p1", "agent": None if f else "claude",
                      "agent_status": None if f else "idle"}]}
          for wid, f in zip(("w7", "w8"), free)]
    agents = {n: {"state_change_seq": 7, "agent_status": "idle"} for n in ("factory", "review")}
    w = World(agents=agents, workspaces=ws)
    lines, _ = run_up(UP_PATH, tmp_path, w, monkeypatch, capsys)
    creates = [c for c in w.acts() if c[:2] == ["workspace", "create"]]
    assert len(creates) == (0 if free[0] else 1)
    assert ["agent", "start", "merge", "--kind", "claude", "--pane", pane,
            "--timeout", "120000", "--", "--name", "Factory - Merge"] in w.acts()
    assert f"merge: 2 workspaces are labelled merge (w7, w8); {want}" in lines
    if free[0]:
        assert [c for c in w.herdr_calls() if c[:2] == ["pane", "list"]] == [
            ["pane", "list", "--workspace", "w7"]]


def test_watchdog_closes_no_job_session_while_herdr_is_down(tmp_path, monkeypatch, capsys):
    w = World(down=True)
    run_up(UP_PATH, tmp_path, w, monkeypatch, capsys)
    assert _session_calls(w) == []


@pytest.mark.parametrize("res, want", [
    # GOO-884: gc ends its stdout with `NEXT: {...}`: with nothing to do the
    # watchdog stays quiet, as before that line.
    ((0, 'GC applied: 0 action(s)\nNEXT: {"next": "none"}\n', ""), []),
    ((0, 'GC applied: 1 action(s)\n- remove venv j\nNEXT: {"next": "continue"}\n', ""),
     ["gc: GC applied: 1 action(s)", "gc: - remove venv j"]),
    # A failed gc prints only its NEXT line on stdout: the reason on stderr is logged.
    ((4, 'NEXT: {"next": "stop_tick"}\n', "factory: Linear unreachable; refusing\n"),
     ["gc: factory: Linear unreachable; refusing"]),
])
def test_watchdog_never_logs_gc_next_line(monkeypatch, res, want):
    mod = _load(UP_PATH)
    lines = []
    monkeypatch.setattr(mod, "log", lines.append)
    monkeypatch.setattr(mod, "subprocess", types.SimpleNamespace(
        run=lambda argv, **k: subprocess.CompletedProcess(argv, *res)))
    mod.gc()
    assert lines == want


# GOO-1069: the watchdog's log (items 1, 2 and 5).
STRAY = "stray record fjob-a-1234 (job 2026-12-01-a): its workspace is gone"
LEFT = "left alone fjob-b-1234 (job 2026-12-01-b, escalated): the agent is at a dialog"


def test_goo1069_a_repeated_session_line_is_logged_once(tmp_path, monkeypatch, capsys):
    """A strays or `left alone` line the step printed in the previous run
    too is not logged again; one that goes away and comes back is. A dry
    run logs every line and keeps nothing."""
    def once(status, close="", dry=False, tag="new"):
        w = alive_world(job_sessions=(0, close), session_out={"status": (0, status)})
        lines, _ = run_up(UP_PATH, tmp_path, w, monkeypatch, capsys, dry=dry, tag=tag)
        return [ln for ln in lines if ln.startswith("job-sessions:")]
    assert once(STRAY + "\n", LEFT + "\n") == [f"job-sessions: {LEFT}", f"job-sessions: {STRAY}"]
    assert once(STRAY + "\n", LEFT + "\n") == []
    other = "duplicate label merge: w7, w8"
    assert once(STRAY + "\n" + other + "\n", LEFT + "\n") == [f"job-sessions: {other}"]
    assert once("", "") == []
    assert once(STRAY + "\n", LEFT + "\n") == [f"job-sessions: {LEFT}", f"job-sessions: {STRAY}"]
    kept = (tmp_path / "new" / "up-sessions.json").read_text()
    assert once(STRAY + "\n", dry=True, tag="new") == [f"job-sessions: {STRAY}"]
    assert (tmp_path / "new" / "up-sessions.json").read_text() == kept


def test_goo1069_a_failed_step_keeps_the_last_lines(tmp_path, monkeypatch, capsys):
    """A step that timed out printed nothing: the next run compares with the
    lines of the last run that did print."""
    def once(status):
        w = alive_world(session_out={"status": status})
        lines, _ = run_up(UP_PATH, tmp_path, w, monkeypatch, capsys)
        return [ln for ln in lines if ln.startswith("job-sessions:")]
    assert once((0, STRAY + "\n")) == [f"job-sessions: {STRAY}"]
    assert once("timeout") == ["job-sessions: status: timed out after 120 s"]
    assert once((0, STRAY + "\n")) == []


@pytest.mark.parametrize("case", ["big", "small", "elsewhere", "dry"])
def test_goo1069_up_log_rotates_past_its_limit(tmp_path, monkeypatch, case):
    """up.log moves to up.log.1 when this run's output is up.log (launchd)
    and it has passed LOG_ROTATE bytes; the run's own line goes to the moved
    file. Not under the limit, not when the output is another file (a run
    from a terminal), not in a dry run."""
    mod = _load(UP_PATH)
    log_file = tmp_path / "logs" / "up.log"
    log_file.parent.mkdir()
    log_file.write_text("x" * 100)
    monkeypatch.setattr(mod, "UP_LOG", log_file)
    monkeypatch.setattr(mod, "LOG_ROTATE", 50 if case != "small" else 1000)
    monkeypatch.setattr(mod, "DRY", case == "dry")
    target = tmp_path / "other.log" if case == "elsewhere" else log_file
    with open(target, "a") as out:
        monkeypatch.setattr(sys, "stdout", out)
        mod.rotate_log()
    old = log_file.with_name("up.log.1")
    if case == "big":
        assert not log_file.exists() and old.exists()
        assert "up.log: 100 bytes, moved to up.log.1" in old.read_text()
    else:
        assert log_file.read_text() == "x" * 100 and not old.exists()


def test_watchdog_limits_low_effort_to_new_dispatchers(tmp_path, monkeypatch, capsys):
    w = World(parallel=on(4))
    run_up(UP_PATH, tmp_path, w, monkeypatch, capsys)
    starts = {c[2]: c[c.index("--") + 1:] for c in w.acts() if c[:2] == ["agent", "start"]}
    assert starts == {
        "factory": ["--name", "Factory - Dispatch 1", "--effort", "low"],
        "factory-2": ["--name", "Factory - Dispatch 2", "--effort", "low"],
        "factory-3": ["--name", "Factory - Dispatch 3", "--effort", "low"],
        "factory-4": ["--name", "Factory - Dispatch 4", "--effort", "low"],
        "merge": ["--name", "Factory - Merge"],
        "review": ["--name", "Factory - Review"],
    }


@pytest.mark.parametrize("slots", [3, 4, 5])
def test_watchdog_limits_dispatchers_to_owner_slots(tmp_path, monkeypatch, capsys, slots):
    w = World(parallel=on(slots))
    run_up(UP_PATH, tmp_path, w, monkeypatch, capsys)
    prompts = [c[2:] for c in w.acts() if c[:2] == ["agent", "prompt"] and c[2].startswith("factory-")]
    assert prompts == [[f"factory-{i}", f"/loop /swe-factory next --slot {i}"]
                       for i in range(2, slots + 1) if slots <= 4]


@pytest.mark.parametrize("failure", ["timeout", "bad json", "server error", "pane list"])
def test_uncertain_herdr_read_never_creates_a_duplicate(tmp_path, monkeypatch, capsys, failure):
    w = alive_world()
    w.workspaces = [{"workspace_id": "w1", "label": "factory"}]
    real = w.herdr

    def broken(a):
        if a == ["agent", "get", "factory"]:
            if failure == "timeout":
                raise subprocess.TimeoutExpired(a, 10)
            if failure == "bad json":
                return subprocess.CompletedProcess(a, 0, "{}", "")
            if failure == "server error":
                return subprocess.CompletedProcess(a, 1, "", '{"error":{"code":"busy"}}')
            return subprocess.CompletedProcess(a, 1, "", '{"error":{"code":"agent_not_found"}}')
        if a[:2] == ["pane", "list"]:
            return w._ok(None, 1)
        return real(a)

    monkeypatch.setattr(w, "herdr", broken)
    lines, state = run_up(UP_PATH, tmp_path, w, monkeypatch, capsys)
    assert not w.acts()
    assert "review" in json.loads(state) and ["chat-pending"] in [a[1:] for a in w.calls]
    assert any("factory:" in l and "unavailable" in l for l in lines)
    assert all(t for a, t in zip(w.calls, w.timeouts) if a[0] == "herdr")


def test_failed_stale_prompt_does_not_restart_two_hour_clock(tmp_path, monkeypatch, capsys):
    w = alive_world()
    real = w.herdr

    def fail(a):
        if a[:3] == ["agent", "prompt", "factory"]:
            return w._ok(None, 1)
        return real(a)

    prev = stale_state(("factory",))
    monkeypatch.setattr(w, "herdr", fail)
    lines, st = run_up(UP_PATH, tmp_path, w, monkeypatch, capsys, state=prev)
    assert json.loads(st)["factory"] == prev["factory"]
    assert any("FAILED" in l for l in lines)
    monkeypatch.setattr(w, "herdr", real)
    w.calls.clear()
    _, st = run_up(UP_PATH, tmp_path, w, monkeypatch, capsys, state=json.loads(st))
    assert len(w.acts()) == 1 and w.acts()[0][:3] == ["agent", "prompt", "factory"]
    assert json.loads(st)["factory"]["since"] == T_UP


@pytest.mark.parametrize("bad", [True, -1, 10**400, float("nan"), T_UP + 1])
def test_bad_watchdog_clock_restarts_grace(tmp_path, monkeypatch, capsys, bad):
    w = alive_world()
    prev = {"factory": {"seq": 7, "since": bad}}
    _, st = run_up(UP_PATH, tmp_path, w, monkeypatch, capsys, state=prev)
    assert json.loads(st)["factory"]["since"] == T_UP
    assert not w.acts()


def test_stalled_gc_does_not_starve_owner_answers(tmp_path, monkeypatch, capsys):
    w = alive_world(chat_pending=_pending("j1"), answers={"j1": [_answers_out(new=1)]})
    real = w.run

    def stalled(argv, **kw):
        if argv[1:2] == ["gc"]:
            assert kw["timeout"] == 300
            raise subprocess.TimeoutExpired(argv, kw["timeout"])
        return real(argv, **kw)

    monkeypatch.setattr(w, "run", stalled)
    lines, _ = run_up(UP_PATH, tmp_path, w, monkeypatch, capsys)
    assert "gc: timed out after 300 s" in lines
    assert "answers: j1: posted 1 to Linear" in lines
