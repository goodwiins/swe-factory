"""One Claude Code session per factory job (the owner's decision of
2026-12-01): `bin/factory-job-session` opens or reuses a job's herdr agent,
and closes the sessions of finished jobs for the watchdog.

herdr and the helper calls are faked at the module's `subprocess`, as in
test_up.py; no real herdr, Claude agent or Linear call is made, and the
record and lock files are in pytest's tmp folder. One test runs the script
as a real process, with HOME in a tmp folder and the sandbox fake bin first
on PATH (sandbox_guard).

Run from the checkout: ./run-tests.sh test_job_session.py
"""
from __future__ import annotations

import ast
import json
import os
import re
import subprocess
import sys
import types
from pathlib import Path

import pytest

import sandbox_guard
from test_factory import BIN, F, load_module
from test_guard import G

JS_PATH = BIN / "factory-job-session"
UP_PATH = BIN / "factory-up"
REAL_FACTORY = os.path.realpath(os.path.expanduser("~/.claude/factory"))
JOB = "2026-12-01-fix-login-redirect"
JOB2 = "2026-12-01-add-export-button"
PROMPT = f"/swe-factory resume {JOB} --unattended"
_n = [0]
CLOCK = [1_000_000.0]   # the script's time.time(); tests move it
NOUS_PATH = "~/development/RAG_system"   # the NOUS profile's `path`; World's default


class World:
    """A fake herdr server plus the helper calls the script makes (`factory
    parallel`, `factory --read-only list`). `agents` maps a name to
    {"agent_status", "workspace_id"}; `workspaces` is herdr's list (each
    with `workspace_id`, `label`, and for `pane list` its `panes`). `jobs`
    maps a job id to (phase, lease) for the list. `fail` names herdr calls
    that fail (their first two words, joined by a space). `unnamed` is a
    list of agents herdr lists without a string `name` (GOO-1027: a pane the
    owner opened by hand): each is the raw dict, so a test can leave the key
    out or give it a value that is not a string."""

    def __init__(self, agents=None, workspaces=None, down=False, mode="off", jobs=None,
                 list_rc=0, fail=(), exits=True, handoff_rc=0, profile=NOUS_PATH, unnamed=()):
        self.agents = {k: dict(v) for k, v in (agents or {}).items()}
        self.unnamed = [dict(u) for u in unnamed]
        self.workspaces = [dict(w) for w in (workspaces or [])]
        self.down, self.mode, self.list_rc = down, mode, list_rc
        self.list_out = None   # GOO-891: raw list --json output, when a test sets it
        self.jobs = dict(jobs or {})
        self.fail = set(fail)
        self.exits = exits            # does `/exit` make the agent leave?
        self.handoff_rc = handoff_rc  # `factory handoff`'s exit
        self.profile = profile        # `factory profile <job>`'s `path`, or None: exit 2
        self.profile_rc = 2           # `factory profile <job>`'s exit when `profile` is None
        self.profile_err = "factory: no repo profile 'gone' (/x/repos/gone.json)"
        self.show_out = json.dumps({"worktree": None})   # `factory show <job>`; None: a timeout
        self.show_rc = 0
        self.calls: list[list[str]] = []
        self.timeouts: list = []      # each call's timeout, in `calls` order
        self.n = 0
        self.meta: dict = {}          # workspace id -> the tokens last reported
        self.prs: dict = {}           # job id -> PR number, for the list
        self.linear: dict = {}        # job id -> Linear issue id, for the list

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
        assert kw.get("timeout"), f"no timeout on {argv}"
        if argv[0] == "herdr":
            return self.herdr(argv[1:])
        if argv[0] == "git":   # GOO-1067: the worktree checks ask real Git
            return subprocess.run(argv, **kw)
        # GOO-911: the helper's file is run itself (its first line pins the
        # interpreter), never with this script's python.
        assert argv[0] == str(JS_PATH.resolve().parent / "factory"), argv
        if argv[1:] == ["parallel"]:
            if self.mode == "broken":
                return subprocess.CompletedProcess(argv, 6, "", "boom")
            if self.mode == "refused":   # GOO-911: the helper's self-check refusal
                return subprocess.CompletedProcess(argv, 1, "", REFUSAL + "\n")
            slots = 2 if self.mode == "on" else None
            return subprocess.CompletedProcess(argv, 0, json.dumps({"mode": self.mode, "slots": slots}), "")
        if argv[1:2] == ["handoff"] and len(argv) == 3:
            return subprocess.CompletedProcess(argv, self.handoff_rc, "{}", "")
        if argv[1:2] == ["claim"] and len(argv) == 3:
            return subprocess.CompletedProcess(argv, 0, "{}", "")
        if argv[1:3] == ["--read-only", "profile"] and len(argv) == 4:
            if self.profile is None:
                return subprocess.CompletedProcess(argv, self.profile_rc, "", self.profile_err + "\n")
            return subprocess.CompletedProcess(argv, 0, json.dumps({"path": self.profile}), "")
        if argv[1:3] == ["--read-only", "show"] and len(argv) == 4:
            if self.show_out is None:
                raise subprocess.TimeoutExpired(argv, kw["timeout"])
            return subprocess.CompletedProcess(argv, self.show_rc, self.show_out, "")
        if argv[1:] == ["--read-only", "list", "--json"]:
            # GOO-891: the JSON form, as cmd_list prints it.
            out = json.dumps({"offline": "test" if self.list_rc == 4 else None, "jobs": [
                {"id": j, "phase": ph, "round": 1, "pr": self.prs.get(j), "home": "mini",
                 "linear": self.linear.get(j),
                 "lease": None if lease in ("-", None) else lease}
                for j, (ph, lease) in sorted(self.jobs.items())]})
            if self.list_out is not None:
                out = self.list_out
            return subprocess.CompletedProcess(argv, self.list_rc, out, "")
        raise AssertionError(f"unexpected call {argv}")

    def herdr(self, a):
        if a[:2] == ["agent", "prompt"] and "agent prompt" in self.fail:
            return self._ok({"error": "prompt refused"}, rc=1)
        if self.down or " ".join(a[:2]) in self.fail:
            return subprocess.CompletedProcess(a, 1, "", "failed")
        if a == ["workspace", "list"]:
            return self._ok({"result": {"workspaces": [
                {k: v for k, v in w.items() if k != "panes"} for w in self.workspaces]}})
        if a == ["agent", "list"]:
            return self._ok({"result": {"agents": [
                {"name": n, **v} for n, v in self.agents.items()] + [dict(u) for u in self.unnamed]}})
        if a[:2] == ["agent", "get"] and len(a) == 3:
            got = self.agents.get(a[2])
            return self._ok({"result": {"agent": got}}) if got else self._ok(None, 1)
        if a[:3] == ["pane", "list", "--workspace"] and len(a) == 4:
            ws = next(w for w in self.workspaces if w["workspace_id"] == a[3])
            return self._ok({"result": {"panes": ws.get("panes", [])}})
        if a[:2] == ["workspace", "create"]:
            assert a[2:] == ["--label", a[3], "--cwd", a[5], "--no-focus"], a
            self.n += 1
            wid = f"w{self.n}"
            self.workspaces.append({"workspace_id": wid, "label": a[3], "pane_count": 1,
                                    "panes": [{"pane_id": f"{wid}:p1", "agent": None}]})
            return self._ok({"result": {"root_pane": {"pane_id": f"{wid}:p1"}}})
        if a[:2] == ["agent", "start"]:
            assert a[3:-1] == ["--kind", "claude", "--pane", a[6], "--timeout", "120000", "--", "--name"], a
            assert re.fullmatch(r"(?:Factory|GOO-\d+) - [A-Za-z0-9 ._-]{1,52}", a[-1]), a
            assert a[2] not in self.agents, f"second agent {a[2]}"
            wid = a[6].split(":")[0]
            ws = next(w for w in self.workspaces if w["workspace_id"] == wid)
            for p in ws["panes"]:
                if p["pane_id"] == a[6]:
                    p["agent"] = "claude"
                    p["agent_status"] = "idle"
            self.agents[a[2]] = {"agent_status": "idle", "workspace_id": wid}
            return self._ok({"result": {}})
        if a[:2] == ["agent", "prompt"] and len(a) == 4:
            assert self.agents[a[2]]["agent_status"] in ("idle", "done"), f"prompted a busy agent: {a}"
            if a[3] == "/exit":
                if self.exits:
                    del self.agents[a[2]]
            else:
                self.agents[a[2]]["agent_status"] = "working"
            return self._ok({"result": {}})
        if a[:2] == ["workspace", "close"] and len(a) == 3:
            assert any(w["workspace_id"] == a[2] for w in self.workspaces), a
            self.workspaces = [w for w in self.workspaces if w["workspace_id"] != a[2]]
            self.agents = {k: v for k, v in self.agents.items() if v.get("workspace_id") != a[2]}
            self.unnamed = [u for u in self.unnamed if u.get("workspace_id") != a[2]]
            return self._ok({"result": {}})
        if a[:2] == ["workspace", "report-metadata"]:
            assert a[3:5] == ["--source", "swe-factory"] and a[-2:] == ["--ttl-ms", "7200000"], a
            assert any(w["workspace_id"] == a[2] for w in self.workspaces), a
            toks = a[5:-2]
            assert toks[0::2] == ["--token"] * (len(toks) // 2), a
            self.meta[a[2]] = dict(t.split("=", 1) for t in toks[1::2])
            return self._ok({"result": {}})
        raise AssertionError(f"unexpected herdr call {a}")

    def herdr_calls(self):
        return [c[1:] for c in self.calls if c[0] == "herdr"]

    def acts(self):
        """The herdr calls that change something."""
        return [c for c in self.herdr_calls() if c[:2] in (
            ["workspace", "create"], ["workspace", "close"], ["agent", "start"], ["agent", "prompt"])]

    def helper_calls(self):
        return [c[1:] for c in self.calls if c[0] not in ("herdr", "git")]

    def prompts(self):
        return [c[2:] for c in self.herdr_calls() if c[:2] == ["agent", "prompt"]]


def _off_live(p: Path) -> bool:
    r = os.path.realpath(str(p))
    return not (r == REAL_FACTORY or r.startswith(REAL_FACTORY + os.sep))


@pytest.fixture
def js(tmp_path, tmp_path_factory, monkeypatch):
    """The script as a module, its record and lock in tmp, no real sleep."""
    _n[0] += 1
    mod = load_module(f"factory_job_session_{_n[0]}", JS_PATH)
    monkeypatch.setattr(mod, "STATE", tmp_path / "job-sessions.json")
    monkeypatch.setattr(mod, "LOCK", tmp_path / ".job-sessions.lock")
    # HOME in its own tmp folder, with the NOUS checkout the default profile
    # names (GOO-899).
    home = tmp_path_factory.mktemp("home")
    monkeypatch.setattr(mod, "HOME", home)
    monkeypatch.setattr(mod, "MANAGED_SETTINGS", home / "managed-settings.json")
    monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)
    (home / "development" / "RAG_system").mkdir(parents=True)
    monkeypatch.setattr(mod, "time", types.SimpleNamespace(sleep=lambda s: None, time=lambda: CLOCK[0]))
    assert _off_live(mod.STATE) and _off_live(mod.LOCK)
    return mod


def run(mod, world, monkeypatch, capsys, *argv):
    """One run of the script against `world`: (exit code, stdout)."""
    monkeypatch.setattr(mod, "subprocess", world.ns())
    monkeypatch.setattr(sys, "argv", ["factory-job-session", *argv])
    capsys.readouterr()
    code = 0
    try:
        mod.main()
    except SystemExit as e:
        code = e.code or 0
    return code, capsys.readouterr().out


def nous_dir(mod) -> str:
    """The folder a NOUS job's new session opens in: its profile's `path`."""
    return str(mod.HOME / "development" / "RAG_system")


def opened(mod, world, monkeypatch, capsys, job=JOB, *more):
    code, out = run(mod, world, monkeypatch, capsys, "open", job, *more)
    return code, json.loads(out)


def record(mod) -> dict:
    return json.loads(mod.STATE.read_text())["jobs"] if mod.STATE.exists() else {}


def name_of(mod, job=JOB) -> str:
    return mod.base_name(job)


def with_session(mod, world, monkeypatch, capsys, job=JOB, status="idle"):
    """A world where `open` already made the job's session; its name."""
    code, got = opened(mod, world, monkeypatch, capsys, job)
    assert code == 0 and got["action"] == "started"
    world.agents[got["agent"]]["agent_status"] = status
    world.calls.clear()
    return got["agent"]


# ------------------------------------------------------------------ open --

def test_open_starts_a_new_agent_in_its_own_workspace(js, monkeypatch, capsys):
    w = World()
    code, got = opened(js, w, monkeypatch, capsys)
    name = name_of(js)
    assert code == 0 and got == {"job": JOB, "agent": name, "action": "started", "prompt": PROMPT}
    assert w.acts() == [
        ["workspace", "create", "--label", name, "--cwd", nous_dir(js), "--no-focus"],
        ["agent", "start", name, "--kind", "claude", "--pane", "w1:p1", "--timeout", "120000",
         "--", "--name", "Factory - Fix login redirect"],
        ["agent", "prompt", name, PROMPT]]
    assert record(js)[JOB]["agent"] == name and record(js)[JOB]["workspace_id"] == "w1"
    assert [w0["label"] for w0 in w.workspaces] == [name]


def test_claude_session_name_is_not_the_prompt_or_workspace_id(js, monkeypatch, capsys):
    folder = js.HOME / ".claude/factory/jobs" / JOB
    folder.mkdir(parents=True)
    data = {"id": JOB, "cache": {"linear": "GOO-42", "request": "GOO-42: fix login redirect\nDetails"}}
    (folder / "job.json").write_text(json.dumps(data))
    w = World()
    code, got = opened(js, w, monkeypatch, capsys)
    assert code == 0 and got["prompt"] == PROMPT
    assert w.acts()[1][-3:] == ["--", "--name", "GOO-42 - Fix login redirect"]
    assert w.prompts() == [[got["agent"], PROMPT]]
    data["cache"]["request"] = "[Frontend] fix login; second command\nPrivate notes"
    (folder / "job.json").write_text(json.dumps(data))
    assert js.claude_title(JOB) == "GOO-42 - Fix login"
    data["cache"]["request"] = "token " * 40
    (folder / "job.json").write_text(json.dumps(data))
    assert len(js.claude_title(JOB)) <= len("GOO-42 - ") + 52


def test_issue_first_name_reuses_old_workspace_after_upgrade(js, monkeypatch, capsys):
    job = "2026-12-13-frontend-15-tsconfig-exclusions-hide-27"
    old = js.base_name(job)
    folder = js.HOME / ".claude/factory/jobs" / job
    folder.mkdir(parents=True)
    (folder / "job.json").write_text(json.dumps({"id": job, "cache": {"linear": "GOO-606"}}))
    new = js.pick_name(job, {}, [], [])
    assert new.startswith("fjob-goo-606-tsconfig-") and len(new) <= 26
    assert new[-4:] == old[-4:]
    assert js.pick_name(job, {}, [], [{"label": old}]) == old
    (folder / "job.json").write_text("{")
    assert js.pick_name(job, {}, [], []) == old


def test_the_name_is_short_valid_and_derived_from_the_job_id(js):
    name = js.base_name(JOB)
    assert name.startswith("fjob-fix-login-redire") and re.fullmatch(r"fjob-[a-z0-9-]+-[0-9a-f]{4}", name)
    for job in (JOB, "2026-12-01-" + "x" * 48 + "-12", "A.B_c", "9", "2026-12-01-----"):
        n = js.base_name(job)
        assert len(n) <= 26 and re.fullmatch(r"fjob-[a-z0-9]+(?:-[a-z0-9]+)*", n), n
    # two jobs whose slugs are cut to the same words still differ
    a, b = "2026-12-01-fix-the-login-redirect-loop", "2026-12-01-fix-the-login-redirect-loop-2"
    assert js.base_name(a) != js.base_name(b) and js.base_name(a)[:-5] == js.base_name(b)[:-5]
    assert js.base_name(JOB) == js.base_name(JOB)


def test_open_prompts_an_idle_agent_again(js, monkeypatch, capsys):
    w = World()
    name = with_session(js, w, monkeypatch, capsys)
    for status in ("idle", "done"):
        w.agents[name]["agent_status"] = status
        w.calls.clear()
        code, got = opened(js, w, monkeypatch, capsys)
        assert code == 0 and got["action"] == "prompted" and got["agent"] == name
        assert w.acts() == [["agent", "prompt", name, PROMPT]]
    assert len(w.workspaces) == 1 and list(w.agents) == [name]


@pytest.mark.parametrize("status", ["working", "blocked", "unknown", None])
def test_open_leaves_a_busy_agent_alone(js, monkeypatch, capsys, status):
    w = World()
    name = with_session(js, w, monkeypatch, capsys, status=status)
    code, got = opened(js, w, monkeypatch, capsys)
    assert code == 3 and got["action"] == "none" and name in got["why"]
    assert got["stuck"] is (status == "blocked") and got["notify"] is (status == "blocked")
    assert w.acts() == []
    # not even the helper is asked: nothing is sent and the lease stays put
    assert w.helper_calls() == []


def test_a_busy_agent_is_reported_stuck_once_after_stuck_after(js, monkeypatch, capsys):
    """The loop holds the job, so its busy agent is not driving it. Busy for
    STUCK_AFTER, it is reported stuck, with `notify` the first time only; a
    prompt that goes through starts the count again."""
    w = World()
    name = with_session(js, w, monkeypatch, capsys, status="working")
    t0 = CLOCK[0]
    try:
        code, got = opened(js, w, monkeypatch, capsys)
        assert code == 3 and not got["stuck"] and not got["notify"] and "busy" in got["why"]
        CLOCK[0] = t0 + js.STUCK_AFTER - 1
        assert opened(js, w, monkeypatch, capsys)[1]["stuck"] is False
        CLOCK[0] = t0 + js.STUCK_AFTER
        code, got = opened(js, w, monkeypatch, capsys)
        assert code == 3 and got["stuck"] and got["notify"] and "stuck (working, 30 min)" in got["why"]
        code, got = opened(js, w, monkeypatch, capsys)
        assert code == 3 and got["stuck"] and not got["notify"]
        assert w.acts() == [] and w.helper_calls() == []
        w.agents[name]["agent_status"] = "idle"
        assert opened(js, w, monkeypatch, capsys)[0] == 0
        assert "busy_since" not in record(js)[JOB] and "notified" not in record(js)[JOB]
    finally:
        CLOCK[0] = t0


def test_open_hands_the_lease_over_just_before_the_prompt(js, monkeypatch, capsys):
    """`F handoff` runs after every check passed and the agent is ready, and
    right before the prompt: never for a refused or dry open."""
    w = World()
    opened(js, w, monkeypatch, capsys)
    assert w.helper_calls() == [["parallel"], ["--read-only", "list", "--json"],
                                ["--read-only", "profile", JOB],
                                ["--read-only", "show", JOB], ["handoff", JOB]]
    i = next(i for i, c in enumerate(w.calls) if c[1:2] == ["handoff"])
    later = [c[1:] for c in w.calls[i + 1:] if c[0] == "herdr"]
    assert later == [["agent", "prompt", name_of(js), PROMPT],
                     ["workspace", "report-metadata", "w1", "--source", "swe-factory",
                      "--token", "phase=dispatched", "--ttl-ms", "7200000"]]
    w.agents[name_of(js)]["agent_status"] = "idle"
    w.calls.clear()
    opened(js, w, monkeypatch, capsys, JOB, "--dry-run")
    assert ["handoff", JOB] not in w.helper_calls()


@pytest.mark.parametrize("rc,code", [(3, 3), (4, 4), (5, 4), (6, 1)])
def test_a_refused_handoff_sends_nothing(js, monkeypatch, capsys, rc, code):
    """No lease to hand over (the caller does not hold it), or the helper
    failed: the prompt is not sent, and the caller keeps what it holds."""
    w = World()
    name = with_session(js, w, monkeypatch, capsys)
    w.handoff_rc = rc
    got_code, got = opened(js, w, monkeypatch, capsys)
    assert got_code == code and got["action"] == "none"
    assert w.prompts() == [] and ["claim", JOB] not in w.helper_calls()
    # a new agent is started, then left unprompted for the next open
    w2 = World(handoff_rc=rc)
    got_code, got = opened(js, w2, monkeypatch, capsys, JOB2)
    assert got_code == code and got["action"] == "started-not-prompted" and w2.prompts() == []


def test_a_failed_prompt_takes_the_lease_back(js, monkeypatch, capsys):
    """The hand-over went through but the prompt did not: the caller claims
    the lease back, so the job is not left waiting for HANDOFF_TTL."""
    w = World()
    with_session(js, w, monkeypatch, capsys)
    w.fail = {"agent prompt"}
    code, got = opened(js, w, monkeypatch, capsys)
    assert code == 1 and w.helper_calls()[-2:] == [["handoff", JOB], ["claim", JOB]]


def test_a_new_session_opens_in_the_jobs_repo(js, monkeypatch, capsys):
    """The workspace's folder is the job's repo (its profile's `path`): a
    swe-factory job's in its checkout, a NOUS job's in NOUS's."""
    (js.HOME / "development" / "swe-factory").mkdir(parents=True)
    w = World(profile="~/development/swe-factory")
    opened(js, w, monkeypatch, capsys)
    assert w.acts()[0][:6] == ["workspace", "create", "--label", name_of(js), "--cwd",
                               str(js.HOME / "development" / "swe-factory")]
    w = World()
    code, got = opened(js, w, monkeypatch, capsys, JOB2)
    assert code == 0 and w.acts()[0][5] == nous_dir(js) == str(js.HOME / "development" / "RAG_system")


def git_in(folder, *args):
    subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.com", *args],
                   cwd=folder, check=True, capture_output=True, timeout=60)


def add_worktree(repo: Path, wt: Path, branch: str) -> str:
    """A real worktree of `repo` (made a Git repo first) at `wt` on
    `branch`; what `factory show` prints for its job."""
    if not (repo / ".git").exists():
        repo.mkdir(parents=True, exist_ok=True)
        git_in(repo, "init", "-q", "-b", "main")
        git_in(repo, "commit", "-q", "--allow-empty", "-m", "base")
    git_in(repo, "worktree", "add", "-q", "-b", branch, str(wt))
    return json.dumps({"worktree": str(wt), "branch": branch})


def test_a_new_session_opens_in_the_jobs_worktree(js, monkeypatch, capsys):
    """GOO-1067: herdr's branch row then shows the job's branch."""
    wt = Path(nous_dir(js)) / ".claude" / "worktrees" / f"factory-{JOB}"
    w = World()
    w.show_out = add_worktree(Path(nous_dir(js)), wt, f"factory/{JOB}")
    code, got = opened(js, w, monkeypatch, capsys)
    assert code == 0 and got["action"] == "started"
    assert w.acts()[0][:6] == ["workspace", "create", "--label", name_of(js), "--cwd", str(wt)]


@pytest.mark.parametrize("case", [
    "null", "missing", "relative", "dots", "number", "root", "outside", "link", "too long",
    "bad json", "not an object", "exit 4", "timeout"])
def test_no_usable_worktree_opens_in_the_jobs_repo(js, monkeypatch, capsys, case):
    """GOO-1067: a worktree that is not a folder inside the repo's own
    worktrees folder is never used (GOO-899: no other repo's checkout), and
    a failed `show` does not stop the session."""
    root = Path(nous_dir(js)) / ".claude" / "worktrees"
    good, other = root / "good", js.HOME / "development" / "other"
    # Both are worktrees of the job's repo, so only the case itself is wrong.
    add_worktree(Path(nous_dir(js)), good, "good")
    add_worktree(Path(nous_dir(js)), other, "other")
    (root / "link").symlink_to(other)
    w = World()
    path = {"null": None, "missing": str(root / "gone"), "relative": "good",
            "dots": f"{root}/x/../good", "number": 7, "root": str(root), "outside": str(other),
            "link": str(root / "link"), "too long": str(root / ("x" * 300))}.get(case, str(good))
    w.show_out = {"bad json": "{", "not an object": "[]", "timeout": None}.get(
        case, json.dumps({"worktree": path, "branch": "other" if case in ("outside", "link") else "good"}))
    w.show_rc = 4 if case == "exit 4" else 0
    code, got = opened(js, w, monkeypatch, capsys)
    assert code == 0 and got["action"] == "started"
    assert ["--read-only", "show", JOB] in w.helper_calls()
    assert w.acts()[0][5] == nous_dir(js)


@pytest.mark.parametrize("case", [
    "sibling link", "other checkout", "other repo's worktree", "plain folder", "subfolder",
    "other branch", "detached", "no branch"])
def test_a_folder_that_is_not_the_jobs_own_worktree_is_not_used(js, monkeypatch, capsys, case):
    """GOO-1067: the right place is not enough. The folder must be the top of
    a worktree of the job's repo, on the job's branch."""
    repo = Path(nous_dir(js))
    root = repo / ".claude" / "worktrees"
    add_worktree(repo, root / "sibling", "factory/sibling")
    path, branch = root / "job", "factory/job"
    if case == "sibling link":
        path.symlink_to(root / "sibling")
    elif case == "other checkout":
        path.mkdir()
        git_in(path, "init", "-q", "-b", branch)
    elif case == "other repo's worktree":
        add_worktree(js.HOME / "development" / "other", path, branch)
    elif case == "plain folder":   # Git sees the repo's own checkout around it
        path.mkdir()
        branch = "main"
    elif case == "subfolder":
        add_worktree(repo, path, branch)
        path = path / "sub"
        path.mkdir()
    else:
        add_worktree(repo, path, branch)
        if case == "other branch":
            branch = "factory/else"
        elif case == "detached":
            git_in(path, "checkout", "-q", "--detach")
        else:
            branch = None
    w = World()
    w.show_out = json.dumps({"worktree": str(path), "branch": branch})
    code, got = opened(js, w, monkeypatch, capsys)
    assert code == 0 and got["action"] == "started" and w.acts()[0][5] == str(repo)


def test_a_callers_git_dir_does_not_answer_for_the_worktree(js, monkeypatch, capsys):
    """A GIT_DIR in the caller's environment (a Git hook) names another repo."""
    repo = Path(nous_dir(js))
    wt = repo / ".claude" / "worktrees" / "job"
    w = World()
    w.show_out = add_worktree(repo, wt, "factory/job")
    monkeypatch.setenv("GIT_DIR", str(js.HOME / "gone"))
    code, got = opened(js, w, monkeypatch, capsys)
    assert code == 0 and w.acts()[0][5] == str(wt)


@pytest.mark.parametrize("linked", [".claude", "worktrees"])
def test_a_worktrees_folder_linked_to_another_repo_is_not_used(js, monkeypatch, capsys, linked):
    """GOO-1067: a link on the way to the worktrees folder must not lead the
    session into another repo (GOO-899)."""
    repo, other = Path(nous_dir(js)), js.HOME / "development" / "other"
    add_worktree(other, other / ".claude" / "worktrees" / "job", "factory/job")
    if linked == ".claude":
        (repo / ".claude").symlink_to(other / ".claude")
    else:
        (repo / ".claude").mkdir()
        (repo / ".claude" / "worktrees").symlink_to(other / ".claude" / "worktrees")
    w = World()
    w.show_out = json.dumps({"worktree": str(repo / ".claude" / "worktrees" / "job"),
                             "branch": "factory/job"})
    code, got = opened(js, w, monkeypatch, capsys)
    assert code == 0 and got["action"] == "started" and w.acts()[0][5] == nous_dir(js)


def test_a_repo_reached_through_a_link_still_uses_its_worktree(js, monkeypatch, capsys):
    real = js.HOME / "disk" / "repo"
    add_worktree(real, real / ".claude" / "worktrees" / "job", "factory/job")
    (js.HOME / "development" / "linked").symlink_to(real)
    wt = js.HOME / "development" / "linked" / ".claude" / "worktrees" / "job"
    w = World(profile="~/development/linked")
    w.show_out = json.dumps({"worktree": str(wt), "branch": "factory/job"})
    code, got = opened(js, w, monkeypatch, capsys)
    assert code == 0 and w.acts()[0][5] == str(wt)


@pytest.mark.parametrize("user, tracked, local, managed, in_worktree", [
    (False, None, True, None, False),    # only the checkout's untracked file turns it on
    (True, False, True, None, False),    # ... over tracked settings that turn it off
    (False, True, None, None, True),     # the tracked file is in the worktree too
    (True, None, None, None, True),
    (False, None, None, None, True),     # off in both: the worktree loses nothing
    (False, None, True, True, True),     # managed settings decide everywhere
    (None, None, None, None, True),      # no settings at all
])
def test_a_worktree_without_the_plugin_is_not_used(js, monkeypatch, capsys, user, tracked, local,
                                                   managed, in_worktree):
    """GOO-1067: `settings.local.json` is untracked, so a worktree does not
    have it. Where only that file enables the plugin, a session in the
    worktree has no hooks and `factory claim` refuses it."""
    repo = Path(nous_dir(js))
    wt = repo / ".claude" / "worktrees" / "job"

    def put(path, value):
        if value is not None:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps({"enabledPlugins": {"swe-factory@swe-factory": value}}))
    out = add_worktree(repo, wt, "factory/job")
    put(js.HOME / ".claude" / "settings.json", user)
    put(repo / ".claude" / "settings.json", tracked)
    put(wt / ".claude" / "settings.json", tracked)
    put(repo / ".claude" / "settings.local.json", local)
    put(js.MANAGED_SETTINGS, managed)
    w = World()
    w.show_out = out
    code, got = opened(js, w, monkeypatch, capsys)
    assert code == 0 and got["action"] == "started"
    assert w.acts()[0][5] == str(wt if in_worktree else repo)


@pytest.mark.parametrize("text", ["{", "[]", '{"enabledPlugins": []}'])
def test_odd_settings_do_not_stop_a_session(js, monkeypatch, capsys, text):
    wt = Path(nous_dir(js)) / ".claude" / "worktrees" / "job"
    w = World()
    w.show_out = add_worktree(Path(nous_dir(js)), wt, "factory/job")
    (Path(nous_dir(js)) / ".claude" / "settings.local.json").write_text(text)
    code, got = opened(js, w, monkeypatch, capsys)
    assert code == 0 and w.acts()[0][5] == str(wt)


@pytest.mark.parametrize("profile, why", [
    (None, "its repo profile does not load (no repo profile 'gone' (/x/repos/gone.json))"),
    ("~/development/gone", "its repo folder '~/development/gone' is not on this Mac"),
    ("/abs/path", "its repo profile names no folder (`path` '/abs/path')"),
    ("~/development/../x", "its repo profile names no folder (`path` '~/development/../x')"),
])
def test_a_job_whose_profile_does_not_load_gets_no_session(js, monkeypatch, capsys, profile, why):
    """GOO-899: a job whose profile does not load (a swe-factory job, a lanes
    profile with no `unit_lane`), or whose `path` names no folder here, gets
    no session, never one in the NOUS checkout: exit 2, one line that names
    the job and the reason, and nothing made, recorded or handed over. Also
    for a dry run."""
    for dry in ((), ("--dry-run",)):
        w = World(profile=profile)
        code, got = opened(js, w, monkeypatch, capsys, JOB, *dry)
        assert code == 2 and got == {"job": JOB, "agent": name_of(js), "action": "none",
                                     "why": f"job {JOB}: {why}"}, dry
        assert w.acts() == [] and not js.STATE.exists()
        assert ["handoff", JOB] not in w.helper_calls()
        assert ["--read-only", "show", JOB] not in w.helper_calls()
        assert ["workspace", "create"] not in [c[:2] for c in w.herdr_calls()]


@pytest.mark.parametrize("rc, why", [
    (4, "factory profile exit 4"), (5, "factory profile exit 5"),
    (6, "factory profile crashed (exit 6)"), (1, "factory profile crashed (exit 1)"),
    (None, "factory profile failed: timed out after 60 s"),
])
def test_a_profile_the_helper_cannot_answer_is_exit_4(js, monkeypatch, capsys, rc, why):
    """Only the helper's profile refusal (exit 2) is a profile that does not
    load. Linear down (exit 4), a crash (exit 6, a traceback) or a timeout
    is the helper failing: exit 4, the caller waits; still no session."""
    w = World(profile=None)
    if rc is None:
        real = w.run

        def run(argv, **kw):
            if argv[1:3] == ["--read-only", "profile"]:
                w.calls.append([str(a) for a in argv])
                raise subprocess.TimeoutExpired(argv, kw["timeout"])
            return real(argv, **kw)
        w.run = run
    else:
        w.profile_rc = rc
        w.profile_err = "Traceback (most recent call last):\n  ...\nKeyError: 'path'"
    code, got = opened(js, w, monkeypatch, capsys)
    assert code == 4 and got["action"] == "none" and got["why"] == why
    assert w.acts() == [] and not js.STATE.exists()
    assert ["handoff", JOB] not in w.helper_calls()


def test_a_path_that_cannot_be_checked_is_exit_2_with_one_line(js, monkeypatch, capsys):
    """Python 3.9's is_dir raises for a name too long (or a closed folder
    above it): a JSON line and exit 2, never a traceback; the path is
    quoted and cut."""
    long = "~/development/" + "x" * 300
    w = World(profile=long)
    code, got = opened(js, w, monkeypatch, capsys)
    assert code == 2 and got["action"] == "none" and w.acts() == [] and not js.STATE.exists()
    head = f"job {JOB}: its repo folder '~/development/"
    assert got["why"].startswith(head), got["why"]
    assert "x" * 200 not in got["why"] and "...'" in got["why"]
    assert got["why"].endswith(("is not on this Mac", ")"))   # Python 3.14's is_dir says False


def test_an_existing_workspace_needs_no_profile(js, monkeypatch, capsys):
    """A job whose workspace is still there starts its agent in it, without
    reading the profile: the check guards only a new workspace's folder."""
    w = World()
    name = with_session(js, w, monkeypatch, capsys)
    del w.agents[name]
    for p in w.workspaces[0]["panes"]:
        p["agent"] = None
        p["agent_status"] = None
    w.profile = None
    code, got = opened(js, w, monkeypatch, capsys)
    assert code == 0 and got["action"] == "started"
    assert ["--read-only", "profile", JOB] not in w.helper_calls()
    assert ["--read-only", "show", JOB] not in w.helper_calls()


def test_open_never_makes_a_second_agent_for_a_job(js, monkeypatch, capsys):
    w = World()
    for _ in range(4):
        opened(js, w, monkeypatch, capsys)
        for a in w.agents.values():
            a["agent_status"] = "idle"
    starts = [c for c in w.herdr_calls() if c[:2] == ["agent", "start"]]
    creates = [c for c in w.herdr_calls() if c[:2] == ["workspace", "create"]]
    assert len(starts) == 1 and len(creates) == 1 and len(w.agents) == 1 and len(w.workspaces) == 1
    assert len(w.prompts()) == 4


def test_open_finds_its_agent_again_after_the_record_is_lost(js, monkeypatch, capsys):
    w = World()
    name = with_session(js, w, monkeypatch, capsys)
    js.STATE.unlink()
    code, got = opened(js, w, monkeypatch, capsys)
    assert code == 0 and got["action"] == "prompted" and got["agent"] == name
    assert w.acts() == [["agent", "prompt", name, PROMPT]]
    assert record(js)[JOB] == {"agent": name, "workspace_id": "w1", "since": record(js)[JOB]["since"]}


def test_open_starts_the_agent_again_in_the_jobs_workspace(js, monkeypatch, capsys):
    """The agent left (the owner closed Claude, a crash): its workspace is
    still there with a shell pane, so no second workspace is made."""
    w = World()
    name = with_session(js, w, monkeypatch, capsys)
    del w.agents[name]
    w.workspaces[0]["panes"][0].update(agent=None, agent_status=None)
    code, got = opened(js, w, monkeypatch, capsys)
    assert code == 0 and got["action"] == "started"
    assert w.acts() == [["agent", "start", name, "--kind", "claude", "--pane", "w1:p1", "--timeout", "120000",
                         "--", "--name", "Factory - Fix login redirect"],
                        ["agent", "prompt", name, PROMPT]]
    assert len(w.workspaces) == 1


def test_open_makes_a_new_workspace_when_the_old_one_is_gone(js, monkeypatch, capsys):
    w = World()
    name = with_session(js, w, monkeypatch, capsys)
    w.agents.clear()
    w.workspaces.clear()
    code, got = opened(js, w, monkeypatch, capsys)
    assert code == 0 and got["action"] == "started" and got["agent"] == name
    assert record(js)[JOB]["workspace_id"] == "w2" and len(w.workspaces) == 1


def test_a_name_another_job_holds_gets_a_suffix(js, monkeypatch, capsys):
    """Two jobs whose names collide (the same slug and hash): the second
    gets `-2`, and each keeps its own agent."""
    w = World()
    monkeypatch.setattr(js, "base_name", lambda job: "fjob-same-abcd")
    assert opened(js, w, monkeypatch, capsys, JOB)[1]["agent"] == "fjob-same-abcd"
    assert opened(js, w, monkeypatch, capsys, JOB2)[1]["agent"] == "fjob-same-abcd-2"
    assert sorted(w.agents) == ["fjob-same-abcd", "fjob-same-abcd-2"]
    assert {k: v["agent"] for k, v in record(js).items()} == {JOB: "fjob-same-abcd", JOB2: "fjob-same-abcd-2"}
    # each job is sent only to its own agent afterwards
    for a in w.agents.values():
        a["agent_status"] = "idle"
    w.calls.clear()
    opened(js, w, monkeypatch, capsys, JOB2)
    assert w.prompts() == [["fjob-same-abcd-2", f"/swe-factory resume {JOB2} --unattended"]]


def test_a_foreign_agent_with_the_name_is_never_used(js, monkeypatch, capsys):
    """An agent someone else named like the job's, in a workspace that is
    not the job's: it is not prompted, and the job gets the next name."""
    name = name_of(js)
    w = World(agents={name: {"agent_status": "idle", "workspace_id": "wX"}},
              workspaces=[{"workspace_id": "wX", "label": "factory", "pane_count": 3, "panes": []}])
    code, got = opened(js, w, monkeypatch, capsys)
    assert code == 0 and got["agent"] == name + "-2" and got["action"] == "started"
    assert all(p[0] != name for p in w.prompts())


def test_open_with_herdr_down_changes_nothing(js, monkeypatch, capsys):
    w = World(down=True)
    code, got = opened(js, w, monkeypatch, capsys)
    assert code == 4 and got == {"job": JOB, "action": "none", "why": "herdr is not reachable"}
    assert w.acts() == [] and not js.STATE.exists()
    assert [c for c in w.calls if c[0] != "herdr"] == []


def test_open_without_herdr_installed_is_herdr_down(js, monkeypatch, capsys):
    def no_herdr(argv, **kw):
        raise FileNotFoundError("herdr")
    monkeypatch.setattr(js, "subprocess", types.SimpleNamespace(
        run=no_herdr, TimeoutExpired=subprocess.TimeoutExpired, SubprocessError=subprocess.SubprocessError))
    monkeypatch.setattr(sys, "argv", ["factory-job-session", "open", JOB])
    with pytest.raises(SystemExit) as e:
        js.main()
    assert e.value.code == 4 and "herdr is not reachable" in capsys.readouterr().out


@pytest.mark.parametrize("fail, action, kept", [
    ("workspace create", "none", False),
    ("agent start", "none", True),
    ("agent prompt", "started-not-prompted", True),
])
def test_a_failed_herdr_step_is_exit_1_and_the_next_open_finishes_it(js, monkeypatch, capsys, fail,
                                                                    action, kept):
    w = World(fail=[fail])
    code, got = opened(js, w, monkeypatch, capsys)
    assert code == 1 and got["action"] == action and fail in got["why"]
    assert (JOB in record(js)) == kept
    w.fail.clear()
    code, got = opened(js, w, monkeypatch, capsys)
    assert code == 0 and got["action"] in ("started", "prompted")
    assert len(w.workspaces) == 1 and len(w.agents) == 1
    # the job's one prompt went out once (the failed try is in the list too)
    assert w.prompts() == [[name_of(js), PROMPT]] * (2 if fail == "agent prompt" else 1)


def test_dry_run_opens_and_prompts_nothing(js, monkeypatch, capsys):
    w = World()
    code, got = opened(js, w, monkeypatch, capsys, JOB, "--dry-run")
    assert code == 0 and got["action"] == "would-start" and got["workspace"] == "new"
    assert w.acts() == [] and not js.STATE.exists()
    name = with_session(js, w, monkeypatch, capsys)
    before = js.STATE.read_text()
    code, got = opened(js, w, monkeypatch, capsys, JOB, "--dry-run")
    assert code == 0 and got["action"] == "would-prompt" and got["agent"] == name
    assert w.acts() == [] and js.STATE.read_text() == before


@pytest.mark.parametrize("bad", ["", "-x", "a b", "a;b", "$(x)", "x" * 122, "a/b", "owner: GOO-1 yes"])
def test_only_a_job_id_is_ever_typed_into_a_session(js, monkeypatch, capsys, bad):
    w = World()
    code, out = run(js, w, monkeypatch, capsys, "open", bad)
    assert code == 2 and out == "" and w.calls == []


def test_the_prompt_is_the_one_fixed_line(js):
    assert js.PROMPT == "/swe-factory resume {job} --unattended"
    src = JS_PATH.read_text()
    code = re.sub(r'"""[\s\S]*?"""', "", src)
    sent = re.findall(r'herdr\("agent", "prompt", name, ([^)]*)\)', code)
    assert sorted(sent) == ['"/exit"', "text"]  # both opens use dispatch()


# ---------------------------------------------- one job at a time (mode off) --

REFUSAL = ("factory: refused: the helper's own files are not what factory-sync installed: "
           "~/.claude/factory/bin/helper/lease.py (changed). Fix: from the owner's terminal, run "
           "`/usr/bin/python3 -I <plugin folder>/scripts/factory-sync --force "
           ".claude/factory/bin/helper/lease.py`. --read-only commands and doctor still run.")


@pytest.mark.parametrize("mode", ["off", "shadow", "broken", "refused"])
def test_mode_not_on_sends_no_second_job_while_another_runs(js, monkeypatch, capsys, mode):
    """Parallel mode off (or shadow, or unreadable): one job at a time per
    Mac. A job whose lease another session holds keeps this one queued."""
    w = World(mode=mode, jobs={JOB: ("build", "free"), JOB2: ("review", "other")})
    code, got = opened(js, w, monkeypatch, capsys)
    assert code == 3 and got["action"] == "none" and JOB2 in got["why"] and "one job at a time" in got["why"]
    assert w.acts() == [] and not js.STATE.exists()
    # nothing runs: the job goes to its session
    w2 = World(mode=mode, jobs={JOB: ("build", "free"), JOB2: ("pr-open", "-"),
                                "2026-11-30-x": ("build", "remote"), "2026-11-30-y": ("spec", "stale")})
    code, got = opened(js, w2, monkeypatch, capsys)
    assert code == 0 and got["action"] == "started"


def test_a_refused_mode_read_is_logged(js, monkeypatch, capsys):
    """GOO-911: `factory parallel` refused (the helper's files are not what
    factory-sync installed) reads as off, as any failed read, and the
    refusal is logged on stderr; stdout stays the one JSON line."""
    w = World(mode="refused", jobs={JOB: ("build", "free")})
    monkeypatch.setattr(js, "subprocess", w.ns())
    capsys.readouterr()
    assert js.room(JOB) == (True, 0, "")
    out, err = capsys.readouterr()
    assert out == "" and err == f"factory-job-session: factory parallel {REFUSAL[:300]}\n"
    w = World(mode="broken", jobs={JOB: ("build", "free")})
    monkeypatch.setattr(js, "subprocess", w.ns())
    assert js.room(JOB) == (True, 0, "") and capsys.readouterr().err == ""


def test_the_jobs_own_lease_never_blocks_it(js, monkeypatch, capsys):
    """The job's own session may hold the lease already (it claimed after an
    earlier prompt): that is not another job."""
    w = World(jobs={JOB: ("build", "other")})
    assert opened(js, w, monkeypatch, capsys)[0] == 0


def test_mode_on_leaves_the_count_to_the_helper(js, monkeypatch, capsys):
    """Mode on: `F active` and `F claim` admit jobs (slots, usage, overlap);
    the opener asks nothing more and makes no list call."""
    w = World(mode="on", jobs={JOB: ("build", "free"), JOB2: ("review", "other")})
    code, got = opened(js, w, monkeypatch, capsys)
    assert code == 0 and got["action"] == "started"
    assert w.helper_calls() == [["parallel"], ["--read-only", "profile", JOB],
                                ["--read-only", "show", JOB], ["handoff", JOB]]


def test_a_failed_list_sends_nothing(js, monkeypatch, capsys):
    w = World(list_rc=4)
    code, got = opened(js, w, monkeypatch, capsys)
    assert code == 4 and got["action"] == "none" and "factory list exit 4" in got["why"]
    assert w.acts() == []


@pytest.mark.parametrize("out", ["not json", '{"jobs": [{"phase": "build"}]}', '{"jobs": 3}',
                                 "job-x build round=1 pr=- home=mini lease=other"])
def test_a_list_this_file_cannot_read_sends_nothing(js, monkeypatch, capsys, out):
    """GOO-891: the one-job check reads `list --json`; output of another
    shape (an old helper's text lines, a damaged document) is a failed list,
    never "no other job runs"."""
    w = World()
    w.list_out = out
    code, got = opened(js, w, monkeypatch, capsys)
    assert code == 4 and got["action"] == "none" and "cannot read" in got["why"]
    assert w.acts() == []


# -------------------------------------------------------- close-finished --

def finished_world(js, monkeypatch, capsys, phases):
    """Sessions for JOB and JOB2, idle; the helper lists `phases`."""
    w = World()
    names = [with_session(js, w, monkeypatch, capsys, j) for j in (JOB, JOB2)]
    w.jobs = dict(phases)
    w.calls.clear()
    return w, names


@pytest.mark.parametrize("phase", ["merged", "closed", "abandoned"])
def test_close_finished_closes_the_session_of_a_finished_job(js, monkeypatch, capsys, phase):
    w, (n1, n2) = finished_world(js, monkeypatch, capsys, {JOB: (phase, "-"), JOB2: ("pr-open", "-")})
    code, out = run(js, w, monkeypatch, capsys, "close-finished")
    assert code == 0 and out.splitlines() == [f"closed {n1} (job {JOB}, {phase})"]
    assert w.acts() == [["agent", "prompt", n1, "/exit"], ["workspace", "close", "w1"]]
    assert list(w.agents) == [n2] and [x["label"] for x in w.workspaces] == [n2]
    assert list(record(js)) == [JOB2]


@pytest.mark.parametrize("phase", ["spec", "build", "review", "approve", "pushed", "pr-open",
                                   "escalated", "blocked"])
def test_close_finished_keeps_the_sessions_of_unfinished_jobs(js, monkeypatch, capsys, phase):
    w, _ = finished_world(js, monkeypatch, capsys, {JOB: (phase, "-"), JOB2: (phase, "-")})
    code, out = run(js, w, monkeypatch, capsys, "close-finished")
    assert code == 0 and out == "" and w.acts() == [] and len(record(js)) == 2


@pytest.mark.parametrize("phase", ["pr-open", "escalated", "blocked"])
def test_close_finished_closes_a_parked_session_after_the_grace(js, monkeypatch, capsys, phase):
    """The first pass that sees the job parked stamps the record; the
    session is closed once PARKED_GRACE has passed, never before."""
    w, (n1, n2) = finished_world(js, monkeypatch, capsys, {JOB: (phase, "-"), JOB2: ("build", "free")})
    t0 = CLOCK[0]
    try:
        code, out = run(js, w, monkeypatch, capsys, "close-finished")
        assert code == 0 and out == "" and w.acts() == []
        assert record(js)[JOB]["parked_since"] == t0 and "parked_since" not in record(js)[JOB2]
        CLOCK[0] = t0 + js.PARKED_GRACE - 1
        code, out = run(js, w, monkeypatch, capsys, "close-finished")
        assert code == 0 and out == "" and w.acts() == [] and record(js)[JOB]["parked_since"] == t0
        CLOCK[0] = t0 + js.PARKED_GRACE
        code, out = run(js, w, monkeypatch, capsys, "close-finished", "--dry-run")
        assert out.splitlines() == [f"would close {n1} (job {JOB}, {phase})"] and w.acts() == []
        code, out = run(js, w, monkeypatch, capsys, "close-finished")
        assert code == 0 and out.splitlines() == [f"closed {n1} (job {JOB}, {phase})"]
        assert w.acts() == [["agent", "prompt", n1, "/exit"], ["workspace", "close", "w1"]]
        assert list(record(js)) == [JOB2]
    finally:
        CLOCK[0] = t0


def test_a_job_that_leaves_parked_starts_its_grace_afresh(js, monkeypatch, capsys):
    w, _ = finished_world(js, monkeypatch, capsys, {JOB: ("escalated", "-")})
    t0 = CLOCK[0]
    try:
        run(js, w, monkeypatch, capsys, "close-finished")
        assert "parked_since" in record(js)[JOB]
        w.jobs = {JOB: ("build", "other")}
        CLOCK[0] = t0 + js.PARKED_GRACE
        code, out = run(js, w, monkeypatch, capsys, "close-finished")
        assert out == "" and w.acts() == [] and "parked_since" not in record(js)[JOB]
        w.jobs = {JOB: ("pr-open", "-")}
        run(js, w, monkeypatch, capsys, "close-finished")
        assert w.acts() == [] and record(js)[JOB]["parked_since"] == CLOCK[0]
    finally:
        CLOCK[0] = t0


@pytest.mark.parametrize("status", ["working", "blocked", "unknown"])
def test_a_parked_session_whose_agent_is_busy_stays(js, monkeypatch, capsys, status):
    w, (n1, _) = finished_world(js, monkeypatch, capsys, {JOB: ("escalated", "-")})
    t0 = CLOCK[0]
    try:
        run(js, w, monkeypatch, capsys, "close-finished")
        w.agents[n1]["agent_status"] = status
        CLOCK[0] = t0 + js.PARKED_GRACE
        code, out = run(js, w, monkeypatch, capsys, "close-finished")
        assert out.splitlines() == [f"left alone {n1} (job {JOB}, escalated): the agent is {status}"]
        assert w.acts() == [] and JOB in record(js)
    finally:
        CLOCK[0] = t0


def test_a_dry_run_never_stamps_a_parked_job(js, monkeypatch, capsys):
    w, _ = finished_world(js, monkeypatch, capsys, {JOB: ("pr-open", "-")})
    before = js.STATE.read_text()
    code, out = run(js, w, monkeypatch, capsys, "close-finished", "--dry-run")
    assert code == 0 and out == "" and js.STATE.read_text() == before


def stamp_parked(js, value, job=JOB):
    """Write `value` as the job's `parked_since` in the record."""
    jobs = js.read_state()
    jobs[job]["parked_since"] = value
    js.write_state(jobs)


@pytest.mark.parametrize("bad", [float("nan"), float("inf"), -1, 10**400, "future", True, "2026-12-01"])
def test_an_unusable_parked_since_is_stamped_again(js, monkeypatch, capsys, bad):
    """A stamp that is not a finite time in the past (NaN, inf, a future
    time, a bool, a string) counts as none: the pass stamps it again and
    closes nothing."""
    w, _ = finished_world(js, monkeypatch, capsys, {JOB: ("escalated", "-")})
    t0 = CLOCK[0]
    try:
        CLOCK[0] = t0 + js.PARKED_GRACE
        stamp_parked(js, CLOCK[0] + 3600 if bad == "future" else bad)
        code, out = run(js, w, monkeypatch, capsys, "close-finished")
        assert code == 0 and out == "" and w.acts() == []
        assert record(js)[JOB]["parked_since"] == CLOCK[0]
        before = js.STATE.read_text()
        stamp_parked(js, CLOCK[0] + 3600 if bad == "future" else bad)
        dry = js.STATE.read_text()
        run(js, w, monkeypatch, capsys, "close-finished", "--dry-run")
        assert js.STATE.read_text() == dry != before
    finally:
        CLOCK[0] = t0


def test_open_drops_parked_since(js, monkeypatch, capsys):
    """A job dispatched again starts its grace afresh: `open` rewrites the
    record without the stamp, whether it prompts the job's agent or makes
    a new workspace."""
    w = World()
    with_session(js, w, monkeypatch, capsys)
    stamp_parked(js, CLOCK[0])
    code, got = opened(js, w, monkeypatch, capsys)
    assert code == 0 and got["action"] == "prompted" and "parked_since" not in record(js)[JOB]
    stamp_parked(js, CLOCK[0])
    w.agents.clear()
    w.workspaces.clear()
    code, got = opened(js, w, monkeypatch, capsys)
    assert code == 0 and got["action"] == "started" and "parked_since" not in record(js)[JOB]


def test_a_parked_job_whose_workspace_is_gone_is_forgotten(js, monkeypatch, capsys):
    """Past its grace, a parked job whose recorded workspace is gone is
    dropped from the record, as a finished job's is, and nothing is asked
    of herdr."""
    w, (n1, _) = finished_world(js, monkeypatch, capsys, {JOB: ("pr-open", "-")})
    t0 = CLOCK[0]
    try:
        run(js, w, monkeypatch, capsys, "close-finished")
        del w.agents[n1]
        w.workspaces = [x for x in w.workspaces if x["workspace_id"] != "w1"]
        CLOCK[0] = t0 + js.PARKED_GRACE
        code, out = run(js, w, monkeypatch, capsys, "close-finished")
        assert code == 0 and out == "" and w.acts() == [] and JOB not in record(js)
    finally:
        CLOCK[0] = t0


def test_close_finished_never_touches_agents_it_did_not_record(js, monkeypatch, capsys):
    """Only the record decides. Other agents stay, whatever they are called:
    the loops, the owner's own `job-712`, and an agent that carries the
    `fjob-` prefix but was not made by `open`."""
    w, (n1, n2) = finished_world(js, monkeypatch, capsys, {JOB: ("merged", "-"), JOB2: ("merged", "-")})
    others = {"factory": "wF", "merge": "wM", "job-712": "wF", "fjob-mine-0000": "wO"}
    for name, wid in others.items():
        w.agents[name] = {"agent_status": "idle", "workspace_id": wid}
    w.workspaces += [{"workspace_id": "wF", "label": "factory", "pane_count": 2, "panes": []},
                     {"workspace_id": "wM", "label": "merge", "pane_count": 1, "panes": []},
                     {"workspace_id": "wO", "label": "fjob-mine-0000", "pane_count": 1, "panes": []}]
    w.jobs["2026-11-01-mine"] = ("merged", "-")
    code, out = run(js, w, monkeypatch, capsys, "close-finished")
    assert code == 0 and len(out.splitlines()) == 2
    assert sorted(w.agents) == sorted(others)
    assert sorted(x["workspace_id"] for x in w.workspaces) == ["wF", "wM", "wO"]
    closed = [c[2] for c in w.herdr_calls() if c[:2] == ["workspace", "close"]]
    assert sorted(closed) == ["w1", "w2"]
    assert {p[0] for p in w.prompts()} == {n1, n2}


@pytest.mark.parametrize("status", ["working", "blocked", "unknown"])
def test_close_finished_leaves_a_busy_session_for_a_later_run(js, monkeypatch, capsys, status):
    w, (n1, _) = finished_world(js, monkeypatch, capsys, {JOB: ("merged", "-")})
    w.agents[n1]["agent_status"] = status
    code, out = run(js, w, monkeypatch, capsys, "close-finished")
    assert code == 0 and out.splitlines() == [f"left alone {n1} (job {JOB}, merged): the agent is {status}"]
    assert w.acts() == [] and JOB in record(js)
    w.agents[n1]["agent_status"] = "idle"
    code, out = run(js, w, monkeypatch, capsys, "close-finished")
    assert out.splitlines() == [f"closed {n1} (job {JOB}, merged)"]


def test_close_finished_leaves_a_workspace_the_owner_also_uses(js, monkeypatch, capsys):
    """Another agent in the job's workspace, or a second pane: not closed."""
    w, (n1, n2) = finished_world(js, monkeypatch, capsys, {JOB: ("merged", "-"), JOB2: ("closed", "-")})
    w.agents["scratch"] = {"agent_status": "idle", "workspace_id": "w1"}
    w.workspaces[1]["pane_count"] = 2
    code, out = run(js, w, monkeypatch, capsys, "close-finished")
    assert out.splitlines() == [
        f"left alone {n2} (job {JOB2}, closed): its workspace has 2 panes",
        f"left alone {n1} (job {JOB}, merged): another agent runs in its workspace"] or out.splitlines() == [
        f"left alone {n1} (job {JOB}, merged): another agent runs in its workspace",
        f"left alone {n2} (job {JOB2}, closed): its workspace has 2 panes"]
    assert w.acts() == [] and len(record(js)) == 2


@pytest.mark.parametrize("status", ["idle", "working"])
def test_close_finished_keeps_the_record_of_a_renamed_live_session(js, monkeypatch, capsys, status):
    """GOO-1067: the owner renamed the workspace and the job's agent still
    runs in it. It is never closed, and its record stays, so that gc keeps
    the worktree the agent runs in. Once the agent left, the record goes."""
    monkeypatch.setattr(F, "FACTORY", js.STATE.parent)
    w, (n1, _) = finished_world(js, monkeypatch, capsys, {JOB: ("merged", "-")})
    w.agents[n1]["agent_status"] = status
    w.workspaces[0]["label"] = "mine now"
    before = js.STATE.read_text()
    for dry in (("--dry-run",), ()):
        code, out = run(js, w, monkeypatch, capsys, "close-finished", *dry)
        assert code == 0 and w.acts() == []
        assert out.splitlines() == [f"left alone {n1} (job {JOB}, merged): its workspace was renamed"]
        assert js.STATE.read_text() == before and JOB in F.recorded_sessions()
    del w.agents[n1]
    code, out = run(js, w, monkeypatch, capsys, "close-finished")
    assert code == 0 and out == "" and w.acts() == []
    assert len(w.workspaces) == 2 and JOB not in F.recorded_sessions()


def test_close_finished_forgets_a_workspace_id_another_agent_uses(js, monkeypatch, capsys):
    """The recorded id now carries another label and the job's agent is not
    in it (herdr gave the id to another workspace): left open, forgotten."""
    w, (n1, _) = finished_world(js, monkeypatch, capsys, {JOB: ("merged", "-")})
    del w.agents[n1]
    w.agents["scratch"] = {"agent_status": "idle", "workspace_id": "w1"}
    w.workspaces[0]["label"] = "mine now"
    code, out = run(js, w, monkeypatch, capsys, "close-finished")
    assert code == 0 and out == "" and w.acts() == []
    assert len(w.workspaces) == 2 and JOB not in record(js)


def test_close_finished_closes_a_workspace_whose_agent_already_left(js, monkeypatch, capsys):
    w, (n1, _) = finished_world(js, monkeypatch, capsys, {JOB: ("abandoned", "-")})
    del w.agents[n1]
    code, out = run(js, w, monkeypatch, capsys, "close-finished")
    assert out.splitlines() == [f"closed {n1} (job {JOB}, abandoned)"]
    assert w.acts() == [["workspace", "close", "w1"]]


def test_close_finished_never_closes_a_live_agent(js, monkeypatch, capsys):
    """`/exit` is asked first. An agent still there after EXIT_WAIT is left
    alone with its workspace, and the record stays for a later run: closing
    now would end a live claude. Nothing is signalled."""
    w, (n1, _) = finished_world(js, monkeypatch, capsys, {JOB: ("merged", "-")})
    w.exits = False
    code, out = run(js, w, monkeypatch, capsys, "close-finished")
    assert out.splitlines() == [f"left alone {n1} (job {JOB}, merged): the agent did not leave after /exit"]
    assert w.acts() == [["agent", "prompt", n1, "/exit"]]
    assert w.herdr_calls().count(["agent", "list"]) >= js.EXIT_WAIT
    assert JOB in record(js) and len(w.workspaces) == 2


def test_close_finished_dry_run_closes_nothing(js, monkeypatch, capsys):
    w, (n1, _) = finished_world(js, monkeypatch, capsys, {JOB: ("merged", "-")})
    before = js.STATE.read_text()
    code, out = run(js, w, monkeypatch, capsys, "close-finished", "--dry-run")
    assert code == 0 and out.splitlines() == [f"would close {n1} (job {JOB}, merged)"]
    assert w.acts() == [] and js.STATE.read_text() == before


def test_close_finished_with_herdr_down_or_no_list_closes_nothing(js, monkeypatch, capsys):
    w, _ = finished_world(js, monkeypatch, capsys, {JOB: ("merged", "-")})
    w.down = True
    code, out = run(js, w, monkeypatch, capsys, "close-finished")
    assert code == 4 and out.strip() == "herdr is not reachable; nothing closed" and len(record(js)) == 2
    w.down, w.list_rc = False, 4   # the helper's offline cache is not trusted to close
    code, out = run(js, w, monkeypatch, capsys, "close-finished")
    assert code == 4 and out.strip() == "factory list failed; nothing closed"
    assert w.acts() == [] and len(record(js)) == 2


def test_close_finished_keeps_a_job_the_list_does_not_have(js, monkeypatch, capsys):
    w, _ = finished_world(js, monkeypatch, capsys, {})
    code, out = run(js, w, monkeypatch, capsys, "close-finished")
    assert code == 0 and out == "" and w.acts() == [] and len(record(js)) == 2


@pytest.mark.parametrize("cmd", [["close-finished"], ["label"], ["status", "--strays"]],
                         ids=["close-finished", "label", "strays"])
def test_close_finished_with_no_record_calls_nothing(js, monkeypatch, capsys, tmp_path, cmd):
    """No job session was ever opened: no herdr call, no helper call and no
    file (the watchdog's differential against the old watchdog relies on
    it). The same holds for `label` and `status --strays`, which the
    watchdog runs next."""
    w = World(agents={"job-712": {"agent_status": "idle", "workspace_id": "wF"}},
              workspaces=[{"workspace_id": "wF", "label": "factory", "panes": []}])
    code, out = run(js, w, monkeypatch, capsys, *cmd)
    assert code == 0 and out == "" and w.calls == []
    assert sorted(p.name for p in tmp_path.iterdir()) == []


def test_the_only_close_is_herdrs_workspace_close_and_nothing_is_signalled():
    """The script's one closing call is `herdr workspace close <recorded
    id>`; like the watchdog it has no signal, kill or terminate call."""
    code = re.sub(r'"""[\s\S]*?"""', "", JS_PATH.read_text())
    for word in ("os.kill", "killpg", ".kill(", ".terminate(", "signal", "pkill", "killall",
                 '"agent", "stop"', '"agent", "kill"', '"pane", "close"', '"server"'):
        assert word not in code, word
    assert code.count('"workspace", "close"') == 1
    assert 'herdr("workspace", "close", wid)' in code


# ------------------------------------------------------------------ status --

def test_status_only_reads(js, monkeypatch, capsys):
    w = World()
    name = with_session(js, w, monkeypatch, capsys)
    before = js.STATE.read_text()
    code, out = run(js, w, monkeypatch, capsys, "status")
    rows = json.loads(out)["sessions"]
    assert code == 0 and [(r["job"], r["agent"], r["state"], r["workspace"]) for r in rows] == \
        [(JOB, name, "idle", True)]
    assert w.acts() == [] and js.STATE.read_text() == before
    del w.agents[name]
    assert json.loads(run(js, w, monkeypatch, capsys, "status", JOB)[1])["sessions"][0]["state"] == "no agent"
    assert json.loads(run(js, w, monkeypatch, capsys, "status", JOB2)[1])["sessions"] == []
    w.down = True
    code, out = run(js, w, monkeypatch, capsys, "status")
    assert code == 4 and "herdr is not reachable" in out


def test_goo1069_status_shows_when_a_parked_session_may_close(js, monkeypatch, capsys):
    """GOO-1069: status did not show parked_since, so the owner could not
    see when a parked job's session would close. A valid stamp now shows,
    with closes_after = parked_since + PARKED_GRACE; an unusable one does
    not. status still writes nothing."""
    w = World()
    with_session(js, w, monkeypatch, capsys)
    doc = json.loads(js.STATE.read_text())
    doc["jobs"][JOB]["parked_since"] = 1000.0
    js.STATE.write_text(json.dumps(doc))
    before = js.STATE.read_text()
    row = json.loads(run(js, w, monkeypatch, capsys, "status", JOB)[1])["sessions"][0]
    assert (row["parked_since"], row["closes_after"]) == (1000.0, 1000.0 + js.PARKED_GRACE)
    assert js.STATE.read_text() == before
    for bad in (True, "1000", None, -1, 10**400, float("nan")):
        doc["jobs"][JOB]["parked_since"] = bad
        js.STATE.write_text(json.dumps(doc))
        row = json.loads(run(js, w, monkeypatch, capsys, "status", JOB)[1])["sessions"][0]
        assert "parked_since" not in row and "closes_after" not in row, (bad, row)


@pytest.mark.parametrize("doc", ['{"jobs": [1]}', '{"jobs": "x"}', '{"jobs": 3}', '[1]', '{"jobs": null}'])
def test_goo1069_read_state_of_an_odd_record_file_is_empty(js, doc):
    """GOO-1069: read_state crashed (AttributeError) on `{"jobs": [1]}`."""
    js.STATE.parent.mkdir(parents=True, exist_ok=True)
    js.STATE.write_text(doc)
    assert js.read_state() == {}


def test_strays_reports_drift_and_changes_nothing(js, monkeypatch, capsys):
    w = World()
    name = with_session(js, w, monkeypatch, capsys)
    before = js.STATE.read_text()
    assert run(js, w, monkeypatch, capsys, "status", "--strays") == (0, "")
    w.workspaces += [{"workspace_id": "w7", "label": "merge", "pane_count": 2},
                     {"workspace_id": "w8", "label": "merge", "pane_count": 1},
                     {"workspace_id": "w9", "label": "fjob-old-job-0000", "pane_count": 1}]
    code, out = run(js, w, monkeypatch, capsys, "status", "--strays")
    assert code == 0 and out.splitlines() == [
        "stray workspace fjob-old-job-0000 (w9): no job session record names it",
        "duplicate label merge: w7, w8"]
    w.workspaces = [x for x in w.workspaces if x["workspace_id"] != "w1"]
    code, out = run(js, w, monkeypatch, capsys, "status", "--strays")
    assert out.splitlines()[-1] == f"stray record {name} (job {JOB}): its workspace is gone"
    assert w.acts() == [] and w.helper_calls() == [] and js.STATE.read_text() == before
    w.down = True
    code, out = run(js, w, monkeypatch, capsys, "status", "--strays")
    assert code == 4 and "herdr is not reachable" in out


@pytest.mark.parametrize("label, want", [("renamed", "is labelled 'renamed'"),
                                         (None, "has no label")], ids=["relabelled", "no-label"])
def test_strays_tells_a_relabelled_workspace_from_a_gone_one(js, monkeypatch, capsys, label, want):
    w = World()
    name = with_session(js, w, monkeypatch, capsys)
    ws = next(x for x in w.workspaces if x["workspace_id"] == "w1")
    ws.pop("label")
    if label is not None:
        ws["label"] = label
    code, out = run(js, w, monkeypatch, capsys, "status", "--strays")
    assert code == 0 and out.splitlines() == [f"stray record {name} (job {JOB}): its workspace w1 {want}"]


def test_strays_reports_a_record_with_an_unusable_workspace_id_as_gone(js, monkeypatch, capsys):
    w = World()
    name = with_session(js, w, monkeypatch, capsys)
    got = json.loads(js.STATE.read_text())
    got["jobs"][JOB]["workspace_id"] = ["w1"]      # a hand-edited record
    js.STATE.write_text(json.dumps(got))
    code, out = run(js, w, monkeypatch, capsys, "status", "--strays")
    assert code == 0 and out.splitlines() == [
        f"stray workspace {name} (w1): no job session record names it",
        f"stray record {name} (job {JOB}): its workspace is gone"]


def test_strays_names_only_the_unrecorded_copy_of_a_duplicate_job_label(js, monkeypatch, capsys):
    w = World()
    name = with_session(js, w, monkeypatch, capsys)
    w.workspaces.append({"workspace_id": "w9", "label": name, "pane_count": 1})
    code, out = run(js, w, monkeypatch, capsys, "status", "--strays")
    assert code == 0 and out.splitlines() == [
        f"duplicate label {name}: w1, w9",
        f"stray workspace {name} (w9): no job session record names it"]


# ------------------------------------------------------------------- label --

def test_open_labels_the_workspace_as_dispatched(js, monkeypatch, capsys):
    w = World()
    code, got = opened(js, w, monkeypatch, capsys)
    assert code == 0 and w.meta == {"w1": {"phase": "dispatched"}}
    w.agents[got["agent"]]["agent_status"] = "idle"
    w.meta.clear()
    code, got = opened(js, w, monkeypatch, capsys)
    assert got["action"] == "prompted" and w.meta == {"w1": {"phase": "dispatched"}}


def test_a_failed_label_never_fails_open(js, monkeypatch, capsys):
    w = World(fail={"workspace report-metadata"})
    code, got = opened(js, w, monkeypatch, capsys)
    assert code == 0 and got["action"] == "started" and w.meta == {}


def test_a_report_waits_at_most_report_timeout(js, monkeypatch, capsys):
    """A display-only report holds the lock briefly: its herdr call has its
    own short timeout, and the calls that act keep HERDR_TIMEOUT."""
    w = World()
    code, got = opened(js, w, monkeypatch, capsys)
    assert code == 0 and js.REPORT_TIMEOUT == 10
    assert [t for c, t in zip(w.calls, w.timeouts) if c[1:3] == ["workspace", "report-metadata"]] == [10]
    assert {t for c, t in zip(w.calls, w.timeouts)
            if c[0] == "herdr" and c[1:3] != ["workspace", "report-metadata"]} == {js.HERDR_TIMEOUT}


def test_open_labels_no_workspace_that_is_not_the_jobs_own(js, monkeypatch, capsys):
    """The owner relabelled the job's workspace: the agent is still prompted,
    but the workspace gets no token."""
    w = World()
    name = with_session(js, w, monkeypatch, capsys)
    w.workspaces[0]["label"] = "mine now"
    w.meta.clear()
    code, got = opened(js, w, monkeypatch, capsys)
    assert code == 0 and got["action"] == "prompted" and got["agent"] == name
    assert w.meta == {}


def test_label_reports_issue_phase_and_pr(js, monkeypatch, capsys):
    w, (n1, n2) = finished_world(js, monkeypatch, capsys, {JOB: ("pr-open", "-"), JOB2: ("build", "free")})
    w.prs, w.linear = {JOB: 2437}, {JOB: "GOO-609"}
    before = js.STATE.read_text()
    code, out = run(js, w, monkeypatch, capsys, "label")
    assert code == 0 and out == "" and w.acts() == [] and js.STATE.read_text() == before
    assert w.meta == {"w1": {"issue": "GOO-609", "phase": "pr-open", "pr": "#2437"},
                      "w2": {"issue": "-", "phase": "build", "pr": "-"}}


def test_label_dry_run_reports_nothing(js, monkeypatch, capsys):
    w, (n1, n2) = finished_world(js, monkeypatch, capsys, {JOB: ("build", "free")})
    w.meta.clear()
    code, out = run(js, w, monkeypatch, capsys, "label", "--dry-run")
    assert code == 0 and w.meta == {}
    assert out.splitlines() == [f"would label {n1}: issue=- phase=build pr=-"]


def test_label_skips_a_workspace_that_is_not_the_jobs_own(js, monkeypatch, capsys):
    """A relabelled or closed workspace gets no token; a failed report is one line."""
    w, (n1, n2) = finished_world(js, monkeypatch, capsys, {JOB: ("build", "free"), JOB2: ("build", "free")})
    w.workspaces[0]["label"] = "mine now"
    w.meta.clear()
    w.fail = {"workspace report-metadata"}
    code, out = run(js, w, monkeypatch, capsys, "label")
    assert code == 0 and w.meta == {}
    assert out.splitlines() == [f"not labelled {n2} (job {JOB2}): herdr workspace report-metadata failed"]


def test_label_with_herdr_down_or_no_list_reports_nothing(js, monkeypatch, capsys):
    w, _ = finished_world(js, monkeypatch, capsys, {JOB: ("build", "free")})
    w.meta.clear()
    w.list_rc = 4
    code, out = run(js, w, monkeypatch, capsys, "label")
    assert code == 4 and "factory list failed" in out and w.meta == {}
    w.down = True
    code, out = run(js, w, monkeypatch, capsys, "label")
    assert code == 4 and "herdr is not reachable" in out


LIST = ["--read-only", "list", "--json"]


def test_goo1069_label_reuses_the_list_close_finished_read(js, monkeypatch, capsys):
    """GOO-1069 (item 6): the watchdog runs close-finished, then label; label
    reads the list close-finished kept instead of asking Linear again."""
    w, _ = finished_world(js, monkeypatch, capsys, {JOB: ("build", "free"), JOB2: ("pr-open", "-")})
    w.prs = {JOB2: 7}
    w.meta.clear()
    assert run(js, w, monkeypatch, capsys, "close-finished") == (0, "")
    assert w.helper_calls().count(LIST) == 1
    assert run(js, w, monkeypatch, capsys, "label") == (0, "")
    assert w.helper_calls().count(LIST) == 1
    assert w.meta["w2"] == {"issue": "-", "phase": "pr-open", "pr": "#7"}


@pytest.mark.parametrize("how", ["old", "future", "odd", "none", "dry"])
def test_goo1069_label_asks_again_without_a_fresh_kept_list(js, monkeypatch, capsys, how):
    """A kept list past LIST_REUSE (or stamped later than now), one this file
    cannot read, none, or a dry close-finished (which keeps nothing): label
    asks the helper."""
    w, _ = finished_world(js, monkeypatch, capsys, {JOB: ("build", "free")})
    assert run(js, w, monkeypatch, capsys, "close-finished", *(["--dry-run"] if how == "dry" else [])) == (0, "")
    kept = js.list_cache()
    assert kept.exists() == (how != "dry")
    if how == "old":
        monkeypatch.setattr(js.time, "time", lambda: CLOCK[0] + js.LIST_REUSE + 1)
    elif how == "future":
        monkeypatch.setattr(js.time, "time", lambda: CLOCK[0] - 5)
    elif how == "odd":
        kept.write_text('{"at": "x", "out": 3}')
    elif how == "none":
        kept.unlink()
    w.calls.clear()
    assert run(js, w, monkeypatch, capsys, "label") == (0, "")
    assert w.helper_calls() == [LIST]


@pytest.mark.parametrize("argv", [[], ["open"], ["open", "a", "b"], ["close"], ["status", "a", "b"],
                                  ["close-finished", "x"], ["status", "--dry-run"], ["label", "x"],
                                  ["status", "--strays", "--dry-run"], ["status", "--strays", "x"]])
def test_usage(js, monkeypatch, capsys, argv):
    w = World()
    code, out = run(js, w, monkeypatch, capsys, *argv)
    assert code == 2 and out == "" and w.calls == []


# ------------------------------------------------- the files around the script --

def test_script_parses_with_python_3_9_grammar_and_uses_only_the_standard_library():
    tree = ast.parse(JS_PATH.read_text(), feature_version=(3, 9))
    ast.parse(Path(__file__).read_text(), feature_version=(3, 9))
    mods = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            mods |= {a.name.split(".")[0] for a in node.names}
        elif isinstance(node, ast.ImportFrom):
            mods.add((node.module or "").split(".")[0])
    assert mods <= {"__future__", "datetime", "fcntl", "hashlib", "json", "math", "os", "re", "subprocess",
                    "sys", "time", "pathlib"}
    assert os.access(JS_PATH, os.X_OK)


def test_the_watchdog_states_its_one_exception():
    """factory-up's own rule, updated to the one exception: it closes the
    sessions of finished jobs, through this script only."""
    doc = " ".join(ast.get_docstring(ast.parse(UP_PATH.read_text())).split())
    assert "It never kills anything, and it closes nothing, with one exception: the sessions of finished and long-parked jobs." in doc
    assert "`factory-job-session close-finished`" in doc and "`herdr workspace close`" in doc
    assert "no agent or workspace that the record does not name is ever closed" in doc
    src = UP_PATH.read_text()
    assert src.count('"factory-job-session"') == 1 and '"close-finished"' in src


def test_the_guard_lets_a_session_run_the_opener_and_still_denies_hand_built_prompts():
    """The skill's dispatch runs the opener by path. gh-guard is unchanged:
    it allows that call, and still denies a herdr prompt, typed by hand,
    that names the helper or holds an owner answer."""
    for cmd in (f"~/.claude/factory/bin/factory-job-session open {JOB}",
                f"~/.claude/factory/bin/factory-job-session open {JOB} --dry-run",
                "~/.claude/factory/bin/factory-job-session status",
                f"~/.claude/factory/bin/factory release {JOB}"):
        assert G.verdict(cmd, "/repo") is None, cmd
    for cmd in (f'herdr agent prompt fjob-x "run ~/.claude/factory/bin/factory claim {JOB}"',
                f'herdr agent prompt fjob-x "$F claim {JOB}"',
                'herdr agent prompt fjob-x "owner: GOO-1 approve"',
                f'~/.claude/factory/bin/factory-job-session open {JOB}; herdr agent prompt fjob-x "owner: GOO-1 yes"'):
        assert G.verdict(cmd, "/repo") is not None, cmd


def test_skill_dispatches_instead_of_driving():
    """The swe-factory skill: `/swe-factory next` hands every job it takes
    to the job's own session (the opener, which hands the lease over; never
    a release first), in each of the four places it used to drive one; the
    job session claims the lease."""
    # GOO-881: SKILL.md routes and holds the inputs; job.md, loop.md and
    # reference.md hold the rest.
    folder = BIN.parent.parent / "skills" / "swe-factory"
    router, job, loop, ref = ((folder / f).read_text() for f in ("SKILL.md", "job.md", "loop.md", "reference.md"))
    flat = " ".join("\n".join((router, job, loop, ref)).split())
    auto = " ".join(loop.split("## Autonomous mode", 1)[1].split())
    assert "`/swe-factory resume <job-id> --unattended`" in " ".join(
        router.split("## Inputs", 1)[1].split())
    d = auto.split("**Dispatch: one session per job.**", 1)[1].split("2. **Check the usage budget**", 1)[0]
    assert "`~/.claude/factory/bin/factory-job-session open <id>`" in d
    assert "never `F release` it first" in d and "(`F handoff <id>`)" in d
    assert "`F release <id>`" not in d
    assert '"stuck": true' in d and '"notify": true' in d and "push notification" in d
    lease = " ".join(ref.split("- **The lease.**", 1)[1].split("- **Public text", 1)[0].split())
    assert "`F handoff`" in lease and "hands out no second job" in lease
    assert "Never drive a job in the loop's own session" in d
    assert "never build a `herdr` command yourself" in d
    for row in ("exit 0", "exit 3", "exit 4", "exit 1 or 2"):
        assert row in d, row
    # GOO-899: no session for a job whose profile does not load; the helper
    # skips a job whose repo folder is missing before that (`skipped`).
    assert "the job's repo profile does not load or names no folder on this Mac" in d
    assert "`F active` already skips such a job" in d
    assert "Jobs under `skipped`" in auto and "repo folder not on this Mac" in auto
    assert "exit 0 → dispatch the printed job (Dispatch, below)" in auto
    assert auto.count("(Dispatch, step 1)") >= 3    # wake, reopen, a new job
    assert "A job was dispatched → wake in 300 seconds." in auto
    res = " ".join(job.split("### Resuming a job", 1)[1].split())
    assert "**A dispatched job session.**" in res and "`/swe-factory resume <job-id> --unattended`" in res
    assert "Wait 60 seconds and run `F claim <id>` once more" in res
    assert "`factory-job-session status`" in flat
    # the owner's own run still drives its job in that session
    assert "A manual `/swe-factory <request>` or `/swe-factory resume <job-id>` drives its job in the session it was typed in" in flat


# -------------------------------------------------------- a real process --

def test_real_process_with_no_record_is_silent_and_writes_nothing(tmp_path):
    """The script as the watchdog runs it, HOME in a tmp folder and the
    sandbox fake bin first on PATH: no record, so no herdr call, no output
    and no file under the home."""
    fake = sandbox_guard.make_fake_bin(tmp_path / "fakebin")
    home = tmp_path / "home"
    (home / ".claude" / "factory").mkdir(parents=True)
    env = sandbox_guard.env_with(fake, {**os.environ, "HOME": str(home), "PYTHONDONTWRITEBYTECODE": "1"})
    assert sandbox_guard.problems(env) == []
    for cmd in (["close-finished"], ["label"], ["status", "--strays"]):
        r = subprocess.run([sys.executable, str(JS_PATH), *cmd], env=env,
                           capture_output=True, text=True, timeout=60)
        assert (r.returncode, r.stdout, r.stderr) == (0, "", ""), cmd
        assert (fake / "calls.log").read_text() == "", cmd
        assert sorted(str(p.relative_to(home)) for p in home.rglob("*")) == [".claude", ".claude/factory"]
    # herdr down (the fake exits 1): open reports it, exit 4, and writes only its lock
    r = subprocess.run([sys.executable, str(JS_PATH), "open", JOB], env=env,
                       capture_output=True, text=True, timeout=60)
    assert r.returncode == 4 and json.loads(r.stdout)["why"] == "herdr is not reachable"
    assert (fake / "calls.log").read_text().splitlines() == ["herdr agent list", "herdr workspace list"] * 2
    assert not (home / ".claude" / "factory" / "job-sessions.json").exists()


def test_close_finished_requires_valid_inventory_after_exit(js, monkeypatch, capsys):
    w, (name, _) = finished_world(js, monkeypatch, capsys, {JOB: ("merged", "-")})
    herdr = w.herdr

    def lose_inventory(args):
        if args == ["agent", "list"] and name not in w.agents:
            return w._ok({"result": {}})
        return herdr(args)

    monkeypatch.setattr(w, "herdr", lose_inventory)
    run(js, w, monkeypatch, capsys, "close-finished")
    assert w.acts() == [["agent", "prompt", name, "/exit"]]
    assert JOB in record(js)


# ------------------------------------------- unnamed panes (GOO-1027) --
# A pane the owner opens by hand has no `name`: herdr's `agent list` leaves
# the key out (2026-12-10: 16 of 49 agents). The opener used to read that as
# "herdr is not reachable" and opened and closed nothing, on every run.

UNNAMED_SHAPES = {
    "key left out": {"agent_status": "idle", "workspace_id": "wU"},
    "name is null": {"name": None, "agent_status": "working", "workspace_id": "wU"},
    "name is a number": {"name": 7, "agent_status": "blocked", "workspace_id": "wU"},
    "no workspace either": {"agent_status": "idle"},
}


def unnamed_panes():
    """Four hand-opened panes in a workspace of their own, `wU`, as herdr lists them."""
    return list(UNNAMED_SHAPES.values())


def owner_workspace():
    """The workspace `wU` those panes live in: not a job's."""
    return {"workspace_id": "wU", "label": "scratch", "pane_count": 4, "panes": []}


@pytest.mark.parametrize("shape", sorted(UNNAMED_SHAPES))
def test_open_starts_a_session_when_an_unnamed_pane_is_listed(js, monkeypatch, capsys, shape):
    """The reported failure: one unnamed agent in the list, and `open` said
    `herdr is not reachable` and did nothing. It starts the job's agent as
    it would without that pane, and sends it nothing else."""
    w = World(workspaces=[owner_workspace()], unnamed=[UNNAMED_SHAPES[shape]])
    code, got = opened(js, w, monkeypatch, capsys)
    name = name_of(js)
    assert code == 0 and got == {"job": JOB, "agent": name, "action": "started", "prompt": PROMPT}
    assert w.acts() == [
        ["workspace", "create", "--label", name, "--cwd", nous_dir(js), "--no-focus"],
        ["agent", "start", name, "--kind", "claude", "--pane", "w1:p1", "--timeout", "120000",
         "--", "--name", "Factory - Fix login redirect"],
        ["agent", "prompt", name, PROMPT]]
    assert record(js)[JOB]["agent"] == name


def test_open_prompts_the_jobs_own_agent_among_unnamed_panes(js, monkeypatch, capsys):
    """A job's agent already there, and unnamed panes listed beside it
    (in the owner's workspace, and in the job's own): the job's agent, found
    by its name, is prompted once, and no unnamed pane is."""
    w = World()
    name = with_session(js, w, monkeypatch, capsys)
    w.workspaces.append(owner_workspace())
    w.unnamed = unnamed_panes() + [{"agent_status": "idle", "workspace_id": "w1"}]
    for status in ("idle", "done"):
        w.agents[name]["agent_status"] = status
        w.calls.clear()
        code, got = opened(js, w, monkeypatch, capsys)
        assert code == 0 and got["action"] == "prompted" and got["agent"] == name
        assert w.acts() == [["agent", "prompt", name, PROMPT]]
    assert len(w.workspaces) == 2 and list(w.agents) == [name]


def test_an_unnamed_pane_is_never_taken_for_the_jobs_agent(js, monkeypatch, capsys):
    """A busy unnamed pane does not make the job's agent look busy, and an
    idle one is not prompted in its place: with no agent of the job's
    name, `open` starts one. It never starts it in, or prompts, an
    unnamed pane (here the one in the workspace that carries the job's
    label)."""
    name = name_of(js)
    mine = {"workspace_id": "wJ", "label": name, "pane_count": 1,
            "panes": [{"pane_id": "wJ:p1", "agent": "claude", "agent_status": "working"}]}
    w = World(workspaces=[mine, owner_workspace()],
              unnamed=[{"agent_status": "working", "workspace_id": "wJ"}] + unnamed_panes())
    code, got = opened(js, w, monkeypatch, capsys)
    assert code == 0 and got["action"] == "started" and got["agent"] == name
    assert all(c[:2] != ["agent", "start"] or c[5] != "wJ:p1" for c in w.acts())
    assert [p[0] for p in w.prompts()] == [name]
    assert all(c[2] == name for c in w.acts() if c[:2] == ["agent", "prompt"])


def test_close_finished_closes_a_finished_jobs_session_among_unnamed_panes(js, monkeypatch, capsys):
    """The other half of the reported failure. The finished job's session
    is closed as before, through `/exit` and `workspace close` (which asks
    herdr for the list again while it waits); the owner's panes, and the
    unfinished job's session, stay."""
    w, (n1, n2) = finished_world(js, monkeypatch, capsys,
                                 {JOB: ("merged", "-"), JOB2: ("pr-open", "-")})
    w.workspaces.append(owner_workspace())
    w.unnamed = unnamed_panes()
    code, out = run(js, w, monkeypatch, capsys, "close-finished")
    assert code == 0 and out.splitlines() == [f"closed {n1} (job {JOB}, merged)"]
    assert w.acts() == [["agent", "prompt", n1, "/exit"], ["workspace", "close", "w1"]]
    assert list(w.agents) == [n2] and list(record(js)) == [JOB2]
    assert [x["workspace_id"] for x in w.workspaces] == ["w2", "wU"]
    assert w.unnamed == unnamed_panes()


def test_close_finished_dry_run_among_unnamed_panes(js, monkeypatch, capsys):
    w, (n1, _) = finished_world(js, monkeypatch, capsys, {JOB: ("merged", "-")})
    w.unnamed = unnamed_panes()
    before = js.STATE.read_text()
    code, out = run(js, w, monkeypatch, capsys, "close-finished", "--dry-run")
    assert code == 0 and out.splitlines() == [f"would close {n1} (job {JOB}, merged)"]
    assert w.acts() == [] and js.STATE.read_text() == before


@pytest.mark.parametrize("agent_there", [True, False])
def test_close_finished_never_closes_a_workspace_that_holds_an_unnamed_pane(js, monkeypatch, capsys,
                                                                           agent_there):
    """The owner opened a pane in a finished job's workspace. It is not
    the job's agent and is never prompted, and closing the workspace would
    end it: the session is left open, the job's agent there or not (with
    the agent gone, the pane count alone would not stop the close)."""
    w, (n1, _) = finished_world(js, monkeypatch, capsys, {JOB: ("merged", "-")})
    w.unnamed = [{"agent_status": "idle", "workspace_id": "w1"}]
    if agent_there:
        w.workspaces[0]["pane_count"] = 2
    else:
        del w.agents[n1]
    code, out = run(js, w, monkeypatch, capsys, "close-finished")
    assert code == 0
    assert out.splitlines() == [f"left alone {n1} (job {JOB}, merged): "
                                "another agent runs in its workspace"]
    assert w.acts() == [] and len(w.workspaces) == 2 and JOB in record(js)


@pytest.mark.parametrize("status", ["idle", "done", "working", "blocked", None])
def test_close_finished_ignores_the_state_of_an_unnamed_pane(js, monkeypatch, capsys, status):
    """An unnamed pane, ready or busy, is never prompted and never makes the
    closer wait on it: it is in the job's workspace, so the workspace stays."""
    w, (n1, _) = finished_world(js, monkeypatch, capsys, {JOB: ("merged", "-")})
    del w.agents[n1]
    w.unnamed = [{"agent_status": status, "workspace_id": "w1"}]
    code, out = run(js, w, monkeypatch, capsys, "close-finished")
    assert code == 0 and w.acts() == [] and len(w.workspaces) == 2


def test_status_reports_the_recorded_sessions_among_unnamed_panes(js, monkeypatch, capsys):
    w = World()
    name = with_session(js, w, monkeypatch, capsys)
    w.workspaces.append(owner_workspace())
    w.unnamed = unnamed_panes()
    code, out = run(js, w, monkeypatch, capsys, "status")
    rows = json.loads(out)["sessions"]
    assert code == 0 and [(r["job"], r["agent"], r["state"], r["workspace"]) for r in rows] == \
        [(JOB, name, "idle", True)]
    assert w.acts() == []


def test_the_snapshot_keeps_an_unnamed_pane_and_still_refuses_what_it_cannot_read(js, monkeypatch):
    """An unnamed pane stays in the list, unchanged, so the closer sees who
    is in a workspace. The answers that stay None, as `herdr is not
    reachable`: herdr fails, the output is not JSON, a list is not one, an
    entry is not an object, a named agent has no string `workspace_id`."""
    ws = [{"workspace_id": "w1", "label": "a"}]
    real_herdr = js.herdr

    def snap(agents, spaces=ws):
        def fake(*args):
            return {"result": {"agents": agents}} if args[0] == "agent" else {"result": {"workspaces": spaces}}
        monkeypatch.setattr(js, "herdr", fake)
        return js.snapshot()

    named = {"name": "fjob-x-0000", "agent_status": "idle", "workspace_id": "w1"}
    got = snap([named] + unnamed_panes())
    assert got is not None and got[0] == [named] + unnamed_panes() and got[1] == ws
    assert snap(unnamed_panes()) is not None and snap([]) is not None
    assert snap([{**named, "workspace_id": None}]) is None
    assert snap([{**named, "workspace_id": 3}]) is None
    assert snap([{k: v for k, v in named.items() if k != "workspace_id"}]) is None
    assert snap([named, "pane"]) is None
    assert snap([named, None]) is None
    assert snap({"not": "a list"}) is None
    assert snap([named], spaces={"not": "a list"}) is None
    assert snap([named], spaces=[{"label": "no id"}]) is None
    # herdr itself failing, or printing something that is not JSON
    monkeypatch.setattr(js, "herdr", real_herdr)
    for rc, out in ((1, ""), (0, "not json"), (0, "[1, 2]")):
        stub = types.SimpleNamespace(
            run=lambda argv, **kw: subprocess.CompletedProcess(argv, rc, out, ""),
            TimeoutExpired=subprocess.TimeoutExpired, SubprocessError=subprocess.SubprocessError)
        monkeypatch.setattr(js, "subprocess", stub)
        assert js.snapshot() is None, (rc, out)


@pytest.mark.parametrize("how", ["named agent without workspace_id", "agents is not a list",
                                 "workspaces is not a list"])
def test_open_with_an_unreadable_list_is_still_herdr_not_reachable(js, monkeypatch, capsys, how):
    """An answer this script cannot read is not an answer about the unnamed
    panes: `open` changes nothing and says herdr is not reachable, exit 4."""
    w = World()
    real = w.herdr

    def bad(a):
        if how == "named agent without workspace_id" and a == ["agent", "list"]:
            return w._ok({"result": {"agents": [{"name": "fjob-x-0000", "agent_status": "idle"}]}})
        if how == "agents is not a list" and a == ["agent", "list"]:
            return w._ok({"result": {"agents": {"a": 1}}})
        if how == "workspaces is not a list" and a == ["workspace", "list"]:
            return w._ok({"result": {"workspaces": "none"}})
        return real(a)

    monkeypatch.setattr(w, "herdr", bad)
    code, got = opened(js, w, monkeypatch, capsys)
    assert code == 4 and got == {"job": JOB, "action": "none", "why": "herdr is not reachable"}
    assert w.acts() == [] and not js.STATE.exists()


def test_open_recovers_one_transient_inventory_failure_before_handoff(js, monkeypatch, capsys):
    w = World()
    real = w.herdr

    def flaky(a):
        if a == ["agent", "list"] and w.herdr_calls().count(a) == 1:
            raise subprocess.TimeoutExpired(a, 10)
        return real(a)

    monkeypatch.setattr(w, "herdr", flaky)
    code, got = opened(js, w, monkeypatch, capsys)
    assert code == 0 and got["action"] == "started"
    assert w.herdr_calls().count(["agent", "list"]) == 2
    assert w.helper_calls().count(["handoff", JOB]) == 1
    assert len(w.workspaces) == len(w.prompts()) == 1


def test_open_cannot_treat_an_unreadable_pane_as_a_missing_workspace(js, monkeypatch, capsys):
    w = World()
    name = with_session(js, w, monkeypatch, capsys)
    del w.agents[name]
    w.fail.add("pane list")
    code, got = opened(js, w, monkeypatch, capsys)
    assert code == 4 and "pane list" in got["why"]
    assert not w.acts() and ["handoff", JOB] not in w.helper_calls()
    assert len(w.workspaces) == 1


def test_unreadable_workspace_refresh_uses_created_pane_id(js, monkeypatch, capsys):
    w = World()
    real = w.herdr

    def damaged(a):
        if a == ["workspace", "list"] and w.workspaces:
            return w._ok({"result": [1]})
        return real(a)

    monkeypatch.setattr(w, "herdr", damaged)
    assert opened(js, w, monkeypatch, capsys)[0] == 0
    assert record(js)[JOB]["workspace_id"] == w.workspaces[0]["workspace_id"]


@pytest.mark.parametrize("agent,status", [("claude", None), (None, "working"), ("claude", "unknown")])
def test_incomplete_occupied_pane_is_never_reused(js, monkeypatch, agent, status):
    w = World(workspaces=[{"workspace_id": "w1", "panes": [
        {"pane_id": "w1:p1", "agent": agent, "agent_status": status}]}])
    monkeypatch.setattr(js, "subprocess", w.ns())
    assert js.shell_pane("w1") is None


@pytest.mark.parametrize("count", [None, True, 0, "1"])
def test_closing_requires_one_confirmed_pane(js, monkeypatch, capsys, count):
    w, _ = finished_world(js, monkeypatch, capsys, {JOB: ("merged", "-")})
    w.workspaces[0]["pane_count"] = count
    code, out = run(js, w, monkeypatch, capsys, "close-finished")
    assert code == 0 and "left alone" in out and not w.acts()
    assert JOB in record(js)
