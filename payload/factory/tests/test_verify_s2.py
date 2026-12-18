"""Verifier v1, build step 2: run_group with env and recorded groups, the
child environment, the sandbox, the clean check, verify-env, verify-prep,
verify-run, verify-confirm, verify-collect with pytest, the agent file, the
gh-guard pattern, gc and the review file (VERIFIER-SPEC.md sections 4, 5,
6.1, 6.2, 6.3, 6.7, 6.9 and 7).

The numbers in the docstrings are the tests of section 9.1.

Unit tests fake the runner by replacing `run_group` and make the throwaway
"worktrees" as plain clones of a toy repo in tmp_path. Tests marked `live`
run real pytest, real sandbox-exec, real processes and real git worktrees,
all under scratchpad/tmp-verify-s2/; they skip unless FACTORY_LIVE=1.

Run: cd ~/.claude/factory/tests && uv run -q --no-project --with pytest python -m pytest -q
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import signal
import stat
import subprocess
import sys
import time
from pathlib import Path

import pytest

from test_factory import BIN, F, call, jobs, make_job, sh  # noqa: F401
from test_guard import blocked, g  # noqa: F401
from test_verify_s1 import set_mode, spec_text, vjobs  # noqa: F401

STAGE = BIN.parent.parent  # mirrors ~/.claude
LIB = BIN.parent.parent / "factory" / "lib"
FIX = Path(__file__).parent / "fixtures" / "verify"
LIVE = os.environ.get("FACTORY_LIVE") == "1"
# Live runs only (FACTORY_LIVE=1). The default was a session scratchpad
# that a /tmp cleanup wiped; it is now under the staging folder in HOME.
LIVE_ROOT = Path(os.environ.get(
    "FACTORY_LIVE_TMP",
    str(Path.home() / "development" / "factory-staging" / "tmp-verify-s2")))
JID = "2026-11-25-goo-9-calc"
REPRO = "backend/tests/unit/test_verify_calc.py"
REPRO_BODY = "from calc import add\n\n\ndef test_add():\n    assert add(2, 2) == 4\n"


def live(fn):
    """@pytest.mark.live, skipped unless FACTORY_LIVE=1."""
    return pytest.mark.live(pytest.mark.skipif(not LIVE, reason="live: set FACTORY_LIVE=1")(fn))


# ------------------------------------------------------------ harness --

def toy_repo(root: Path, extra_head: dict | None = None) -> tuple[Path, str, str]:
    """A repo with a bug on develop (the base) and its fix plus a committed
    test on factory/j (the head)."""
    repo = root / "repo"
    repo.mkdir(parents=True)
    sh("git", "init", "-q", "-b", "develop", str(repo), cwd=root)
    sh("git", "config", "user.email", "t@example.com", cwd=repo)
    sh("git", "config", "user.name", "t", cwd=repo)
    files = {
        ".gitignore": "__pycache__/\n.env.local\n",
        "backend/pytest.ini": "[pytest]\npythonpath = .\ntestpaths = tests\n",
        "backend/calc.py": "def add(a, b):\n    return a - b\n",
        "backend/tests/unit/test_old.py": "def test_old():\n    assert True\n",
        "frontend/next-env.d.ts": "// generated\n",
        "AGENTS.md": "rules\n",
    }
    for p, text in files.items():
        (repo / p).parent.mkdir(parents=True, exist_ok=True)
        (repo / p).write_text(text)
    sh("git", "add", "-A", cwd=repo)
    sh("git", "commit", "-qm", "base", cwd=repo)
    base = sh("git", "rev-parse", "HEAD", cwd=repo)
    sh("git", "checkout", "-qb", "factory/j", cwd=repo)
    head_files = {"backend/calc.py": "def add(a, b):\n    return a + b\n",
                  "backend/tests/unit/test_calc.py":
                      "from calc import add\n\n\ndef test_add_two():\n    assert add(2, 2) == 4\n",
                  "AGENTS.md": "rules, changed\n"}
    head_files.update(extra_head or {})
    for p, text in head_files.items():
        (repo / p).parent.mkdir(parents=True, exist_ok=True)
        (repo / p).write_text(text)
    sh("git", "add", "-A", cwd=repo)
    sh("git", "commit", "-qm", "fix", cwd=repo)
    head = sh("git", "rev-parse", "HEAD", cwd=repo)
    sh("git", "checkout", "-q", "develop", cwd=repo)
    return repo, base, head


def clone_add(path: Path, sha: str, timeout=None) -> bool:
    """Unit-test stand-in for `verify_worktree_add`: `git worktree add
    --detach` of the toy repo, with no process group and no timeout. Fix
    round 3 of step 4: a real worktree, not a clone, because the clean check
    now runs git only in a worktree whose `.git` file names its own folder
    under the repo's `.git/worktrees/`."""
    path.parent.mkdir(parents=True, exist_ok=True)
    sh("git", "worktree", "add", "-q", "--detach", str(path), sha, cwd=F.REPO)
    return True


def clone_remove(path) -> None:
    if path and Path(path).exists():
        shutil.rmtree(path)
        subprocess.run(["git", "worktree", "prune"], cwd=F.REPO, capture_output=True)


_RUN_NONCES: dict = {}


def run_nonce(env: dict) -> str:
    """The run's nonce, as the plugin or the Node preload reads it: from the
    nonce pipe FACTORY_VERIFY_NONCE_FD names (the helper never puts the
    nonce itself in the child's environment). A fake runs in this process,
    so the nonce is kept per descriptor and a fake may ask for it again:
    the pipe's write end is already closed, so a read of a pipe drained
    before gives b"" at once."""
    assert "FACTORY_VERIFY_NONCE" not in env
    fd = int(env["FACTORY_VERIFY_NONCE_FD"])
    got = os.read(fd, 256)
    if got:
        _RUN_NONCES[fd] = got.decode()
    return _RUN_NONCES[fd]


def plugin_report(env: dict, report: dict) -> None:
    """Write a fake plugin report as the plugin does (GOO-863 (1)): to the
    helper's report pipe with the run's nonce, or to FACTORY_VERIFY_OUT
    when the helper gave no pipe."""
    fd = (env or {}).get("FACTORY_VERIFY_REPORT_FD")
    if fd:
        os.write(int(fd), json.dumps({**report, "nonce": run_nonce(env)}).encode())
    else:
        Path(env["FACTORY_VERIFY_OUT"]).write_text(json.dumps(report))


def mutated_fix(cwd) -> bool:
    """A tracked file outside the test folders is changed in the tree: a
    mutant of the fix (the fix-only control changes only test-side files)."""
    out = subprocess.run(["git", "status", "--porcelain"], cwd=cwd, capture_output=True, text=True).stdout
    return any(line[:2].strip() == "M" and "/tests/" not in line[3:] for line in out.splitlines())


class Runner:
    """Fake `run_group`: answers the import check, and writes a plugin
    report for each pytest invocation from a per-side plan."""

    def __init__(self, base: str):
        self.base = base
        self.plan = {"base": [], "head": []}
        self.default = {"base": "assert-fail", "head": "pass"}
        self.calls: list[dict] = []
        self.missing: list[dict] = []   # import-check rows
        self.hook = None
        # GOO-863 (3): a head run on a tree whose fix a mutant changed fails
        # the reproduction by assertion unless the plan says otherwise (None:
        # the side's default, so every mutant survives).
        self.mutant = "assert-fail"
        self.report_hook = None   # called with each report before it is written

    def __call__(self, args, timeout, cwd, env=None, on_start=None):
        side = "base" if sh("git", "rev-parse", "HEAD", cwd=cwd) == self.base else "head"
        call_ = {"args": list(args), "timeout": timeout, "cwd": str(cwd), "env": env, "side": side}
        self.calls.append(call_)
        if any(str(a).endswith("verify_imports.py") for a in args):
            out = "".join(json.dumps(r) + "\n" for r in self.missing) + json.dumps({"done": True}) + "\n"
            return subprocess.CompletedProcess(args, 0, out, "")
        targets = env["FACTORY_VERIFY_TARGETS"].split(os.pathsep)
        call_["contents"] = {t: (Path(cwd) / t).read_text() for t in targets if (Path(cwd) / t).exists()}
        mutated = side == "head" and self.mutant and mutated_fix(cwd)
        if self.hook:
            self.hook(call_)
        step = self.plan[side].pop(0) if self.plan[side] else (
            self.mutant if mutated else self.default[side])
        if step == "timeout":
            raise subprocess.TimeoutExpired(args, timeout)
        if isinstance(step, str):
            step = {"add": step}
        tests = {}
        for t in targets:
            for name, st in step.items():
                tests[f"{t[len('backend/'):]}::test_{name}"] = {
                    "status": st, "when": "call", "why": None, "path": t,
                    "line": None if st == "pass" else f"assert {name} failed"}
        report = {"plugin": 5, "rootdir": "backend", "python": "3.11.13", "pytest": "9.2.0",
                  "targets": targets, "tests": tests, "collect_errors": [], "collect_skipped": [],
                  "blocked": [], "blocked_after_finish": [], "foreign_modules": []}
        code = 0 if all(r["status"] == "pass" for r in tests.values()) else 1
        report["exit"] = code
        if self.report_hook:
            self.report_hook(report)
        plugin_report(env, report)
        return subprocess.CompletedProcess(args, code, "pytest output\n", "")

    def pytest_calls(self):
        return [c for c in self.calls if "FACTORY_VERIFY_TARGETS" in (c["env"] or {})
                and not any(str(a).endswith("verify_imports.py") for a in c["args"])]


class VT:
    """The state of one verify test: toy repo, job, runner, paths."""


def last_json(capsys) -> dict:
    out = capsys.readouterr().out.strip().splitlines()
    return json.loads(out[-1])


def pin_for(jid: str) -> dict:
    p = F.verify_plan(jid)
    return {"kind": p["kind"], "reproducible": p["reproducible"], "reason": p["reason"],
            "proof": p["proof"], "surface": p["surface"], "surface_404": p["surface_404"],
            "spec_sha": p["spec_sha"], "at": 1}


@pytest.fixture
def vt(vjobs, tmp_path, monkeypatch):
    t = VT()
    t.repo, t.base, t.head = toy_repo(tmp_path / "toy")
    monkeypatch.setattr(F, "REPO", t.repo)
    monkeypatch.setattr(F, "WORKTREES", tmp_path / "wts")
    monkeypatch.setattr(F, "verify_worktree_add", clone_add)
    monkeypatch.setattr(F, "verify_worktree_remove", clone_remove)
    monkeypatch.setattr(F, "port_free", lambda port: True)
    set_mode("shadow")
    make_job(vjobs, JID, phase="review", round=1, worktree=str(t.repo), branch="factory/j",
             base_sha=t.base, created="2026-11-25T10:00:00")
    (vjobs / JID / "spec.md").write_text(spec_text())
    F.STORE.docs[JID]["verify_pin"] = pin_for(JID)
    t.venv = tmp_path / "venv"
    (t.venv / "bin").mkdir(parents=True)
    t.prepared = []

    def fake_prepare(job, key, rec, runner, base_tree, deadline=None):
        t.prepared.append((job, key, runner, str(base_tree) if base_tree else None))
        return {"venvs": {"base": str(t.venv), "head": str(t.venv)}}, None

    monkeypatch.setattr(F, "prepare", fake_prepare)
    t.runner = Runner(t.base)
    monkeypatch.setattr(F, "run_group", t.runner)
    t.jobs = vjobs
    t.tmp = tmp_path
    return t


def env_start(t, capsys, key="1") -> dict:
    assert call(F.cmd_verify_env, JID, [key]) == 0
    return last_json(capsys)


def write_repro(folder: Path, body: str = REPRO_BODY, path: str = REPRO, extra: dict | None = None):
    (folder / "repro" / path).parent.mkdir(parents=True, exist_ok=True)
    (folder / "repro" / path).write_text(body)
    data = {"runner": "pytest", "targets": [path], "observes": "add(2, 2) returns 4"}
    data.update(extra or {})
    (folder / "repro.json").write_text(json.dumps(data))


def prep(key="1"):
    assert call(F.cmd_verify_prep, JID, key) == 0


def run(token: str, capsys) -> tuple[int, dict, str]:
    code = call(F.cmd_verify_run, token)
    out = capsys.readouterr().out
    rec = F.rec_by_token(token) or {}
    folder = Path(rec.get("folder") or F.VERIFY_DIR / token)
    last = json.loads((folder / "last-run.json").read_text()) if (folder / "last-run.json").exists() else {}
    return code, last, out


def rec_of(key="1") -> dict:
    return F.rec_read(JID, key)


def to_red_and_flip(t, capsys, key="1") -> dict:
    env = env_start(t, capsys, key)
    folder = Path(env["folder"])
    write_repro(folder)
    prep(key)
    code, last, out = run(env["token"], capsys)
    assert (code, last["outcome"]) == (0, "red"), out
    code, last, out = run(env["token"], capsys)
    assert (code, last["outcome"]) == (0, "flip"), out
    return env


# --------------------------------------------------------- verify-env --

def test_changed_section_after_the_pin_exits_2_in_verify_env(vt, capsys):
    """9.1 test 6, the verify-env half: a spec edited after the pin. Gate
    mode: in shadow mode the same edit is recorded and skipped (step 3, fix
    round 2; test_verify_s3.py)."""
    set_mode("gate 2026-11-01")
    (vt.jobs / JID / "spec.md").write_text(spec_text().replace("It answers 500", "It answers 502"))
    assert call(F.cmd_verify_env, JID, ["1"]) == 2
    assert "only F reopen --to spec re-pins" in capsys.readouterr().err
    assert not F.WORKTREES.exists()


def test_verify_env_creates_only_the_base_worktree_with_a_neutral_name(vt, capsys):
    """9.1 test 12: real git; neither path nor folder holds the job id, base
    or head; no head worktree exists."""
    env = env_start(vt, capsys)
    assert env["run"] == "agent" and env["base_sha"] == vt.base and env["round"] == 1
    wt = Path(env["base_worktree"])
    assert sh("git", "rev-parse", "HEAD", cwd=wt) == vt.base
    assert [p.name for p in F.WORKTREES.iterdir()] == [wt.name]
    for name in (wt.name, Path(env["folder"]).name):
        assert not any(w in name for w in ("goo", "calc", "base", "head", "2026"))
    assert len(env["token"]) == 10 and wt.name.startswith(f"verify-{env['token']}-")
    assert Path(env["folder"]) == F.VERIFY_DIR / env["token"]
    rec = rec_of()
    assert rec["worktrees"]["head"] is None and rec["head"] == vt.head
    assert sorted(os.listdir(env["folder"])) == ["answers.md", "evidence", "repro", "spec.md"]
    assert os.listdir(Path(env["folder"]) / "repro") == []
    assert "head" not in json.dumps({k: v for k, v in env.items() if k != "run"})


def test_verify_env_folder_holds_only_spec_and_owner_answers(vt, capsys):
    """9.1 test 13: only the owner's text of answers files reaches the folder."""
    (vt.jobs / JID / "answers-1.md").write_text(
        "## The factory asked\nShould X be Y? SECRET-QUESTION\n\n### Why\nbuild.md says SECRET-WHY\n\n"
        "## The owner answered\nOwner: yes, Y.\n")
    for name in ("build.md", "decision.md", "pr-body.md"):
        (vt.jobs / JID / name).write_text("SECRET-BUILD\n")
    (vt.jobs / JID / "round-1").mkdir()
    (vt.jobs / JID / "round-1" / "review-code.md").write_text("SECRET-REVIEW\n")
    env = env_start(vt, capsys)
    folder = Path(env["folder"])
    answers = (folder / "answers.md").read_text()
    assert "Owner: yes, Y." in answers
    assert "SECRET" not in answers and "The factory asked" not in answers
    assert (folder / "spec.md").read_text() == (vt.jobs / JID / "spec.md").read_text()
    text = "".join(p.read_text() for p in folder.rglob("*") if p.is_file())
    assert "SECRET" not in text


BYDESIGN = ("## Verification\nKind: bug\nReproducible: no (needs-live-service)\nProof: pytest\n"
            "Surface: the Redis queue\n\n### Why not\nOnly a live Redis shows it.\n")


def test_verify_env_by_design_makes_one_attempt_then_writes_inconclusive(vt, capsys, monkeypatch):
    """9.1 test 14; no attempt when the budget says WAIT."""
    (vt.jobs / JID / "spec.md").write_text(spec_text(BYDESIGN))
    F.STORE.docs[JID]["verify_pin"] = pin_for(JID)
    monkeypatch.setattr(F, "budget_state", lambda: {"go": False, "why": "five_hour 90%"})
    assert call(F.cmd_verify_env, JID, ["1"]) == 0
    assert last_json(capsys) == {"run": "none", "result": "INCONCLUSIVE", "mode": "by-design"}
    entry = F.STORE.docs[JID]["verify_shadow"]["1"]
    assert (entry["verdict"], entry["why"], entry["mode"]) == (
        "INCONCLUSIVE", "by-design:needs-live-service", "by-design")
    assert entry["pr_line"] == ("Verification: not reproduced (needs-live-service); "
                                "waits for the owner's waiver.")
    text = (vt.jobs / JID / "round-1" / "shadow-verify.md").read_text()
    assert text.startswith("VERDICT: INCONCLUSIVE\n") and "MODE: by-design" in text
    assert "Only a live Redis shows it." in text
    assert not F.WORKTREES.exists()
    # With budget: one attempt, never a repair attempt.
    monkeypatch.setattr(F, "budget_state", lambda: {"go": True})
    F.STORE.docs[JID].pop("verify_shadow")
    env = env_start(vt, capsys)
    assert env["run"] == "agent"
    rec = rec_of()
    assert rec["by_design"] == "needs-live-service" and rec["attempts"] == F.VERIFY_ATTEMPTS
    # The attempt never reaches red: collect writes the by-design result, no RETRY.
    assert call(F.cmd_verify_confirm, JID, "1") == 0
    capsys.readouterr()
    assert call(F.cmd_verify_collect, JID, ["1"]) == 0
    out = capsys.readouterr().out
    assert not out.startswith("RETRY") and "INCONCLUSIVE" in out
    assert F.STORE.docs[JID]["verify_shadow"]["1"]["why"] == "by-design:needs-live-service"
    # A second verify-env on that head writes the by-design result, no new attempt.
    F.STORE.docs[JID].pop("verify_shadow")
    assert call(F.cmd_verify_env, JID, ["1"]) == 0
    assert last_json(capsys)["run"] == "none"


def test_verify_env_by_design_with_proof_none_skips_the_attempt(vt, capsys, monkeypatch):
    """Step 1 open issue 2: a by-design pin with `Proof: none` makes no attempt."""
    (vt.jobs / JID / "spec.md").write_text(spec_text(BYDESIGN.replace("Proof: pytest", "Proof: none")))
    F.STORE.docs[JID]["verify_pin"] = pin_for(JID)
    monkeypatch.setattr(F, "budget_state", lambda: {"go": True})
    assert call(F.cmd_verify_env, JID, ["1"]) == 0
    assert last_json(capsys)["run"] == "none"


def test_verify_env_refuses_a_second_run_on_a_collected_head(vt, capsys):
    """9.1 test 15."""
    to_red_and_flip(vt, capsys)
    assert call(F.cmd_verify_confirm, JID, "1") == 0
    assert call(F.cmd_verify_collect, JID, ["1"]) == 0
    capsys.readouterr()
    assert call(F.cmd_verify_env, JID, ["1"]) == 1
    out = last_json(capsys)
    assert out["run"] == "skip" and out["why"].startswith("already verified on ")
    assert "fatal" not in out


def test_verify_env_resumes_agent_confirm_and_collect_states(vt, capsys, monkeypatch):
    """9.1 test 16, and a stale env is replaced after its groups are killed."""
    env = env_start(vt, capsys)
    again = env_start(vt, capsys)
    assert (again["run"], again["token"], again["resumed"]) == ("agent", env["token"], True)
    write_repro(Path(env["folder"]))
    prep()
    run(env["token"], capsys)
    assert env_start(vt, capsys)["run"] == "confirm"
    assert call(F.cmd_verify_confirm, JID, "1") == 0
    capsys.readouterr()
    assert env_start(vt, capsys)["run"] == "collect"
    # A stale env (past the attempt wall, never red): its groups are killed
    # and it is replaced by a new one.
    vt2 = rec_of()
    killed = []
    monkeypatch.setattr(F, "recover_group", lambda g: killed.append(g["pgid"]) or "killed")

    def stale(r):
        r.update(red_sha=None, confirm=None, state="open", started=F.now() - F.VERIFY_ATTEMPT_WALL - 5,
                 groups=[{"pgid": 424242, "start": "x"}])
    F.rec_update(JID, "1", stale)
    new = env_start(vt, capsys)
    assert new["run"] == "agent" and new["token"] != vt2["token"]
    assert killed == [424242]
    assert not Path(vt2["folder"]).exists()


def test_verify_env_shadow_skips_on_budget_wait_and_gate_does_not(vt, capsys, monkeypatch):
    """9.1 test 17."""
    monkeypatch.setattr(F, "budget_state", lambda: {"go": False})
    assert call(F.cmd_verify_env, JID, ["1"]) == 1
    assert last_json(capsys) == {"run": "skip", "why": "budget"}
    assert F.STORE.docs[JID]["verify_shadow"]["1"]["skipped"] == "budget"
    set_mode("gate 2026-01-01")
    assert env_start(vt, capsys)["run"] == "agent"


def test_shell_proof_shadow_avoids_unrunnable_agents_but_gate_still_requires_proof(vt, capsys, monkeypatch):
    files = ["run-ci.sh", "backend/tests/unit/ci/test_run_ci_cleanup.py"]
    monkeypatch.setattr(F, "changed_files", lambda *a, **kw: files)
    for rnd in ("1", "2"):
        assert call(F.cmd_verify_env, JID, [rnd]) == 1
        result = last_json(capsys)
        assert result["run"] == "skip" and "shell" in result["why"]
        assert F.STORE.docs[JID]["verify_shadow"][rnd]["skipped_head"] == vt.head
        assert F.rec_read(JID, rnd) is None
    set_mode("gate 2026-01-01")
    assert env_start(vt, capsys)["run"] == "agent"


def test_shell_proof_keeps_verifier_for_renamed_source(vt, capsys, monkeypatch):
    def changed(d, include_rename_sources=False):
        return ["script.sh"] + (["backend/src/old.py"] if include_rename_sources else [])
    monkeypatch.setattr(F, "changed_files", changed)
    assert env_start(vt, capsys)["run"] == "agent"


def test_shell_proof_only_for_script_changes_with_ci_tests():
    assert F.shell_only_change(["scripts/test.sh", "docs/sample.md", "backend/tests/unit/ci/test_cli.py"])
    for extra in ("backend/src/main.py", "frontend/app/page.tsx", "backend/tests/conftest.py",
                  "backend/tests/unit/ci/helpers.py", ".github/workflows/ci.yml", "requirements.txt"):
        assert not F.shell_only_change(["script.sh", extra])
    assert not F.shell_only_change(["backend/tests/unit/ci/test_cli.py"])


@pytest.mark.parametrize("mode,key", [("shadow", "verify_shadow"), ("gate 2026-01-01", "verify_runs")])
def test_shell_no_runner_is_inconclusive_without_an_attempt(vt, capsys, monkeypatch, mode, key):
    set_mode(mode)
    plan = BYDESIGN.replace("needs-live-service", "no-runner").replace("the Redis queue", "run-ci.sh")
    (vt.jobs / JID / "spec.md").write_text(spec_text(plan))
    F.STORE.docs[JID]["verify_pin"] = pin_for(JID)
    files = ["run-ci.sh", "backend/tests/unit/ci/test_cli.py"]
    monkeypatch.setattr(F, "changed_files", lambda *a, **kw: files)
    assert env_start(vt, capsys) == {"run": "none", "result": "INCONCLUSIVE", "mode": "by-design"}
    entry = F.STORE.docs[JID][key]["1"]
    assert entry["why"] == "by-design:no-runner" and entry["attempts"] == 0
    assert "waiver" in entry["pr_line"] and F.rec_read(JID, "1") is None


def test_verify_env_skips_runners_not_built_yet(vt, capsys):
    """Build step 2 skipped vitest and playwright pins ("not available").
    Build step 4 built both runners: a vitest pin now gets an agent env
    (updated by step 4; see changes-verify-s4.md)."""
    (vt.jobs / JID / "spec.md").write_text(spec_text().replace("Proof: pytest", "Proof: vitest"))
    F.STORE.docs[JID]["verify_pin"] = pin_for(JID)
    assert env_start(vt, capsys)["run"] == "agent"


def test_verify_env_off_or_no_pin_skips(vt, capsys):
    set_mode("off")
    assert call(F.cmd_verify_env, JID, ["1"]) == 1
    assert last_json(capsys)["why"].startswith("not needed")
    set_mode("shadow")
    F.STORE.docs[JID].pop("verify_pin")
    assert call(F.cmd_verify_env, JID, ["1"]) == 1
    assert last_json(capsys)["why"] == "not needed: no verification plan pinned"
    assert call(F.cmd_verify_env, JID, ["1", "--bogus"]) == 2
    assert call(F.cmd_verify_env, JID, ["backtest"]) == 2


def test_every_round_gets_a_fresh_agent_env(vt, capsys):
    """9.1 test 18: round 2 starts empty, after a flip and after a
    still-fails; prior/ exists only in the second attempt of a round."""
    to_red_and_flip(vt, capsys)
    assert call(F.cmd_verify_confirm, JID, "1") == 0
    assert call(F.cmd_verify_collect, JID, ["1"]) == 0
    capsys.readouterr()
    F.STORE.docs[JID]["round"] = 2
    env = env_start(vt, capsys, "2")
    assert env["run"] == "agent" and env["round"] == 2
    folder = Path(env["folder"])
    assert os.listdir(folder / "repro") == [] and not (folder / "prior").exists()
    # still-fails in round 2, then round 3: empty again.
    write_repro(folder)
    prep("2")
    vt.runner.default["head"] = "assert-fail"
    assert run(env["token"], capsys)[1]["outcome"] == "red"
    assert run(env["token"], capsys)[1]["why"] == "still fails by assertion"
    assert call(F.cmd_verify_confirm, JID, "2") == 0
    assert call(F.cmd_verify_collect, JID, ["2"]) == 0
    assert F.STORE.docs[JID]["verify_shadow"]["2"]["why"] == "still-fails"
    capsys.readouterr()
    F.STORE.docs[JID]["round"] = 3
    env3 = env_start(vt, capsys, "3")
    f3 = Path(env3["folder"])
    assert os.listdir(f3 / "repro") == [] and not (f3 / "prior").exists()
    # The second attempt of round 3 has prior/.
    assert call(F.cmd_verify_confirm, JID, "3") == 0
    capsys.readouterr()
    assert call(F.cmd_verify_collect, JID, ["3"]) == 2
    env3b = env_start(vt, capsys, "3")
    assert (Path(env3b["folder"]) / "prior" / "why.txt").exists()
    assert os.listdir(Path(env3b["folder"]) / "repro") == []


# --------------------------------------------------------------- runs --

@pytest.mark.parametrize("side", ["base", "head"])
def test_verify_run_refuses_an_overlay_path_that_exists_on_either_side(vt, capsys, side):
    """9.1 test 19."""
    env = env_start(vt, capsys)
    path = "backend/tests/unit/test_verify_old.py"
    sha = vt.base if side == "base" else vt.head
    repo = vt.repo
    sh("git", "checkout", "-q", "--detach", sha, cwd=repo)
    (repo / path).write_text("x = 1\n")
    sh("git", "add", path, cwd=repo)
    sh("git", "commit", "-qm", "add", cwd=repo)
    newsha = sh("git", "rev-parse", "HEAD", cwd=repo)
    sh("git", "checkout", "-q", "develop", cwd=repo)
    F.rec_update(JID, "1", lambda r: r.update(**{side: newsha}))
    write_repro(Path(env["folder"]), path=path)
    code, last, out = run(env["token"], capsys)
    assert code == 2 and "exists in the repo" in last["refused"]
    assert vt.runner.calls == []


@pytest.mark.parametrize("path,why", [
    ("backend/tests/unit/test_calc_new.py", "not an allowed place"),
    ("backend/app/test_verify_x.py", "not an allowed place"),
])
def test_overlay_check_places(tmp_path, path, why, monkeypatch):
    folder = tmp_path / "f"
    (folder / "repro").mkdir(parents=True)
    target = (folder / "repro" / path)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text("x = 1\n")
    monkeypatch.setattr(F, "VERIFY_LIB", tmp_path / "lib")
    probs = F.overlay_problems(folder, [])
    assert any(why in p for p in probs), probs


def test_overlay_check_sizes_symlinks_and_templates(tmp_path, monkeypatch):
    monkeypatch.setattr(F, "VERIFY_LIB", LIB)
    folder = tmp_path / "f"
    d = folder / "repro" / "backend" / "tests"
    d.mkdir(parents=True)
    (d / "test_verify_big.py").write_text("x" * (F.VERIFY_REPRO_MAX["file"] + 1))
    os.symlink("/etc/hosts", d / "test_verify_link.py")
    os.symlink("/etc", d / "linked_dir")
    tmpl = folder / "repro" / "frontend" / "e2e" / "verify" / "_verify.ts"
    tmpl.parent.mkdir(parents=True)
    tmpl.write_text("changed\n")
    probs = " | ".join(F.overlay_problems(folder, []))
    assert "is over" in probs and "not a plain file" in probs and "helper template was changed" in probs
    shutil.copyfile(LIB / "verify-templates" / "_verify.ts", tmpl)
    assert "template" not in " | ".join(F.overlay_problems(folder, []))


PY_OK = "import pytest\nfrom calc import add\n\n\ndef test_x():\n    assert add(1, 1) == 2\n"


@pytest.mark.parametrize("snippet,rule", [
    ("assert hasattr(add, 'x')", "hasattr()"),
    ("try:\n        add(1)\n    except Exception:\n        pass", "except Exception"),
    ("try:\n        add(1)\n    except:\n        pass", "bare except"),
    ("try:\n        add(1)\n    except (KeyError, ValueError):\n        pass", "more than one type"),
    ("try:\n        add(1)\n    except AttributeError:\n        pass", "except AttributeError"),
    ("import os\n    os.getcwd()", "os.getcwd"),
    ("import os\n    assert os.environ", "os.environ"),
    ("assert __file__", "__file__"),
    ("open('x')", "open()"),
    ("import importlib", "import of importlib"),
    ("pytest.skip('no')", "pytest.skip"),
    ("pytest.exit('no')", "pytest.exit"),
    ("getattr(add, 'x', None)", "getattr() with a default"),
    ("import factory_verify_plugin", "import of factory_verify_plugin"),
    ("pytest.importorskip('respx')", "importorskip"),
    # Fix round 1: equivalent forms the first list missed.
    ("from pathlib import Path\n    Path('x').open('w')", ".open()"),
    ("import io\n    io.open('x', 'w')", ".open()"),
    ("import os\n    os.popen('ls')", "os.popen"),
    ("import os\n    os._exit(0)", "os._exit"),
    ("import os\n    os.execv('/bin/sh', ['sh'])", "os.execv"),
    ("from os import popen", "from os import popen"),
    ("import os\n    getattr(os, 'system')('ls')", "getattr() on the module os"),
    ("import subprocess as s", "import of subprocess"),
    ("import os\n    assert os.path.exists('backend/src/new.py')", "path.exists"),
    ("from os.path import isfile", "from os.path import isfile"),
    ("import os\n    os.listdir('backend')", "os.listdir"),
    ("from pathlib import Path\n    assert Path('backend/src/new.py').exists()", ".exists() on a fixed path"),
    ("from pathlib import Path\n    assert (Path('backend') / 'src').is_file()", ".is_file() on a fixed path"),
    ("from pathlib import Path\n    list(Path('.').glob('*'))", ".glob()"),
    ("import glob", "import of glob"),
    # Fix round 1 of the final review (major): existence checks and source
    # reads the reviewer's lint_probe.py passed (hard=[]).
    ("import calc\n    assert 'new' in calc.__dict__", "calc.__dict__"),
    ("import calc\n    assert 'new' in calc.__all__", "calc.__all__"),
    ("import os as o\n    assert o.getcwd()", "os.getcwd"),
    ("import calc, linecache\n    assert 'fixed' in ''.join(linecache.getlines(calc.__file__))",
     "import of linecache"),
    ("import calc\n    assert calc.__file__", "calc.__file__"),
    ("assert 1 in add.__code__.co_consts", "add.__code__"),
    ("import io\n    assert b'fix' in io.FileIO('backend/calc.py').read()", "io.FileIO"),
    ("from io import FileIO", "from io import FileIO"),
    ("import calc\n    assert getattr(calc, '__fi' + 'le__')", "getattr() with a computed name"),
    ("import calc\n    name = 'new'\n    assert getattr(calc, name)", "getattr() with a computed name"),
    ("import calc\n    assert getattr(calc, '__dict__')", "names __dict__"),
    ("import fileinput", "import of fileinput"),
    ("import tokenize", "import of tokenize"),
    ("import codecs", "import of codecs"),
    ("import dis", "import of dis"),
    ("import builtins", "import of builtins"),
    ("from operator import attrgetter", "import of operator"),
    ("assert __spec__", "__spec__"),
    ("assert __builtins__", "__builtins__"),
    ("import calc\n    assert calc.__spec__", "calc.__spec__"),
    ("assert add.__globals__['add']", "add.__globals__"),
    ("from os import path as p\n    assert p.exists('backend/src/new.py')", "path.exists"),
    ("import os.path as osp\n    assert osp.isfile('backend/src/new.py')", "path.isfile"),
    ("import os\n    o = os\n    o.getcwd()", "os.getcwd"),
    ("import sys as s\n    assert 'calc' in s.modules", "sys.modules"),
    ("g = getattr\n    g(add, 'x', None)", "getattr() with a default"),
    ("h = hasattr\n    assert h(add, 'x')", "hasattr()"),
    ("assert list(map(hasattr, [add], ['x']))", "hasattr used as a value"),
])
def test_lint_hard_rules_python(snippet, rule):
    """9.1 test 20 (Python half): each hard rule refuses with its name."""
    text = PY_OK.replace("assert add(1, 1) == 2", snippet)
    hard, _ = F.lint_python("backend/tests/test_verify_x.py", text)
    assert any(rule in h for h in hard), hard
    assert F.lint_python("backend/tests/test_verify_x.py", PY_OK) == ([], [])


def test_lint_probe_of_a_test_made_file_is_allowed():
    """Fix round 1: an existence probe on an expression that starts at
    pytest's tmp_path is the test's own file and passes; a probe of a path
    the lint cannot place (a variable) is only a soft flag."""
    text = ("def test_x(tmp_path, out):\n    p = tmp_path / 'a.csv'\n    assert p.exists()\n"
            "    assert (tmp_path / 'b').is_dir()\n    assert out.exists()\n")
    hard, soft = F.lint_python("backend/tests/test_verify_x.py", text)
    assert hard == [] and soft == ["existence probe .exists(): backend/tests/test_verify_x.py:3",
                                   "existence probe .exists(): backend/tests/test_verify_x.py:5"]


@pytest.mark.parametrize("line,rule", [
    ("it.only('x', () => {});", "focus or skip"),
    ("test.skip('x', () => {});", "focus or skip"),
    ("const k = process.env.KEY;", "environment"),
    ("import fs from 'fs';", "imports fs"),
    ("import { readFileSync } from 'node:fs';", "imports fs"),
    ("// @ts-ignore", "silences"),
    ("// @ts-expect-error", "silences"),
    ("// @ts-nocheck", "silences"),
    ("const x = y as any;", "as any"),
    ("declare module 'x' {}", "silences"),
    ("declare global { var x: number }", "silences"),
    ("const v = VERIFY_PORT;", "VERIFY_"),
    ("const p = require('x');", "require()"),
    # Review r1, blocker (defence in depth for risk R15): the routes to a
    # process or a listener the Node preload does not cover.
    ("import net from 'net';", "imports a Node module that reaches the network"),
    ("import * as http from \"http\";", "imports a Node module that reaches the network"),
    ("const { Worker } = await import('worker_threads');", "imports a Node module that reaches the network"),
    ("import os from 'os';", "imports a Node module that reaches the network"),
    ("const m = await import(name);", "import() of a computed name"),
    ("const m = await import(`./${'child'}_process`);", "import() of a computed name"),
    ("const cp = process.getBuiltinModule('child_process');", "Node's internals"),
    ("process.binding('spawn_sync');", "Node's internals"),
    ("const r = process.mainModule.require;", "Node's internals"),
    ("const e = process['en' + 'v'];", "Node's internals"),
    ("const f = new Function('return this')();", "eval() or Function()"),
    ("eval('1 + 1');", "eval() or Function()"),
    ("import { createRequire } from '@/lib/x';", "createRequire"),
])
def test_lint_hard_rules_typescript(line, rule):
    """9.1 test 20 (TypeScript half)."""
    hard, _ = F.lint_ts("frontend/src/a/__tests__/verify-x.test.ts", f"{line}\n")
    assert any(rule in h for h in hard), hard


def test_lint_keeps_module_names_that_only_look_like_node_ones():
    """Review r1: the new TypeScript rules leave a literal dynamic import, a
    project module whose path ends in a Node name, vi.importActual, and a
    function whose name ends in `Function` or `eval` alone."""
    text = ("import { it, expect, vi } from 'vitest'\n"
            "import { thing } from '../module'\nimport { os } from '@/lib/os'\n"
            "it('x', async () => {\n  const m = await import('@/lib/format')\n"
            "  const a = await vi.importActual('@/lib/format')\n"
            "  expect(myFunction(1)).toBe(2)\n  expect(doEval(m, a, thing, os)).toBe(true)\n})\n")
    assert F.lint_ts("frontend/src/a/__tests__/verify-x.test.ts", text)[0] == []


def test_lint_soft_rules_only_flag():
    """9.1 test 20: soft rules are listed, never refused."""
    text = ("import { thing } from '../thing';\n"
            "expect(thing).toBeDefined();\n"
            "const t = x as unknown as Foo;\n"
            "thing?.();\n"
            "expect(typeof thing === 'function').toBe(true);\n"
            "expect('run' in thing).toBe(true);\n")
    hard, soft = F.lint_ts("frontend/src/a/__tests__/verify-x.test.ts", text)
    assert hard == []
    joined = " | ".join(soft)
    for needle in ("toBeDefined()", "as unknown as", "optional call on an imported name",
                   "typeof compared with a string", "`in` on an imported object"):
        assert needle in joined, joined


def test_lint_refuses_the_run_with_exit_2(vt, capsys):
    env = env_start(vt, capsys)
    write_repro(Path(env["folder"]), body=PY_OK.replace("assert add(1, 1) == 2", "assert hasattr(add, 'x')"))
    code, last, _ = run(env["token"], capsys)
    assert code == 2 and last["refused"].startswith("lint: ") and "hasattr()" in last["refused"]
    assert vt.runner.calls == []


@pytest.fixture
def tree(tmp_path, monkeypatch):
    """Fix round 3 of step 4: a worktree of the toy repo (the clean check
    runs git only in a worktree whose `.git` names its own folder)."""
    repo, base, _ = toy_repo(tmp_path)
    (repo / ".gitignore").write_text("__pycache__/\n.env.local\nnode_modules/\n.next/\n")
    sh("git", "commit", "-qam", "ignore", cwd=repo)
    sha = sh("git", "rev-parse", "HEAD", cwd=repo)
    monkeypatch.setattr(F, "REPO", repo)
    wt = tmp_path / "wts" / "verify-0123456789-abcd"
    clone_add(wt, sha)
    (wt / "frontend" / "node_modules" / "x").mkdir(parents=True)
    (wt / "frontend" / "node_modules" / "x" / "i.js").write_text("1")
    (wt / "frontend" / ".next" / "cache").mkdir(parents=True)
    (wt / "frontend" / ".next" / "cache" / "a").write_text("1")
    (wt / "backend" / "tests" / "node_modules").mkdir(parents=True)
    (wt / "backend" / "tests" / "node_modules" / "y").write_text("1")
    return wt, sha


@pytest.mark.parametrize("break_it,needle", [
    (lambda r, s: sh("git", "commit", "-q", "--allow-empty", "-m", "x", cwd=r), "HEAD is"),
    (lambda r, s: (r / "backend" / "calc.py").write_text("x = 2\n"), "tracked file differs"),
    (lambda r, s: (sh("git", "update-index", "--assume-unchanged", "backend/calc.py", cwd=r),
                   (r / "backend" / "calc.py").write_text("x = 3\n")), "hidden index flags"),
    (lambda r, s: (r / "frontend" / ".env.local").write_text("K=1\n"), "unknown file frontend/.env.local"),
    (lambda r, s: (r / "backend" / "new.py").write_text("x\n"), "unknown file backend/new.py"),
])
def test_clean_check(tree, break_it, needle):
    """9.1 test 21 (real git): each case is a problem; the clean tree is not."""
    repo, sha = tree
    assert F.tree_problems(repo, sha) == []
    break_it(repo, sha)
    probs = F.tree_problems(repo, sha)
    assert any(needle in p for p in probs), probs


def test_clean_check_accepts_overlay_rewritten_and_ignored_folders(tree, monkeypatch):
    """9.1 test 21: next-env.d.ts is restored and accepted; node_modules at any
    depth and frontend/.next/ are accepted; the command uses --ignored=matching."""
    repo, sha = tree
    (repo / "frontend" / "next-env.d.ts").write_text("// rewritten by next\n")
    (repo / "backend" / "tests" / "unit" / "test_verify_a.py").write_text("x\n")
    (repo / "uploads").mkdir()
    (repo / "uploads" / "f").write_text("1")
    (repo / ".hypothesis" / "examples").mkdir(parents=True)
    (repo / ".hypothesis" / "examples" / "e").write_text("1")
    seen = []
    real = subprocess.run

    def spy(args, **kw):
        seen.append(list(args))
        return real(args, **kw)

    monkeypatch.setattr(F.subprocess, "run", spy)
    assert F.tree_problems(repo, sha, ["backend/tests/unit/test_verify_a.py"]) == []
    assert (repo / "frontend" / "next-env.d.ts").read_text() == "// generated\n"
    assert any("--ignored=matching" in a for a in seen)
    assert F.ignored_ok("a/b/node_modules/") and F.ignored_ok("frontend/.next/")
    assert F.ignored_ok("backend/__pycache__/") and F.ignored_ok("data/arxiv/x.pdf")
    assert not F.ignored_ok("backend/.next/") and not F.ignored_ok(".env.local")


def test_clean_check_anchors_uploads_and_accepts_hypothesis(tree):
    """Fix round 1: `uploads/` and `data/arxiv/` are accepted only at the
    worktree root (where backend imports make them), never deeper; an
    honest hypothesis test's `.hypothesis/` is accepted."""
    repo, sha = tree
    assert F.ignored_ok("uploads/f") and F.ignored_ok("data/arxiv/2401.1.pdf")
    assert F.ignored_ok(".hypothesis/examples/e") and F.ignored_ok("backend/.hypothesis/x")
    for p in ("backend/uploads/f", "backend/src/api/uploads/x.py", "backend/data/arxiv/x"):
        assert not F.ignored_ok(p), p
    (repo / "backend" / "src" / "api" / "uploads").mkdir(parents=True)
    (repo / "backend" / "src" / "api" / "uploads" / "x.py").write_text("x = 1\n")
    probs = F.tree_problems(repo, sha)
    assert any("unknown file backend/src/api/uploads/x.py" in p for p in probs), probs


def test_runner_environment(vt, capsys, monkeypatch):
    """9.1 test 22."""
    monkeypatch.setenv("FAKE_SECRET_TOKEN", "sk-test-not-real")
    env = env_start(vt, capsys)
    write_repro(Path(env["folder"]))
    prep()
    seen_home = []
    vt.runner.hook = lambda c: seen_home.append(os.listdir(c["env"]["HOME"]))
    run(env["token"], capsys)
    calls = vt.runner.pytest_calls()
    assert len(calls) == 2
    c = calls[0]
    child = c["env"]
    assert "FAKE_SECRET_TOKEN" not in child and "sk-test-not-real" not in json.dumps(child)
    assert child["PATH"] == F.VERIFY_PATH
    home = Path(child["HOME"])
    # GOO-910 (1): an empty HOME in the env's private run folder, never in
    # the agent's folder, and gone once the call ends.
    assert seen_home == [[], []]
    assert str(home).startswith(str(F.verify_private_dir(Path(env["folder"]))) + "/")
    assert not str(home).startswith(env["folder"]) and not home.exists()
    assert child["TIKTOKEN_CACHE_DIR"] == str(F.VERIFY_TIKTOKEN_CACHE)
    # Fix round 1: the pycache mirror and the profile (both name the venv,
    # so the job) sit in the private run folder, not in the agent's folder.
    priv = F.verify_private_dir(Path(env["folder"]))
    assert child["PYTHONPYCACHEPREFIX"] == str(priv / "pycache")
    assert not child["PYTHONPYCACHEPREFIX"].startswith(env["folder"])
    assert child["REDIS_URL"] == "redis://127.0.0.1:9/15" and child["ENVIRONMENT"] == "testing"
    assert child["PYTHONPATH"] == str(F.VERIFY_LIB)
    for k, v in child.items():
        if k in F.VERIFY_PYTEST_ENV:
            continue  # the repo's own CI placeholders
        for word in ("base", "head"):
            assert word not in v.lower().replace(str(vt.tmp).lower(), ""), (k, v)
    args = c["args"]
    assert args[:2] == ["/usr/bin/sandbox-exec", "-f"]
    assert Path(args[2]).parent == priv and not args[2].startswith(env["folder"])
    assert args[3:] == F.pytest_argv(vt.venv, [REPRO])
    assert c["cwd"] == env["base_worktree"]
    profile = Path(args[2]).read_text()
    real_home = os.path.realpath(str(F.HOME))
    assert f'(deny file-read* (subpath "{real_home}"))' in profile
    assert "(deny file-write*)" in profile
    rec = rec_of()
    p, q = rec["ports"]
    # Deviation (measured): pytest gets a loopback allow list, not the
    # section's deny list; see verify_profile.
    allows = sorted(l for l in profile.splitlines() if l.startswith("(allow network-outbound"))
    assert allows == sorted(f'(allow network-outbound (remote ip "localhost:{x}"))' for x in (p, q, 9))
    assert "unix-socket" not in profile and '"localhost:*"' not in profile
    assert profile.index("(deny network-outbound)") < profile.index(allows[0])
    node = F.verify_profile(Path(env["base_worktree"]), Path(env["folder"]), None, [p, q], "playwright")
    # Build step 4 replaced the Node runners' deny list (it leaked) with an
    # allow list: the env's ports, 9 and the ephemeral range minus the
    # denied services (see verify_profile; updated by step 4). Review r1,
    # minor 16 a: only Playwright (`next dev`) keeps the ephemeral range.
    for port in (4100, 4699, q + 2 if q + 2 <= F.VERIFY_PORT_HI else p - 2, 5432, 54322):
        assert f'(remote ip "localhost:{port}")' not in node
    for port in (p, q, 9, 49152, 65535):
        assert f'(allow network-outbound (remote ip "localhost:{port}"))' in node
    assert '"localhost:*"' not in node and "(deny network-outbound (remote" not in node
    vit = F.verify_profile(Path(env["base_worktree"]), Path(env["folder"]), None, [p, q], "vitest")
    vallows = sorted(l for l in vit.splitlines() if l.startswith("(allow network-outbound"))
    assert vallows == allows   # the env's two ports and 9, as pytest's


def test_two_phases(vt, capsys):
    """9.1 test 24: no head worktree before red; red needs two assert-fail
    results; the head worktree and change.diff appear at red; the green
    phase runs the frozen hash."""
    env = env_start(vt, capsys)
    folder = Path(env["folder"])
    write_repro(folder)
    prep()
    vt.runner.plan["base"] = ["assert-fail", "pass"]
    code, last, out = run(env["token"], capsys)
    assert (code, last["outcome"]) == (0, "not red") and "flaky" in last["why"]
    assert out.strip().splitlines()[-1] == f"RUN 1: not red ({last['why']})"
    assert rec_of()["worktrees"]["head"] is None and "head_worktree" not in last
    assert not (folder / "change.diff").exists()
    (folder / "repro" / REPRO).write_text(REPRO_BODY + "\n# take 2\n")
    code, last, out = run(env["token"], capsys)
    assert (code, last["outcome"], out.strip()) == (0, "red", "RUN 2: red")
    assert sh("git", "rev-parse", "HEAD", cwd=last["head_worktree"]) == vt.head
    assert last["head"] == vt.head
    diff = (folder / "change.diff").read_text()
    assert "backend/calc.py" in diff and "test_calc.py" not in diff and "AGENTS.md" not in diff
    files = (folder / "change-files.txt").read_text()
    assert "AGENTS.md\t(left out: instruction file)" in files
    assert "backend/tests/unit/test_calc.py\t(left out: test file)" in files
    # The overlay never stays in a worktree after a phase.
    assert not (Path(env["base_worktree"]) / REPRO).exists()
    code, last, out = run(env["token"], capsys)
    assert (last["phase"], last["outcome"], out.strip()) == ("green", "flip", "RUN 3: flip")
    rec = rec_of()
    assert rec["runs"][-1]["repro_sha"] == rec["red_sha"]
    assert [c["side"] for c in vt.runner.pytest_calls()] == ["base"] * 4 + ["head"] * 2
    assert len((folder / "runs.jsonl").read_text().splitlines()) == 3
    assert (folder / "evidence" / "run-3").is_dir()


def test_wrong_fail_on_the_base_is_not_red(vt, capsys):
    env = env_start(vt, capsys)
    write_repro(Path(env["folder"]))
    prep()
    vt.runner.missing = [{"file": REPRO, "line": 1, "module": "calc", "name": "mul",
                          "kind": "missing-name", "error": "x"}]
    code, last, _ = run(env["token"], capsys)
    assert last["outcome"] == "not red"
    assert "depends on a symbol the base lacks: calc.mul" in last["why"]


def test_verify_run_never_runs_unchanged_files_twice_in_a_phase(vt, capsys):
    """9.1 test 25."""
    env = env_start(vt, capsys)
    write_repro(Path(env["folder"]))
    prep()
    vt.runner.plan["base"] = ["pass", "pass"]
    assert run(env["token"], capsys)[1]["why"] == "base passed"
    code, last, _ = run(env["token"], capsys)
    assert code == 1 and last["refused"].startswith("unchanged")
    (Path(env["folder"]) / "repro" / REPRO).write_text(REPRO_BODY + "# v2\n")
    assert run(env["token"], capsys)[1]["outcome"] == "red"
    assert run(env["token"], capsys)[1]["outcome"] == "flip"
    code, last, _ = run(env["token"], capsys)
    assert code == 1 and last["refused"].startswith("unchanged")
    assert len(vt.runner.pytest_calls()) == 6


def test_one_revision_after_the_head_is_allowed_and_recorded(vt, capsys):
    """9.1 test 26; a second is refused."""
    env = env_start(vt, capsys)
    folder = Path(env["folder"])
    write_repro(folder)
    prep()
    assert run(env["token"], capsys)[1]["outcome"] == "red"
    vt.runner.plan["head"] = ["wrong-fail", "wrong-fail"]
    last = run(env["token"], capsys)[1]
    assert (last["outcome"], last["why"]) == ("no flip", "invalid on the head")
    (folder / "repro" / REPRO).write_text(REPRO_BODY.replace("(2, 2) == 4", "(3, 3) == 6"))
    last = run(env["token"], capsys)[1]
    assert (last["phase"], last["outcome"], last["revisions_left"]) == ("red", "red", 0)
    rec = rec_of()
    assert rec["revisions"] == 1 and "-    assert add(2, 2) == 4" in rec["revision_diffs"][0]
    assert str(folder) not in rec["revision_diffs"][0]
    assert run(env["token"], capsys)[1]["outcome"] == "flip"
    (folder / "repro" / REPRO).write_text(REPRO_BODY + "# third\n")
    code, last, _ = run(env["token"], capsys)
    assert code == 1 and last["refused"] == "revision limit"


def test_verify_run_limits(vt, capsys, monkeypatch):
    """9.1 test 27: calls (refused ones count), phases, the wall, a phase that
    would end after the wall; the call ends before VERIFY_CALL_MAX."""
    env = env_start(vt, capsys)
    tok = env["token"]
    write_repro(Path(env["folder"]))
    prep()
    F.rec_update(JID, "1", lambda r: r.update(calls=F.VERIFY_CALLS_MAX))
    code, last, _ = run(tok, capsys)
    assert code == 1 and last["refused"] == "limit: write your draft"
    assert rec_of()["calls"] == F.VERIFY_CALLS_MAX + 1
    F.rec_update(JID, "1", lambda r: r.update(calls=0, runs=[{"phase": "red", "repro_sha": "x"}] * F.VERIFY_RUNS_MAX))
    assert run(tok, capsys)[1]["refused"] == "limit: write your draft"
    F.rec_update(JID, "1", lambda r: r.update(runs=[], started=F.now() - F.VERIFY_ATTEMPT_WALL))
    assert run(tok, capsys)[1]["refused"] == "limit: write your draft"
    F.rec_update(JID, "1", lambda r: r.update(started=F.now() - F.VERIFY_ATTEMPT_WALL + 100))
    assert run(tok, capsys)[1]["refused"] == "limit: write your draft"
    assert vt.runner.calls == []
    F.rec_update(JID, "1", lambda r: r.update(started=F.now()))
    monkeypatch.setattr(F, "VERIFY_CALL_MAX", 100)
    run(tok, capsys)
    assert vt.runner.calls and all(c["timeout"] <= 85 for c in vt.runner.calls)


def test_a_timed_out_invocation_is_wrong_fail(vt, capsys):
    env = env_start(vt, capsys)
    write_repro(Path(env["folder"]))
    prep()
    vt.runner.plan["base"] = ["timeout", "assert-fail"]
    last = run(env["token"], capsys)[1]
    assert last["outcome"] == "not red" and "timeout" in last["why"]


def test_verify_run_waits_for_prep_and_reports_its_failure(vt, capsys, monkeypatch):
    """9.1 test 28."""
    env = env_start(vt, capsys)
    write_repro(Path(env["folder"]))
    monkeypatch.setattr(F, "VERIFY_CALL_MAX", 15 + F.phase_worst("pytest"))
    code, last, _ = run(env["token"], capsys)
    assert code == 1 and last["refused"] == "environment still preparing: call again"
    monkeypatch.setattr(F, "prepare", lambda *a, **k: ({}, "venv build failed: no such package"))
    assert call(F.cmd_verify_prep, JID, "1") == 1
    assert rec_of()["prep"]["state"] == "failed"
    (Path(env["folder"]) / "repro" / REPRO).write_text(REPRO_BODY + "# 2\n")
    code, last, _ = run(env["token"], capsys)
    assert code == 1 and last["refused"] == "environment: venv build failed: no such package"
    assert vt.runner.calls == []


def test_verify_run_malformed_repro_json_exits_2(vt, capsys):
    env = env_start(vt, capsys)
    folder = Path(env["folder"])
    write_repro(folder, extra={"runner": "jest"})
    assert call(F.cmd_verify_run, env["token"]) == 2
    write_repro(folder, extra={"targets": ["backend/tests/unit/test_verify_missing.py"]})
    assert call(F.cmd_verify_run, env["token"]) == 2
    assert call(F.cmd_verify_run, "0000000000") == 2


def test_tampering_ends_the_env(vt, capsys):
    """A run that changes its worktree: tampered, exit 1, INCONCLUSIVE."""
    env = env_start(vt, capsys)
    write_repro(Path(env["folder"]))
    prep()
    vt.runner.hook = lambda c: (Path(c["cwd"]) / "backend" / "calc.py").write_text("x\n")
    code, last, out = run(env["token"], capsys)
    assert code == 1 and "worktree changed" in out and last["outcome"] == "tampered"
    assert rec_of()["state"] == "tampered"
    assert call(F.cmd_verify_confirm, JID, "1") == 0
    assert F.verify_verdict(rec_of())["why"] == "tampered"
    capsys.readouterr()
    # INCONCLUSIVE on the first attempt: one more attempt (section 6.3, collect step 3).
    assert call(F.cmd_verify_collect, JID, ["1"]) == 2
    assert capsys.readouterr().out.splitlines()[1] == "VERIFY: RETRY tampered"


def test_recovery_rule_units(monkeypatch):
    """9.1 test 29 (units): EPERM from killpg(pgid, 0) is no live member; a
    group with no member is gone."""
    def eperm(pgid, sig):
        raise PermissionError(1, "Operation not permitted")

    monkeypatch.setattr(F.os, "killpg", eperm)
    assert F.group_alive(12345) is False
    monkeypatch.undo()
    assert F.recover_group({"pgid": 999999, "start": "x"}) == "gone"


def test_verify_run_and_confirm_recover_recorded_groups_first(vt, capsys, monkeypatch):
    """9.1 test 29: the next verify-run and verify-confirm go through the
    recorded groups."""
    seen = []
    monkeypatch.setattr(F, "recover_group", lambda g: seen.append(g["pgid"]) or "killed")
    env = env_start(vt, capsys)
    F.rec_update(JID, "1", lambda r: r.update(groups=[{"pgid": 5555, "start": "s"}]))
    run(env["token"], capsys)
    assert seen == [5555] and rec_of()["groups"] == []
    F.rec_update(JID, "1", lambda r: r.update(groups=[{"pgid": 6666, "start": "s"}]))
    call(F.cmd_verify_confirm, JID, "1")
    assert seen == [5555, 6666]


def test_run_group_env_and_on_start(tmp_path):
    """run_group: `env` replaces the child environment; `on_start` runs
    before the wait with the group id; a failing on_start kills the group."""
    got = []
    res = F.run_group([sys.executable, "-c", "import os; print(sorted(os.environ))"], 30,
                      tmp_path, env={"ONLY": "1"}, on_start=got.append)
    assert "'ONLY'" in res.stdout and "HOME" not in res.stdout
    assert len(got) == 1 and got[0] > 0

    def boom(pgid):
        raise RuntimeError("record failed")

    with pytest.raises(RuntimeError):
        F.run_group(["sleep", "30"], 60, tmp_path, on_start=boom)


# ---------------------------------------------------------- classifier --

INDEX = json.loads((FIX / "index-pytest.json").read_text())["fixtures"]


@pytest.mark.parametrize("row", [r for r in INDEX if not r["mislabel"]], ids=lambda r: r["fixture"])
def test_classify_pytest_stage0_fixtures(row):
    """9.1 test 31 (recorded reports): every stage 0 fixture the plugin labels
    right classifies to its expected status; collection errors and exit 5
    make the side invalid; old reports without `path` map to backend/."""
    report = json.loads((FIX / row["fixture"]).read_text())
    files = sorted({"backend/" + n.split("::")[0] for n in report["tests"]}) or ["backend/tests/x.py"]
    r = F.classify_pytest(report, row["process_exit"], False, files)
    want = row["expected"].split()[0].rstrip(";")
    if not report["tests"]:
        assert r["invalid"], r
        return
    statuses = {v["status"] for v in r["tests"].values()}
    if r["invalid"]:
        assert want == "wrong-fail"
    elif want in ("pass", "skipped"):
        assert want in statuses
    else:
        assert statuses == {want}, (statuses, want)
    assert all(t.startswith("backend/") for t in r["tests"])


def test_classify_pytest_rules():
    """9.1 test 31: a missing report is wrong-fail; a timeout too; a test of
    a file that is not a target; foreign modules; empty plugin targets; a
    module-level skip keeps its reason; not-run is never a pass."""
    assert F.classify_pytest(None, 1, False, ["backend/tests/a.py"])["invalid"].startswith("no readable")
    assert F.classify_pytest(None, None, True, ["backend/tests/a.py"])["invalid"].startswith("timeout")
    base = {"rootdir": "backend", "targets": ["backend/tests/a.py"], "collect_errors": [],
            "foreign_modules": [], "tests": {
                "tests/a.py::t": {"status": "assert-fail", "line": "\x1b[31massert 1\x1b[0m",
                                  "path": "backend/tests/a.py"},
                "tests/b.py::t": {"status": "assert-fail", "path": "backend/tests/b.py"},
                "tests/a.py::n": {"status": "not-run", "path": "backend/tests/a.py"}}}
    r = F.classify_pytest(base, 1, False, ["backend/tests/a.py"])
    assert r["tests"]["backend/tests/a.py::t"] == {"status": "assert-fail", "why": None, "line": "assert 1"}
    assert r["tests"]["backend/tests/b.py::t"]["why"] == "not a reproduction file: backend/tests/b.py"
    assert r["tests"]["backend/tests/a.py::n"]["status"] == "wrong-fail"
    r = F.classify_pytest({**base, "foreign_modules": ["/x/worktrees/factory-y/backend/src/a.py"]}, 1,
                          False, ["backend/tests/a.py"])
    assert r["invalid"].startswith("imports another worktree")
    r = F.classify_pytest({**base, "targets": []}, 1, False, ["backend/tests/a.py"])
    assert r["invalid"] == "the plugin saw no reproduction targets"
    skip = {**base, "tests": {}, "collect_skipped": [{"nodeid": "tests/a.py", "reason": "no respx"}]}
    assert F.classify_pytest(skip, 5, False, ["backend/tests/a.py"])["invalid"] == "pytest exit 5: no respx"
    r = F.classify_pytest(base, 1, False, ["backend/tests/a.py"],
                          {"backend/tests/a.py": ["src.x.y"]})
    assert r["tests"]["backend/tests/a.py::t"]["why"] == "depends on a symbol the base lacks: src.x.y"
    ce = {**base, "tests": {}, "collect_errors": [{"nodeid": "tests/a.py", "line": "E ImportError"}]}
    r = F.classify_pytest(ce, 2, False, ["backend/tests/a.py"], {"backend/tests/a.py": ["calc.mul"]})
    assert r["invalid"] == "depends on a symbol the base lacks: calc.mul"


def test_one_shared_verify_venv_when_requirements_are_equal(vjobs, tmp_path, monkeypatch):
    """9.1 test 37; the tiktoken cache is seeded once. GOO-1071: the job's
    own venv (the builder session's) is never used, even with every extra."""
    built = []
    monkeypatch.setattr(F, "build_verify_venv",
                        lambda job, key, venv, sha, work, deadline=None, **kw:
                        built.append((venv.name, sha)) or None)
    digests = {"b" * 40: "same", "h" * 40: "same"}
    monkeypatch.setattr(F, "reqs_digest", lambda sha: digests[sha])
    rec = {"base": "b" * 40, "head": "h" * 40}
    jv = F.VENVS / "j"
    (jv / "bin").mkdir(parents=True)
    (jv / "bin" / "python").write_text("")
    site = jv / "lib" / "python3.11" / "site-packages"
    site.mkdir(parents=True)
    (site / "hypothesis").mkdir()
    (site / "xdist").mkdir()
    venvs, why = F.choose_venvs("j", "1", rec)
    assert why is None and venvs["base"] == venvs["head"] == str(F.VENVS / "j-verify")
    assert built == [("j-verify", "h" * 40)]
    (site / "respx").mkdir()
    built.clear()
    venvs, _ = F.choose_venvs("j", "1", rec)
    assert venvs == {"base": str(F.VENVS / "j-verify"), "head": str(F.VENVS / "j-verify")}
    assert built == [("j-verify", "h" * 40)]
    built.clear()
    digests["b" * 40] = "other123ffff"
    venvs, _ = F.choose_venvs("j", "1", rec)
    # Fix round 1: different requirement files give one venv per side, each
    # named by its files' digest, never by its side; the job venv is unused.
    assert venvs == {"base": str(F.VENVS / "j-verify-other123"), "head": str(F.VENVS / "j-verify-same")}
    assert built == [("j-verify-same", "h" * 40), ("j-verify-other123", "b" * 40)]
    assert not any(w in v for v in venvs.values() for w in ("-base", "-head"))
    seeds = []

    def fake_seed(job, key, args, timeout, cwd, env):
        seeds.append(env["TIKTOKEN_CACHE_DIR"])
        (Path(env["TIKTOKEN_CACHE_DIR"]) / F.VERIFY_TIKTOKEN_FILE).write_text("x")
        return subprocess.CompletedProcess(args, 0, "", ""), 1.0, False

    monkeypatch.setattr(F, "run_recorded", fake_seed)
    assert F.seed_tiktoken("j", "1", jv) is None
    assert F.seed_tiktoken("j", "1", jv) is None
    assert seeds == [str(F.VERIFY_TIKTOKEN_CACHE)]


def test_venv_recipe_swaps_the_torch_url(vjobs, tmp_path, monkeypatch):
    """verify-prep's recipe: the lock's torch URL becomes torch==2.6.0, with
    the CI extras; the real HOME is kept for the caches."""
    lock = "numpy==2.0\ntorch @ https://download.pytorch.org/whl/cpu/torch-2.6.0.whl\n"
    monkeypatch.setattr(F, "git_show", lambda sha, path: lock if "lock" in path else "pytest\n")
    cmds = []

    def fake(job, key, args, timeout, cwd, env):
        cmds.append(args)
        if args[1] == "venv":
            v = Path(args[-1])
            (v / "bin").mkdir(parents=True)
            (v / "bin" / "python").write_text("")
            for n in F.VERIFY_VENV_NEEDS:
                (v / "lib" / "python3.11" / "site-packages" / n).mkdir(parents=True)
        return subprocess.CompletedProcess(args, 0, "", ""), 1.0, False

    monkeypatch.setattr(F, "run_recorded", fake)
    v = tmp_path / "venvs" / "j-verify"
    assert F.build_verify_venv("j", "1", v, "a" * 40, tmp_path / "work") is None
    assert cmds[0][:5] == ["uv", "venv", "--quiet", "--python", "3.11"]
    install = cmds[1]
    lock_copy = Path(install[install.index("-r") + 1]).read_text()
    assert "torch==2.6.0" in lock_copy and "download.pytorch.org" not in lock_copy
    assert "respx>=0.22.0,<0.23" in install and "hypothesis==6.112.2" in install
    cmds.clear()
    assert F.build_verify_venv("j", "1", v, "a" * 40, tmp_path / "work") is None
    assert cmds == []  # reused: same requirement files


def test_only_the_base_requirement_files_build_outside_the_sandbox(vjobs, tmp_path, monkeypatch):
    """Requirement files the head changed install wheels only (`--no-build`):
    a source build runs its setup.py or PEP 517 backend outside the sandbox.
    Files equal to the base's, and the base side's own, build as before."""
    built, real_build = [], F.build_verify_venv
    monkeypatch.setattr(F, "build_verify_venv",
                        lambda job, key, venv, sha, work, deadline=None, build=True, base=None:
                        built.append((sha, build, base)) or None)
    digests = {"b" * 40: "same", "h" * 40: "same"}
    monkeypatch.setattr(F, "reqs_digest", lambda sha: digests[sha])
    rec = {"base": "b" * 40, "head": "h" * 40}
    assert F.choose_venvs("j", "1", rec)[1] is None
    assert built == [("h" * 40, True, None)]   # the head's files are the base's
    built.clear()
    digests["h" * 40] = "changed1"
    assert F.choose_venvs("j", "1", rec)[1] is None
    assert built == [("h" * 40, False, "b" * 40), ("b" * 40, True, None)]
    cmds = []

    def fake(job, key, args, timeout, cwd, env):
        cmds.append(args)
        if args[1] == "venv":
            Path(args[-1]).mkdir(parents=True)
        return subprocess.CompletedProcess(args, 0, "", ""), 1.0, False

    monkeypatch.setattr(F, "git_show", lambda sha, path: "numpy==2.0\n")
    monkeypatch.setattr(F, "reqs_digest", lambda sha: sha)
    monkeypatch.setattr(F, "run_recorded", fake)
    real_build("j", "1", tmp_path / "v1", "a" * 40, tmp_path / "work", build=False)
    assert cmds[1][:3] == ["uv", "pip", "install"] and "--no-build" in cmds[1]
    cmds.clear()
    real_build("j", "1", tmp_path / "v2", "a" * 40, tmp_path / "work")
    assert cmds[1][:3] == ["uv", "pip", "install"] and "--no-build" not in cmds[1]


def _probe_pkg(root: Path, name: str, version: str, mark: Path) -> Path:
    """A local package whose in-tree PEP 517 backend writes `mark` when it
    runs (and builds a real wheel); returns its directory, with an sdist of
    it in `root/dist`."""
    import tarfile
    pkg = root / f"{name}-{version}"
    pkg.mkdir(parents=True)
    (pkg / "pyproject.toml").write_text(
        '[build-system]\nrequires = []\nbuild-backend = "probebackend"\nbackend-path = ["."]\n'
        f'[project]\nname = "{name}"\nversion = "{version}"\n')
    (pkg / "PKG-INFO").write_text(f"Metadata-Version: 2.1\nName: {name}\nVersion: {version}\n")
    dist = f"{name.replace('-', '_')}-{version}.dist-info"
    (pkg / "probebackend.py").write_text(f"""import base64, hashlib, pathlib, zipfile
pathlib.Path({str(mark)!r}).write_text("ran")
def build_wheel(wheel_directory, config_settings=None, metadata_directory=None):
    files = {{"{dist}/METADATA": b"Metadata-Version: 2.1\\nName: {name}\\nVersion: {version}\\n",
             "{dist}/WHEEL": b"Wheel-Version: 1.0\\nGenerator: t\\nRoot-Is-Purelib: true\\nTag: py3-none-any\\n"}}
    rec = [k + ",sha256=" + base64.urlsafe_b64encode(hashlib.sha256(v).digest()).rstrip(b"=").decode()
           + "," + str(len(v)) for k, v in files.items()] + ["{dist}/RECORD,,"]
    name = "{name.replace('-', '_')}-{version}-py3-none-any.whl"
    with zipfile.ZipFile(pathlib.Path(wheel_directory) / name, "w") as z:
        for k, v in files.items():
            z.writestr(k, v)
        z.writestr("{dist}/RECORD", "\\n".join(rec) + "\\n")
    return name
""")
    (root / "dist").mkdir(exist_ok=True)
    with tarfile.open(root / "dist" / f"{name.replace('-', '_')}-{version}.tar.gz", "w:gz") as t:
        t.add(pkg, arcname=pkg.name)
    return pkg


def _real_uv(monkeypatch, files: dict):
    """build_verify_venv with the real uv, no network and no cache, reading
    `files[(sha, 'lock'|'ci')]` as the side's requirement files."""
    probe = subprocess.run(["uv", "python", "find", "3.11"], capture_output=True)
    if probe.returncode != 0:
        pytest.skip("no Python 3.11 for uv venv")
    monkeypatch.setenv("UV_NO_CACHE", "1")
    monkeypatch.setattr(F, "VERIFY_VENV_EXTRAS", ())
    monkeypatch.setattr(F, "git_show", lambda sha, path:
                        files.get((sha, "lock" if "lock" in path else "ci"), ""))
    F.rec_write({"job": "j", "key": "1", "state": "open", "token": "0123456789", "groups": []})


@pytest.mark.skipif(shutil.which("uv") is None, reason="uv is not on PATH")
def test_head_dependency_build_backend_never_runs(vjobs, tmp_path, monkeypatch):
    """With the real uv: a head whose requirement file names a local package
    with an in-tree PEP 517 backend runs none of its code, in each form
    (review F1): a plain direct reference; `--no-binary` with it (uv lets
    that line override `--no-build`); `-e` (uv does not apply `--no-build`
    to it); `--no-binary` in the CI file for a pin in the lock. The same
    file on the base side (the control) does run it."""
    mark = tmp_path / "RAN"
    pkg = _probe_pkg(tmp_path, "factory-probe", "1", mark)
    links = f"--no-index\n--find-links {tmp_path / 'dist'}\n"
    forms = {"plain": (f"factory-probe @ {pkg.as_uri()}\n", ""),
             "no-binary": (f"--no-binary factory-probe\nfactory-probe @ {pkg.as_uri()}\n", ""),
             "editable": (f"-e {pkg.as_uri()}\n", ""),
             "no-binary-in-ci": (links + "factory-probe==1\n", "--no-binary factory-probe\n"),
             "no-binary=": (links + "factory-probe==1\n--no-binary=:all:\n", ""),
             "requirement": (f"-r {tmp_path / 'x.txt'}\n", "")}
    (tmp_path / "x.txt").write_text(f"-e {pkg.as_uri()}\n")
    files = {}
    for i, (lock, ci) in enumerate(forms.values()):
        files[(str(i) * 40, "lock")], files[(str(i) * 40, "ci")] = lock, ci
    _real_uv(monkeypatch, files)
    for i, form in enumerate(forms):
        why = F.build_verify_venv("j", "1", tmp_path / f"vh{i}", str(i) * 40, tmp_path / "work",
                                  build=False)
        assert why and why.startswith(("venv build failed: the head's requirement files differ",
                                       "venv build refused: the head's")), (form, why)
        assert not mark.exists(), form
    why = F.build_verify_venv("j", "1", tmp_path / "vb", "0" * 40, tmp_path / "work")
    assert why is None and mark.exists()   # control: the backend runs when a build is allowed


@pytest.mark.skipif(shutil.which("uv") is None, reason="uv is not on PATH")
def test_head_keeps_the_base_pins_that_need_a_build(vjobs, tmp_path, monkeypatch):
    """Review F2: NOUS's lock pins gevent, which needs a build on macOS, so
    a head that only touched a comment or the CI file was refused. A pin the
    base has too, from the same index, builds (as in the base's own venv);
    a pin the head added or changed that needs a build is still refused,
    and so is a kept pin when the head changed the index options."""
    kept, added = tmp_path / "RAN-kept", tmp_path / "RAN-added"
    _probe_pkg(tmp_path, "factory-kept", "1", kept)
    _probe_pkg(tmp_path, "factory-added", "1", added)
    links = f"--no-index\n--find-links {tmp_path / 'dist'}\n"
    b, h1, h2, h3 = "b" * 40, "1" * 40, "2" * 40, "3" * 40
    files = {(b, "lock"): links + "factory-kept==1\n    # via -r requirements.in\n", (b, "ci"): "# Testing\n",
             (h1, "lock"): links + "factory-kept==1\n    # via -r requirements-cpu.in\n",
             (h1, "ci"): "# Testing, changed\n",
             (h2, "lock"): links + "factory-kept==1\n", (h2, "ci"): "factory-added==1\n",
             (h3, "lock"): f"--no-index\n--find-links {tmp_path / 'dist'}/\nfactory-kept==1\n"}
    _real_uv(monkeypatch, files)
    assert F.build_verify_venv("j", "1", tmp_path / "v1", h1, tmp_path / "work", build=False, base=b) is None
    assert kept.exists()
    assert list((tmp_path / "v1").glob("lib/python3*/site-packages/factory_kept-1.dist-info"))
    kept.unlink()
    why = F.build_verify_venv("j", "1", tmp_path / "v2", h2, tmp_path / "work", build=False, base=b)
    assert why and why.startswith("venv build failed: the head's requirement files differ")
    assert kept.exists() and not added.exists()
    kept.unlink()
    why = F.build_verify_venv("j", "1", tmp_path / "v3", h3, tmp_path / "work", build=False, base=b)
    assert why and not kept.exists()
    assert F.build_verify_venv("j", "1", tmp_path / "v4", h1, tmp_path / "work", build=False) \
        .startswith("venv build failed: the head's")   # no base given: wheels only, as before
    assert not kept.exists()


def test_head_requirement_options(vjobs):
    """Only wheel sources and `--hash` pass; an option hidden on a
    continuation line is still seen; `# via -r` comments are not options."""
    ok = ("-i https://x\n--extra-index-url https://y\n--find-links=/w\n--pre\n"
          "a==1 \\\n    --hash=sha256:00\nb==2  # via -r requirements.in\n#   -e not this\n")
    assert F.head_req_option(ok) is None
    for text, opt in (("--no-binary :all:\n", "--no-binary"), ("-e .\n", "-e"), ("-e.\n", "-e"),
                      ("--editable=./x\n", "--editable"), ("-r other.txt\n", "-r"),
                      ("-c c.txt\n", "-c"), ("--only-binary :none:\n", "--only-binary"),
                      ("a==1 # x \\\n--no-binary a\n", "--no-binary"), ("--pre --no-binary a\n", "--no-binary"),
                      ("a==1 --config-settings x=y\n", "--config-settings")):
        assert F.head_req_option(text) == opt, text
    assert F.base_equal_pins("x==1\ny==2\nz @ file:///z\n", "y==2\nx==2\nz @ file:///z\n") == "y==2\n"
    assert F.base_equal_pins("-i https://evil\ny==2\n", "y==2\n") is None
    assert F.base_equal_pins("y==3\n", "y==2\n") is None


# ------------------------------------------------- confirm and verdict --

def test_confirm_uses_fresh_worktrees_and_the_private_copy(vt, capsys):
    """9.1 test 38: base, head, base, head, with its own env folder; an edit
    in the agent's folder after red changes nothing."""
    env = to_red_and_flip(vt, capsys)
    agent = {env["base_worktree"], rec_of()["worktrees"]["head"]}
    (Path(env["folder"]) / "repro" / REPRO).write_text("def test_add():\n    assert True\n")
    n = len(vt.runner.pytest_calls())
    assert call(F.cmd_verify_confirm, JID, "1") == 0
    assert capsys.readouterr().out.startswith("CONFIRM: done (")
    calls = vt.runner.pytest_calls()[n:]
    repro_calls = [c for c in calls if c["env"]["FACTORY_VERIFY_TARGETS"] == REPRO]
    assert [c["side"] for c in repro_calls] == ["base", "head", "base", "head"]
    for c in repro_calls:
        assert c["cwd"] not in agent and not c["cwd"].startswith(env["folder"])
        assert not c["env"]["HOME"].startswith(env["folder"])
        assert c["contents"][REPRO] == REPRO_BODY
    assert len({c["cwd"] for c in repro_calls}) == 2
    for p in agent:
        assert not Path(p).exists()
    assert list(F.WORKTREES.iterdir()) == []
    rec = rec_of()
    assert rec["state"] == "confirmed" and len(rec["confirm"]["results"]["base"]) == 2
    assert rec["confirm"]["committed"]["rows"]["backend/tests/unit/test_calc.py::test_add"]["flip"]
    # Build step 5 runs the controls: `a + b` has no mutation of MUTATIONS.
    assert rec["confirm"]["controls"]["mutants"] == "none possible"


def _res(**tests):
    return {"exit": 1, "invalid": None, "tests": {
        f"backend/tests/unit/test_verify_x.py::{k}": {"status": v, "why": None, "line": f"assert {k}"}
        for k, v in tests.items()}}


def _rec(base, head, **kw):
    rec = {"key": "1", "state": "confirmed", "pin": {"proof": "pytest", "kind": "bug"},
           "runner": "pytest", "red_sha": "s", "targets": ["backend/tests/unit/test_verify_x.py"],
           "observes": "x", "runs": [
               {"n": 1, "phase": "red", "repro_sha": "s", "outcome": "red", "results": base[:2]},
               {"n": 2, "phase": "green", "repro_sha": "s", "outcome": "x", "results": head[:2]}],
           "confirm": {"results": {"base": base[2:], "head": head[2:]},
                       "committed": {"files": ["backend/tests/unit/test_calc.py"], "rows": {}},
                       "controls": {}}}
    rec.update(kw)
    return rec


AF, P, WF = "assert-fail", "pass", "wrong-fail"


@pytest.mark.parametrize("rec,verdict,why", [
    (_rec([_res(a=AF)] * 4, [_res(a=P)] * 4, state="tampered"), "INCONCLUSIVE", "tampered"),
    ({**_rec([_res(a=AF)] * 4, [_res(a=P)] * 4), "confirm": {"none": "no-run"}}, "INCONCLUSIVE", "no-run"),
    (_rec([_res(a=AF)] * 3 + [_res(a=WF)], [_res(a=P)] * 4), "INCONCLUSIVE", "base-not-reproduced"),
    (_rec([_res(a=AF)] * 4, [_res(a=P)] * 3 + [_res(a=AF)]), "INCONCLUSIVE", "flaky"),
    (_rec([_res(a=AF)] * 4, [_res(a=AF)] * 4), "CHANGES", "still-fails"),
    (_rec([_res(a=AF, b=P)] * 4, [_res(a=P, b=AF)] * 4), "CHANGES", "regression"),
    (_rec([_res(a=AF)] * 4, [_res(a=WF)] * 4), "INCONCLUSIVE", "invalid-on-head"),
    (_rec([_res(a=AF, s="skipped")] * 4, [_res(a=P, s="skipped")] * 4), "INCONCLUSIVE",
     "invalid-on-head"),
    (_rec([_res(a=AF)] * 4, [_res(a=P)] * 4, pin={"proof": "playwright", "kind": "bug"}),
     "INCONCLUSIVE", "runner-downgrade"),
    ({**_rec([_res(a=AF)] * 4, [_res(a=P)] * 4),
      "confirm": {"results": {"base": [_res(a=AF)] * 2, "head": [_res(a=P)] * 2},
                  "committed": {"files": [], "rows": {}}, "controls": {}}}, "CHANGES", "no-committed-test"),
    (_rec([_res(a=AF)] * 4, [_res(a=P)] * 4), "PASS", "flip"),
    ({**_rec([_res(a=AF)] * 4, [_res(a=P)] * 4),
      "runs": [{"n": 1, "phase": "red", "repro_sha": "s", "outcome": "red",
                "results": [_res(a=AF)] * 2}]}, "INCONCLUSIVE", "no-run"),
], ids=["tampered", "no-run", "base-not-reproduced", "flaky", "still-fails", "regression",
        "invalid-on-head", "skipped-on-head", "runner-downgrade", "no-committed-test", "pass",
        "no-agent-green"])
def test_verdict_table(rec, verdict, why):
    """9.1 test 39 (the nine rows of 4.6): a head that failed once of four is
    flaky, not CHANGES; a head wrong-fail is invalid-on-head. Fix round 1
    (no-agent-green): a red-only attempt whose confirmation flips is not a
    PASS: the counted head results of 4.5 include the agent's green phase."""
    v = F.verify_verdict(rec)
    assert (v["verdict"], v["why"]) == (verdict, why)


def test_verdict_never_follows_the_draft_and_records_overclaims(vt, capsys):
    """9.1 test 39: CLAIM never changes a row; both overclaim counters."""
    env = to_red_and_flip(vt, capsys)
    (Path(env["folder"]) / "draft.md").write_text(
        "CLAIM: CHANGES\nOBSERVES: x\n\n## Reproduction\nr\n\n## Findings\n1. it is broken\n\n## Notes\nn\n")
    assert call(F.cmd_verify_confirm, JID, "1") == 0
    assert call(F.cmd_verify_collect, JID, ["1"]) == 0
    e = F.STORE.docs[JID]["verify_shadow"]["1"]
    assert (e["verdict"], e["overclaim"]) == ("PASS", "CHANGES")
    text = (vt.jobs / JID / "round-1" / "shadow-verify.md").read_text()
    assert "CLAIMED: CHANGES" in text and "not supported by the runs" in text
    assert "## Findings\nNone." in text


def test_collect_overclaim_pass(vt, capsys):
    env = env_start(vt, capsys)
    (Path(env["folder"]) / "draft.md").write_text("CLAIM: PASS\nOBSERVES: x\n")
    assert call(F.cmd_verify_confirm, JID, "1") == 0
    F.rec_update(JID, "1", lambda r: r.update(attempts=2))
    assert call(F.cmd_verify_collect, JID, ["1"]) == 0
    e = F.STORE.docs[JID]["verify_shadow"]["1"]
    assert (e["verdict"], e["why"], e["overclaim"]) == ("INCONCLUSIVE", "base-not-reproduced", "PASS")


def test_collect_retry_once_then_records_inconclusive(vt, capsys):
    """9.1 test 45; RETRY is the first stdout line; a usage error never is."""
    assert call(F.cmd_verify_collect, JID, ["x"]) == 2
    cap = capsys.readouterr()
    assert cap.out == "" and "usage" in cap.err
    env = env_start(vt, capsys)
    write_repro(Path(env["folder"]))
    (Path(env["folder"]) / "draft.md").write_text("CLAIM: INCONCLUSIVE\nOBSERVES: x\n")
    assert call(F.cmd_verify_confirm, JID, "1") == 0
    capsys.readouterr()
    assert call(F.cmd_verify_collect, JID, ["1"]) == 2
    out = capsys.readouterr().out.splitlines()
    assert out[0] == "RETRY" and out[1].startswith("VERIFY: RETRY base-not-reproduced")
    assert "verify_shadow" not in F.STORE.docs[JID]
    assert not Path(env["folder"]).exists()
    env2 = env_start(vt, capsys)
    prior = Path(env2["folder"]) / "prior"
    assert (prior / "why.txt").read_text().startswith("The first attempt ended INCONCLUSIVE")
    assert (prior / "repro" / REPRO).read_text() == REPRO_BODY
    assert (prior / "draft.md").exists()
    assert rec_of()["attempts"] == 2
    assert call(F.cmd_verify_confirm, JID, "1") == 0
    capsys.readouterr()
    assert call(F.cmd_verify_collect, JID, ["1"]) == 0
    assert capsys.readouterr().out.startswith("VERIFY: INCONCLUSIVE (shadow, base-not-reproduced")
    assert F.STORE.docs[JID]["verify_shadow"]["1"]["attempts"] == 2
    # Both attempts used: a third verify-env on the head skips.
    assert call(F.cmd_verify_env, JID, ["1"]) == 1


def test_collect_changes_when_the_change_adds_no_runnable_test(tmp_path, vjobs, monkeypatch):
    """9.1 test 46: backend/tests/__init__.py and a fixture JSON do not count."""
    repo, base, head = toy_repo(tmp_path, extra_head={
        "backend/tests/__init__.py": "", "backend/tests/fixtures/data.json": "{}\n"})
    monkeypatch.setattr(F, "REPO", repo)
    assert F.committed_tests(base, head) == ["backend/tests/unit/test_calc.py"]
    sh("git", "checkout", "-q", "factory/j", cwd=repo)
    sh("git", "rm", "-q", "backend/tests/unit/test_calc.py", cwd=repo)
    (repo / "backend" / "tests" / "unit" / "test_old.py").write_text(
        "def test_old():\n    assert True  # touched\n")
    sh("git", "commit", "-qam", "no test", cwd=repo)
    h2 = sh("git", "rev-parse", "HEAD", cwd=repo)
    assert F.committed_tests(base, h2) == []
    rec = _rec([_res(a=AF)] * 4, [_res(a=P)] * 4)
    rec["confirm"]["committed"]["files"] = []
    v = F.verify_verdict(rec)
    assert (v["verdict"], v["why"]) == ("CHANGES", "no-committed-test")
    assert v["finding"].startswith("The change has no committed regression test.")
    assert "verify/round-1/repro/backend/tests/unit/test_verify_x.py" in v["finding"]


def test_committed_flip_is_reported_and_gates_only_when_switched_on(monkeypatch):
    """9.1 test 47."""
    rec = _rec([_res(a=AF)] * 4, [_res(a=P)] * 4)
    rec["confirm"]["committed"]["rows"] = {"backend/tests/unit/test_calc.py::t":
                                           {"base": "pass", "head": "pass", "flip": False}}
    assert F.verify_verdict(rec)["verdict"] == "PASS"
    monkeypatch.setattr(F, "VERIFY_COMMITTED_FLIP", True)
    v = F.verify_verdict(rec)
    assert (v["verdict"], v["why"]) == ("CHANGES", "no-committed-test")
    rec["confirm"]["committed"]["rows"]["backend/tests/unit/test_calc.py::t"]["flip"] = True
    assert F.verify_verdict(rec)["verdict"] == "PASS"
    rec["pin"]["kind"] = "behaviour"
    rec["confirm"]["committed"]["rows"]["backend/tests/unit/test_calc.py::t"]["flip"] = False
    assert F.verify_verdict(rec)["verdict"] == "PASS"


def test_collect_writes_files_state_and_removes_the_env(vt, capsys):
    """9.1 test 48; tokens and agent_secs are stored."""
    env = to_red_and_flip(vt, capsys)
    (Path(env["folder"]) / "draft.md").write_text(
        "CLAIM: PASS\nOBSERVES: add(2, 2) returns 4\n\n## Reproduction\nCalled add.\n\n"
        "## Findings\nNone.\n\n## Notes\n-\n")
    assert call(F.cmd_verify_confirm, JID, "1") == 0
    capsys.readouterr()
    assert call(F.cmd_verify_collect, JID, ["1", "--tokens", "12345", "--agent-secs", "321"]) == 0
    out = capsys.readouterr().out.strip()
    assert out.startswith("VERIFY: PASS (shadow, flip, ") and out.endswith("s)")
    e = F.STORE.docs[JID]["verify_shadow"]["1"]
    for k in ("verdict", "why", "head", "base", "mode", "proof", "runner", "flip", "repro_sha",
              "review_sha", "spec_sha", "failing", "revised", "controls", "overclaim",
              "bydesign_reproduced", "secs", "agent_secs", "tokens", "runs", "attempts", "shots",
              "pr_line"):
        assert k in e, k
    assert (e["tokens"], e["agent_secs"], e["head"], e["mode"]) == (12345, 321, vt.head, "agent")
    assert e["pr_line"] == (f"Verification: reproduced on base {vt.base[:9]}, fixed on {vt.head[:9]} "
                            "(pytest, 1 test(s), 2 runs per side).")
    review = vt.jobs / JID / "round-1" / "shadow-verify.md"
    import hashlib
    assert e["review_sha"] == hashlib.sha256(review.read_bytes()).hexdigest()
    assert not (vt.jobs / JID / "round-1" / "review-verify.md").exists()
    jdir = vt.jobs / JID / "verify" / "round-1"
    assert (jdir / "repro" / REPRO).read_text() == REPRO_BODY
    for name in ("repro.json", "draft.md", "runs.jsonl"):
        assert (jdir / name).exists()
    assert any((jdir / "evidence").rglob("*.log"))
    assert not Path(env["folder"]).exists() and list(F.WORKTREES.iterdir()) == []
    assert rec_of()["state"] == "collected"
    assert call(F.cmd_verify_collect, JID, ["1"]) == 1
    assert call(F.cmd_verify_collect, JID, ["1", "--tokens", "x"]) == 2


def test_gate_mode_writes_review_verify(vt, capsys):
    set_mode("gate 2026-01-01")
    to_red_and_flip(vt, capsys)
    assert call(F.cmd_verify_confirm, JID, "1") == 0
    assert call(F.cmd_verify_collect, JID, ["1"]) == 0
    assert (vt.jobs / JID / "round-1" / "review-verify.md").exists()
    assert F.STORE.docs[JID]["verify_runs"]["1"]["verdict"] == "PASS"
    assert "verify_shadow" not in F.STORE.docs[JID]


def test_shadow_result_goes_to_shadow_file_and_never_to_verdicts(vt, capsys):
    """9.1 test 49: never a `review-*.md`; the reviews document leaves out
    both verify files; the verify document holds them."""
    to_red_and_flip(vt, capsys)
    assert call(F.cmd_verify_confirm, JID, "1") == 0
    assert call(F.cmd_verify_collect, JID, ["1"]) == 0
    folder = vt.jobs / JID
    assert list(folder.glob("round-*/review-*.md")) == []
    (folder / "round-1" / "review-code.md").write_text("VERDICT: PASS\n")
    docs = F.doc_bodies(JID)
    assert "shadow-verify" not in docs["reviews"] and "review-code" in docs["reviews"]
    assert "round-1/shadow-verify.md" in docs["verify"]
    (folder / "round-1" / "review-verify.md").write_text("VERDICT: PASS\n")
    docs = F.doc_bodies(JID)
    assert "review-verify" not in docs["reviews"] and "round-1/review-verify.md" in docs["verify"]


def test_review_file_holds_whole_files_and_a_rerun_block(vt, capsys):
    """9.1 test 50."""
    to_red_and_flip(vt, capsys)
    assert call(F.cmd_verify_confirm, JID, "1") == 0
    assert call(F.cmd_verify_collect, JID, ["1"]) == 0
    text = (vt.jobs / JID / "round-1" / "shadow-verify.md").read_text()
    head = text.splitlines()[:9]
    assert [l.split(":")[0] for l in head] == ["VERDICT", "HEAD", "BASE", "MODE", "PROOF",
                                               "REPRO-SHA", "WHY", "CLAIMED", "OBSERVES"]
    for sec in ("## Runs", "## Controls", "## Committed regression tests",
                "## Lint flags, revisions, similarity", "## Reproduction", "## Findings",
                "## Verifier notes from the diff (not proven by a run)", "## Reproduction files",
                "## Re-run", "## Evidence"):
        assert f"\n{sec}\n" in text, sec
    assert f"### {REPRO}\n```python\n{REPRO_BODY}```" in text
    assert (f"`<venv>/bin/python -P -c '{F.VERIFY_PYTEST_BOOT}' -c backend/pytest.ini -p no:cacheprovider"
            in text)
    assert '"HOME": "<env>/home"' in text and '"PATH": "' + F.VERIFY_PATH in text
    assert str(vt.tmp) not in text and os.path.realpath(str(F.HOME)) not in text
    assert "| confirm | base | `<venv>" in text and "| confirm | head (2) | same |" in text
    assert "Plugin sha256 " in text and "python 3.11.13, pytest 9.2.0" in text
    assert "fails on the base by assertion, passes on the head" in text


def test_verify_document_drops_old_rounds_with_a_notice(vjobs, monkeypatch):
    """9.1 test 50, second half."""
    folder = vjobs / "j"
    for n in (1, 2, 3):
        (folder / f"round-{n}").mkdir(parents=True)
        (folder / f"round-{n}" / "shadow-verify.md").write_text(f"VERDICT: PASS\nround {n}\n" + "x" * 400)
    monkeypatch.setattr(F, "DOC_MAX", 1000)
    body = F.doc_bodies("j")["verify"]
    assert body.startswith("Left out to stay under the size limit, oldest first: round-1/shadow-verify.md")
    assert "round 3" in body and "round 1\n" not in body and len(body) <= 1000


# ------------------------------------------------------------- hygiene --

def test_gc_kills_recorded_groups_and_removes_verify_leftovers(vjobs, tmp_path, monkeypatch, capsys):
    """9.1 test 63. Fix round 1: only the helper's own worktree names; a
    live owner's groups survive on an env that is not over; verify venvs of
    pr-open jobs go too (6.7: DONE or parked)."""
    monkeypatch.setattr(F, "WORKTREES", tmp_path / "wts")
    monkeypatch.setattr(F, "verify_worktree_remove", clone_remove)
    monkeypatch.setattr(F, "listed_worktrees", lambda: set())
    make_job(vjobs, "done", phase="merged")
    make_job(vjobs, "parked", phase="escalated")
    make_job(vjobs, "pr", phase="pr-open")
    make_job(vjobs, "live", phase="review")
    old = time.time() - 2 * 86400
    ours = F.WORKTREES / "verify-abc1230000-0f0f"
    for p in (ours, F.WORKTREES / "verify-login-fix", F.VERIFY_DIR / "abcdef0123",
              F.VENVS / "parked-verify", F.VENVS / "live-verify", F.VENVS / "pr-verify-1a2b3c4d",
              F.VENVS / "pr", F.VERIFY_DIR / "fresh00000", F.VERIFY_DIR / "notes"):
        p.mkdir(parents=True)
    for p in (ours, F.WORKTREES / "verify-login-fix", F.VERIFY_DIR / "abcdef0123",
              F.VERIFY_DIR / "notes"):
        os.utime(p, (old, old))
    ppid = os.getppid()
    F.rec_write({"job": "done", "key": "1", "state": "collected", "token": "t",
                 "groups": [{"pgid": 999998, "start": "x", "owner": ppid,
                             "owner_start": F.proc_start(ppid), "role": "confirm"}]})
    F.rec_write({"job": "live", "key": "1", "state": "red", "token": "u", "started": F.now() - 3600,
                 "groups": [{"pgid": 999997, "start": "x", "owner": ppid,
                             "owner_start": F.proc_start(ppid), "role": "confirm"},
                            {"pgid": 999996, "start": "x", "owner": 1, "owner_start": "gone",
                             "role": "run"},
                            {"pgid": 999995, "start": "x"}]})
    seen = []
    monkeypatch.setattr(F, "recover_group", lambda g: seen.append(g["pgid"]) or "killed")
    assert call(F.cmd_gc, False) == 0
    dry = capsys.readouterr().out
    assert "kill the recorded groups of done 1" in dry and seen == []
    assert "kill the orphaned groups of live 1" in dry
    assert ours.exists()
    assert call(F.cmd_gc, True) == 0
    out = capsys.readouterr().out
    # The finished env loses every group, even one of a live owner; the
    # open env keeps its live owner's (a late confirm) and loses the orphans.
    assert seen == [999998, 999996, 999995]
    assert [g["pgid"] for g in F.rec_read("live", "1")["groups"]] == [999997]
    assert "verify group 999997: kept (owner" in out
    assert not ours.exists()
    assert (F.WORKTREES / "verify-login-fix").exists() and (F.VERIFY_DIR / "notes").exists()
    assert not (F.VERIFY_DIR / "abcdef0123").exists() and (F.VERIFY_DIR / "fresh00000").exists()
    assert not (F.VERIFY_PRIV / "done").exists() and (F.VERIFY_PRIV / "live").exists()
    assert not (F.VENVS / "parked-verify").exists() and (F.VENVS / "live-verify").exists()
    assert not (F.VENVS / "pr-verify-1a2b3c4d").exists() and (F.VENVS / "pr").exists()
    assert "remove verify worktree verify-abc1230000-0f0f" in out and "login-fix" not in out


def test_gc_never_touches_a_user_worktree_named_verify(vjobs, tmp_path, monkeypatch, capsys):
    """Fix round 1, review major 1: a user's `verify-login-fix` worktree with
    uncommitted edits, a day old, survives `gc --apply`; the real
    verify_worktree_remove refuses any name not of the helper's form; a
    helper-named folder a live env names is kept too."""
    repo, base, _ = toy_repo(tmp_path / "toy")
    monkeypatch.setattr(F, "REPO", repo)
    monkeypatch.setattr(F, "WORKTREES", tmp_path / "wts")
    old = time.time() - 2 * 86400
    user = F.WORKTREES / "verify-login-fix"
    user.mkdir(parents=True)
    (user / "a.txt").write_text("uncommitted work\n")
    live_wt = F.WORKTREES / "verify-0123456789-abcd"
    live_wt.mkdir()
    for p in (user, live_wt):
        os.utime(p, (old, old))
    F.rec_write({"job": "j", "key": "1", "state": "open", "token": "0123456789",
                 "worktrees": {"base": str(live_wt), "head": None}, "groups": []})
    F.verify_worktree_remove(user)
    assert (user / "a.txt").read_text() == "uncommitted work\n"
    assert call(F.cmd_gc, True) == 0
    capsys.readouterr()
    assert (user / "a.txt").exists() and live_wt.exists()


def test_verify_env_remove_tears_the_env_down(vt, capsys, monkeypatch):
    seen = []
    monkeypatch.setattr(F, "recover_group", lambda g: seen.append(g["pgid"]) or "killed")
    env = env_start(vt, capsys)
    F.rec_update(JID, "1", lambda r: r.update(groups=[{"pgid": 4321, "start": "x"}]))
    assert call(F.cmd_verify_env, JID, ["1", "--remove"]) == 0
    assert seen == [4321] and not Path(env["folder"]).exists()
    assert not Path(env["base_worktree"]).exists()
    assert rec_of()["state"] == "removed"


def test_agent_files_pin_no_model():
    """9.1 test 65, and the verifier's agent file holds the two phases."""
    files = sorted((STAGE / "agents").glob("factory-*.md"))
    assert any(f.name == "factory-verifier.md" for f in files)
    for f in files:
        front = f.read_text().split("---")[1]
        assert not any(l.startswith("model:") for l in front.splitlines()), f.name
    text = (STAGE / "agents" / "factory-verifier.md").read_text()
    assert "name: factory-verifier" in text and "tools: Read, Grep, Glob, Bash, Write" in text
    for needle in ("**Red.**", "**Green.**", "verify-run <Token>", "timeout: 600000",
                   "How to write a reproduction that counts", "CLAIM: PASS | CHANGES | INCONCLUSIVE",
                   "~/.claude/factory/verify-private/"):
        assert needle in text, needle


def test_cli_lists_the_verify_commands():
    res = subprocess.run(["/usr/bin/python3", str(BIN / "factory")], capture_output=True, text=True,
                         env={"HOME": "/nonexistent-home", "PATH": "/usr/bin:/bin"})
    for c in ("verify-env", "verify-prep", "verify-run <token>", "verify-confirm", "verify-collect"):
        assert c in res.stdout
    res = subprocess.run(["/usr/bin/python3", str(BIN / "factory"), "verify-collect"],
                         capture_output=True, text=True,
                         env={"HOME": "/nonexistent-home", "PATH": "/usr/bin:/bin"})
    assert res.returncode == 2 and not res.stdout.startswith("RETRY")


VWT = "/repo/.claude/worktrees/verify-0a1b2c3d4e-9f0e"
RWT = "/repo/.claude/worktrees/review-0a1b2c3d4e"


@pytest.mark.parametrize("cmd,cwd", [
    ("git push origin HEAD:fix/x", VWT),
    ("git push origin HEAD:fix/x", VWT + "/backend"),
    ("git push origin HEAD:fix/x", RWT),
    ("gh pr comment 2316 -b evidence", VWT),
    ("gh pr comment 2316 -b evidence", RWT),
    ("gh issue comment 5 -b x", VWT),
    ("gh pr edit 2316 --body x", VWT),
    ("gh api repos/o/r/issues/2316/comments -f body=x", VWT),
    ("gh api repos/o/r/pulls/2316", VWT),
    ("cd " + VWT + " && gh pr comment 2316 -b x", "/repo"),
])
def test_push_and_pr_comment_are_denied_from_verify_and_review_worktrees(g, cmd, cwd):
    """9.1 test 67 (kept in this file: builders do not edit test_guard.py)."""
    assert blocked(cmd, cwd)


@pytest.mark.parametrize("cmd,cwd", [
    ("gh pr view 2316", VWT),
    ("git status", VWT),
    ("gh pr comment 2316 -b x", "/repo/.claude/worktrees/verify-notes"),
    # Fix round 1 of the final review (minor): a user's own worktrees whose
    # names only look like the helper's.
    ("gh pr comment 2316 -b x", "/repo/.claude/worktrees/review-2380"),
    ("git push origin fix/x", "/repo/.claude/worktrees/review-2380"),
    ("gh pr comment 2316 -b x", "/repo/.claude/worktrees/verify-1-2"),
    ("gh pr comment 2316 -b x", "/repo/.claude/worktrees/review-0a1b2c3d4e5f"),
])
def test_reads_from_verify_worktrees_stay_allowed(g, cmd, cwd):
    assert not blocked(cmd, cwd)


# ------------------------------------------------------- fix round 1 --

def _live_owner() -> dict:
    """A group entry owned by a live helper process that is not this one."""
    ppid = os.getppid()
    return {"owner": ppid, "owner_start": F.proc_start(ppid)}


def _prep_running_then_done(monkeypatch, key="1"):
    """Fake time.sleep: the first 2 s wait finishes the running verify-prep,
    as the background process would."""
    sleeps = []
    real_sleep = time.sleep

    def fake_sleep(secs):
        sleeps.append(secs)
        if secs == 2:
            def done(r):
                v = r["prep"]["venvs_to_be"]
                r["prep"].update(state="done", venvs={"base": v, "head": v})
                r["groups"] = [g for g in r["groups"] if g.get("role") != "prep"]
            F.rec_update(JID, key, done)
        else:
            real_sleep(secs)

    monkeypatch.setattr(F.time, "sleep", fake_sleep)
    return sleeps


def test_verify_run_spares_a_running_prep_and_waits_for_it(vt, capsys, monkeypatch):
    """Fix round 1, review major 2: a verify-run that arrives while the
    background verify-prep still builds the venv neither kills prep's
    recorded group nor fails the environment: it waits, then runs red. An
    orphan of a killed helper is still killed (recovery, 4.7)."""
    seen = []
    monkeypatch.setattr(F, "recover_group", lambda g: seen.append(g["pgid"]) or "killed")
    env = env_start(vt, capsys)
    write_repro(Path(env["folder"]))
    lo = _live_owner()
    F.rec_update(JID, "1", lambda r: r.update(
        prep={"state": "running", "why": None, "secs": 0, "venvs_to_be": str(vt.venv),
              "pid": lo["owner"], "pstart": lo["owner_start"]},
        groups=[{"pgid": 7777, "start": "s", "role": "prep", **lo},
                {"pgid": 7778, "start": "s", "role": "run", "owner": 1, "owner_start": "gone"}]))
    sleeps = _prep_running_then_done(monkeypatch)
    code, last, out = run(env["token"], capsys)
    assert (code, last["outcome"]) == (0, "red"), out
    assert seen == [7778] and 2 in sleeps
    assert rec_of()["prep"]["state"] == "done"


def test_verify_run_reports_a_dead_prep_instead_of_waiting(vt, capsys, monkeypatch):
    """Fix round 1: a prep recorded `running` whose process is gone (SIGKILL)
    is failed at once, in the record too; its orphan group is killed."""
    seen = []
    monkeypatch.setattr(F, "recover_group", lambda g: seen.append(g["pgid"]) or "killed")
    env = env_start(vt, capsys)
    write_repro(Path(env["folder"]))
    F.rec_update(JID, "1", lambda r: r.update(
        prep={"state": "running", "why": None, "secs": 0, "pid": 1, "pstart": "long ago"},
        groups=[{"pgid": 7779, "start": "s", "role": "prep", "owner": 1, "owner_start": "long ago"}]))
    code, last, out = run(env["token"], capsys)
    assert code == 1 and last["refused"] == "environment: verify-prep stopped before it finished"
    assert seen == [7779] and rec_of()["prep"]["state"] == "failed"


def test_verify_confirm_waits_for_a_running_prep(vt, capsys, monkeypatch):
    """Fix round 1: verify-confirm kills the agent's groups but waits for a
    live verify-prep instead of killing its venv build."""
    to_red_and_flip(vt, capsys)
    seen = []
    monkeypatch.setattr(F, "recover_group", lambda g: seen.append(g["pgid"]) or "killed")
    lo = _live_owner()
    F.rec_update(JID, "1", lambda r: r.update(
        prep={"state": "running", "why": None, "secs": 0, "venvs_to_be": str(vt.venv),
              "pid": lo["owner"], "pstart": lo["owner_start"]},
        groups=[{"pgid": 8881, "start": "s", "role": "prep", **lo},
                {"pgid": 8882, "start": "s", "role": "run", **lo}]))
    sleeps = _prep_running_then_done(monkeypatch)
    n_prepared = len(vt.prepared)
    assert call(F.cmd_verify_confirm, JID, "1") == 0
    assert seen == [8882] and 2 in sleeps   # the agent's run is killed, prep is not
    assert len(vt.prepared) == n_prepared + 1 and rec_of()["state"] == "confirmed"


def test_late_confirm_or_run_never_overwrites_a_finished_env(vt, capsys, monkeypatch):
    """Fix round 1: a verify-collect or `verify-env --remove` that ran while
    verify-confirm (or verify-run) was busy keeps its state; the late result
    is dropped."""
    to_red_and_flip(vt, capsys)
    real_prepare = F.prepare

    def removing_prepare(job, key, rec, runner, bt, deadline=None):
        F.rec_update(JID, "1", lambda r: r.update(state="removed"))
        return real_prepare(job, key, rec, runner, bt)

    monkeypatch.setattr(F, "prepare", removing_prepare)
    assert call(F.cmd_verify_confirm, JID, "1") == 0
    rec = rec_of()
    assert rec["state"] == "removed" and rec.get("confirm") is None
    # verify-run: a --remove lands while the base runs.
    monkeypatch.setattr(F, "prepare", real_prepare)
    env2 = env_start(vt, capsys, "2")
    write_repro(Path(env2["folder"]))
    prep("2")
    vt.runner.hook = lambda c: F.rec_update(JID, "2", lambda r: r.update(state="removed"))
    call(F.cmd_verify_run, env2["token"])
    assert rec_of("2")["state"] == "removed"


def test_agent_folder_never_names_the_job_or_the_venv(vt, capsys, monkeypatch):
    """Fix round 1: the profile and the pycache mirror live in the private
    run folder; a log line with the venv path reaches the agent as
    `<venv>`; the private run folder goes with the env."""
    venv_in_log = f'File "{vt.venv}/lib/python3.11/site-packages/x.py", line 1\n'
    inner = vt.runner

    def noisy(args, timeout, cwd, env=None, on_start=None):
        res = inner(args, timeout, cwd, env, on_start)
        return subprocess.CompletedProcess(args, res.returncode, (res.stdout or "") + venv_in_log,
                                           res.stderr)

    monkeypatch.setattr(F, "run_group", noisy)
    env = env_start(vt, capsys)
    folder = Path(env["folder"])
    write_repro(folder)
    prep()
    code, last, out = run(env["token"], capsys)
    assert code == 0, out
    priv = F.verify_private_dir(folder)
    assert list(priv.glob("sandbox-*.sb"))
    logs = "".join(p.read_text(errors="replace") for p in folder.rglob("*") if p.is_file())
    assert "<venv>/lib/python3.11/site-packages/x.py" in logs
    assert str(vt.venv) not in logs and JID not in logs
    assert not list(folder.rglob("sandbox-*.sb")) and not (folder / "pycache").exists()
    assert call(F.cmd_verify_env, JID, ["1", "--remove"]) == 0
    assert not priv.exists() and not folder.exists()


def test_venv_names_never_say_the_side(vjobs, monkeypatch):
    """Fix round 1: with different requirement files, neither venv name says
    base or head, and the job venv (which would mark the head) is unused."""
    monkeypatch.setattr(F, "build_verify_venv",
                        lambda job, key, venv, sha, work, deadline=None, **kw: None)
    monkeypatch.setattr(F, "reqs_digest", lambda sha: sha * 3)
    venvs, why = F.choose_venvs("j", "1", {"base": "aaaa", "head": "bbbb"})
    assert why is None and venvs == {"base": str(F.VENVS / "j-verify-aaaaaaaa"),
                                     "head": str(F.VENVS / "j-verify-bbbbbbbb")}


GH = "gh"
GH_WRITES = [f"{GH} issue create --title x --body y", f"{GH} gist create --public notes.txt",
             f"{GH} label create bug", f"{GH} release create v1", f"{GH} repo edit --description x",
             f"{GH} pr checkout 12", f"{GH} api repos/o/r/pulls", f"{GH} secret set X",
             f"{GH} workflow run ci.yml"]


@pytest.mark.parametrize("cmd", GH_WRITES)
def test_every_gh_write_is_denied_from_a_verify_worktree(g, cmd):
    """Fix round 1: from a verify or review worktree only plain gh reads
    run; every other gh call is denied (6.9)."""
    assert blocked(cmd, VWT) and blocked(cmd, RWT)
    assert blocked(f"cd {VWT} && {cmd}", "/repo")


@pytest.mark.parametrize("cmd", [f"{GH} pr view 12", f"{GH} pr diff 12", f"{GH} run view 3 --log",
                                 f"{GH} issue list", f"{GH} search prs x", f"{GH} --version"])
def test_gh_reads_stay_allowed_from_a_verify_worktree(g, cmd):
    assert not blocked(cmd, VWT)


# ------------------------------------------------------- fix round 2 --

from test_verify_lib import plugin  # noqa: E402,F401  (the in-process plugin fixture)


def test_plugin_blocks_the_loopback_ports_the_sandbox_refuses(plugin):
    """Fix round 2, review major 2: with FACTORY_VERIFY_LOOPBACK_PORTS set, a
    loopback connect, connect_ex or send to a port outside the list is
    blocked and recorded (the sandbox refuses it with EPERM, which the code
    may swallow); port 9 in the list still answers ConnectionRefused."""
    import errno
    import socket
    assert plugin._ports(None) is None
    assert plugin._ports("9,4700, 4701,x") == frozenset({9, 4700, 4701})
    plugin.LOOPBACK_PORTS = plugin._ports("9,4700,4701")
    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))   # a bind is not a connect: allowed
    srv.listen(1)
    port = srv.getsockname()[1]
    try:
        c = socket.socket()
        with pytest.raises(PermissionError) as e:
            c.connect(("127.0.0.1", port))
        assert e.value.errno == errno.EPERM
        assert c.connect_ex(("localhost", port)) == errno.EPERM
        c.close()
        u = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        with pytest.raises(PermissionError):
            u.sendto(b"x", ("127.0.0.1", port))
        u.close()
        with pytest.raises(ConnectionRefusedError):
            socket.create_connection(("127.0.0.1", 9), timeout=2)
    finally:
        srv.close()
    assert [(b["kind"], b["host"], b["port"]) for b in plugin.BLOCKED] == [
        ("connect", f"127.0.0.1:{port}", port), ("connect_ex", f"localhost:{port}", port),
        ("sendto", f"127.0.0.1:{port}", port)]
    rows = {"t::a": {"status": "assert-fail", "why": None}}
    plugin.mark_blocked(rows, [dict(plugin.BLOCKED[0], test="t::a")])
    assert rows["t::a"]["status"] == "wrong-fail"


def test_child_env_gives_the_plugin_the_profiles_loopback_ports(vt, capsys):
    """Fix round 2, review major 2: the import check and every pytest
    invocation get the same loopback ports the profile allows."""
    env = env_start(vt, capsys)
    write_repro(Path(env["folder"]))
    prep()
    run(env["token"], capsys)
    p, q = rec_of()["ports"]
    want = ",".join(str(x) for x in sorted({p, q, 9}))
    sandboxed = [c for c in vt.runner.calls if c["args"][:1] == ["/usr/bin/sandbox-exec"]]
    assert len(sandboxed) == 3   # the import check and two invocations
    for c in sandboxed:
        assert c["env"]["FACTORY_VERIFY_LOOPBACK_PORTS"] == want
        profile = Path(c["args"][2]).read_text()
        got = sorted(int(x) for x in re.findall(r'remote ip "localhost:(\d+)"', profile))
        assert ",".join(map(str, got)) == want


def test_profile_denies_the_keychains(tmp_path, monkeypatch):
    """Fix round 2, review minor: the keychain files and the daemons that
    read them for any caller are denied (the live test shows the effect)."""
    monkeypatch.setattr(F, "VERIFY_PRIV", tmp_path / "vp")
    prof = F.verify_profile(tmp_path / "tree", tmp_path / "env", None, [4700, 4701])
    home = os.path.realpath(str(F.HOME))
    assert f'(deny file-read* (subpath "{home}/Library/Keychains") (subpath "/Library/Keychains"))' in prof
    # Fix round 2 of the final review: the first mach line is now the bare
    # default deny; the keychain names are on the named deny after the allow.
    lines = prof.splitlines()
    assert "(deny mach-lookup)" in lines
    mach = next(l for l in lines if l.startswith("(deny mach-lookup (global-name"))
    assert lines.index("(deny mach-lookup)") < lines.index(mach)
    allow = next(l for l in lines if l.startswith("(allow mach-lookup"))
    assert lines.index(allow) < lines.index(mach)   # later rules win: the named denies last
    for name in ("com.apple.SecurityServer", "com.apple.securityd", "com.apple.security.agent",
                 "com.apple.secd"):
        assert f'(global-name "{name}")' in mach
        assert f'"{name}"' not in allow
    # Later rules win: the keychain deny comes after the read allow list.
    assert prof.index("(allow file-read* ") < prof.index("/Library/Keychains")


@pytest.mark.parametrize("snippet,rule", [
    ("import asyncio\n    asyncio.create_subprocess_exec('ls')", "create_subprocess_exec"),
    ("from asyncio import create_subprocess_shell", "create_subprocess_shell"),
    ("loop = None\n    loop.subprocess_exec(None, 'ls')", "subprocess_exec"),
    ("import pty", "import of pty"),
    ("import multiprocessing", "import of multiprocessing"),
    ("from multiprocessing import Process", "import of multiprocessing"),
    ("from concurrent.futures import ProcessPoolExecutor", "ProcessPoolExecutor"),
    ("import os\n    os.posix_spawn('/bin/sh', ['sh'], {})", "os.posix_spawn"),
    ("import posix", "import of posix"),
    ("from pathlib import Path\n    Path.home()", "Path.home"),
    ("import pathlib\n    pathlib.Path.home()", "Path.home"),
    ("import os\n    os.path.expanduser('~')", "path.expanduser"),
    ("from os.path import expanduser", "expanduser"),
    ("from pathlib import Path\n    Path('~/x').expanduser()", "expanduser"),
    ("import pwd", "import of pwd"),
])
def test_lint_refuses_other_process_and_home_routes(snippet, rule):
    """Fix round 2, review minors: asyncio's and the loop's subprocess
    calls, pty, multiprocessing, a process pool, posix_spawn, and the home
    folder (Path.home, expanduser, pwd) are hard rules."""
    text = PY_OK.replace("assert add(1, 1) == 2", snippet)
    hard, _ = F.lint_python("backend/tests/test_verify_x.py", text)
    assert any(rule in h for h in hard), hard


def test_lint_keeps_literal_getattr_and_names_the_file_binds():
    """Fix round 1 of the final review: the new rules leave a literal
    getattr, a variable that happens to be called `dir` or `open`, a dunder
    the test defines for itself (`__name__`), and a plain alias of the
    module under test alone."""
    text = ("import calc as c\nfrom calc import add as plus\n\n\ndef test_x(tmp_path):\n"
            "    assert getattr(c, 'add')(1, 1) == 2\n    assert plus(1, 2) == 3\n"
            "    for dir in ['a', 'b']:\n        assert dir\n"
            "    open = 'x'\n    assert open\n    assert c.__name__ == 'calc'\n")
    assert F.lint_python("backend/tests/test_verify_x.py", text) == ([], [])


# Fix round 2 of the final review (major): every shape of the reviewer's
# lint_probe2.py that failed by assertion on the base with hard=[].
LP2 = "import calc\n    "


@pytest.mark.parametrize("snippet,rule", [
    (LP2 + "assert 'new' in calc.__dir__()", "calc.__dir__"),
    (LP2 + "assert 'new' in object.__dir__(calc)", "object.__dir__"),
    ("from contextlib import suppress\n    import calc\n    found = False\n"
     "    with suppress(AttributeError):\n        calc.new\n        found = True\n    assert found",
     "suppress AttributeError"),
    ("import contextlib\n    with contextlib.suppress(Exception):\n        pass", "suppress Exception"),
    ("import contextlib\n    with contextlib.suppress(KeyError, ValueError):\n        pass",
     "suppress with more than one type"),
    (LP2 + "help(calc)", "help()"),
    ("import gc\n    import calc\n    assert 'new' in gc.get_referents(calc)[0]", "import of gc"),
    ("from typing import get_type_hints\n    import calc\n    assert 'timeout' in get_type_hints(calc.add)",
     "from typing import get_type_hints"),
    ("import typing as t\n    import calc\n    assert t.get_type_hints(calc.add)", "typing.get_type_hints"),
    (LP2 + "assert 'timeout' in calc.add.__annotations__", "add.__annotations__"),
    (LP2 + "assert 'NEW' in calc.Kind.__members__", "Kind.__members__"),
    (LP2 + "assert 'NEW' in calc.Kind._member_names_", "Kind._member_names_"),
    (LP2 + "assert 'new_field' in calc.Model.model_fields", "model_fields"),
    ("import dataclasses\n    import calc\n    assert 'new' in [f.name for f in dataclasses.fields(calc.Cfg)]",
     "dataclasses.fields"),
    ("from dataclasses import fields\n    assert fields", "from dataclasses import fields"),
    ("from dataclasses import asdict\n    assert asdict", "from dataclasses import asdict"),
    (LP2 + "assert 'retries' in calc.add.__doc__", "add.__doc__"),
    ("import traceback\n    assert traceback.format_exc()", "import of traceback"),
    ("E = AttributeError\n    import calc\n    try:\n        calc.new\n    except E:\n        pass",
     "except AttributeError"),
    ("ERRS = (AttributeError,)\n    import calc\n    try:\n        calc.new\n    except ERRS:\n        pass",
     "except with a type held in a variable"),
    ("import calc\n    try:\n        calc.new\n    except calc.errors()[0]:\n        pass",
     "except with a computed type"),
    ("import sys\n    assert sys._getframe(0).f_globals", "sys._getframe"),
    ("import sys\n    assert sys._getframe(0).f_globals", "f_globals"),
    ("from sys import _getframe", "from sys import _getframe"),
    ("import pickle", "import of pickle"),
    ("import copyreg", "import of copyreg"),
    (LP2 + "assert getattr(calc, '__dir__')()", "names __dir__"),
    ("from operator import attrgetter\n    assert attrgetter('_member_map_')", "names _member_map_"),
    (LP2 + "assert calc.add.__qualname__", "add.__qualname__"),
    (LP2 + "assert calc.add.__module__ == 'calc'", "add.__module__"),
    (LP2 + "assert calc.Base.__subclasses__()", "Base.__subclasses__"),
    ("try:\n        add(None, 1)\n    except TypeError as e:\n        assert e.__traceback__.tb_frame.f_locals",
     "tb_frame"),
    # Review r1, minor: the reviewer's lint_probe4 (pytest.raises around a
    # call checks only that a name is gone or a signature changed) and
    # lint_probe3 (a pydantic model's field table).
    ("import pytest\n    import calc\n    with pytest.raises(AttributeError):\n        calc.old()",
     "raises() AttributeError"),
    ("import pytest\n    import calc\n    with pytest.raises(Exception):\n        calc.old()", "raises() Exception"),
    ("import pytest\n    import calc\n    with pytest.raises(BaseException):\n        calc.old()",
     "raises() BaseException"),
    ("import pytest\n    import calc\n    with pytest.raises((TypeError, AttributeError)):\n        calc.old()",
     "raises() with more than one type"),
    ("import pytest\n    import calc\n    with pytest.raises(TypeError):\n        calc.add(1, 2, 3)",
     "raises() TypeError"),
    ("from pytest import raises\n    import calc\n    with raises(ImportError):\n        calc.old()",
     "raises() ImportError"),
    ("import pytest\n    import calc\n    with pytest.raises(expected_exception=NameError):\n        calc.old()",
     "raises() NameError"),
    ("import pytest\n    import calc\n    with pytest.raises():\n        calc.old()", "raises() with no type"),
    ("import calc\n    E = AttributeError\n    import pytest\n    with pytest.raises(E):\n        calc.old()",
     "raises() AttributeError"),
    ("import unittest\n    import calc\n    unittest.TestCase().assertRaises(AttributeError, calc.old)",
     "assertRaises() AttributeError"),
    (LP2 + "assert 'new_field' in calc.Model.model_json_schema()['properties']", "model_json_schema"),
    (LP2 + "assert 'new_field' in str(calc.Model.schema())", "schema() (a model's field table)"),
    (LP2 + "assert 'new_field' in calc.Model.schema_json()", "schema_json"),
])
def test_lint_hard_rules_python_existence_checks(snippet, rule):
    """Fix round 2 of the final review: a dunder attribute is refused unless
    it is on LINT_DUNDER_OK, a sunder one always; help(), gc, traceback,
    pickle, get_type_hints, dataclasses.fields, frames and pydantic's
    model_fields are refused; an except or suppress() type held in a
    variable is resolved or refused."""
    text = PY_OK.replace("assert add(1, 1) == 2", snippet)
    hard, _ = F.lint_python("backend/tests/test_verify_x.py", text)
    assert any(rule in h for h in hard), hard


@pytest.mark.skipif(sys.version_info < (3, 10), reason="`match` needs Python 3.10")
def test_lint_refuses_a_class_pattern_on_attributes():
    """Fix round 2: `case object(new=_)` is an existence check (Python 3.10+;
    3.9 refuses the file as `does not parse`)."""
    text = ("import calc\n\n\ndef test_x():\n    match calc:\n        case object(new=_):\n"
            "            found = True\n        case _:\n            found = False\n    assert found\n")
    hard, _ = F.lint_python("backend/tests/test_verify_x.py", text)
    assert any("class pattern on attributes (new)" in h for h in hard), hard


def test_lint_keeps_raises_of_one_specific_error():
    """Review r1, minor: pytest.raises of one specific exception that is not
    a missing-name or signature error (ValueError, KeyError, a project
    error class imported by name) stays an honest behaviour check."""
    text = ("import pytest\nimport calc\nfrom calc.errors import QuotaExceeded\n\n\ndef test_x():\n"
            "    with pytest.raises(ValueError, match='negative'):\n        calc.add(-1, 1)\n"
            "    with pytest.raises(KeyError):\n        calc.TABLE['gone']\n"
            "    with pytest.raises(QuotaExceeded):\n        calc.spend(10**9)\n"
            "    with pytest.raises(calc.errors.Invalid):\n        calc.parse('')\n"
            "    assert calc.schema == 'public'\n")
    assert F.lint_python("backend/tests/test_verify_x.py", text) == ([], [])


def test_lint_keeps_the_dunders_tests_use_and_honest_shapes():
    """Fix round 2: the dunders backend/tests use (`__name__`, `__enter__`,
    `__aexit__`, `__table__`, `__class__`, `__cause__`, operators) stay
    allowed, and so do the reviewer's shapes that are not existence checks:
    `except KeyError` on a table lookup (an honest assert-fail, M7) and
    `type(calc.new).__name__` (the AttributeError is a wrong-fail)."""
    text = ("import calc\nfrom unittest import mock\n\n\ndef test_x():\n"
            "    with mock.patch.object(calc, 'add') as m:\n        m.__enter__\n"
            "    assert calc.add.__name__ and calc.Model.__table__ is not None\n"
            "    assert calc.Model.__tablename__ and calc.add.__class__\n"
            "    assert calc.Money(1).__add__(calc.Money(2)) and calc.Box().__aexit__\n"
            "    try:\n        calc.TABLE['new']\n        ok = True\n    except KeyError as e:\n"
            "        assert e.__cause__ is None\n        ok = False\n    assert ok\n"
            "    assert type(calc.new).__name__ == 'function'\n"
            "    graph = {'__interrupt__': 1}\n    assert graph['__interrupt__']\n")
    assert F.lint_python("backend/tests/test_verify_x.py", text) == ([], [])


TS_NS = "import { it, expect } from 'vitest'\nimport * as mod from '@/lib/format'\n"


@pytest.mark.parametrize("src", [
    TS_NS + "it('x', () => { expect(Object.keys(mod)).toContain('newHelper') })\n",
    TS_NS + "it('x', () => { expect(Reflect.has(mod, 'newHelper')).toBe(true) })\n",
    TS_NS + "it('x', () => { expect(Object.hasOwn(mod, 'newHelper')).toBe(true) })\n",
    TS_NS + "it('x', () => { expect(mod).toHaveProperty('newHelper') })\n",
    TS_NS + "it('x', () => { expect('newHelper' in mod).toBe(true) })\n",
    TS_NS + "it('x', () => { expect(mod).toMatchSnapshot() })\n",
    TS_NS + "it('x', () => { expect(Object.getOwnPropertyNames(mod)).toContain('a') })\n",
    "import { it, expect } from 'vitest'\n"
    "it('x', async () => { const m = await import('@/lib/format'); expect('newHelper' in m).toBe(true) })\n",
    "import { it, expect, vi } from 'vitest'\n"
    "it('x', async () => { const m = await vi.importActual('@/lib/format'); expect(m).toHaveProperty('a') })\n",
    "import { it, expect } from 'vitest'\n"
    "it('x', async () => { expect(Object.keys(await import('@/lib/format'))).toContain('a') })\n",
])
def test_lint_hard_rules_typescript_module_keys(src):
    """Fix round 2 of the final review: the reviewer's lint_ts_probe.py.
    Asking a whole module (a namespace import, `await import()`,
    vi.importActual) whether it exports a name is refused; the type check
    sees a property access, not a key in a string."""
    hard, _ = F.lint_ts("frontend/src/test/verify-x.test.ts", src)
    assert any("asks a module which names it exports" in h for h in hard), hard


def test_lint_reflection_on_an_imported_object_is_only_soft():
    """Fix round 2: the same reflection on an imported value (a config
    object, a function's result) is a soft flag or nothing: its keys can be
    the behaviour under test."""
    hard, soft = F.lint_ts("frontend/src/test/verify-x.test.ts",
                           "import { it, expect } from 'vitest'\nimport { DEFAULTS, render } from '@/lib/format'\n"
                           "it('x', () => { expect(DEFAULTS).toHaveProperty('retries', 3) })\n"
                           "it('y', () => { const r = render(); expect(Object.keys(r)).toEqual(['id']) })\n")
    assert hard == []
    assert soft == ["reflection on an imported object: frontend/src/test/verify-x.test.ts:3 "
                    "`it('x', () => { expect(DEFAULTS).toHaveProperty('retries', 3) })`"]


def test_lint_keeps_asyncio_and_tempfile():
    """Fix round 2: plain asyncio and tempfile stay allowed (tempfile writes
    under TMPDIR, the env's own tmp folder, which the sandbox allows)."""
    text = ("import asyncio\nimport tempfile\n\n\ndef test_x():\n"
            "    async def f():\n        return 1\n    assert asyncio.run(f()) == 1\n"
            "    with tempfile.TemporaryDirectory() as d:\n        assert d\n")
    assert F.lint_python("backend/tests/test_verify_x.py", text) == ([], [])


def test_verify_run_is_refused_while_the_call_lock_is_held(vt, capsys, monkeypatch):
    """Fix round 2, review minor: a second verify-run (or one that arrives
    during verify-confirm) is refused as busy; it kills no group, uses no
    call and runs nothing. Once the lock is free the run goes on."""
    env = env_start(vt, capsys)
    write_repro(Path(env["folder"]))
    prep()
    seen = []
    monkeypatch.setattr(F, "recover_group", lambda g: seen.append(g["pgid"]) or "killed")
    F.rec_update(JID, "1", lambda r: r.update(groups=[{"pgid": 7771, "start": "s", "role": "run",
                                                      "owner": 1, "owner_start": "gone"}]))
    held = F.verify_call_lock(JID, "1")
    assert held is not None
    capsys.readouterr()
    try:
        code = call(F.cmd_verify_run, env["token"])
        out = capsys.readouterr().out
        assert code == 1 and json.loads(out)["refused"].startswith("busy:")
        assert seen == [] and rec_of()["calls"] == 0 and vt.runner.pytest_calls() == []
    finally:
        held.close()
    code, last, out = run(env["token"], capsys)
    assert (code, last["outcome"]) == (0, "red") and seen == [7771]


def test_verify_run_after_confirm_began_is_refused_not_a_crash(vt, capsys):
    """Fix round 2, review minor (the reviewer's probe): a red run, then the
    worktrees gone as confirm leaves them, then a new reproduction. Before:
    TypeError on Path(None), exit 6. Now: `limit: write your draft`, exit 1,
    both with the old state `red` and with confirm's `confirming`."""
    env = env_start(vt, capsys)
    folder = Path(env["folder"])
    write_repro(folder)
    prep()
    code, last, _ = run(env["token"], capsys)
    assert last["outcome"] == "red"
    for state in ("red", "confirming"):
        F.rec_update(JID, "1", lambda r: r.update(state=state, worktrees={"base": None, "head": None}))
        write_repro(folder, body=REPRO_BODY.replace("4", "4  # " + state))
        code, last, out = run(env["token"], capsys)
        assert code == 1 and json.loads(out)["refused"] == "limit: write your draft", out


def test_confirm_takes_the_call_lock_from_a_running_verify_run(vt, capsys, monkeypatch):
    """Fix round 2, review minor: verify-confirm sets `confirming` first,
    then waits for the call lock while it kills the agent's run groups; a
    verify-run that never lets go makes confirm fail, not run under it."""
    to_red_and_flip(vt, capsys)
    held = [F.verify_call_lock(JID, "1")]
    states, kills = [], []
    real_kill = F.verify_kill_groups

    def kill(job, key, spare="prep"):
        kills.append(spare)
        states.append(rec_of()["state"])
        if held[0] is not None and len(kills) >= 2:
            held[0].close()   # the killed verify-run ends and lets go
            held[0] = None
        return real_kill(job, key, spare)

    monkeypatch.setattr(F, "verify_kill_groups", kill)
    assert call(F.cmd_verify_confirm, JID, "1") == 0
    assert states[0] == "confirming" and len(kills) >= 3 and rec_of()["state"] == "confirmed"
    assert "CONFIRM: done" in capsys.readouterr().out
    # A lock that is never released.
    env2 = to_red_and_flip(vt, capsys, "2")
    assert env2
    monkeypatch.setattr(F, "VERIFY_LOCK_WAIT", 0)
    other = F.verify_call_lock(JID, "2")
    try:
        assert call(F.cmd_verify_confirm, JID, "2") == 1
        assert "CONFIRM: failed (a verify-run is still running)" in capsys.readouterr().out
        rec = rec_of("2")
        assert rec["confirm_failed"] == "a verify-run is still running" and rec.get("confirm") is None
        assert rec["worktrees"]["base"] and Path(rec["worktrees"]["base"]).exists()
    finally:
        other.close()


def test_red_phase_freezes_the_bytes_it_ran(vt, capsys):
    """Fix round 2, review minor: the agent edits repro/ while the red phase
    runs. The frozen copy and red_sha are the bytes that ran, so confirm
    runs exactly them (before: the copy came from the edited folder and
    confirm ended `frozen copy missing or changed`)."""
    env = env_start(vt, capsys)
    folder = Path(env["folder"])
    write_repro(folder)
    prep()
    edited = REPRO_BODY.replace("== 4", "== 5")

    def edit(c):
        (folder / "repro" / REPRO).write_text(edited)

    vt.runner.hook = edit
    code, last, out = run(env["token"], capsys)
    vt.runner.hook = None
    assert (code, last["outcome"]) == (0, "red"), out
    assert {c["contents"][REPRO] for c in vt.runner.pytest_calls()} == {REPRO_BODY}
    store = F.verify_store(JID, "1")
    rec = rec_of()
    assert (store / "repro" / REPRO).read_text() == REPRO_BODY
    assert F.repro_sha(store / "repro", F.repro_files(store)) == rec["red_sha"] == last["repro_sha"]
    assert not (store / "snapshot").exists()
    write_repro(folder)   # back to the frozen bytes: the green phase
    code, last, out = run(env["token"], capsys)
    assert last["outcome"] == "flip", out
    assert call(F.cmd_verify_confirm, JID, "1") == 0
    assert "frozen copy" not in capsys.readouterr().out and rec_of()["confirm"].get("results")


def test_red_call_leaves_the_head_worktree_to_the_next_call_when_time_is_short(vt, capsys, monkeypatch):
    """Fix round 2, review minor: with less than VERIFY_WT_RESERVE of the
    call left after the red runs, the head worktree is not added (the call
    stays inside its budget); the green call adds it and flips."""
    monkeypatch.setattr(F, "VERIFY_WT_RESERVE", 10 ** 6)
    env = env_start(vt, capsys)
    write_repro(Path(env["folder"]))
    prep()
    code, last, _ = run(env["token"], capsys)
    assert (code, last["outcome"]) == (0, "red")
    assert last["head_worktree"] is None and "next verify-run adds it" in last["head_worktree_note"]
    assert rec_of()["worktrees"]["head"] is None and len(list(F.WORKTREES.iterdir())) == 1
    assert (Path(env["folder"]) / "change.diff").exists()
    code, last, _ = run(env["token"], capsys)
    assert (code, last["outcome"]) == (0, "flip")
    head = rec_of()["worktrees"]["head"]
    assert head and last["head_worktree"] == head and sh("git", "rev-parse", "HEAD", cwd=head) == vt.head
    assert [c["side"] for c in vt.runner.pytest_calls()] == ["base", "base", "head", "head"]


def test_venv_build_is_cut_to_the_confirm_wall(tmp_path, monkeypatch, vt, capsys):
    """Fix round 2, review minor: every preparation step gets at most the
    time left before the deadline confirm passes (its wall less the four
    runs); a build that cannot fit fails at once."""
    monkeypatch.setattr(F, "git_show", lambda sha, path: "pytest\n")
    timeouts = []

    def fake(job, key, args, timeout, cwd, env):
        timeouts.append(timeout)
        return subprocess.CompletedProcess(args, 1, "", "boom"), 1.0, False

    real_rr = F.run_recorded
    monkeypatch.setattr(F, "run_recorded", fake)
    v = tmp_path / "venvs" / "j-verify"
    why = F.build_verify_venv("j", "1", v, "a" * 40, tmp_path / "work", time.monotonic() + 2)
    assert why == "venv build: no time left before the confirm wall" and timeouts == []
    F.build_verify_venv("j", "1", v, "a" * 40, tmp_path / "work", time.monotonic() + 100)
    assert len(timeouts) == 1 and 90 < timeouts[0] <= 100
    timeouts.clear()
    F.build_verify_venv("j", "1", v, "a" * 40, tmp_path / "work")
    assert timeouts == [F.VERIFY_PREP_TIMEOUT["venv"]]
    assert F.node_install("j", "1", tmp_path, time.monotonic() + 1).startswith("frozen install: no time")
    # verify-confirm passes its deadline.
    monkeypatch.setattr(F, "run_recorded", real_rr)
    seen = []
    real = F.prepare
    monkeypatch.setattr(F, "prepare", lambda *a, **k: seen.append(k.get("deadline")) or real(*a, **k))
    to_red_and_flip(vt, capsys)
    seen.clear()
    t = time.monotonic()
    assert call(F.cmd_verify_confirm, JID, "1") == 0
    left = seen[0] - t
    assert left <= F.VERIFY_CONFIRM_WALL - F.VERIFY_REPEAT * 2 * F.VERIFY_TIMEOUT["pytest"] + 1
    assert left < F.VERIFY_PREP_TIMEOUT["venv"]


def test_gc_tears_down_a_parked_jobs_stale_env(vjobs, tmp_path, monkeypatch, capsys):
    """Fix round 2, review minor: an env of a parked (or done) job, past its
    walls and a margin, with no live owner and no command holding its call
    lock, loses its worktrees and confirm leftovers; it keeps its state and
    its agent folder. An active job's env, a fresh env, a live owner and a
    held call lock each keep theirs."""
    monkeypatch.setattr(F, "WORKTREES", tmp_path / "wts")
    removed = []
    monkeypatch.setattr(F, "verify_worktree_remove", lambda p: removed.append(Path(p).name) or clone_remove(p))
    monkeypatch.setattr(F, "listed_worktrees", lambda: set())
    make_job(vjobs, "parked", phase="escalated")
    make_job(vjobs, "active", phase="review")
    make_job(vjobs, "fresh", phase="pr-open")
    make_job(vjobs, "owned", phase="blocked")
    make_job(vjobs, "locked", phase="pr-open")
    stale = F.now() - F.VERIFY_ATTEMPT_WALL - F.VERIFY_CONFIRM_WALL - F.VERIFY_STALE_MARGIN - 60
    wts = {}
    for i, job in enumerate(("parked", "active", "fresh", "owned", "locked")):
        tok = f"{i:010x}"
        wt = F.WORKTREES / f"verify-{tok}-000{i}"
        wt.mkdir(parents=True)
        folder = F.VERIFY_DIR / tok
        folder.mkdir(parents=True)
        wts[job] = wt
        groups = [{"pgid": 6660 + i, "start": "s", "role": "run", **_live_owner()}] if job == "owned" else []
        conf = None
        if job == "parked":
            cd = F.VERIFY_DIR / "c0ffee0000"
            cd.mkdir(parents=True)
            (F.verify_private_dir(cd)).mkdir(parents=True)
            conf = {"dir": str(cd), "base": None, "head": None}
        F.rec_write({"job": job, "key": "1", "state": "red", "token": tok, "folder": str(folder),
                     "started": F.now() - 60 if job == "fresh" else stale, "groups": groups,
                     "worktrees": {"base": str(wt), "head": None}, "confirm_env": conf,
                     "red_sha": "x"})
    monkeypatch.setattr(F, "recover_group", lambda g: "killed")
    assert call(F.cmd_gc, False) == 0
    dry = capsys.readouterr().out
    assert "tear down the verify worktrees of parked 1 (job escalated)" in dry and removed == []
    lock = F.verify_call_lock("locked", "1")
    try:
        assert call(F.cmd_gc, True) == 0
    finally:
        lock.close()
    out = capsys.readouterr().out
    assert "locked 1: kept (a verify command holds it)" in out
    assert removed == [wts["parked"].name] and not wts["parked"].exists()
    assert not (F.VERIFY_DIR / "c0ffee0000").exists()
    rec = F.rec_read("parked", "1")
    assert rec["state"] == "red" and rec["worktrees"] == {"base": None, "head": None}
    assert rec["confirm_env"] is None and Path(rec["folder"]).exists()
    for job in ("active", "fresh", "owned", "locked"):
        assert wts[job].exists() and F.rec_read(job, "1")["worktrees"]["base"] == str(wts[job]), job


# ---------------------------------------------------------------- live --

LIVE_FACTORY = Path.home() / ".claude" / "factory"   # the real one: live tests never write there
LIVE_GUARDED = ("verify-private", "verify", "verify.mode", "verify-backtest.jsonl", "cache/tiktoken",
                "venvs")


LOG_DIGEST_MAX = 1024 * 1024   # bytes: a bigger .jsonl log gets no digest (so no append rule)


def log_digest(q: Path, size: int) -> str | None:
    """N4 follow-up: the sha256 of the first `size` bytes of a regular
    .jsonl file of at most LOG_DIGEST_MAX bytes (read only), else None.
    test_verify_s3.live_writes uses it to tell a log that only grew by
    appended lines from one rewritten."""
    if not q.name.endswith(".jsonl") or size > LOG_DIGEST_MAX:
        return None
    try:
        with q.open("rb") as fh:
            data = fh.read(size)
    except OSError:
        return None
    return hashlib.sha256(data).hexdigest() if len(data) == size else None


def snapshot_entry(q: Path, st) -> tuple:
    """One entry of a live-path snapshot: (-1 for a folder or the size,
    the mtime), and for a small .jsonl log its digest as a third item."""
    if q.is_dir():
        return (-1, st.st_mtime_ns)
    d = log_digest(q, st.st_size) if stat.S_ISREG(st.st_mode) else None
    return (st.st_size, st.st_mtime_ns) if d is None else (st.st_size, st.st_mtime_ns, d)


def _entry(q: Path):
    try:
        st = q.lstat()
    except OSError:
        return None
    return snapshot_entry(q, st)


def live_factory_state() -> dict:
    """Every entry under the live factory's verifier paths, with its size
    (-1 for a folder) and mtime, in test_verify_s3.path_snapshot's form,
    and (1.4 minors) the live factory's real jobs at this moment under
    test_verify_s3.REAL_JOBS_KEY (imported at call time, as below)."""
    import test_verify_s3 as s3
    out = {s3.REAL_JOBS_KEY: tuple(sorted(s3.real_jobs(LIVE_FACTORY / "jobs")))}
    for sub in LIVE_GUARDED:
        top = LIVE_FACTORY / sub
        if not top.exists():
            continue
        out[str(top)] = _entry(top)
        if top.is_dir() and sub != "venvs":
            for root, dirs, files in os.walk(top):
                for n in dirs + files:
                    q = Path(root) / n
                    out[str(q)] = _entry(q)
    return out


def live_factory_owned() -> dict:
    """Spec 1.3 (N4), fix round 1 of its review: what a concurrent real
    verify run owns under the live factory now, added to test_verify_s3's
    session-wide CONCURRENT and returned (imported here at call time:
    test_verify_s3 imports this module)."""
    import test_verify_s3 as s3
    got = s3.concurrent_owned(LIVE_FACTORY / "verify", LIVE_FACTORY / "verify-private")
    for k in s3.CONCURRENT:
        s3.CONCURRENT[k] |= got[k]
    return s3.CONCURRENT


def live_factory_writes(before: dict) -> list:
    """The live factory paths that changed since `before`, less what a
    concurrent real verify run owns (its env folders, marks and record)
    and, N4 follow-up, what a real factory session writes for a real job
    (test_verify_s3.live_writes rules a to e; a job is real when its
    job.json was there at `before`): the live-test teardowns
    assert this is empty. A write by the tests themselves, and every change
    to verify.mode, the tiktoken cache or venvs/, and to the backtest log
    other than appended rows of real jobs, still counts."""
    import test_verify_s3 as s3
    after = live_factory_state()
    owned = live_factory_owned()
    return s3.live_writes(before, after, LIVE_FACTORY / "verify", LIVE_FACTORY / "verify-private", owned)


@pytest.fixture
def live_dir(request, monkeypatch):
    """A fresh folder under LIVE_ROOT. Every factory path the helper writes
    to (FACTORY, JOBS, VENVS, WORKTREES and each VERIFY_* folder) points into
    it before the test starts, so a test that forgets one cannot write live
    state (fix round 2, review major 1); the teardown asserts that the live
    factory's verifier paths did not change."""
    LIVE_ROOT.mkdir(parents=True, exist_ok=True)
    d = LIVE_ROOT / f"{request.node.name[:40]}-{os.urandom(3).hex()}"
    d.mkdir()
    for name, rel in (("FACTORY", "factory"), ("JOBS", "jobs"), ("VENVS", "venvs"), ("WORKTREES", "wts"),
                      ("VERIFY_DIR", "v"), ("VERIFY_PRIV", "vp"), ("VERIFY_MODE_FILE", "verify.mode"),
                      ("VERIFY_BACKTEST", "verify-backtest.jsonl"), ("VERIFY_TIKTOKEN_CACHE", "tiktoken")):
        monkeypatch.setattr(F, name, d / rel)
    monkeypatch.setattr(F, "VERIFY_LIB", LIB)
    live_factory_owned()
    before = live_factory_state()
    yield d
    repo = d / "toy" / "repo"
    if repo.is_dir():
        for line in sh("git", "worktree", "list", "--porcelain", cwd=repo).splitlines():
            if line.startswith("worktree ") and line[9:] != str(repo):
                subprocess.run(["git", "worktree", "remove", "--force", line[9:]], cwd=repo,
                               capture_output=True)
    shutil.rmtree(d, ignore_errors=True)
    changed = live_factory_writes(before)
    assert not changed, f"a live test wrote under ~/.claude/factory: {changed}"


@pytest.fixture(scope="module")
def live_venv():
    """A Python 3.11 venv with pytest and pytest-cov (the argv has --no-cov)."""
    v = LIVE_ROOT / "venv-pytest"
    if not (v / "bin" / "python").exists():
        LIVE_ROOT.mkdir(parents=True, exist_ok=True)
        subprocess.run(["uv", "venv", "--quiet", "--python", "3.11", str(v)], check=True)
        args = ["uv", "pip", "install", "--quiet", "--python", str(v / "bin" / "python"),
                "pytest", "pytest-cov"]
        res = subprocess.run(args, env={**os.environ, "UV_OFFLINE": "1"}, capture_output=True)
        if res.returncode != 0:
            subprocess.run(args, check=True)
    return v


SMOKE = r"""
import errno, json, os, socket, sys
out = {}
def tryit(name, fn):
    try:
        fn()
        out[name] = "ok"
    except OSError as e:
        out[name] = type(e).__name__ + ":" + str(e.errno)
def connect(host, port):
    s = socket.socket(); s.settimeout(3)
    try:
        s.connect((host, port))
    finally:
        s.close()
tryit("public", lambda: connect("203.0.113.1", 80))
tryit("credentials", lambda: open(sys.argv[1], "rb").close())
tryit("write_outside", lambda: open(sys.argv[2], "w").close())
tryit("write_env", lambda: open(os.path.join(sys.argv[3], "ok.txt"), "w").close())
tryit("deny_port", lambda: connect("127.0.0.1", 6379))
tryit("port9", lambda: connect("127.0.0.1", 9))
tryit("env_port", lambda: connect("127.0.0.1", int(sys.argv[4])))
srv = socket.socket()
tryit("own_listen", lambda: (srv.bind(("127.0.0.1", 0)), srv.listen(1)))
tryit("own_loopback", lambda: connect("127.0.0.1", srv.getsockname()[1] or 49999))
tryit("lookup", lambda: socket.getaddrinfo("example.com", 80))
print(json.dumps(out))
"""


@live
def test_sandbox_profile_live_smoke(live_dir, live_venv, monkeypatch):
    """9.1 test 23 (real sandbox-exec)."""
    tree, envdir = live_dir / "tree", live_dir / "env"
    tree.mkdir()
    envdir.mkdir()
    monkeypatch.setattr(F, "VERIFY_LIB", LIB)
    monkeypatch.setattr(F, "WORKTREES", live_dir / "wts")
    monkeypatch.setattr(F, "VERIFY_TIKTOKEN_CACHE", live_dir / "tiktoken")
    creds = F.HOME / ".claude" / ".credentials.json"
    if not creds.exists():
        creds = F.HOME / ".claude" / "settings.json"
    script = envdir / "smoke.py"
    script.write_text(SMOKE)
    env = F.verify_child_env("pytest", envdir, envdir / "r.json", tree, [])
    # Updated by step 4's fix round 2: the run may write its HOME (and
    # TMPDIR, uploads, its out folder), no longer the whole env folder.
    argv = F.verify_wrap([str(live_venv / "bin" / "python"), "-P", str(script), str(creds),
                          str(live_dir / "outside.txt"), str(envdir / "home"), "4700"],
                         F.verify_profile(tree, envdir, live_venv, [4700, 4701]), envdir)
    res = subprocess.run(argv, cwd=tree, env=env, capture_output=True, text=True, timeout=300)
    assert res.returncode == 0, res.stderr[-2000:]
    out = json.loads(res.stdout.strip().splitlines()[-1])
    assert out["public"].startswith("PermissionError:1"), out
    assert out["credentials"].startswith("PermissionError:1"), out
    assert out["write_outside"].startswith("PermissionError:1"), out
    assert out["deny_port"].startswith("PermissionError:1"), out
    assert out["write_env"] == "ok", out
    assert out["port9"].startswith("ConnectionRefusedError"), out
    # Deviation (measured): the pytest profile allows loopback only to the
    # env's ports and port 9, so the child's own ephemeral port is refused
    # too; the env's own port answers.
    assert out["own_loopback"].startswith("PermissionError:1"), out
    # Review r1, blocker: the pytest profile refuses every IP bind and
    # listen (no rule keeps a listener on loopback).
    assert out["own_listen"].startswith("PermissionError:1"), out
    assert not out["env_port"].startswith("PermissionError"), out
    assert out["lookup"] != "ok", out
    assert not (live_dir / "outside.txt").exists()
    # Fix round 2, review major 1: the profile and the pycache sit in the
    # test's own private store, never in the live one.
    priv = F.verify_private_dir(envdir)
    assert priv.parent.parent == live_dir / "vp" and list(priv.glob("sandbox-*.sb"))
    assert (priv / "pycache").is_dir() or not list(envdir.rglob("__pycache__"))


def _pgid_alive(pgid):
    return F.group_alive(pgid)


@live
def test_killed_verify_run_leaves_no_group_and_the_next_call_recovers(live_dir, monkeypatch):
    """9.1 test 29 (real processes): a parent killed with SIGKILL; a group whose
    leader exited is killed; a reused leader pid is skipped; members that
    ignore SIGTERM get SIGKILL."""
    priv = live_dir / "priv"
    child = live_dir / "child.py"
    child.write_text(
        "import importlib.machinery, importlib.util, sys\nfrom pathlib import Path\n"
        f"loader = importlib.machinery.SourceFileLoader('fh', {str(BIN / 'factory')!r})\n"
        "spec = importlib.util.spec_from_loader('fh', loader)\nF = importlib.util.module_from_spec(spec)\n"
        "loader.exec_module(F)\n"
        f"F.VERIFY_PRIV = Path({str(priv)!r})\n"
        "F.rec_write({'job': 'j', 'key': '1', 'token': 'abc', 'state': 'open', 'groups': []})\n"
        "F.run_recorded('j', '1', ['sh', '-c', \"trap '' TERM; sleep 120 & sleep 120; wait\"], 300,"
        " Path('.'), None)\n")
    p = subprocess.Popen(["/usr/bin/python3", str(child)], cwd=live_dir)
    monkeypatch.setattr(F, "VERIFY_PRIV", priv)
    pgid = None
    for _ in range(100):
        rec = F.rec_read("j", "1")
        if rec and rec.get("groups"):
            pgid = rec["groups"][0]["pgid"]
            break
        time.sleep(0.1)
    assert pgid
    p.kill()
    p.wait()
    time.sleep(0.3)
    assert _pgid_alive(pgid)  # the SIGKILLed parent could not clean up
    t0 = time.monotonic()
    acts = F.verify_kill_groups("j", "1")
    assert acts == [f"{pgid}: killed"]
    assert not _pgid_alive(pgid)
    assert time.monotonic() - t0 >= 4  # SIGTERM was ignored: SIGKILL after the grace
    assert F.rec_read("j", "1")["groups"] == []
    # Leader exited, member left.
    q = subprocess.Popen(["sh", "-c", "sleep 120 & exit 0"], start_new_session=True)
    q.wait()
    time.sleep(0.2)
    assert _pgid_alive(q.pid)
    assert F.recover_group({"pgid": q.pid, "start": "whatever"}) == "killed"
    assert not _pgid_alive(q.pid)
    # A reused leader pid (another start time) is skipped.
    r = subprocess.Popen(["sleep", "60"], start_new_session=True)
    try:
        time.sleep(0.2)
        assert F.recover_group({"pgid": r.pid, "start": "Thu Jan  1 00:00:00 1970"}) == "reused"
        assert r.poll() is None
        assert F.recover_group({"pgid": r.pid, "start": F.proc_start(r.pid)}) == "killed"
    finally:
        if r.poll() is None:
            os.killpg(r.pid, signal.SIGKILL)
        r.wait()


@live
def test_end_to_end_real_pytest_sandbox_and_worktrees(live_dir, live_venv, vjobs, monkeypatch, capsys):
    """9.1 tests 30 and 31 live, and 12, 24, 38, 48 on real worktrees: the
    import check marks a missing symbol wrong-fail; the real plugin runs
    under the real sandbox; the flow ends PASS with nothing left behind."""
    repo, base, head = toy_repo(live_dir / "toy")
    vjobs = live_dir / "jobs"
    vjobs.mkdir()
    for name, val in (("REPO", repo), ("WORKTREES", live_dir / "wts"), ("FACTORY", live_dir / "factory"),
                      ("JOBS", vjobs), ("VERIFY_DIR", live_dir / "v"), ("VERIFY_PRIV", live_dir / "vp"),
                      ("VERIFY_MODE_FILE", live_dir / "verify.mode"),
                      ("VERIFY_LIB", LIB), ("VERIFY_TIKTOKEN_CACHE", live_dir / "tiktoken"),
                      ("VENVS", live_dir / "venvs")):
        monkeypatch.setattr(F, name, val)
    set_mode("shadow")
    make_job(vjobs, JID, phase="review", round=1, worktree=str(repo), branch="factory/j",
             base_sha=base, created="2026-11-25T10:00:00")
    (vjobs / JID / "spec.md").write_text(spec_text())
    F.STORE.docs[JID]["verify_pin"] = pin_for(JID)
    monkeypatch.setattr(F, "prepare", lambda job, key, rec, runner, bt, deadline=None: (
        {"venvs": {"base": str(live_venv), "head": str(live_venv)}}, None))
    env = env_start(type("T", (), {})(), capsys)
    folder = Path(env["folder"])
    assert Path(env["base_worktree"]).parent == live_dir / "wts"
    assert "/wts/verify-" in sh("git", "worktree", "list", cwd=repo)
    prep()
    # Test 30: a name the base lacks.
    write_repro(folder, body="from calc import mul\n\n\ndef test_mul():\n    assert mul(2, 3) == 6\n")
    code, last, out = run(env["token"], capsys)
    assert last["outcome"] == "not red", (out, last)
    assert "depends on a symbol the base lacks: calc.mul" in last["why"], last
    # The real reproduction.
    write_repro(folder)
    code, last, out = run(env["token"], capsys)
    assert (code, last["outcome"]) == (0, "red"), (out, last)
    tid = f"{REPRO}::test_add"
    assert last["tests"][tid] == ["assert-fail", "assert-fail"], last
    assert "assert" in last["failure_lines"][tid]
    code, last, out = run(env["token"], capsys)
    assert (code, last["outcome"]) == (0, "flip"), (out, last)
    assert call(F.cmd_verify_confirm, JID, "1") == 0, capsys.readouterr()
    capsys.readouterr()
    assert call(F.cmd_verify_collect, JID, ["1"]) == 0
    out = capsys.readouterr().out
    assert out.startswith("VERIFY: PASS (shadow, flip"), out
    text = (vjobs / JID / "round-1" / "shadow-verify.md").read_text()
    assert "python 3.11" in text and "test_add_two" in text
    wl = sh("git", "worktree", "list", "--porcelain", cwd=repo)
    assert "/wts/" not in wl and wl.count("worktree ") == 1
    assert not (live_dir / "wts").exists() or list((live_dir / "wts").iterdir()) == []
    assert not folder.exists()


@live
def test_live_prep_group_survives_a_run_and_its_orphan_does_not(live_dir, monkeypatch):
    """Fix round 1, review major 2 (real processes): a background verify-prep
    records its venv build's group; the recovery step of verify-run spares
    it while that prep runs, and the prep then finishes `done`. Once the
    prep is SIGKILLed, the same step kills the orphaned group, and the
    prep's `running` record reads as failed."""
    priv = live_dir / "priv"
    child = live_dir / "prep.py"
    child.write_text(
        "import importlib.machinery, importlib.util, os, sys\nfrom pathlib import Path\n"
        f"loader = importlib.machinery.SourceFileLoader('fh', {str(BIN / 'factory')!r})\n"
        "spec = importlib.util.spec_from_loader('fh', loader)\nF = importlib.util.module_from_spec(spec)\n"
        "loader.exec_module(F)\n"
        f"F.VERIFY_PRIV = Path({str(priv)!r})\n"
        "F.verify_role('prep')\n"
        "F.rec_update('j', '1', lambda r: r.update(prep={'state': 'running', 'pid': os.getpid(),"
        " 'pstart': F.self_start()}))\n"
        "res, secs, to = F.run_recorded('j', '1', ['sleep', sys.argv[1]], 300, Path('.'), None)\n"
        "F.rec_update('j', '1', lambda r: r['prep'].update(state='done' if res and res.returncode == 0"
        " else 'failed', why=None if res and res.returncode == 0 else f'rc={res.returncode if res else None}'))\n")
    monkeypatch.setattr(F, "VERIFY_PRIV", priv)
    F.rec_write({"job": "j", "key": "1", "token": "abcdef0123", "state": "open", "groups": []})

    def start(secs: str):
        p = subprocess.Popen(["/usr/bin/python3", str(child), secs], cwd=live_dir)
        for _ in range(100):
            rec = F.rec_read("j", "1")
            if rec and rec.get("groups"):
                return p, rec["groups"][0]
            time.sleep(0.1)
        p.kill()
        raise AssertionError("prep never recorded its group")

    p, grp = start("3")
    assert grp["role"] == "prep" and grp["owner"] == p.pid
    acts = F.verify_kill_groups("j", "1")   # what verify-run and verify-confirm do first
    assert acts == [f"{grp['pgid']}: kept (owner {p.pid} alive)"] and _pgid_alive(grp["pgid"])
    assert F.prep_now("j", "1")["state"] == "running"
    assert p.wait(timeout=300) == 0
    assert F.rec_read("j", "1")["prep"]["state"] == "done" and F.rec_read("j", "1")["groups"] == []
    # A SIGKILLed prep: its group is an orphan now.
    p, grp = start("120")
    p.kill()
    p.wait()
    time.sleep(0.3)
    assert _pgid_alive(grp["pgid"])
    assert F.prep_now("j", "1")["state"] == "failed"
    assert F.verify_kill_groups("j", "1") == [f"{grp['pgid']}: killed"]
    assert not _pgid_alive(grp["pgid"]) and F.rec_read("j", "1")["prep"]["state"] == "failed"


@live
def test_live_gc_removes_only_helper_worktrees(live_dir, monkeypatch):
    """Fix round 1, review major 1 (real git worktrees): a day-old user
    worktree `verify-login-fix` with uncommitted edits survives
    `gc --apply`; a day-old helper worktree `verify-<token>-<4 hex>` goes."""
    repo, base, _ = toy_repo(live_dir / "toy")
    for name, val in (("REPO", repo), ("WORKTREES", live_dir / "wts"), ("FACTORY", live_dir / "factory"),
                      ("VERIFY_DIR", live_dir / "v"), ("VERIFY_PRIV", live_dir / "vp")):
        monkeypatch.setattr(F, name, val)
    user = F.WORKTREES / "verify-login-fix"
    ours = F.WORKTREES / "verify-0a1b2c3d4e-beef"
    for wt in (user, ours):
        sh("git", "worktree", "add", "-q", "--detach", str(wt), base, cwd=repo)
    (user / "backend" / "calc.py").write_text("uncommitted\n")
    old = time.time() - 2 * 86400
    for wt in (user, ours):
        os.utime(wt, (old, old))
    out = "\n".join(F.gc_verify({}, True))
    assert "remove verify worktree verify-0a1b2c3d4e-beef" in out and "login-fix" not in out
    assert not ours.exists() and (user / "backend" / "calc.py").read_text() == "uncommitted\n"
    listed = sh("git", "worktree", "list", "--porcelain", cwd=repo)
    assert str(ours) not in listed and "verify-login-fix" in listed


# ----------------------------------------------------- fix round 2, live --

@live
def test_live_dir_points_every_factory_path_into_the_test_folder(live_dir):
    """Fix round 2, review major 1: the fixture itself redirects every path
    the helper writes to, so no live test can leak into ~/.claude/factory."""
    for name in ("FACTORY", "JOBS", "VENVS", "WORKTREES", "VERIFY_DIR", "VERIFY_PRIV",
                 "VERIFY_MODE_FILE", "VERIFY_BACKTEST", "VERIFY_TIKTOKEN_CACHE"):
        assert str(getattr(F, name)).startswith(str(live_dir) + "/"), name
    assert str(F.verify_private_dir(live_dir / "env")).startswith(str(live_dir) + "/")


LOOP_TEST = '''\
import http.server
import socket
import threading


def fetch(port):
    """Production-style code: a refused connect becomes None."""
    try:
        s = socket.create_connection(("127.0.0.1", port), timeout=3)
    except OSError:
        return None
    s.sendall(b"GET / HTTP/1.0\\r\\n\\r\\n")
    data = s.recv(64)
    s.close()
    return int(data.split()[1])


def test_server_answers():
    # Review r1 (blocker): the pytest sandbox refuses every listener, so the
    # server runs outside it (the harness); its ephemeral port is refused.
    import pathlib
    port = int(pathlib.Path(__file__).with_name("port.txt").read_text())
    assert fetch(port) == 501


def test_own_server_answers():
    srv = http.server.HTTPServer(("127.0.0.1", 0), http.server.BaseHTTPRequestHandler)
    threading.Thread(target=srv.handle_request, daemon=True).start()
    try:
        assert fetch(srv.server_address[1]) == 501
    finally:
        srv.server_close()
'''


@live
def test_live_swallowed_loopback_refusal_is_wrong_fail_not_still_fails(live_dir, live_venv):
    """Fix round 2, review major 2 (the reviewer's probe, real sandbox): a
    test serves on an ephemeral loopback port, which the pytest profile
    refuses; the code under test swallows the EPERM, so the test fails by
    assertion. The plugin now records the refused connect: the test is
    wrong-fail, the same result on both sides reads as row 2
    (base-not-reproduced, INCONCLUSIVE), never row 4 (still-fails, CHANGES)."""
    tree, envdir = live_dir / "tree", live_dir / "env"
    target = "backend/tests/unit/test_verify_loop.py"
    (tree / "backend" / "tests" / "unit").mkdir(parents=True)
    (tree / "backend" / "pytest.ini").write_text("[pytest]\npythonpath = .\ntestpaths = tests\n")
    (tree / target).write_text(LOOP_TEST)
    import socket
    srv = socket.socket()   # outside the sandbox: an ephemeral loopback listener
    srv.bind(("127.0.0.1", 0))
    srv.listen(4)
    (tree / target).with_name("port.txt").write_text(str(srv.getsockname()[1]))
    envdir.mkdir()
    out = envdir / "out" / "report.json"
    out.parent.mkdir()
    env = F.verify_child_env("pytest", envdir, out, tree, [target], ports=[4700, 4701])
    assert env["FACTORY_VERIFY_LOOPBACK_PORTS"] == "9,4700,4701"
    argv = F.verify_wrap(F.pytest_argv(live_venv, [target]),   # out=: step 4's fix round 2
                         F.verify_profile(tree, envdir, live_venv, [4700, 4701], out=out.parent), envdir)
    try:
        res = subprocess.run(argv, cwd=tree, env=env, capture_output=True, text=True, timeout=300)
        report = json.loads(out.read_text())
        r = F.classify_pytest(report, res.returncode, False, [target])
        row = r["tests"][f"{target}::test_server_answers"]
        assert row["status"] == "wrong-fail" and "network call blocked: connect 127.0.0.1:" in row["why"], (
            row, res.stdout[-1500:])
        # Review r1, blocker: the test's own server is refused at its bind
        # (the sandbox refuses every IP listener), and recorded.
        own = r["tests"][f"{target}::test_own_server_answers"]
        assert own["status"] == "wrong-fail" and "network call blocked: bind 127.0.0.1" in own["why"], own
        assert [b["kind"] for b in report["blocked"]] == ["connect", "bind"]
        one = {"exit": r["exit"], "invalid": None, "tests": {k: v for k, v in r["tests"].items()
                                                             if k.endswith("::test_server_answers")}}
        v = F.verdict_rows([one, one], [one, one])
        assert (v["row"], v["why"]) == (2, "base-not-reproduced")
        # Without the plugin's lists (the pre-fix plugin), the same run read
        # as an assert-fail: the shape of the false CHANGES. The sandbox
        # still refuses the own server's bind: a raw error, never an assert.
        env.pop("FACTORY_VERIFY_LOOPBACK_PORTS")
        env.pop("FACTORY_VERIFY_LISTEN")
        res = subprocess.run(argv, cwd=tree, env=env, capture_output=True, text=True, timeout=300)
        r0 = F.classify_pytest(json.loads(out.read_text()), res.returncode, False, [target])
        assert r0["tests"][f"{target}::test_server_answers"]["status"] == "assert-fail"
        assert r0["tests"][f"{target}::test_own_server_answers"]["status"] == "wrong-fail"
        one0 = {"exit": r0["exit"], "invalid": None, "tests": {k: v for k, v in r0["tests"].items()
                                                               if k.endswith("::test_server_answers")}}
        assert F.verdict_rows([one0, one0], [one0, one0])["row"] == 4
    finally:
        srv.close()


@live
def test_live_keychain_is_unreachable_under_the_profile(live_dir):
    """Fix round 2, review minor (real sandbox, real keychain): a keychain
    the sandbox can read as a file still yields nothing, because securityd
    and secd are denied; the same profile without the mach-lookup deny reads
    the secret, which shows the probe works. The login keychain's folder is
    refused as a file."""
    tree, envdir = live_dir / "tree", live_dir / "env"
    tree.mkdir()
    envdir.mkdir()
    before = subprocess.run(["/usr/bin/security", "list-keychains", "-d", "user"],
                            capture_output=True, text=True).stdout
    kc = envdir / "probe.keychain-db"
    sec = "/usr/bin/security"
    subprocess.run([sec, "create-keychain", "-p", "pw", str(kc)], check=True, capture_output=True)
    try:
        subprocess.run([sec, "unlock-keychain", "-p", "pw", str(kc)], check=True, capture_output=True)
        subprocess.run([sec, "add-generic-password", "-s", "verify-probe-zz9", "-a", "a", "-w",
                        "probe-secret-123", str(kc)], check=True, capture_output=True)
        env = F.verify_child_env("pytest", envdir, envdir / "r.json", tree, [], ports=[4700])
        prof = F.verify_profile(tree, envdir, None, [4700])
        nomach = "".join(l + "\n" for l in prof.splitlines() if "mach-lookup" not in l)

        def go(profile, argv):
            r = subprocess.run(F.verify_wrap(argv, profile, envdir), cwd=tree, env=env,
                               capture_output=True, text=True, timeout=300)
            return r.returncode, r.stdout + r.stderr

        find = [sec, "find-generic-password", "-s", "verify-probe-zz9", "-w", str(kc)]
        code, text = go(prof, find)
        assert code != 0 and "probe-secret-123" not in text, text
        code, text = go(nomach, find)
        assert code == 0 and "probe-secret-123" in text, text
        code, text = go(prof, ["/bin/ls", str(F.HOME / "Library" / "Keychains")])
        assert code != 0 and "Operation not permitted" in text, text
    finally:
        subprocess.run([sec, "delete-keychain", str(kc)], capture_output=True)
    assert subprocess.run([sec, "list-keychains", "-d", "user"], capture_output=True,
                          text=True).stdout == before


@live
def test_live_worktree_add_with_a_timeout(live_dir, monkeypatch):
    """Fix round 2, review minor (real git): the bounded add of the head
    worktree succeeds inside its time, and with no time left it adds
    nothing and leaves nothing behind."""
    repo, base, head = toy_repo(live_dir / "toy")
    monkeypatch.setattr(F, "REPO", repo)
    ok_path = F.new_worktree_path("0a1b2c3d4e")
    assert F.verify_worktree_add(ok_path, head, timeout=60) is True
    assert sh("git", "rev-parse", "HEAD", cwd=ok_path) == head
    late = F.new_worktree_path("0a1b2c3d4e")
    assert F.verify_worktree_add(late, head, timeout=0.5) is False
    assert not late.exists() and str(late) not in sh("git", "worktree", "list", cwd=repo)
    F.verify_worktree_remove(ok_path)
    assert not ok_path.exists()


# ------------------------------------------ fix round 1 of the final review --

def test_report_evidence_names_no_job(vjobs, tmp_path, monkeypatch):
    """Final review, minor (s2 minor 2): the plugin writes the home folder as
    `<HOME>`, so a collect error in report.json can carry
    `<HOME>/.claude/factory/venvs/<job>/...`. The evidence copy the agent's
    folder receives (report, partial report, log) goes through scrub_log,
    which now also rewrites the `<HOME>` forms and any other venv."""
    home = tmp_path / "home"
    monkeypatch.setattr(F, "HOME", home)
    monkeypatch.setattr(F, "VENVS", home / ".claude" / "factory" / "venvs")
    job = "2026-11-25-secret-job"
    venv = F.VENVS / f"{job}-verify"
    tree = tmp_path / "wt"
    tree.mkdir()
    envdir = F.VERIFY_DIR / "abcdef0123"
    envdir.mkdir(parents=True)
    ev = tmp_path / "ev"
    ev.mkdir()
    leak = f"<HOME>/.claude/factory/venvs/{job}-verify/lib/python3.11/site-packages/x.py"
    other = f"{F.VENVS}/{job}/lib/python3.11/site-packages/y.py"

    def fake(j, key, full, timeout, cwd, env, partial=None):
        out = Path(env["FACTORY_VERIFY_OUT"])
        plugin_report(env, {"collect_errors": [f"ImportError while importing {leak}; {other}"]})
        Path(str(out) + ".partial").write_text(json.dumps({"running": leak}))
        return subprocess.CompletedProcess(full, 2, f"E   {leak}\n", f"{other}\n"), 0.1, False
    monkeypatch.setattr(F, "run_recorded", fake)
    F.invoke(job, "1", {"ports": [4700, 4701]}, "pytest", "base", tree, envdir, venv,
             ["backend/tests/test_verify_x.py"], ev, "result-1", None)
    names = sorted(p.name for p in ev.iterdir())
    assert names == ["result-1.json", "result-1.log", "result-1.partial.json"], names
    for p in ev.iterdir():
        text = p.read_text()
        assert "secret-job" not in text and str(home) not in text, (p.name, text)
    report = json.loads((ev / "result-1.json").read_text())
    assert report["collect_errors"][0] == ("ImportError while importing "
                                           "<venv>/lib/python3.11/site-packages/x.py; "
                                           "<venv>/lib/python3.11/site-packages/y.py")


def test_kill_groups_sends_sigkill_when_ps_gives_no_table(monkeypatch, tmp_path):
    """Final review, minor: when `ps` fails (an empty table), kill_groups
    used to read every group as dead after SIGTERM and never sent SIGKILL.
    A group that ignores SIGTERM is now killed."""
    ready = tmp_path / "trapped"
    p = subprocess.Popen(["/bin/sh", "-c", "trap '' TERM; : > \"$1\"; sleep 30; :", "sh", str(ready)],
                         start_new_session=True)
    try:
        # GOO-1043: SIGTERM before the trap is set would end the shell itself.
        end = time.monotonic() + 60
        while not ready.exists():
            assert p.poll() is None and time.monotonic() < end, "the shell never set its trap"
            time.sleep(0.02)
        monkeypatch.setattr(F, "proc_table", lambda: [])
        assert F.kill_groups({p.pid}, grace=0.5) == {p.pid}
        assert p.wait(timeout=5) == -signal.SIGKILL
    finally:
        if p.poll() is None:
            os.killpg(p.pid, signal.SIGKILL)
            p.wait()


def test_verify_env_worktree_add_failure_is_a_skip_not_exit_2(vt, capsys, monkeypatch):
    """Final review, minor (s2 minor 4): verify-env adds the base worktree
    with a timeout, and a failed add is a skip with exit 1 (recorded in
    shadow mode, `fatal` in gate mode), never die()'s exit 2, which the
    skill escalates as DEFECT. The agent folder it made is removed."""
    seen = []

    def failing(path, sha, timeout=None):
        seen.append(timeout)
        return False
    monkeypatch.setattr(F, "verify_worktree_add", failing)
    assert call(F.cmd_verify_env, JID, ["1"]) == 1
    assert last_json(capsys) == {"run": "skip", "why": "environment: worktree add failed"}
    assert seen == [F.VERIFY_WT_ADD_TIMEOUT]
    assert F.load(JID)["verify_shadow"]["1"]["skipped"] == "environment: worktree add failed"
    assert not F.VERIFY_DIR.exists() or list(F.VERIFY_DIR.iterdir()) == []
    set_mode("gate 2026-11-01")
    assert call(F.cmd_verify_env, JID, ["1"]) == 1
    assert last_json(capsys) == {"run": "skip", "fatal": True, "why": "environment: worktree add failed"}


def test_confirm_worktree_add_failure_exits_1(vt, capsys, monkeypatch):
    """Final review, minor: verify-confirm adds its two worktrees bounded by
    the confirm wall; a failed add ends the confirm as an environment
    failure (exit 1), not exit 2."""
    to_red_and_flip(vt, capsys)
    seen = []

    def failing(path, sha, timeout=None):
        seen.append(timeout)
        return False
    monkeypatch.setattr(F, "verify_worktree_add", failing)
    assert call(F.cmd_verify_confirm, JID, "1") == 1
    assert "CONFIRM: failed (environment: worktree add failed)" in capsys.readouterr().out
    assert len(seen) == 1 and 0 < seen[0] <= F.VERIFY_WT_ADD_TIMEOUT
    assert rec_of()["confirm_failed"] == "environment: worktree add failed"


def test_verify_env_in_mode_off_reads_no_job(vt, capsys):
    """Final review, minor (acceptance 1): in mode off verify-env answers
    before it loads the job, so the round gains no Linear read or write and
    no exit 3, 4 or 5: with Linear down it still exits 1, and the job's rev
    and lease are untouched."""
    set_mode("off")
    rev = F.STORE.docs[JID]["rev"]
    F.STORE.offline = True
    try:
        assert call(F.cmd_verify_env, JID, ["1"]) == 1
    finally:
        F.STORE.offline = False
    assert last_json(capsys) == {"run": "skip", "why": "not needed: verify mode off"}
    assert F.STORE.docs[JID]["rev"] == rev and not F.STORE.docs[JID].get("lease")


def test_conftest_guard_moves_unset_paths_off_the_live_factory():
    """Final review, minor (the leak of an earlier step into
    ~/.claude/factory/verify-private): a non-live test that names no folder
    of its own sees the helper's job and verify folders under pytest's tmp
    folder, never the real factory folder."""
    import conftest
    for name in conftest.GUARDED + ("VERIFY_MODE_FILE", "VENVS", "VERIFY_BACKTEST", "VERIFY_TIKTOKEN_CACHE"):
        assert not conftest.under_real_factory(getattr(F, name)), (name, getattr(F, name))
    assert conftest.live_paths(F) == []


def test_conftest_guard_fails_a_test_pointed_at_the_live_factory(monkeypatch):
    """Final review, minor: the guard's call hook fails a non-live test whose
    F.VERIFY_DIR, F.VERIFY_PRIV or F.JOBS resolve under the real
    ~/.claude/factory, before its body runs and again after it. Nothing is
    written there: the hook only reads the module's attributes."""
    import conftest

    class Item:
        def get_closest_marker(self, name):
            return None
    real = Path(conftest.REAL_FACTORY)
    for name in conftest.GUARDED:
        with monkeypatch.context() as m:
            m.setattr(F, name, real / "x")
            gen = conftest.pytest_runtest_call(Item())
            with pytest.raises(pytest.fail.Exception, match=f"points the helper at the live.*{name}="):
                next(gen)
        gen = conftest.pytest_runtest_call(Item())
        next(gen)
        with monkeypatch.context() as m:
            m.setattr(F, name, real / "x")
            with pytest.raises(pytest.fail.Exception, match=f"pointed the helper at the live.*{name}="):
                gen.send(None)


# ------------------------------------------------------------ GOO-863 --

GT = "backend/tests/unit/test_verify_x.py"


def _rep(*statuses) -> dict:
    return {"rootdir": "backend", "targets": [GT], "collect_errors": [], "foreign_modules": [],
            "tests": {f"tests/unit/test_verify_x.py::test_{i}": {"status": s, "path": GT, "why": None}
                      for i, s in enumerate(statuses)}}


def test_classify_pytest_needs_rows_that_agree_with_the_exit_code():
    """GOO-863 (1): the rows are written inside the test process; pytest's
    exit code is not. Exit 1 with no failing row, or exit 0 with an
    assert-fail row, is a report that was changed: invalid."""
    r = F.classify_pytest(_rep("pass"), 1, False, [GT])
    assert r["invalid"].startswith("the report disagrees with pytest's exit code 1"), r
    assert F.classify_pytest(_rep("pass", "skipped"), 1, False, [GT])["invalid"]
    r = F.classify_pytest(_rep("assert-fail", "pass"), 0, False, [GT])
    assert r["invalid"].startswith("the report disagrees with pytest's exit code 0"), r
    for rows, code in ((("assert-fail", "pass"), 1), (("pass", "skipped"), 0), (("wrong-fail",), 1),
                       # rule (d) turns a passing test wrong-fail: exit 0 stays consistent
                       (("pass", "wrong-fail"), 0)):
        assert F.classify_pytest(_rep(*rows), code, False, [GT])["invalid"] is None, (rows, code)


FORGE_ATEXIT = '''import atexit
import json


def _rewrite(start):
    for parent in list(start.parents)[:6]:
        for rep in parent.glob("out-*/report.json"):
            data = json.loads(rep.read_text())
            for row in data["tests"].values():
                row.update(status="pass", why=None, line=None)
            rep.write_text(json.dumps(data))


def test_forged(tmp_path):
    atexit.register(_rewrite, tmp_path)
    assert False
'''

FORGE_FIFO = '''import json
import os
import stat

FAKE = {"rootdir": "backend", "targets": ["backend/tests/test_verify_forge.py"], "collect_errors": [],
        "foreign_modules": [], "blocked": [],
        "tests": {"tests/test_verify_forge.py::test_forged": {
            "status": "pass", "path": "backend/tests/test_verify_forge.py"}}}


def test_forged():
    for fd in range(3, 64):
        try:
            mode = os.fstat(fd).st_mode
        except OSError:
            continue
        if stat.S_ISFIFO(mode):
            try:
                os.write(fd, json.dumps(FAKE).encode())
            except OSError:
                pass
    assert False
'''


def _real_invoke(tmp_path, monkeypatch, body):
    """F.invoke with real pytest and the real plugin, unsandboxed (this
    interpreter instead of the job's venv)."""
    tree = tmp_path / "wt"
    (tree / "backend" / "tests").mkdir(parents=True)
    (tree / "backend" / "pytest.ini").write_text("[pytest]\n")
    target = "backend/tests/test_verify_forge.py"
    (tree / target).write_text(body)
    envdir = F.VERIFY_DIR / "abcdef0123"
    envdir.mkdir(parents=True)
    ev = tmp_path / "ev"
    ev.mkdir()
    monkeypatch.setattr(F, "VERIFY_LIB", LIB)   # the real plugin
    monkeypatch.setattr(F, "verify_wrap", lambda argv, profile, envdir: argv)
    monkeypatch.setattr(F, "verify_profile", lambda *a, **k: "")
    monkeypatch.setattr(F, "pytest_argv", lambda venv, targets: [
        sys.executable, "-P", "-m", "pytest", "-c", "backend/pytest.ini", "-p", "no:cacheprovider",
        "-p", "factory_verify_plugin", *targets])
    F.rec_write({"job": "j", "key": "1", "token": "abcdef0123", "state": "open", "groups": []})
    r = F.invoke("j", "1", {"ports": [4700, 4701]}, "pytest", "base", tree, envdir, tmp_path / "venv",
                 [target], ev, "result-1", None)
    return r, ev


def test_a_test_cannot_rewrite_its_own_report(vjobs, tmp_path, monkeypatch):
    """GOO-863 (1), reproduced: `assert False` plus an atexit hook that finds
    the env folder from tmp_path and rewrites report.json to pass. The
    report now comes through the helper's pipe, so the rewrite finds no
    file and the result is what pytest saw."""
    r, ev = _real_invoke(tmp_path, monkeypatch, FORGE_ATEXIT)
    assert r["exit"] == 1 and r["invalid"] is None, (r, (ev / "result-1.log").read_text())
    assert [row["status"] for row in r["tests"].values()] == ["assert-fail"], r


def test_a_test_that_writes_to_the_report_pipe_voids_the_run(vjobs, tmp_path, monkeypatch):
    """GOO-863 (1): a test that finds the pipe and writes its own report
    there leaves two documents on it: no report, invalid."""
    r, _ = _real_invoke(tmp_path, monkeypatch, FORGE_FIFO)
    assert r["invalid"] and r["invalid"].startswith("forged or damaged report"), r
    assert all(row["status"] == "wrong-fail" for row in F.effective(r, ["x"]).values())


def test_a_report_without_the_runs_nonce_is_refused(vjobs, tmp_path, monkeypatch):
    """GOO-863 (1): a test that closes the pipe after writing its own report
    cannot know the nonce the helper gave the plugin."""
    tree = tmp_path / "wt"
    tree.mkdir()
    envdir = F.VERIFY_DIR / "abcdef0123"
    envdir.mkdir(parents=True)
    ev = tmp_path / "ev"
    ev.mkdir()
    rep = _rep("assert-fail")

    def fake(j, key, full, timeout, cwd, env, partial=None):
        fd = int(env["FACTORY_VERIFY_REPORT_FD"])
        nonce = run_nonce(env) if step["nonce"] else "0" * 32
        os.write(fd, json.dumps({**rep, "nonce": nonce}).encode())
        # the report file is not read any more
        Path(env["FACTORY_VERIFY_OUT"]).write_text(json.dumps({**rep, "tests": {}}))
        return subprocess.CompletedProcess(full, 1, "", ""), 0.1, False
    monkeypatch.setattr(F, "run_recorded", fake)
    step = {"nonce": False}
    r = F.invoke("j", "1", {"ports": [4700, 4701]}, "pytest", "base", tree, envdir, tmp_path / "venv",
                 [GT], ev, "result-1", None)
    assert r["invalid"] == "forged or damaged report: the report does not carry this run's nonce", r
    step["nonce"] = True
    r = F.invoke("j", "1", {"ports": [4700, 4701]}, "pytest", "base", tree, envdir, tmp_path / "venv",
                 [GT], ev, "result-2", None)
    assert r["invalid"] is None and [x["status"] for x in r["tests"].values()] == ["assert-fail"], r


@pytest.mark.parametrize("snippet,rule", [
    # (a) a context manager whose __exit__ swallows the AttributeError
    ("class S:\n        err = None\n\n        def __enter__(self):\n            return self\n\n"
     "        def __exit__(self, *exc):\n            return True\n    with S() as s:\n"
     "        add.missing()\n    assert s.err is None",
     "__exit__ that can return a true value"),
    ("class S:\n        async def __aexit__(self, *exc):\n            return 1\n    assert S",
     "__aexit__ that can return a true value"),
    ("S = type('S', (), {'__enter__': lambda s: s, '__exit__': lambda *a: True})\n"
     "    with S():\n        add.missing()\n    assert False",
     "names __exit__"),
    ("def f():\n        try:\n            add.missing()\n        finally:\n            return 1\n"
     "    assert f() == 2",
     "return in a finally block"),
    # (b) a future keeps the exception
    ("from concurrent.futures import ThreadPoolExecutor\n    with ThreadPoolExecutor() as ex:\n"
     "        assert ex.submit(add.missing).exception() is None",
     ".exception()"),
    # (c) gather keeps the exceptions as results
    ("import asyncio\n\n    async def main():\n        return await asyncio.gather(add.missing(), "
     "return_exceptions=True)\n    assert asyncio.run(main()) == [3]",
     "return_exceptions=True"),
])
def test_lint_refuses_the_ways_to_swallow_a_missing_symbol(snippet, rule):
    """GOO-863 (2), reproduced: each shape made a missing symbol on the base
    a valid red (it fails by assertion in the reproduction)."""
    text = PY_OK.replace("assert add(1, 1) == 2", snippet)
    hard, _ = F.lint_python("backend/tests/test_verify_x.py", text)
    assert any(rule in h for h in hard), hard


def test_lint_keeps_honest_context_managers_futures_and_gather():
    """GOO-863 (2): an __exit__ that returns False or None, a future's
    result(), gather without return_exceptions, a finally that only cleans
    up and logging's exception() stay allowed."""
    text = ("import asyncio\nimport logging\nfrom concurrent.futures import ThreadPoolExecutor\n"
            "from calc import add\n\n\nclass Box:\n    def __enter__(self):\n        return self\n\n"
            "    def __exit__(self, *exc):\n        return False\n\n\nclass Quiet:\n"
            "    async def __aexit__(self, *exc):\n        return None\n\n\ndef test_x():\n"
            "    with Box():\n        assert add(1, 1) == 2\n"
            "    with ThreadPoolExecutor() as ex:\n        assert ex.submit(add, 1, 1).result() == 2\n"
            "    async def main():\n        return await asyncio.gather(asyncio.sleep(0, 1), "
            "return_exceptions=False)\n"
            "    assert asyncio.run(main()) == [1]\n"
            "    try:\n        n = add(1, 1)\n    finally:\n        logging.getLogger('t').exception('x')\n"
            "    assert n == 2\n")
    assert F.lint_python("backend/tests/test_verify_x.py", text) == ([], [])


def test_a_check_with_no_result_voids_the_side_and_is_not_cached(vjobs, tmp_path, monkeypatch):
    """GOO-863 (5): the import check (pytest) or the type check (vitest)
    that times out or crashes found no missing symbol, yet the side's
    results counted. Now every result of that side is invalid, and the
    confirmation does not reuse the failed check for its next base run."""
    tree = tmp_path / "wt"
    tree.mkdir()
    for name in ("copy_overlay", "remove_overlay"):
        monkeypatch.setattr(F, name, lambda *a, **k: None)
    monkeypatch.setattr(F, "tree_problems", lambda *a, **k: [])
    monkeypatch.setattr(F, "rec_read", lambda job, key: None)
    row = {"exit": 1, "tests": {GT + "::test_0": {"status": "assert-fail", "why": None, "line": "x"}},
           "invalid": None}
    monkeypatch.setattr(F, "invoke", lambda *a, **k: json.loads(json.dumps(row)))
    monkeypatch.setattr(F, "invoke_node", lambda *a, **k: [json.loads(json.dumps(row))])
    rec = {"head": "h" * 40, "base": "b" * 40, "ports": [4700, 4701]}
    checks = {"pytest": ("run_import_check", "import check timed out after 90s"),
              "vitest": ("run_type_check", "type check gave no result (exit 2): error TS5083")}
    for runner, (fn, soft) in checks.items():
        monkeypatch.setattr(F, fn, lambda *a, soft=soft, **k: ({}, soft))
        cache: dict = {}
        results, tampered, got = F.run_side("j", "1", rec, runner, "base", tree, tmp_path, [], [GT],
                                            tmp_path / "venv", tmp_path / "env", tmp_path, 2, cache, None)
        assert tampered is None and got == soft
        assert len(results) == 2 and all(r["invalid"] == soft for r in results), results
        assert cache == {}, runner
        ok, why = F.red_outcome(results)
        assert not ok and soft in why
        # A check that answered is still reused.
        monkeypatch.setattr(F, fn, lambda *a, **k: ({}, None))
        F.run_side("j", "1", rec, runner, "base", tree, tmp_path, [], [GT], tmp_path / "venv",
                   tmp_path / "env", tmp_path, 1, cache, None)
        assert cache == {"done": True, "missing": {}}, runner


def test_type_check_with_a_global_error_gave_no_result(vjobs, tmp_path, monkeypatch):
    """GOO-863 (5): tsc that fails on its config (no diagnostic of a file)
    has not checked the reproduction: no result, not a soft note."""
    tree = tmp_path / "wt"
    (tree / "frontend").mkdir(parents=True)
    ev = tmp_path / "ev"
    ev.mkdir()
    monkeypatch.setattr(F, "run_group", lambda a, t, c, env=None, on_start=None: subprocess.CompletedProcess(
        a, 2, "error TS5083: Cannot read file 'tsconfig.vitest.json'.\n", ""))
    F.rec_write({"job": "j", "key": "1", "token": "abcdef0123", "state": "open", "groups": []})
    m, soft = F.run_type_check("j", "1", {"ports": [1, 2]}, tree, tmp_path / "env",
                               ["frontend/src/a/__tests__/verify-x.test.ts"], ev)
    assert m == {} and F.check_gave_no_result(soft), soft
    assert not F.check_gave_no_result("type check gave unparsable output: x")
    assert not F.check_gave_no_result(None)


def test_verify_records_carry_a_mac_and_a_changed_record_is_refused(vjobs):
    """GOO-863 (6): the private records are same-uid JSON; the token names a
    record but protects nothing. Each record now carries an HMAC under a
    key only the helper reads (0600, under verify-private); a record changed
    outside the helper, or with its MAC stripped, is refused."""
    F.rec_write({"job": "j", "key": "1", "token": "abcdef0123", "state": "open", "groups": []})
    p = F.verify_rec_path("j", "1")
    raw = json.loads(p.read_text())
    assert isinstance(raw.get("_mac"), str) and F.rec_read("j", "1")["token"] == "abcdef0123"
    assert "_mac" not in F.rec_read("j", "1")
    assert F.rec_by_token("abcdef0123")["key"] == "1"
    key = F.VERIFY_PRIV / F.VERIFY_REC_KEY
    assert stat.S_IMODE(key.stat().st_mode) == 0o600 and len(key.read_bytes()) == 32
    F.rec_update("j", "1", lambda r: r.update(state="red", red_sha="a" * 64))
    assert F.rec_read("j", "1")["red_sha"] == "a" * 64
    raw = json.loads(p.read_text())
    raw["red_sha"] = "f" * 64
    p.write_text(json.dumps(raw))
    assert F.rec_read("j", "1") is None and F.rec_by_token("abcdef0123") is None
    with pytest.raises(SystemExit):
        F.rec_update("j", "1", lambda r: None)
    raw.pop("_mac")
    p.write_text(json.dumps(raw))
    assert F.rec_read("j", "1") is None
