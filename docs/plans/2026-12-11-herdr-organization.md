# Herdr Organization Implementation Plan

> **For Claude:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task.

**Goal:** Clean the owner's herdr sidebar once, and change the SWE Factory plugin so it stays clean: no duplicate loop workspaces, a readable row per job, no idle sessions for parked jobs, and a log line when something drifts.

**Architecture:** All herdr access stays in two scripts: `payload/factory/bin/factory-job-session` (one session per job) and `payload/factory/bin/factory-up` (the watchdog, every 30 minutes). The job-session script gains two subcommands (`label`, `status --strays`) and a wider `close-finished`. The watchdog calls them after `close-finished`. No new files, no new state file: the only new stored value is `parked_since` in `job-sessions.json`.

**Tech Stack:** Python 3.9 standard library only (both scripts say so and a test checks it). pytest through `./run-tests.sh`. herdr 0.9.1 CLI. Tests fake herdr at the module's `subprocess` (class `World` in each test file).

**Base:** `origin/main` at `e57328b`. Every line number below is from that revision. The checkout's current branch (`fix/guard-timing-test-deadline`) is behind it, so read files with `git show origin/main:<path>` until Task 0 is done.

---

## Conventions for every task

Run one test file (extra arguments go to pytest; the script stages the repo in a temp home and runs from `payload/factory/tests`):

```bash
./run-tests.sh test_job_session.py
./run-tests.sh test_up.py
./run-tests.sh test_job_session.py -k parked -x
```

After any change under `payload/`, regenerate and check the packaged files, and commit the regenerated files with the change:

```bash
/usr/bin/python3 -I scripts/build-plugin
/usr/bin/python3 -I scripts/build-plugin --check     # expected: exit 0, no output
```

Every commit message ends with these two lines:

```text
Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>
Claude-Session: https://claude.ai/code/session_012ogwfVyyCfYMnxR68MAkmp
```

Keep the SWE Factory plugin disabled while you work here (`AGENTS.md`). Do not run any herdr command that changes something from this repo's tests or by hand, except the Part A commands the owner approved.

---

## Task 0: Branch from origin/main

**Files:** none.

**Step 1: Make a worktree**

```bash
cd /Users/abdelghafourelbikha/development/swe-factory
git fetch origin
git worktree add -b feat/herdr-organization ../swe-factory-herdr origin/main
cd ../swe-factory-herdr
git log -1 --format=%h      # expected: e57328b or a later origin/main commit
```

If `origin/main` moved past `e57328b`, check the line numbers in this plan against the new revision before each task.

**Step 2: Baseline**

```bash
./run-tests.sh test_job_session.py test_up.py
/usr/bin/python3 -I scripts/build-plugin --check
```

Expected: all tests pass, `--check` exits 0. If not, stop and report: the baseline is broken, not this plan.

---

# Part A: One-time cleanup runbook (no code)

The owner runs this, or approves each tier before anyone else does. **Every tier needs the owner's explicit OK.** Ids are from 2026-12-11 and herdr never reuses a closed id, but tabs and workspaces may have changed: re-list first.

Verified syntax (from herdr 0.9.1's own usage strings in the binary; nested `--help` only prints the top-level help):

```text
herdr tab close <tab_id>
herdr workspace close <workspace_id> [--group]
herdr pane get <pane_id>
```

Never add `--group`.

**Never close:** `w6:t1` (agent `factory`), `w8` (agent `merge`), `w9:t1` (agent `review`), `wM` (`factory-2`: the watchdog keeps it while parallel mode is on, `factory-up:61`), `wK:t6` (the owner's current session) and therefore never `herdr workspace close wK`.

## Step A0: Re-list and compare

```bash
herdr workspace list
herdr tab list
herdr agent list
~/.claude/factory/bin/factory-job-session close-finished --dry-run
```

Expected on 2026-12-11: 36 workspaces, 66 tabs, 52 agents; the dry run prints nothing (the abandoned GOO-830 session was closed by the watchdog at 01:01, `~/.claude/factory/logs/up.log`). For each id below, confirm the label still matches before closing it. Skip any id that does not.

## Tier A: shell-only, no agent (owner OK required)

Confirm each pane has no agent (`"agent": null`) and nothing the owner wants running: `herdr pane get w7:p1`, `herdr pane get w7:p2`, `herdr pane get wE:p1`.

```bash
herdr workspace close w7        # empty duplicate `merge` (2 shell panes); agent `merge` lives in w8
herdr workspace close wE        # hooktest4A, one shell pane
herdr tab close w6:t2
herdr tab close w6:t4
herdr tab close w6:t5
herdr tab close w6:tC
herdr tab close w2:tC
herdr tab close w2:tD
herdr tab close w2:tG
herdr tab close w2:tJ
herdr tab close w9:t2
```

Closing `w7` also removes the case Task 1 guards against.

## Tier B: idle test Claude sessions (owner OK required; their conversations are lost)

```bash
herdr workspace close wB        # hooktest
herdr workspace close wC        # hooktest2
herdr workspace close wD        # hooktest3
herdr workspace close wG        # verifytest
herdr workspace close wA        # factory-academic
herdr workspace close wF        # openworker (unnamed Claude + shell)
herdr workspace close wJ        # ro-tester (cwd ~/development/factory-staging)
```

**OWNER CHECK, do not close without a specific yes:** `wH` (`factory-ui`, agent `factoryui`, title "BRIEF.md planning with Fable", cwd `~/development/factory-ui`). It may be live planning work.

## Tier C: old tabs in `factory` (w6) (owner OK required)

```bash
herdr tab close w6:t6           # job-GOO-712: merged
herdr tab close w6:t9           # job-GOO-485: duplicated by fjob-backend-twelve-u-5133 (w1H)
```

**OWNER CHECK, each needs a specific yes:**

- `w6:t7` (job-GOO-775), `w6:t8` (job-GOO-616), `w6:tA` (job-GOO-486): their Linear state was not checked.
- `w6:t3` (unnamed Claude, title "/swe-factory next on NOUS RAG_system") and `w6:tB` (unnamed Claude, title "Swe-factory loop"): they look like old loop sessions, which is a guess from the titles.

After Tier C, `factory` should hold `w6:t1` only.

## Tier E: the owner's own sessions (owner decides, nothing proposed)

`RAG_system` w2 unnamed Claude tabs `w2:t2 w2:tA w2:tB w2:tE w2:tF w2:tH`; `par-tester` wK tabs `wK:t1` to `wK:t5`. Suggested end state: one `scratch` workspace for hand-started sessions. Never `wK:t6`.

## Tier D: parked job sessions. Only after Part B Task 3 ships.

Do not close these by hand. Once Task 3 is installed, the watchdog closes the session of a job that has been parked for `PARKED_GRACE`, and `open` makes a new one when the job comes back. Today's parked sessions: escalated `wS wT w1H w11`, blocked `wW`, pr-open `w14 w1K wX`. `wX`'s agent is in herdr state `blocked` (it waits at a dialog): the script leaves it alone until the owner answers.

## Step A-last: Verify

```bash
herdr workspace list
~/.claude/factory/bin/factory-job-session status
```

Expected: no workspace labelled `hooktest*`, `verifytest`, `factory-academic`, `openworker`, `ro-tester`; exactly one `merge`; every `fjob-*` session still listed with `"workspace": true`.

---

# Part B: Plugin changes

## Task 1: The watchdog never multiplies a loop's workspace

**Problem:** `workspace_by_label` (`factory-up:90-95`) returns the first workspace with the label. `start` (`factory-up:107-125`) creates a new workspace when that first one has no free shell pane, even when a second workspace with the same label has one. That is how two `merge` workspaces came to exist, and with two, the restart lands in whichever is listed first.

**Files:**
- Modify: `payload/factory/bin/factory-up:90-119`
- Test: `payload/factory/tests/test_up.py` (add after `test_watchdog_logs_a_failing_close_step_and_goes_on`, line 834)

**Step 1: Write the failing test**

```python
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
            "--timeout", "120000"] in w.acts()
    assert "merge: 2 workspaces are labelled merge (w7, w8); using w8" in lines
```

**Step 2: Run it, expect FAIL**

```bash
./run-tests.sh test_up.py -k labelled_workspace_that_has_a_shell
```

Expected: 1 failed. The first assert fails: a `workspace create --label merge` call is in `w.acts()`.

**Step 3: Minimal implementation**

Replace `workspace_by_label` (lines 90-95) and the top of `start` (lines 108-111):

```python
def workspaces_by_label(label: str) -> list:
    data = herdr("workspace", "list") or {}
    return [w for w in data.get("result", {}).get("workspaces", []) if w.get("label") == label]
```

```python
def start(loop: dict) -> None:
    found = workspaces_by_label(loop["label"])
    ws, pane = None, None
    for w in found:   # the first with a free shell pane, never a new one beside it
        pane = shell_pane(w)
        if pane:
            ws = w
            break
    if len(found) > 1:
        ids = ", ".join(str(w.get("workspace_id")) for w in found)
        log(f"{loop['name']}: {len(found)} workspaces are labelled {loop['label']} ({ids}); "
            + (f"using {ws['workspace_id']}" if ws else "none has a free shell pane"))
    if not pane:
```

The rest of `start` (from `if DRY:` at line 113) is unchanged. `grep -n workspace_by_label payload/factory/bin/factory-up` must print nothing afterwards (its only caller was line 108).

**Step 4: Run, expect PASS, and the parity test still passes**

```bash
./run-tests.sh test_up.py
```

Expected: all pass. `test_mode_off_watchdog_is_todays` (line 457) compares calls and log lines with the reference watchdog; with zero or one labelled workspace the new code makes the same `workspace list` and `pane list` calls and logs no new line.

**Step 5: Docs, build, commit**

No skill or doc text describes this lookup (`git grep -n "workspace_by_label\|labelled" -- payload/skills payload/docs docs` prints nothing relevant). Run the two build-plugin commands, then:

```bash
git add payload/factory/bin/factory-up payload/factory/tests/test_up.py payload.lock.json
git commit   # "factory-up: start a loop in the labelled workspace that has a shell; name duplicates"
```

---

## Task 2: Sidebar tokens for each job workspace (issue, phase, pr)

**Problem:** herdr's default space row is `[["state_icon","workspace"],["branch","git_status"]]` (`herdr --default-config`). Every job session's cwd is the repo's main checkout (`job_cwd`, `factory-job-session:287-319`, passed at `:417`), so every row reads `develop ↑2 ↓863`. herdr shows custom `$name` tokens reported with `herdr workspace report-metadata <workspace_id> --source ID [--token NAME=VALUE] [--ttl-ms N]` (verified: usage string; API `WorkspaceReportMetadataParams`: at most 16 tokens, names `[A-Za-z0-9_-]{1,32}`, `ttl_ms` at most 86400000).

**Design:**
- `open` reports `phase=dispatched` on the job's workspace, with no helper call. (`test_mode_on_leaves_the_count_to_the_helper`, `test_job_session.py:632-638`, pins that `open` makes no `list` call in mode `on`; keep that.)
- New `factory-job-session label [--dry-run]` reports `issue`, `phase`, `pr` for every recorded session from one `factory --read-only list --json`. The watchdog runs it after `close-finished`.
- Tokens lapse after two hours (`--ttl-ms 7200000`), so a stopped watchdog leaves no stale phase on screen.
- A failed report never changes an exit code.

**Files:**
- Modify: `payload/factory/bin/helper/jobs.py:2072-2077` (`list_row`: add `linear`)
- Modify: `payload/factory/bin/factory-job-session` (docstring `:27-31`, constants `:88`, `list_rows` `:274`, `cmd_open` `:396-400` and `:438`, new `cmd_label` after `cmd_status` `:464`, `main` `:561-568`)
- Modify: `payload/factory/bin/factory-up:234-235` and `:270-287`
- Test: `payload/factory/tests/test_job_session.py` (`World` `:42-160`, new tests after line 834), `payload/factory/tests/test_up.py` (`World.run` `:98-104`, parity test `:457-500`, tests `:804-826`), `payload/factory/tests/test_factory.py:1799-1830`

### 2a: `list --json` carries the Linear issue id

**Step 1: Failing test.** Open `payload/factory/tests/test_factory.py` at the `list --json` test (line 1811). In the same style as its existing key checks, assert that every job row has a `linear` key and that a job created with an issue id carries it. Read the test first: it builds its jobs with a local helper, so reuse that helper and its issue id.

**Step 2:** `./run-tests.sh test_factory.py -k "list and json"`. Expected: FAIL with `KeyError: 'linear'` (or the assert on the key).

**Step 3: Implementation** in `list_row` (`helper/jobs.py:2075`):

```python
    return {"id": d["id"], "phase": d["phase"], "round": d.get("round"), "pr": d.get("pr") or None,
            "home": d.get("home") or None, "linear": d.get("linear") or None,
```

The text form of `F list` (`jobs.py:2098-2100`) does not print it: leave it. If the helper's usage text lists the JSON keys (`git grep -n '"home"' -- payload/factory/bin/helper payload/skills ui`), add `linear` there too, and check `ui/` reads rows by key (an added key must not break it; run `ui`'s tests if any row shape is pinned).

**Step 4:** `./run-tests.sh test_factory.py test_read_only.py`. Expected: PASS.

**Step 5:** build-plugin, commit: "factory list --json: add each job's Linear issue id".

### 2b: `open` labels its workspace; `label` reports issue, phase, pr

**Step 1: Extend the fake herdr.** In `test_job_session.py` `World.__init__` (after line 65) add:

```python
        self.meta: dict = {}          # workspace id -> the tokens last reported
        self.prs: dict = {}           # job id -> PR number, for the list
        self.linear: dict = {}        # job id -> Linear issue id, for the list
```

In `World.run`, replace the row at lines 107-109 with:

```python
                {"id": j, "phase": ph, "round": 1, "pr": self.prs.get(j), "home": "mini",
                 "linear": self.linear.get(j),
                 "lease": None if lease in ("-", None) else lease}
```

In `World.herdr`, before the final `raise` (line 149), add:

```python
        if a[:2] == ["workspace", "report-metadata"]:
            assert a[3:5] == ["--source", "swe-factory"] and a[-2:] == ["--ttl-ms", "7200000"], a
            assert any(w["workspace_id"] == a[2] for w in self.workspaces), a
            toks = a[5:-2]
            assert toks[0::2] == ["--token"] * (len(toks) // 2), a
            self.meta[a[2]] = dict(t.split("=", 1) for t in toks[1::2])
            return self._ok({"result": {}})
```

`acts()` stays as it is: a display-only token is not an act, so every existing `w.acts() == [...]` keeps its meaning.

**Step 2: Write the failing tests** (new section after `test_status_only_reads`, line 833):

```python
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
```

**Step 3: Run, expect FAIL**

```bash
./run-tests.sh test_job_session.py -k "label"
```

Expected: 6 failed. The `open` tests fail on `w.meta == {}`; the `label` tests fail with exit 2 (usage).

**Step 4: Minimal implementation** in `factory-job-session`.

After line 88:

```python
META_SOURCE = "swe-factory"            # herdr's `--source` for the tokens this script reports
META_TTL_MS = str(2 * 3600 * 1000)     # they lapse two hours after the last report
```

`list_rows`, line 274:

```python
        rows = [{"id": r["id"], "phase": r["phase"], "lease": r.get("lease"),
                 "pr": r.get("pr"), "linear": r.get("linear")}
```

New function after `new_workspace_id` (line 231):

```python
def report(workspace_id, **tokens) -> bool:
    """Display-only sidebar tokens for one job workspace (`herdr workspace
    report-metadata`). Best effort: the caller's exit never depends on it."""
    if not workspace_id:
        return False
    args = []
    for key, value in sorted(tokens.items()):
        args += ["--token", f"{key}={value}"]
    return herdr("workspace", "report-metadata", workspace_id, "--source", META_SOURCE,
                 *args, "--ttl-ms", META_TTL_MS) is not None
```

In `cmd_open`, just before `say(0, job=job, agent=name, action="prompted", prompt=text)` (line 400):

```python
            report(agent.get("workspace_id"), phase="dispatched")
```

and just before the last line `say(0, job=job, agent=name, action="started", prompt=text)` (line 438):

```python
        report(ws.get("workspace_id"), phase="dispatched")
```

New command after `cmd_status` (line 464):

```python
def cmd_label(dry: bool) -> None:
    """Report each recorded session's sidebar tokens: its Linear issue, its
    phase and its PR. Silent when all went well; with no record file it
    makes no herdr call. Only a workspace that is still the one `open` made
    (the recorded id, labelled with the recorded name) gets tokens."""
    if not STATE.exists():
        return
    with locked():
        jobs = read_state()
        if not jobs:
            return
        snap = snapshot()
        if snap is None:
            print("herdr is not reachable; nothing labelled")
            sys.exit(4)
        rows = list_rows()
        if isinstance(rows, str):
            print("factory list failed; nothing labelled")
            sys.exit(4)
        by_id = {r["id"]: r for r in rows}
        for job, e in sorted(jobs.items()):
            name, wid, r = e["agent"], e.get("workspace_id"), by_id.get(job)
            if not r or label_of(snap[1], wid) != name:
                continue
            tokens = {"issue": r.get("linear") or "-", "phase": r["phase"],
                      "pr": f"#{r['pr']}" if r.get("pr") else "-"}
            if dry:
                print(f"would label {name}: " + " ".join(f"{k}={v}" for k, v in sorted(tokens.items())))
            elif not report(wid, **tokens):
                print(f"not labelled {name} (job {job}): herdr workspace report-metadata failed")
```

In `main` (after the `close-finished` branch, line 564) add `elif a == ["label"]: cmd_label(dry)`, and add `| label [--dry-run]` to the usage string (lines 566-567). In the module docstring add, after line 31:

```text
  factory-job-session label [--dry-run]
      Report each recorded session's sidebar tokens to herdr (`issue`,
      `phase`, `pr`; display only). The watchdog runs it after
      close-finished. `open` reports `phase=dispatched` itself.
```

**Step 5: Run, expect PASS**

```bash
./run-tests.sh test_job_session.py
```

Expected: all pass. If `test_the_only_close_is_herdrs_workspace_close_and_nothing_is_signalled` (line 805) or `test_usage` (line 837) pins the set of herdr verbs or the usage text, add `report-metadata` / `label` there; nothing else in those tests should change.

**Step 6: Commit** (build-plugin first): "factory-job-session: report issue, phase and pr as herdr sidebar tokens".

### 2c: The watchdog runs `label`

**Step 1: Extend the fake** in `test_up.py`. Add `session_out=None` to `World.__init__`'s parameters and `self.session_out = dict(session_out or {})` to its body. Replace lines 98-104:

```python
        if argv[1].endswith("/factory-job-session"):
            assert argv[2:] in (["close-finished"], ["close-finished", "--dry-run"],
                                ["label"], ["label", "--dry-run"]), argv
            answer = self.job_sessions if argv[2] == "close-finished" else self.session_out.get(argv[2], (0, ""))
            if answer == "timeout":
                raise subprocess.TimeoutExpired(argv, kw.get("timeout"))
            if answer == "oserror":
                raise OSError("no such file")
            rc, out, *err = answer
            return subprocess.CompletedProcess(argv, rc, out, err[0] if err else "")
```

**Step 2: Failing test** (after line 826):

```python
def test_watchdog_labels_job_sessions_after_closing(tmp_path, monkeypatch, capsys):
    line = "not labelled fjob-a-1234 (job 2026-12-01-a): herdr workspace report-metadata failed"
    w = alive_world(session_out={"label": (0, line + "\n")})
    lines, _ = run_up(UP_PATH, tmp_path, w, monkeypatch, capsys)
    assert _session_calls(w) == [["close-finished"], ["label"]]
    assert f"job-sessions: {line}" in lines
    w = alive_world()
    run_up(UP_PATH, tmp_path, w, monkeypatch, capsys, dry=True, tag="dry")
    assert _session_calls(w) == [["close-finished", "--dry-run"], ["label", "--dry-run"]]
```

**Step 3:** `./run-tests.sh test_up.py -k labels_job_sessions`. Expected: FAIL, `_session_calls(w) == [["close-finished"]]`.

**Step 4: Implementation** in `factory-up`. Turn `close_job_sessions` (lines 270-287) into one runner plus two callers. The string `"factory-job-session"` must appear exactly once in the file (`test_the_watchdog_states_its_one_exception`, `test_job_session.py:866`):

```python
def job_sessions(*cmd: str) -> None:
    """Run `factory-job-session <cmd>` beside this file and log its lines;
    a failure never fails the run."""
    args = [sys.executable, str(Path(__file__).resolve().parent / "factory-job-session"), *cmd]
    try:
        res = subprocess.run(args, capture_output=True, text=True, timeout=SESSIONS_TIMEOUT)
    except subprocess.TimeoutExpired:
        log(f"job-sessions: timed out after {SESSIONS_TIMEOUT} s"); return
    except (OSError, subprocess.SubprocessError) as e:
        log(f"job-sessions: failed: {type(e).__name__}"); return
    for line in (res.stdout or "").strip().splitlines():
        log(f"job-sessions: {line}")
    if res.returncode != 0 and not (res.stdout or "").strip():
        log(f"job-sessions: exit {res.returncode}: {_last(res.stderr or '')}")


def close_job_sessions() -> None:
    """(keep the existing docstring of lines 271-275)"""
    job_sessions("close-finished", *(["--dry-run"] if DRY else []))


def label_job_sessions() -> None:
    """Sidebar tokens (issue, phase, pr) for the job sessions that remain:
    `factory-job-session label`. Display only."""
    job_sessions("label", *(["--dry-run"] if DRY else []))
```

In `main`, after `close_job_sessions()` (line 235): `label_job_sessions()`.

**Step 5: Update the tests that list the watchdog's calls**

- `test_mode_off_watchdog_is_todays` (lines 489-494): add to the expected `new` list
  `(sys.executable, helper + "-job-session", "label") + (("--dry-run",) if dry else ())`, and one sentence to its docstring.
- `test_watchdog_closes_finished_job_sessions_after_gc` (line 807): `_session_calls(w) == [["close-finished"], ["label"]]`.
- `test_watchdog_dry_run_closes_no_job_session` (line 819): `[["close-finished", "--dry-run"], ["label", "--dry-run"]]`.

**Step 6:** `./run-tests.sh test_up.py test_job_session.py`. Expected: PASS.

**Step 7: Docs and the owner's config**

- `factory-up` docstring (lines 8-17): after the sentence ending "...is ever closed." add "After that it runs `factory-job-session label`, which only reports display tokens to herdr."
- `payload/skills/swe-factory/reference.md:395-398` (the `status` entry): add a line "`factory-job-session label`: the watchdog's; reports each session's `issue`, `phase` and `pr` to herdr's sidebar. Display only."
- Give the owner this snippet for `~/.config/herdr/config.toml` (it is not a plugin file; the plugin must not write it). Put it in the Linear issue and in `skills/factory-setup/SKILL.md` if that guide has a herdr section (`grep -n -i herdr skills/factory-setup/SKILL.md`):

```toml
[ui.sidebar.spaces]
rows = [["state_icon", "workspace"], ["$issue", "$phase", "$pr"], ["branch", "git_status"]]
```

Then `herdr server reload-config`. **OWNER DECISION:** whether to drop the `["branch", "git_status"]` row. It is global: dropping it also hides the branch on `RAG_system` and other hand-made workspaces. How herdr renders a row whose `$tokens` are all unset (non-factory workspaces) was not verified; the owner looks at one after reloading.

**Step 8:** build-plugin, commit: "factory-up: label job sessions after closing the finished ones".

---

## Task 3: Close the sessions of parked jobs after a grace period

**Problem:** `cmd_close_finished` skips every job that is not merged, closed or abandoned (`factory-job-session:500-501`). A job parked at `pr-open`, `escalated` or `blocked` (`PARKED`, line 81) keeps its workspace and an idle Claude forever: 8 of 20 sessions on 2026-12-11. `open` already makes a new workspace and agent when the old one is gone (lines 403-422, `test_open_makes_a_new_workspace_when_the_old_one_is_gone`), and `/swe-factory resume` reads the job's folder, so a closed session costs only the conversation.

**OWNER DECISION: `PARKED_GRACE`.** Recommended default: 24 hours. The owner can read a just-parked session for a day (an escalation usually gets its answer in Linear, per `job.md` "A dispatched job session"), and a session never outlives its usefulness by more than that. `0` would close on the watchdog pass after the one that first sees the job parked (up to an hour). The grace is counted from the first `close-finished` pass that sees the job parked, stored as `parked_since` in the job's record; `open` rewrites the record (lines 394-395, 425-426), which drops it.

Every existing condition stays: only the recorded workspace, labelled with the recorded name, one pane, no other agent, and its own agent `idle` or `done`. An agent in herdr state `blocked` (waiting at a dialog) is left alone, as now.

**Files:**
- Modify: `payload/factory/bin/factory-job-session` (docstring `:10-12`, `:29-31`, `:44-50`; constants `:87`; `cmd_close_finished` `:477-501`)
- Modify: `payload/factory/bin/factory-up:8-17` (docstring)
- Modify: `payload/skills/swe-factory/job.md:970-973`, `payload/skills/swe-factory/reference.md:395-398`
- Test: `payload/factory/tests/test_job_session.py` (after line 687)

**Step 1: Write the failing tests**

```python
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
        assert out == "" and w.acts() == [] and record(js)[JOB]["parked_since"] == t0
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
```

**Step 2: Run, expect FAIL**

```bash
./run-tests.sh test_job_session.py -k "parked"
```

Expected: the first three fail (`AttributeError: ... has no attribute 'PARKED_GRACE'`); the dry-run test passes already.

**Step 3: Minimal implementation**

After line 87:

```python
PARKED_GRACE = 24 * 3600  # a parked job's session stays this long, then is closed
```

Replace lines 500-501 in `cmd_close_finished`:

```python
            if phase in PARKED:
                first = e.get("parked_since")
                if not isinstance(first, (int, float)) or isinstance(first, bool):
                    if not dry:      # first sight: the grace starts now
                        e["parked_since"] = time.time()
                        changed = True
                    continue
                if time.time() - first < PARKED_GRACE:
                    continue
            elif phase not in DONE:   # running, or a job the list does not have
                if "parked_since" in e and not dry:
                    del e["parked_since"]
                    changed = True
                continue
```

Nothing below line 501 changes: the same checks and the same `/exit` then `workspace close` now also serve a parked job past its grace. `e` is the dict inside `jobs`, so `write_state(jobs)` at line 549 stores the stamp.

**Step 4: Run, expect PASS**

```bash
./run-tests.sh test_job_session.py
```

Expected: all pass, including `test_close_finished_keeps_the_sessions_of_unfinished_jobs` (line 684): its single pass only stamps the parked ones, and it asserts no act and two records.

**Step 5: Update the text that says a session stays open**

- `factory-job-session` docstring: lines 10-12 ("drives the job until it parks and then stays open, so the owner can read it") → say it stays open for `PARKED_GRACE` (24 hours) after the watchdog first sees it parked, and `open` makes a new session when the job comes back later. Lines 29-31 and the docstring of `cmd_close_finished` (477-480): "merged, closed and abandoned jobs, and of jobs parked for PARKED_GRACE". Lines 44-50: add the parked rule.
- `factory-up` docstring lines 12-13: "the job is merged, closed or abandoned" → "the job is merged, closed or abandoned, or has been parked (`pr-open`, `escalated`, `blocked`) for a day". Keep the sentence "It never kills anything, and it closes nothing, with one exception: the sessions of finished jobs." word for word, or update the assert at `test_job_session.py:862` in the same commit. Recommended: change both to "the sessions of finished and long-parked jobs".
- `payload/skills/swe-factory/job.md:970-973`: "The session stays open afterwards: the owner reads it, the loop prompts it again when the job comes back, and the watchdog closes it once the job is merged, closed or abandoned, or a day after it parked. A job that comes back after that gets a new session, which resumes from the job's folder."
- `payload/skills/swe-factory/reference.md:395-398`: add "A session closed after its job parked is not listed; the job gets a new one when it is dispatched again."
- Check nothing else promises an open session: `git grep -n -i "stays open\|session stays" -- payload/skills payload/docs`. `test_skill_dispatches_instead_of_driving` (line 886) pins other sentences of these files: run it.

**Step 6:** `./run-tests.sh test_job_session.py test_up.py`, build-plugin, commit: "factory-job-session: close a parked job's session after PARKED_GRACE".

**After install:** Part A Tier D happens by itself: first pass stamps, the pass 24 hours later closes. Verify then with `grep job-sessions ~/.claude/factory/logs/up.log | tail`.

---

## Task 4: `status --strays`, a read-only drift report in the watchdog's log

**Problem:** Nothing tells the owner when the layout drifts: a second workspace with a loop's label, an `fjob-` workspace no record names, a record whose workspace was closed by hand.

**Scope (YAGNI):** three findings, plain lines, silent when clean. Unnamed agents are not reported: the owner starts them on purpose (GOO-1027) and a line every 30 minutes about them would be noise.

**Files:**
- Modify: `payload/factory/bin/factory-job-session` (docstring `:27-28`, new `cmd_strays` after `cmd_label`, `main` `:561-562`)
- Modify: `payload/factory/bin/factory-up` (`main` after `label_job_sessions()`, new caller beside it)
- Modify: `payload/skills/swe-factory/reference.md:395-398`
- Test: `payload/factory/tests/test_job_session.py`, `payload/factory/tests/test_up.py`

**Step 1: Write the failing test** (`test_job_session.py`, after `test_status_only_reads`):

```python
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
```

**Step 2:** `./run-tests.sh test_job_session.py -k strays`. Expected: FAIL. Today `status --strays` is read as `status <job>` with job `--strays` and prints `{"sessions": []}`.

**Step 3: Minimal implementation**

```python
def cmd_strays() -> None:
    """Read-only: what drifted from "one recorded workspace per job, one
    workspace per label". One line per finding, nothing when all is in
    order. It makes no helper call and writes nothing."""
    snap = snapshot()
    if snap is None:
        print("herdr is not reachable; strays unknown")
        sys.exit(4)
    spaces = snap[1]
    jobs = read_state()
    recorded = {e.get("workspace_id") for e in jobs.values()}
    by_label: dict = {}
    for w in spaces:
        if isinstance(w.get("label"), str):
            by_label.setdefault(w["label"], []).append(w["workspace_id"])
    for label, ids in sorted(by_label.items()):
        if len(ids) > 1:
            print(f"duplicate label {label}: {', '.join(ids)}")
        for wid in ids:
            if label.startswith(PREFIX) and wid not in recorded:
                print(f"stray workspace {label} ({wid}): no job session record names it")
    for job, e in sorted(jobs.items()):
        if label_of(spaces, e.get("workspace_id")) != e["agent"]:
            print(f"stray record {e['agent']} (job {job}): its workspace is gone")
```

In `main`, **before** the `status` branch (line 561):

```python
    elif a == ["status", "--strays"] and not dry:
        cmd_strays()
```

Add to the docstring after line 28 and to the usage string: `status --strays`: "What drifted: a label two workspaces carry, an `fjob-` workspace no record names, a record whose workspace is gone. Read-only."

**Step 4:** `./run-tests.sh test_job_session.py`. Expected: PASS (`test_usage`, line 837, has `["status", "a", "b"]` as a bad call: still bad).

**Step 5: Wire it into the watchdog.** In `test_up.py`: add `["status", "--strays"]` to the allowed list in `World.run` (the Task 2c block), then the failing test:

```python
def test_watchdog_logs_strays(tmp_path, monkeypatch, capsys):
    w = alive_world(session_out={"status": (0, "duplicate label merge: w7, w8\n")})
    lines, _ = run_up(UP_PATH, tmp_path, w, monkeypatch, capsys)
    assert _session_calls(w) == [["close-finished"], ["label"], ["status", "--strays"]]
    assert "job-sessions: duplicate label merge: w7, w8" in lines
    w = alive_world()
    run_up(UP_PATH, tmp_path, w, monkeypatch, capsys, dry=True, tag="dry")
    assert _session_calls(w)[-1] == ["status", "--strays"]    # read-only: the same in a dry run
```

Run it (expected FAIL: two calls, not three), then in `factory-up` add beside `label_job_sessions`:

```python
def report_strays() -> None:
    """What drifted in herdr (`factory-job-session status --strays`): read-only."""
    job_sessions("status", "--strays")
```

and call `report_strays()` in `main` after `label_job_sessions()`. Update the three lists from Task 2c Step 5 again: the parity test's `new` list gets `(sys.executable, helper + "-job-session", "status", "--strays")` (no `--dry-run` suffix), and the two `_session_calls` asserts get `["status", "--strays"]` appended.

**Step 6:** `./run-tests.sh test_up.py test_job_session.py`. Expected: PASS.

**Step 7: Docs.** `reference.md:395-398`: add "`factory-job-session status --strays`: read-only; lists a label two workspaces carry, an `fjob-` workspace no record names, and a record whose workspace is gone. The watchdog logs its lines in `~/.claude/factory/logs/up.log` as `job-sessions: ...`." `factory-up` docstring: one sentence. build-plugin, commit: "factory-job-session status --strays: a read-only drift report, logged by the watchdog".

---

## Task 5 (OPTIONAL, OWNER DECISION): open a job's session in the job's worktree

Do this only after Task 2 is installed and the owner has looked at the sidebar. If the tokens are enough, skip this task and say so on the Linear issue.

**What it changes:** `job_cwd` (`factory-job-session:287-319`) returns the repo profile's `path`, so the session's cwd is the main checkout. herdr accepts any folder for `workspace create --cwd` (API `WorkspaceCreateParams.cwd`), and `factory --read-only show <job>` prints the job's `worktree` (for NOUS: `~/development/RAG_system/.claude/worktrees/factory-<job-id>`). With the worktree as cwd, herdr's `branch` shows `factory/<job-id>`.

**Risks the owner must accept first (none of them tested):**
- **`.claude` loading.** Claude Code would load `.claude/settings.json`, `CLAUDE.md`, hooks and project skills from the job branch's tree, not from the main checkout. The orchestrating session would then run under whatever the branch carries, including a change the job itself makes to those files.
- **First-run prompts.** A folder Claude Code has not seen may show a trust prompt. `herdr agent start` then returns `agent_not_ready` (herdr's skill text), and `open` exits 1 ("herdr agent start failed").
- **The worktree goes away.** `factory gc` removes the worktree of a finished job before `close-finished` runs in the same watchdog pass (`factory-up:234-235`): for a moment a live session's cwd no longer exists.
- **Per-folder state.** Claude Code's project memory and permissions are keyed by folder, so each job session starts without the main checkout's.
- **The row gets long.** `factory/<job-id>` is longer than herdr's sidebar (`sidebar_max_width` 36).

**Files:**
- Modify: `payload/factory/bin/factory-job-session:316-319` (the end of `job_cwd`), docstring `:23-26`
- Modify: `payload/skills/swe-factory/loop.md:74-76` ("It opens a workspace with a Claude agent for the job in the job's repo")
- Test: `payload/factory/tests/test_job_session.py` (`World` `:53-65`, `:102-105`; after line 366)

**Step 1: Extend the fake.** `World.__init__`: add parameter `worktree=None` and `self.worktree = worktree`. In `World.run`, after the `profile` branch (line 105):

```python
        if argv[1:3] == ["--read-only", "show"] and len(argv) == 4:
            if self.worktree is None:
                return subprocess.CompletedProcess(argv, 1, "", "factory: no such job\n")
            return subprocess.CompletedProcess(argv, 0, json.dumps({"worktree": self.worktree}), "")
```

**Step 2: Failing test**

```python
def test_a_new_session_opens_in_the_jobs_worktree_when_it_is_there(js, monkeypatch, capsys):
    tree = js.HOME / "development" / "RAG_system" / ".claude" / "worktrees" / f"factory-{JOB}"
    tree.mkdir(parents=True)
    w = World(worktree=str(tree))
    opened(js, w, monkeypatch, capsys)
    assert w.acts()[0] == ["workspace", "create", "--label", name_of(js), "--cwd", str(tree), "--no-focus"]
    # no worktree on this Mac, a path outside the home, or no answer: the repo checkout, as before
    for bad in (str(tree) + "-gone", "/etc", None):
        w = World(worktree=bad)
        opened(js, w, monkeypatch, capsys, JOB2)
        assert w.acts()[0][5] == nous_dir(js), bad
        js.STATE.unlink()
```

**Step 3:** `./run-tests.sh test_job_session.py -k jobs_worktree`. Expected: FAIL (`--cwd` is the repo checkout).

**Step 4: Implementation.** New function before `job_cwd`, and its last line (319) becomes `return (job_worktree(job) or got), 0, ""`:

```python
def job_worktree(job: str):
    """The job's worktree, when `F show` names one that is a folder under
    this home; else None, and the session opens in the repo checkout."""
    rc, out = helper("--read-only", "show", job)
    if rc != 0:
        return None
    try:
        path = json.loads(out).get("worktree")
    except (ValueError, AttributeError):
        return None
    if not (isinstance(path, str) and path.startswith(str(HOME) + os.sep)
            and ".." not in path.split("/")):
        return None
    try:
        return Path(path) if Path(path).is_dir() else None
    except OSError:
        return None
```

**Step 5:** `./run-tests.sh test_job_session.py`. Expected: PASS after adding `["--read-only", "show", JOB]` to the exact helper-call lists at lines 320 and 638 (`show` now follows `profile` for a new workspace). `test_an_existing_workspace_needs_no_profile` (line 424) must still pass unchanged: no `show` call either.

**Step 6: Manual check before install (the owner, in a scratch herdr workspace):** start Claude Code by hand in one job's worktree and confirm no trust prompt appears, the factory hooks load, and `F show <job>` works from there. Only then install.

**Step 7:** update `loop.md:74-76` ("in the job's worktree, or the job's repo when the worktree is not on this Mac") and the script docstring, check `test_skill_dispatches_instead_of_driving` still passes, build-plugin, commit: "factory-job-session: open a job's session in its worktree".

---

## Task 6: Final verification and Linear report

**Step 1: Full affected suites on the final tree**

```bash
./run-tests.sh test_job_session.py test_up.py test_factory.py test_read_only.py test_guard.py
./run-tests.sh
/usr/bin/python3 -I scripts/build-plugin --check
git status --short            # expected: clean
git log --oneline origin/main..HEAD
```

Expected: every test passes, `--check` exits 0. Record the head commit.

**Step 2: Cross-host note.** These changes are in the helper scripts the watchdog runs under launchd, not in host-specific hooks, so Claude Code and Codex share them. State that on the issue instead of running a per-host check (`AGENTS.md`, loop step 3).

**Step 3: Linear.** In project `P-GOO-4`, first read "Developing SWE Factory with Claude Code and Codex", then search for an existing issue before filing each of these (one per Part B task):

1. "factory-up: start a loop in the labelled workspace that has a free shell; name duplicate labels" (Task 1)
2. "Job sessions: report issue, phase and PR to herdr's sidebar (`factory-job-session label`)" (Task 2; include the `config.toml` snippet and the owner decision on the `branch` row)
3. "Job sessions: close a parked job's session after PARKED_GRACE (owner decision: 24 h)" (Task 3)
4. "Job sessions: `status --strays`, a read-only drift report in the watchdog log" (Task 4)
5. "Job sessions: open in the job's worktree (owner decision, optional)" (Task 5; list the five risks; leave open if skipped)

Plus one for Part A: "Herdr one-time cleanup: test workspaces, duplicate `merge`, old `job-*` tabs" with the runbook and what the owner approved.

On each issue, add once: the revision tested, the commands above with their results, and what stays unverified (below). Leave an issue open when an owner decision is pending.

**Step 4:** Open one pull request against `main` with Tasks 1-4 (Task 5 separately if the owner wants it). Do not merge it.

---

## Verified vs inferred

**Verified (read-only, 2026-12-11):**
- `origin/main` is `e57328b`; the installed `~/.claude/factory/bin/factory-job-session` is byte-equal to it (`diff -q`).
- All line numbers above, from `git show origin/main:<path>`.
- herdr CLI syntax from the binary's usage strings: `tab close <tab_id>`, `workspace close <workspace_id> [--group]`, `workspace report-metadata <workspace_id> --source ID [--token NAME=VALUE] [--clear-token NAME] [--seq N] [--ttl-ms N]`. Parameter shapes from `herdr api schema --json`.
- Sidebar rows and `$name` tokens from `herdr --default-config`; the owner's `config.toml` sets no sidebar rows.
- The live inventory (36 workspaces, 66 tabs, 67 panes, 52 agents), the 20 records in `job-sessions.json` and each job's phase from `factory --read-only list --json`.
- `close-finished --dry-run` prints nothing; `up.log` shows the abandoned GOO-830 session closed at 2026-12-11T01:01:41 and `factory-2: alive (idle)`.
- `factory --read-only show <job>` prints `worktree` and `linear`; `list --json` rows have `id, phase, round, pr, home, lease` (no `linear` yet).
- The test constraints named in the tasks: the parity test (`test_up.py:457`), the single `"factory-job-session"` string (`test_job_session.py:866`), the no-`list`-call pin for mode `on` (`test_job_session.py:638`).

**Inferred, not verified:**
- That the Tier B workspaces are test leftovers (from their names, cwd and titles), and what `w6:t3`, `w6:tB`, `w6:t7`, `w6:t8`, `w6:tA` and `wH` are.
- How herdr renders a row of unset `$tokens`, whether it merges or replaces tokens per source, and what happens to tokens with no `--ttl-ms`.
- How two `merge` workspaces first arose; Task 1 fixes the one path the code shows.
- That `d.get("linear")` is set for every job the list returns (seen for one job in `show`).
- The exact shape of the `list --json` test at `test_factory.py:1811` and whether `ui/` pins the row keys: Task 2a says to read both first.
- Every Task 5 risk (trust prompt, `.claude` loading, memory per folder): reasoned from how Claude Code and herdr are documented to behave, not tried.
- None of the code in this plan was run. The tests are written against the fixtures as read; expect small fixes on first run.
