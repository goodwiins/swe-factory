"""Tests for the factory worktree hooks: factory-edit-check (PostToolUse) and
factory-related-tests (SubagentStop). Synthetic hook JSON on stdin, throwaway
git repos shaped like factory worktrees, fake uvx/eslint/vitest/venv python.
The hooks run under /usr/bin/python3 (3.9) exactly as settings.json runs them.

Set FACTORY_TEST_TMP to keep the throwaway trees somewhere other than tmp_path.
"""
from __future__ import annotations

import hashlib
import importlib.machinery
import importlib.util
import io
import json
import os
import re
import shutil
import subprocess
import sys
import time
import uuid
from pathlib import Path

import pytest

BIN = Path(__file__).resolve().parent.parent / "bin"
EDIT = BIN / "factory-edit-check"
RELATED = BIN / "factory-related-tests"
SETTINGS = Path(__file__).resolve().parent.parent.parent / "settings.json"
PY39 = "/usr/bin/python3" if os.path.exists("/usr/bin/python3") else sys.executable
JOB = "2026-11-24-demo-job"
REPO = Path.home() / "development" / "RAG_system"


def load(name, path):
    loader = importlib.machinery.SourceFileLoader(name, str(path))
    spec = importlib.util.spec_from_loader(name, loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


@pytest.fixture
def root(tmp_path):
    base = os.environ.get("FACTORY_TEST_TMP")
    if not base:
        return tmp_path
    d = Path(base) / uuid.uuid4().hex[:10]
    d.mkdir(parents=True)
    return d


def write_exe(path: Path, body: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"#!{PY39}\n" + body)
    path.chmod(0o755)
    return path


def run_hook(script: Path, payload, env: dict, timeout=60):
    data = payload if isinstance(payload, str) else json.dumps(payload)
    full = dict(os.environ)
    full.update(env)
    return subprocess.run([PY39, "-I", str(script)], input=data, text=True,
                          capture_output=True, env=full, timeout=timeout)


def git(cwd, *args):
    return subprocess.run(["git", "-c", "user.email=t@example.invalid", "-c", "user.name=t",
                           "-c", "commit.gpgsign=false", *args], cwd=cwd, check=True,
                          capture_output=True, text=True).stdout.strip()


# =============================================================== edit check

FAKE_UVX = r'''
import json, os, sys
args = sys.argv[1:]
log = os.environ["FAKE_ULOG"]
with open(log, "a") as f:
    f.write(json.dumps(args) + "\n")
offline = "--offline" in args
spec = args[args.index("--from") + 1]
tool = spec.split("==")[0]
rest = args[args.index("--from") + 2:]
while rest and rest[0] == "--with":
    rest = rest[2:]
rest = rest[1:]  # the tool's own name
if tool in os.environ.get("FAKE_UNAVAILABLE", "").split(","):
    print("error: no solution found (network disabled)", file=sys.stderr); sys.exit(1)
if rest and rest[0] in ("--version", "--version-number"):
    print("1.0"); sys.exit(0)
if os.environ.get("FAKE_UVX_SLEEP"):
    import time
    open(os.environ["FAKE_PIDFILE"], "w").write(str(os.getpid()))
    time.sleep(float(os.environ["FAKE_UVX_SLEEP"]))
rc = int(os.environ.get("FAKE_%s_RC" % tool.upper(), "0"))
if tool == "ruff" and rc == 1:
    print("backend/src/x.py:1:8: F401 [*] `os` imported but unused")
    print("Found 1 error.")
if tool == "black" and os.environ.get("FAKE_BLACK_FILES"):
    # per file (black runs one file at a time): diff, fail (exit 1, no diff) or 123
    mode = json.loads(os.environ["FAKE_BLACK_FILES"]).get(rest[-1])
    if mode == "diff":
        print("--- %s\n+++ %s\n@@ -1 +1 @@\n-x=1\n+x = 1" % (rest[-1], rest[-1])); sys.exit(1)
    if mode == "fail":
        print("Traceback (most recent call last):\nPermissionError: [Errno 1] Operation not permitted", file=sys.stderr)
        sys.exit(1)
    if mode == "123":
        print("error: cannot format %s: Cannot parse" % rest[-1], file=sys.stderr); sys.exit(123)
    sys.exit(0)
if tool == "black" and rc == 1:
    print("--- backend/src/x.py\n+++ backend/src/x.py\n@@ -1 +1 @@\n-x=1\n+x = 1")
if tool == "isort" and rc == 1:
    print("ERROR: imports are incorrectly sorted", file=sys.stderr)
if tool == "mypy" and rc == 1:
    print(rest[-1] + ":3: error: Missing return statement  [return]")
    print("Found 1 error in 1 file (checked 1 source file)")
if tool == "bandit":
    found = json.loads(os.environ.get("FAKE_BANDIT_RESULTS", "[]"))
    print(json.dumps({"errors": [], "results": found}))
    sys.exit(1 if found else 0)
if rc == 2:
    print("ruff failed: bad config", file=sys.stderr)
sys.exit(rc)
'''


@pytest.fixture
def fake_tools(tmp_path, monkeypatch):
    """Stage test-only hooks for the fake executables and their control environment."""
    d = tmp_path / "fake-hooks"
    d.mkdir()
    edit = d / EDIT.name
    source = EDIT.read_text()
    fake_boundary = """
# Fixture commands depend on synthetic environment flags and log paths.
def sandbox_available():
    return True

def fixture_run_worktree(self, cmd, root, cwd, timeout, *, reads=(),
                         merge_stderr=False, git_only=False, node=False, env_extra=None, preview_index=False):
    env = dict(os.environ)
    env.update(env_extra or {})
    if os.environ.get("FAKE_READS_LOG"):
        with open(os.environ["FAKE_READS_LOG"], "a") as f:
            f.write(json.dumps({"cmd": cmd, "reads": list(reads), "env_extra": env_extra}) + "\\n")
    if os.path.basename(cmd[0]) in ("eslint", "vitest"):
        env["CI"] = "1"
        env["PATH"] = "/opt/homebrew/opt/node@24/bin:" + env.get("PATH", "")
    if "backend/pytest.ini" in cmd:
        env["ENVIRONMENT"] = "testing"
    if git_only:
        cmd = ["git", *cmd[1:]]
    if preview_index:
        import tempfile, time, shutil
        with tempfile.TemporaryDirectory() as scratch:
            if not self.preview_index(root, scratch, env, [], shutil.which("git"), time.monotonic() + timeout):
                return None, "", "could not prepare the private Git index"
            return self.run(cmd, cwd, timeout, env=env, merge_stderr=merge_stderr)
    return self.run(cmd, cwd, timeout, env=env, merge_stderr=merge_stderr)

Procs.run_worktree = fixture_run_worktree

def pinned(procs, uvx, tool, version, root, deadline, extra=(), **kwargs):
    withs = [arg for dependency in extra for arg in ("--with", dependency)]
    prefix = [uvx, "--offline", "--from", f"{tool}=={version}", *withs, tool]
    flag = "--version-number" if tool == "isort" else "--version"
    rc, _, err = procs.run(prefix + [flag], root, min(PROBE_OFFLINE, max(0.5, left(deadline))))
    if rc == 0:
        return prefix, ""
    if procs.dir and os.path.basename(procs.path).startswith("edit-check"):
        return None, f"{tool}=={version} not in the uv cache"
    return None, f"{tool}=={version} unavailable ({err.strip()})"
"""
    marker = 'if __name__ == "__main__":'
    edit.write_text(source.replace(marker, fake_boundary + "\n" + marker))
    related = d / RELATED.name
    shutil.copy(RELATED, related)
    monkeypatch.setitem(globals(), "EDIT", edit)
    monkeypatch.setitem(globals(), "RELATED", related)


@pytest.fixture
def ewt(root, fake_tools):
    """A factory worktree (no git needed for the edit check) + fake uvx."""
    wt = root / "repo" / ".claude" / "worktrees" / f"factory-{JOB}"
    (wt / "backend" / "src").mkdir(parents=True)
    (wt / "backend" / "src" / "x.py").write_text("import os\n")
    (wt / "frontend" / "src" / "types" / "generated").mkdir(parents=True)
    (wt / "frontend" / "src" / "a.ts").write_text("export const a = 1\n")
    (wt / "frontend" / "src" / "types" / "generated" / "g.ts").write_text("x\n")
    uvx = write_exe(root / "fakebin" / "uvx", FAKE_UVX)
    log = root / "uvx.log"
    home = root / "home"
    (home / "jobs" / JOB).mkdir(parents=True, exist_ok=True)
    env = {"FACTORY_UVX": str(uvx), "FAKE_ULOG": str(log), "FACTORY_HOME": str(home),
           "FAKE_LOG": str(root / "eslint.log")}
    return {"wt": wt, "env": env, "log": log, "root": root, "home": home, "elog": root / "eslint.log"}


def edit_payload(path, tool="Edit"):
    return {"session_id": "s", "hook_event_name": "PostToolUse", "tool_name": tool,
            "cwd": "/tmp", "tool_input": {"file_path": str(path), "old_string": "a", "new_string": "b"},
            "tool_response": {"filePath": str(path)}, "tool_use_id": "toolu_1"}


def test_edit_outside_factory_worktree_is_silent(ewt, root):
    other = root / "repo" / ".claude" / "worktrees" / "fix-something" / "backend" / "x.py"
    other.parent.mkdir(parents=True)
    other.write_text("import os\n")
    for p in (other, Path("/etc/hosts"), root / "repo" / "backend" / "x.py"):
        r = run_hook(EDIT, edit_payload(p), ewt["env"])
        assert (r.returncode, r.stdout, r.stderr) == (0, "", "")
    assert not ewt["log"].exists()


def test_edit_garbage_and_missing_fields(ewt):
    for payload in ("", "not json", "[]", {"tool_input": {}}, {"tool_input": "x"},
                    {"tool_input": {"file_path": 3}}, {"tool_input": {"notebook_path": "/a"}}):
        r = run_hook(EDIT, payload, ewt["env"])
        assert r.returncode == 0 and r.stdout == ""


def test_edit_fast_path_under_budget(ewt, monkeypatch):
    """Python work for a non-factory path is far under 100 ms."""
    mod = load("edit_check_fast", EDIT)
    payload = json.dumps(edit_payload("/Users/x/development/RAG_system/backend/src/a.py"))
    t0 = time.perf_counter()
    for _ in range(50):
        monkeypatch.setattr(sys, "stdin", io.StringIO(payload))
        assert mod.main() == 0
    assert (time.perf_counter() - t0) / 50 < 0.01


def test_edit_clean_python_passes_and_runs_pinned_tools_from_root(ewt):
    r = run_hook(EDIT, edit_payload(ewt["wt"] / "backend" / "src" / "x.py", "Write"), ewt["env"])
    assert r.returncode == 0, r.stderr
    calls = [json.loads(ln) for ln in ewt["log"].read_text().splitlines()]
    froms = {c[c.index("--from") + 1] for c in calls}
    assert froms == {"ruff==0.15.15", "black==26.5.1", "isort==5.13.2"}
    real = [c for c in calls if c[-1] == "backend/src/x.py"]
    assert len(real) == 3 and all("--offline" in c for c in real)
    assert any(c[-4:] == ["check", "--no-cache", "--output-format=concise", "backend/src/x.py"] for c in real)
    assert any("--check-only" in c for c in real) and any("--check" in c for c in real)


def test_edit_ruff_finding_blocks_with_short_message(ewt):
    env = dict(ewt["env"], FAKE_RUFF_RC="1", FAKE_BLACK_RC="1")
    r = run_hook(EDIT, edit_payload(ewt["wt"] / "backend" / "src" / "x.py"), env)
    assert r.returncode == 2
    err = r.stderr
    assert "backend/src/x.py" in err and "F401" in err and "1:8" in err
    assert "ruff check --fix backend/src/x.py" in err
    assert "black: would reformat backend/src/x.py" in err and "black==26.5.1 black backend/src/x.py" in err
    assert len(err.strip().splitlines()) <= 40
    # N5 (live test): the printed fix commands use the uv cache like the checks
    assert "uvx --offline --from ruff==0.15.15 ruff check --fix backend/src/x.py" in err
    assert "uvx --offline --from black==26.5.1 black backend/src/x.py" in err
    assert "uvx --from" not in err


def test_edit_black_failing_without_a_diff_is_its_own_finding(ewt):
    """GOO-1033: black exiting 1 with no diff is black failing (the sandbox
    refused its multiprocessing socket), never "would reformat"."""
    env = dict(ewt["env"], FAKE_BLACK_FILES=json.dumps({"backend/src/x.py": "fail"}))
    r = run_hook(EDIT, edit_payload(ewt["wt"] / "backend" / "src" / "x.py"), env)
    assert r.returncode == 2
    assert ("black: backend/src/x.py exited 1 without a diff: "
            "PermissionError: [Errno 1] Operation not permitted") in r.stderr
    assert "would reformat" not in r.stderr


def test_black_findings_keep_every_file_apart():
    """Each file's black run is judged alone: a diff never hides another
    file's failure, the fix names only the files with a diff, and an
    unparsable file (123) is a note."""
    edit = load("factory_edit_black_findings", EDIT)
    fix = "uvx --offline --from black==26.5.1 black"
    diff = "--- b.py\n+++ b.py\n@@ -1 +1 @@\n-x=1\n+x = 1\n"
    runs = [("a.py", 1, "", "Traceback\nAborted!\n"), ("b.py", 1, diff, ""), ("c.py", 0, "", ""),
            ("d.py", 123, "", "error: cannot format d.py: Cannot parse\n"), ("e.py", 1, "", "")]
    findings, notes = edit.black_findings(runs, "", "/wt", fix)
    assert findings[0] == "black: would reformat b.py. Diff head:"
    assert f"  fix: cd /wt && {fix} b.py" in findings
    assert "black: a.py exited 1 without a diff: Aborted!" in findings
    assert "black: e.py exited 1 without a diff: no output" in findings
    assert not any("c.py" in f or "d.py" in f for f in findings)
    assert notes == ["black exited 123 on d.py: error: cannot format d.py: Cannot parse"]
    assert edit.black_findings([("c.py", 0, "", "")], "", "/wt", fix) == ([], [])
    assert edit.black_findings([], "black: no time left in the hook deadline", "/wt", fix) == (
        [], ["black: no time left in the hook deadline"])


def test_edit_isort_finding_blocks(ewt):
    r = run_hook(EDIT, edit_payload(ewt["wt"] / "backend" / "src" / "x.py"), dict(ewt["env"], FAKE_ISORT_RC="1"))
    assert r.returncode == 2 and "isort" in r.stderr and "isort==5.13.2 isort backend/src/x.py" in r.stderr
    assert "uvx --offline --from isort==5.13.2 isort backend/src/x.py" in r.stderr


def test_edit_unavailable_tool_never_blocks_and_never_downloads(ewt):
    env = dict(ewt["env"], FAKE_UNAVAILABLE="ruff,black,isort", FAKE_RUFF_RC="1")
    r = run_hook(EDIT, edit_payload(ewt["wt"] / "backend" / "src" / "x.py"), env)
    assert r.returncode == 0
    assert "ruff==0.15.15 not in the uv cache" in r.stderr and "not blocking" in r.stderr
    calls = [json.loads(ln) for ln in ewt["log"].read_text().splitlines()]
    assert len(calls) == 3 and all("--offline" in c for c in calls)  # probes only, no download


def test_edit_tool_crash_and_missing_uvx_never_block(ewt):
    r = run_hook(EDIT, edit_payload(ewt["wt"] / "backend" / "src" / "x.py"), dict(ewt["env"], FAKE_RUFF_RC="2"))
    assert r.returncode == 0 and "ruff exited 2" in r.stderr
    r = run_hook(EDIT, edit_payload(ewt["wt"] / "backend" / "src" / "x.py"),
                 dict(ewt["env"], FACTORY_UVX=str(ewt["root"] / "nope")))
    assert r.returncode == 0 and "uvx not found" in r.stderr


def test_edit_deleted_file_and_other_suffix_ignored(ewt):
    (ewt["wt"] / "README.md").write_text("x")
    for p in (ewt["wt"] / "backend" / "src" / "gone.py", ewt["wt"] / "README.md"):
        r = run_hook(EDIT, edit_payload(p), dict(ewt["env"], FAKE_RUFF_RC="1"))
        assert r.returncode == 0 and r.stderr == ""


FAKE_ESLINT = r'''
import json, os, sys
open(os.environ["FAKE_LOG"], "a").write(json.dumps({"argv": sys.argv[1:], "cwd": os.getcwd(), "path": os.environ["PATH"].split(":")[0]}) + "\n")
errs = int(os.environ.get("FAKE_ERRORS", "0")); warns = int(os.environ.get("FAKE_WARNINGS", "0"))
msgs = [{"ruleId": "no-unused-vars", "severity": 2, "message": "'b' is unused", "line": 3, "column": 7}] * errs
msgs += [{"ruleId": "react-hooks/exhaustive-deps", "severity": 1, "message": "missing dep", "line": 9, "column": 1}] * warns
files = [a for a in sys.argv[1:] if not a.startswith("--") and a != "json"]
print(json.dumps([{"filePath": os.path.abspath(f), "messages": msgs, "errorCount": errs, "warningCount": warns} for f in files]))
sys.exit(1 if errs else 0)
'''


def test_eslint_without_node_modules_is_silent(ewt):
    r = run_hook(EDIT, edit_payload(ewt["wt"] / "frontend" / "src" / "a.ts"), ewt["env"])
    assert (r.returncode, r.stderr) == (0, "")


def test_eslint_errors_block_and_warnings_follow_baseline(ewt):
    write_exe(ewt["wt"] / "frontend" / "node_modules" / ".bin" / "eslint", FAKE_ESLINT)
    (ewt["wt"] / "frontend" / "quality-baseline.json").write_text(
        json.dumps({"eslint": {"errors": 0, "warnings": 2, "byFile": {"src/a.ts": {"errors": 0, "warnings": 2}}}}))
    target = ewt["wt"] / "frontend" / "src" / "a.ts"
    r = run_hook(EDIT, edit_payload(target), dict(ewt["env"], FAKE_ERRORS="1"))
    assert r.returncode == 2 and "frontend/src/a.ts:3:7 no-unused-vars" in r.stderr
    assert f"rerun `cd {ewt['wt'] / 'frontend'} && node_modules/.bin/eslint src/a.ts`" in r.stderr
    call = json.loads(ewt["elog"].read_text().splitlines()[-1])
    assert call["argv"] == ["--format", "json", "--no-warn-ignored", "src/a.ts"]
    assert call["cwd"].endswith("/frontend") and call["path"] == "/opt/homebrew/opt/node@24/bin"
    r = run_hook(EDIT, edit_payload(target), dict(ewt["env"], FAKE_WARNINGS="2"))
    assert r.returncode == 0, r.stderr
    r = run_hook(EDIT, edit_payload(target), dict(ewt["env"], FAKE_WARNINGS="3"))
    assert r.returncode == 2 and "baseline allows 2" in r.stderr


def test_eslint_skips_generated_and_non_frontend(ewt):
    write_exe(ewt["wt"] / "frontend" / "node_modules" / ".bin" / "eslint", FAKE_ESLINT)
    (ewt["wt"] / "scripts").mkdir()
    (ewt["wt"] / "scripts" / "b.ts").write_text("x")
    for p in (ewt["wt"] / "frontend" / "src" / "types" / "generated" / "g.ts", ewt["wt"] / "scripts" / "b.ts"):
        r = run_hook(EDIT, edit_payload(p), dict(ewt["env"], FAKE_ERRORS="1"))
        assert r.returncode == 0
    assert not ewt["elog"].exists()


def test_eslint_only_where_ci_lints(ewt):
    """CI lints `eslint app src` only; e2e/, cli/, config files are never
    baselined, so linting them would block on pre-existing warnings."""
    write_exe(ewt["wt"] / "frontend" / "node_modules" / ".bin" / "eslint", FAKE_ESLINT)
    (ewt["wt"] / "frontend" / "quality-baseline.json").write_text(json.dumps({"eslint": {"byFile": {}}}))
    for rel in ("frontend/e2e/x.spec.ts", "frontend/cli/run.ts", "frontend/vitest.config.ts",
                "frontend/.design-sync/a.mjs"):
        p = ewt["wt"] / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("x\n")
        r = run_hook(EDIT, edit_payload(p), dict(ewt["env"], FAKE_WARNINGS="2", FAKE_ERRORS="1"))
        assert (r.returncode, r.stderr) == (0, ""), rel
    assert not ewt["elog"].exists()
    page = ewt["wt"] / "frontend" / "app" / "page.tsx"
    page.parent.mkdir(parents=True)
    page.write_text("x\n")
    r = run_hook(EDIT, edit_payload(page), dict(ewt["env"], FAKE_WARNINGS="1"))
    assert r.returncode == 2 and "frontend/app/page.tsx" in r.stderr and "baseline allows 0" in r.stderr


def test_node_tool_prefers_frontend_then_hoisted_root(root):
    mod = load("edit_check_node_tool", EDIT)
    wt = root / "wt"
    write_exe(wt / "frontend" / "node_modules" / ".bin" / "katex", "")
    assert mod.node_tool(str(wt), "eslint") is None
    write_exe(wt / "node_modules" / ".bin" / "eslint", "")
    assert mod.node_tool(str(wt), "eslint") == str(wt / "node_modules" / ".bin" / "eslint")
    write_exe(wt / "frontend" / "node_modules" / ".bin" / "eslint", "")
    assert mod.node_tool(str(wt), "eslint") == str(wt / "frontend" / "node_modules" / ".bin" / "eslint")


def test_eslint_from_hoisted_root_node_modules(ewt):
    """The repo's .npmrc sets pnpm node-linker=hoisted: eslint lives in
    <worktree>/node_modules/.bin and frontend/node_modules/.bin holds only katex."""
    write_exe(ewt["wt"] / "frontend" / "node_modules" / ".bin" / "katex", "")
    write_exe(ewt["wt"] / "node_modules" / ".bin" / "eslint", FAKE_ESLINT)
    target = ewt["wt"] / "frontend" / "src" / "a.ts"
    r = run_hook(EDIT, edit_payload(target), dict(ewt["env"], FAKE_ERRORS="1"))
    assert r.returncode == 2 and "frontend/src/a.ts:3:7 no-unused-vars" in r.stderr
    assert f"rerun `cd {ewt['wt'] / 'frontend'} && ../node_modules/.bin/eslint src/a.ts`" in r.stderr
    (call,) = calls(ewt["elog"])
    assert call["argv"] == ["--format", "json", "--no-warn-ignored", "src/a.ts"]
    assert call["cwd"].endswith("/frontend") and call["path"] == "/opt/homebrew/opt/node@24/bin"
    r = run_hook(EDIT, edit_payload(target), ewt["env"])
    assert (r.returncode, r.stderr) == (0, "")
    assert len(calls(ewt["elog"])) == 2


def test_eslint_in_neither_node_modules_is_silent(ewt):
    write_exe(ewt["wt"] / "frontend" / "node_modules" / ".bin" / "katex", "")
    r = run_hook(EDIT, edit_payload(ewt["wt"] / "frontend" / "src" / "a.ts"), dict(ewt["env"], FAKE_ERRORS="1"))
    assert (r.returncode, r.stderr) == (0, "")
    assert not ewt["elog"].exists()


def _real_tools_available() -> bool:
    try:
        uvx = os.environ.get("FACTORY_UVX", "uvx")
        return all(subprocess.run([uvx, "--offline", "--from", spec, tool, flag], capture_output=True,
                                  timeout=30).returncode == 0
                   for spec, tool, flag in (("ruff==0.15.15", "ruff", "--version"),
                                            ("black==26.5.1", "black", "--version"),
                                            ("isort==5.13.2", "isort", "--version-number")))
    except (OSError, subprocess.TimeoutExpired):
        return False


@pytest.mark.skipif(not _real_tools_available(), reason="pinned ruff/black/isort not in the uv cache")
@pytest.mark.skipif(sys.platform != "darwin" or not Path("/usr/bin/sandbox-exec").exists(),
                    reason="requires the macOS builder sandbox")
def test_edit_real_pinned_tools(root):
    wt = root / "repo" / ".claude" / "worktrees" / f"factory-{JOB}"
    (wt / "backend" / "src").mkdir(parents=True)
    try:
        pyproject = subprocess.run(["git", "show", "origin/develop:pyproject.toml"], cwd=REPO,
                                   capture_output=True, text=True, check=True).stdout
    except (OSError, subprocess.CalledProcessError):
        pyproject = '[tool.black]\nline-length = 88\n[tool.isort]\nprofile = "black"\n[tool.ruff]\nline-length = 88\n'
    (wt / "pyproject.toml").write_text(pyproject)
    bad = wt / "backend" / "src" / "bad.py"
    # the repo config ignores F401; F821 (undefined name) is enforced
    bad.write_text("import sys\nimport os\nx=1\nprint(undefined_name)\n")
    r = run_hook(EDIT, edit_payload(bad), {}, timeout=200)
    assert r.returncode == 2, r.stderr
    assert "F821" in r.stderr and "black:" in r.stderr and "isort:" in r.stderr
    assert len(r.stderr.strip().splitlines()) <= 40
    good = wt / "backend" / "src" / "good.py"
    good.write_text("import os\n\nx = os.sep\n")
    r = run_hook(EDIT, edit_payload(good), {}, timeout=200)
    assert r.returncode == 0, r.stderr


@pytest.mark.skipif(not _real_tools_available(), reason="pinned ruff/black/isort not in the uv cache")
@pytest.mark.skipif(sys.platform != "darwin" or not Path("/usr/bin/sandbox-exec").exists(),
                    reason="requires the macOS builder sandbox")
def test_real_black_lints_several_clean_files_in_the_sandbox(root):
    """GOO-575/537/750: `black --check --diff` over two or more files starts a
    multiprocessing Manager, whose AF_UNIX socket the builder sandbox refuses
    (or whose path is too long under a deep TMPDIR). Black then exits 1 with
    no diff and the gate reported clean files as "would reformat"."""
    wt = root / "repo" / ".claude" / "worktrees" / f"factory-{JOB}"
    (wt / "backend" / "src").mkdir(parents=True)
    (wt / "pyproject.toml").write_text('[tool.black]\nline-length = 88\n[tool.isort]\nprofile = "black"\n')
    rels = []
    for name in ("a.py", "b.py", "c.py"):
        (wt / "backend" / "src" / name).write_text("import os\n\nx = os.sep\n")
        rels.append(f"backend/src/{name}")
    edit = load("factory_edit_black_many", EDIT)
    procs = edit.Procs(None, "test")
    findings, notes = edit.check_python(procs, str(wt), rels, time.monotonic() + 180)
    assert findings == [], findings
    (wt / "backend" / "src" / "b.py").write_text("x=1\n")
    findings, notes = edit.check_python(procs, str(wt), rels, time.monotonic() + 180)
    black = [ln for ln in findings if ln.startswith("black:")]
    assert black == ["black: would reformat backend/src/b.py. Diff head:"], findings


# =============================================================== related tests

FAKE_PY = r'''
import json, os, sys
open(os.environ["FAKE_LOG"], "a").write(json.dumps({"argv": sys.argv[1:], "cwd": os.getcwd(), "env": os.environ.get("ENVIRONMENT"), "tiktoken": os.environ.get("TIKTOKEN_CACHE_DIR")}) + "\n")
if os.environ.get("FAKE_DETACH"):
    import subprocess
    # a helper in its own session that inherits (and holds) our stdout pipe
    d = subprocess.Popen(["/bin/sleep", os.environ["FAKE_DETACH"]], start_new_session=True)
    open(os.environ["FAKE_DPIDFILE"], "w").write(str(d.pid))
if os.environ.get("FAKE_SLEEP"):
    import subprocess, time
    g = subprocess.Popen(["/bin/sleep", os.environ["FAKE_SLEEP"]])
    open(os.environ["FAKE_PIDFILE"], "w").write(f"{os.getpid()} {g.pid}\n")
    time.sleep(float(os.environ["FAKE_SLEEP"]))
rc = int(os.environ.get("FAKE_PYTEST_RC", "0"))
# pytest's own last line; FAKE_PYTEST_SUMMARY overrides it ("" prints none).
# The unit lane (backend/tests as the only target) may answer differently.
summary = os.environ.get("FAKE_PYTEST_SUMMARY")
if sys.argv[-1] == "backend/tests" and os.environ.get("FAKE_LANE_RC"):
    rc, summary = int(os.environ["FAKE_LANE_RC"]), None
if summary is None:
    summary = {0: "3 passed in 0.10s", 1: "1 failed in 0.1s", 5: "no tests ran in 0.01s"}.get(rc, "")
for i in range(60):
    print(f"line {i}")
if rc == 1:
    print("FAILED backend/tests/unit/services/test_foo.py::test_bar - assert 1 == 2")
if summary:
    print(summary)
sys.exit(rc)
'''

FAKE_VITEST = r'''
import json, os, sys
open(os.environ["FAKE_VLOG"], "a").write(json.dumps({"argv": sys.argv[1:], "cwd": os.getcwd(), "ci": os.environ.get("CI")}) + "\n")
rc = int(os.environ.get("FAKE_VITEST_RC", "0"))
if rc:
    print(" FAIL  src/a.test.ts > adds")
sys.exit(rc)
'''

BUILDER_PROMPT = """Job folder: {folder}
Worktree: {wt}
Branch: factory/{job}
Round: 1
Port: 4450
Job id: {job}
Backend venv: build a throwaway venv at ~/.claude/factory/venvs/{job} with uv, and run pytest with -P from the worktree root."""

REVIEWER_PROMPT = """Job folder: {folder}
Job id: {job}
Worktree: {wt}
Branch: factory/{job}
Round: 1
Base ref: origin/develop
Head: abc
Base SHA: def"""


@pytest.fixture
def job(root, fake_tools):
    home = root / "home"
    folder = home / "jobs" / JOB
    folder.mkdir(parents=True)
    wt = root / "repo" / ".claude" / "worktrees" / f"factory-{JOB}"
    wt.mkdir(parents=True)
    git(wt, "init", "-q", "-b", "develop")
    files = {
        ".gitignore": "node_modules/\n",
        "backend/pytest.ini": "[pytest]\n",
        "backend/src/__init__.py": "",
        "backend/src/services/__init__.py": "",
        "backend/src/services/foo.py": "X = 1\n",
        "backend/src/services/other.py": "Y = 1\n",
        "backend/tests/unit/services/test_foo.py": "from src.services.foo import X\n",
        "backend/tests/unit/test_uses_foo.py": "import src.services.foo\n",
        "backend/tests/unit/test_from_pkg.py": "from src.services import (\n    other,\n    foo,\n)\n",
        "backend/tests/unit/test_patch.py": "patch('src.services.foo.X')\n",
        "backend/tests/unit/test_unrelated.py": "from src.services.other import Y\nfrom src.services.foobar import Z\n",
        "backend/tests/standalone/test_foo.py": "from src.services.foo import X\n",
        "frontend/src/a.ts": "export const a = 1\n",
        "frontend/src/a.test.ts": "import { a } from './a'\n",
        "docs/readme.md": "x\n",
    }
    for rel, body in files.items():
        p = wt / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(body)
    git(wt, "add", "-A")
    git(wt, "commit", "-q", "-m", "base")
    git(wt, "update-ref", "refs/remotes/origin/develop", "HEAD")
    (folder / "job.json").write_text(json.dumps({"worktree": str(wt), "id": JOB}))
    (folder / "build.md").write_text("STATUS: READY\nCOMMIT: x\n")
    tdir = root / "transcripts"
    tdir.mkdir()
    transcript = tdir / "agent-abc.jsonl"

    def set_prompt(text, content_list=False):
        content = [{"type": "text", "text": text}] if content_list else text
        recs = [{"type": "user", "message": {"role": "user", "content": content}},
                {"type": "user", "isMeta": True, "message": {"role": "user", "content": "<system-reminder>x"}},
                {"type": "assistant", "message": {"role": "assistant", "content": []}}]
        transcript.write_text("\n".join(json.dumps(r) for r in recs) + "\n")

    set_prompt(BUILDER_PROMPT.format(folder=folder, wt=wt, job=JOB))
    venv_py = write_exe(home / "venvs" / JOB / "bin" / "python", FAKE_PY)
    log, vlog = root / "py.log", root / "vitest.log"
    uvx = write_exe(root / "fakebin" / "uvx", FAKE_UVX)
    ulog = root / "uvx.log"
    env = {"FACTORY_HOME": str(home), "FAKE_LOG": str(log), "FAKE_VLOG": str(vlog),
           "FACTORY_UVX": str(uvx), "FAKE_ULOG": str(ulog)}
    return {"root": root, "home": home, "folder": folder, "wt": wt, "transcript": transcript,
            "set_prompt": set_prompt, "venv_py": venv_py, "log": log, "vlog": vlog, "env": env,
            "ulog": ulog}


def stop_payload(j, agent_type="factory-builder", agent_id="a1", **kw):
    p = {"session_id": "s", "transcript_path": "/x/main.jsonl", "cwd": str(REPO),
         "hook_event_name": "SubagentStop", "stop_hook_active": False, "agent_id": agent_id,
         "agent_transcript_path": str(j["transcript"]), "last_assistant_message": "done"}
    if agent_type is not None:
        p["agent_type"] = agent_type
    p.update(kw)
    return p


def calls(path: Path):
    return [json.loads(ln) for ln in path.read_text().splitlines()] if path.exists() else []


def report(j):
    return (j["folder"] / "related-tests.md").read_text()


def change_foo(j):
    (j["wt"] / "backend" / "src" / "services" / "foo.py").write_text("X = 2\n")


SEEDED = "9b5ad71b2ce5302211f9c61530b329a4922fc6a4"  # tiktoken's cache file for cl100k_base


def _gate_runs(job, env, agent_id):
    """Run the related-tests hook; (pytest runs as the fake python logged them,
    run_worktree calls with their reads and env_extra), both logs then cleared."""
    r = run_hook(RELATED, stop_payload(job, agent_id=agent_id), env)
    assert r.returncode in (0, 2), r.stderr
    assert job["log"].exists(), (r.returncode, r.stdout, r.stderr)
    runs = [json.loads(ln) for ln in job["log"].read_text().splitlines()]
    sandbox = [json.loads(ln) for ln in Path(env["FAKE_READS_LOG"]).read_text().splitlines()]
    job["log"].unlink()
    Path(env["FAKE_READS_LOG"]).unlink()
    return runs, sandbox


def test_related_backend_lane_gets_the_tiktoken_cache_for_nous_only(job):
    """GOO-1033: NOUS backend imports load tiktoken's cl100k_base, and the
    sandbox has no network, so every backend run errored. The NOUS backend
    pytest run now reads the cache verify-prep seeded, through
    TIKTOKEN_CACHE_DIR. The scripts lane, git and every other command get
    neither; an unseeded cache is a report note, not a silent RED."""
    env = dict(job["env"], FAKE_READS_LOG=str(job["root"] / "reads.log"))
    change_foo(job)
    (job["wt"] / "scripts" / "ci").mkdir(parents=True)
    (job["wt"] / "scripts" / "ci" / "check.py").write_text("A = 1\n")

    runs, sandbox = _gate_runs(job, env, "a1")
    assert runs and all(run["tiktoken"] is None for run in runs)
    assert all(not c["env_extra"] for c in sandbox)
    assert "tiktoken cache not seeded" in report(job)

    cache = job["home"] / "cache" / "tiktoken"
    cache.mkdir(parents=True)
    real = os.path.realpath(cache)
    runs, sandbox = _gate_runs(job, env, "a2")
    assert "tiktoken cache not seeded" in report(job)  # the folder alone holds no cl100k_base

    (cache / SEEDED).write_text("seeded\n")
    runs, sandbox = _gate_runs(job, env, "a3")
    assert "tiktoken cache not seeded" not in report(job)
    backend = [run for run in runs if "backend/pytest.ini" in run["argv"]]
    scripts = [run for run in runs if "tests/unit/scripts/" in run["argv"]]
    assert backend and all(run["tiktoken"] == real for run in backend)
    assert scripts and all(run["tiktoken"] is None for run in scripts)
    granted = [c for c in sandbox if real in c["reads"]]
    assert granted and all("backend/pytest.ini" in c["cmd"] for c in granted)
    assert all(c["env_extra"] == {"TIKTOKEN_CACHE_DIR": real} for c in granted)
    assert all(not c["env_extra"] and real not in c["reads"] for c in sandbox if c not in granted)


def test_related_other_profile_with_the_nous_mapping_gets_no_tiktoken_cache(job):
    """The grant is for the NOUS repo itself. Another profile may borrow the
    NOUS mapping (related_tests.mapping "nous") and so run the backend lane;
    its runs get neither the cache read nor TIKTOKEN_CACHE_DIR, and no note."""
    env = dict(job["env"], FAKE_READS_LOG=str(job["root"] / "reads.log"))
    (job["home"] / "repos").mkdir(parents=True, exist_ok=True)
    (job["home"] / "repos" / "other.json").write_text(json.dumps(
        {"name": "other", "related_tests": {"mapping": "nous"}, "lint": {"mapping": "nous"}}))
    data = json.loads((job["folder"] / "job.json").read_text())
    data["cache"] = {"repo": "other"}
    (job["folder"] / "job.json").write_text(json.dumps(data))
    cache = job["home"] / "cache" / "tiktoken"
    cache.mkdir(parents=True)
    (cache / SEEDED).write_text("seeded\n")
    change_foo(job)
    runs, sandbox = _gate_runs(job, env, "a1")
    assert any("backend/pytest.ini" in run["argv"] for run in runs)
    assert all(run["tiktoken"] is None for run in runs)
    real = os.path.realpath(cache)
    assert all(not c["env_extra"] and real not in c["reads"] for c in sandbox)
    assert "tiktoken cache not seeded" not in report(job)


def test_related_ignores_other_agents(job):
    change_foo(job)
    for t in ("factory-reviewer-code", "Explore", "general-purpose"):
        r = run_hook(RELATED, stop_payload(job, agent_type=t), job["env"])
        assert (r.returncode, r.stdout) == (0, "")
    assert not (job["folder"] / "related-tests.md").exists() and not job["log"].exists()


def test_related_green_maps_backend_tests(job):
    change_foo(job)
    # a committed change and an untracked new test count too
    (job["wt"] / "backend" / "src" / "services" / "other.py").write_text("Y = 2\n")
    git(job["wt"], "commit", "-qam", "round 1")
    (job["wt"] / "backend" / "tests" / "unit" / "test_new.py").write_text("def test_x():\n    pass\n")
    r = run_hook(RELATED, stop_payload(job), job["env"])
    assert r.returncode == 0 and r.stdout == "", r.stderr
    rep = report(job)
    assert rep.splitlines()[0] == "RELATED: GREEN"
    (call,) = calls(job["log"])
    argv = call["argv"]
    assert argv[:12] == ["-P", "-m", "pytest", "-c", "backend/pytest.ini", "-m",
                         "unit or not (integration or e2e or slow)", "-q", "-x", "-p", "no:cacheprovider", "--color=no"]
    tests = argv[12:]
    assert tests[0] == "backend/tests/unit/test_new.py"  # changed tests first
    assert tests[1] == "backend/tests/unit/services/test_foo.py"  # then name matches
    assert set(tests) == {"backend/tests/unit/test_new.py", "backend/tests/unit/services/test_foo.py",
                          "backend/tests/unit/test_uses_foo.py", "backend/tests/unit/test_from_pkg.py",
                          "backend/tests/unit/test_patch.py", "backend/tests/unit/test_unrelated.py"}
    assert call["cwd"] == str(job["wt"]) and call["env"] == "testing"
    assert "backend/tests/standalone/test_foo.py" not in tests
    assert str(job["wt"]) not in rep and str(job["home"]) not in rep and "<worktree>" in rep and "Exit: 0" in rep


def test_related_importer_regex_precision(job):
    change_foo(job)
    r = run_hook(RELATED, stop_payload(job), job["env"])
    assert r.returncode == 0
    tests = calls(job["log"])[0]["argv"][12:]
    assert "backend/tests/unit/test_unrelated.py" not in tests  # src.services.foobar is not foo


def test_related_red_blocks_three_times_then_allows(job):
    change_foo(job)
    env = dict(job["env"], FAKE_PYTEST_RC="1")
    for n in (1, 2, 3):
        r = run_hook(RELATED, stop_payload(job, stop_hook_active=n > 1), env)
        assert r.returncode == 0
        out = json.loads(r.stdout)
        assert out["decision"] == "block"
        assert "FAILED backend/tests/unit/services/test_foo.py::test_bar" in out["reason"]
        assert f"block {n} of 3" in out["reason"]
        assert "line 59" in out["reason"] and "line 10\n" not in out["reason"]  # last 40 lines only
        assert report(job).splitlines()[0] == "RELATED: RED"
    r = run_hook(RELATED, stop_payload(job, stop_hook_active=True), env)
    assert (r.returncode, r.stdout) == (0, "")
    rep = report(job)
    assert rep.splitlines()[0] == "RELATED: RED" and "Exit: 1" in rep
    assert "Block cap reached (3 per builder agent in round 1)" in rep
    # another builder agent has its own budget
    r = run_hook(RELATED, stop_payload(job, agent_id="a2"), env)
    assert json.loads(r.stdout)["decision"] == "block"


def set_round(j, rnd, max_rounds=3):
    data = json.loads((j["folder"] / "job.json").read_text())
    data.update(round=rnd, max_rounds=max_rounds)
    (j["folder"] / "job.json").write_text(json.dumps(data))


def test_related_commit_does_not_reset_block_cap(job):
    """Regression: the cap was keyed on HEAD, so a builder that committed got
    3 fresh blocks after every commit (7 blocks in 7 stops)."""
    set_round(job, 1)
    env = dict(job["env"], FAKE_PYTEST_RC="1")
    decisions = []
    for i in range(7):
        change_foo(job)
        (job["wt"] / "backend" / "src" / "services" / "foo.py").write_text(f"X = {i + 2}\n")
        r = run_hook(RELATED, stop_payload(job), env)
        decisions.append(bool(r.stdout))
        git(job["wt"], "commit", "-qam", f"builder commit {i}")
    assert decisions == [True, True, True, False, False, False, False]
    # the orchestrator moving the round gives the builder a new round budget
    set_round(job, 2)
    r = run_hook(RELATED, stop_payload(job), env)
    assert json.loads(r.stdout)["decision"] == "block"


def test_related_round_cap_six_whatever_the_agent(job):
    set_round(job, 1)
    change_foo(job)
    env = dict(job["env"], FAKE_PYTEST_RC="1")
    blocked = [bool(run_hook(RELATED, stop_payload(job, agent_id=f"x{i}"), env).stdout) for i in range(8)]
    assert blocked == [True] * 6 + [False] * 2
    assert "Block cap reached (6 per job round (round 1))" in report(job)


def test_related_lifetime_cap_per_agent(job):
    set_round(job, 1, max_rounds=1)
    change_foo(job)
    env = dict(job["env"], FAKE_PYTEST_RC="1")
    for rnd in (1, 2):
        set_round(job, rnd, max_rounds=1)
        outs = [bool(run_hook(RELATED, stop_payload(job), env).stdout) for _ in range(4)]
        assert outs == ([True, True, True, False] if rnd == 1 else [False] * 4)
    assert "3 per builder agent for the whole job" in report(job)
    state = json.loads((job["folder"] / "related-tests.state.json").read_text())
    assert state["agents"]["a1"]["blocks"] == 3


def test_related_skips_blocked_build(job):
    change_foo(job)
    (job["folder"] / "build.md").write_text("STATUS: BLOCKED\n\n## Blocked\nx\n")
    r = run_hook(RELATED, stop_payload(job), dict(job["env"], FAKE_PYTEST_RC="1"))
    assert (r.returncode, r.stdout) == (0, "")
    assert report(job).splitlines()[0] == "RELATED: SKIPPED build.md is STATUS: BLOCKED"
    assert not job["log"].exists()


def test_related_transcript_fallback_without_agent_type(job):
    change_foo(job)
    r = run_hook(RELATED, stop_payload(job, agent_type=None), job["env"])
    assert r.returncode == 0 and report(job).startswith("RELATED: GREEN")
    (job["folder"] / "related-tests.md").unlink()
    job["set_prompt"](REVIEWER_PROMPT.format(folder=job["folder"], wt=job["wt"], job=JOB))
    r = run_hook(RELATED, stop_payload(job, agent_type=None), job["env"])
    assert (r.returncode, r.stdout) == (0, "")
    assert not (job["folder"] / "related-tests.md").exists()


def test_related_content_block_prompt_and_meta_sidecar(job):
    change_foo(job)
    job["set_prompt"](BUILDER_PROMPT.format(folder=job["folder"], wt=job["wt"], job=JOB), content_list=True)
    r = run_hook(RELATED, stop_payload(job), job["env"])
    assert report(job).startswith("RELATED: GREEN")
    (job["folder"] / "related-tests.md").unlink()
    (job["transcript"].parent / "agent-abc.meta.json").write_text(json.dumps({"agentType": "general-purpose"}))
    r = run_hook(RELATED, stop_payload(job, agent_type=None), job["env"])
    assert r.stdout == "" and not (job["folder"] / "related-tests.md").exists()


def test_related_missing_venv_asks_once(job):
    change_foo(job)
    shutil.rmtree(job["home"] / "venvs")
    r = run_hook(RELATED, stop_payload(job), job["env"])
    out = json.loads(r.stdout)
    assert out["decision"] == "block" and str(job["home"] / "venvs" / JOB) in out["reason"]
    assert "Backend venv:" not in out["reason"] and "throwaway venv" in out["reason"]
    r = run_hook(RELATED, stop_payload(job), job["env"])
    assert r.stdout == ""
    assert report(job).splitlines()[0] == "RELATED: SKIPPED backend: no job venv"


def test_related_frontend_vitest_and_missing_node_modules(job):
    (job["wt"] / "frontend" / "src" / "a.ts").write_text("export const a = 2\n")
    r = run_hook(RELATED, stop_payload(job), job["env"])
    out = json.loads(r.stdout)
    # No `PATH=... pnpm` prefix: node@24's own pnpm by absolute path if it has
    # one, else the repo's pinned pnpm through corepack.
    node24_pnpm = "/opt/homebrew/opt/node@24/bin/pnpm"
    pnpm = node24_pnpm if os.path.exists(node24_pnpm) else "corepack pnpm@10.18.2"
    assert (f"- frontend dependencies: {pnpm} --dir {job['wt']} install --frozen-lockfile "
            "--prefer-offline  (one Bash call, no cd;") in out["reason"]
    assert "PATH=" not in out["reason"] and "$PATH" not in out["reason"]
    assert "cd " not in out["reason"] and f"factory-related-tests --check {JOB}" in out["reason"]
    write_exe(job["wt"] / "frontend" / "node_modules" / ".bin" / "vitest", FAKE_VITEST)
    r = run_hook(RELATED, stop_payload(job, agent_id="a9"), job["env"])
    assert r.stdout == "" and report(job).startswith("RELATED: GREEN")
    assert ("<worktree>/frontend/node_modules/.bin/vitest related <worktree>/frontend/src/a.ts --run "
            "--passWithNoTests --root <worktree>/frontend") in report(job)
    (call,) = calls(job["vlog"])
    assert call["argv"] == ["related", "src/a.ts", "--run", "--passWithNoTests"]
    assert call["cwd"] == str(job["wt"] / "frontend") and call["ci"] == "1"
    assert not job["log"].exists()  # no backend change, no pytest
    r = run_hook(RELATED, stop_payload(job, agent_id="a9"), dict(job["env"], FAKE_VITEST_RC="1"))
    out = json.loads(r.stdout)
    assert "FAIL src/a.test.ts > adds" in out["reason"]


def test_related_caps_at_40_tests(job):
    """GOO-864 5: past 40 mapped test files the rest were dropped and the run
    still said GREEN. Now the directory holding them all runs instead."""
    d = job["wt"] / "backend" / "tests" / "unit" / "many"
    d.mkdir()
    for i in range(45):
        (d / f"test_m{i:02d}.py").write_text("def test_x():\n    pass\n")
    run_hook(RELATED, stop_payload(job), job["env"])
    tests = calls(job["log"])[0]["argv"][12:]
    assert tests == ["backend/tests/unit/many"]
    rep = report(job)
    assert "45 test files mapped, over the cap of 40: ran backend/tests/unit/many" in rep
    assert "dropped" not in rep and rep.startswith("RELATED: GREEN")
    # spread over several folders: their common folder runs
    (job["wt"] / "backend" / "tests" / "unit" / "services" / "test_s.py").write_text("def test_x():\n    pass\n")
    run_hook(RELATED, stop_payload(job, agent_id="a2"), job["env"])
    assert calls(job["log"])[-1]["argv"][12:] == ["backend/tests/unit"]


def test_related_impact_map(job):
    (job["wt"] / "backend" / "alembic" / "versions").mkdir(parents=True)
    (job["wt"] / "backend" / "alembic" / "versions" / "abc.py").write_text("x = 1\n")
    (job["home"] / "impact-map.json").write_text(json.dumps({
        "backend/alembic/versions/*.py": ["backend/tests/unit/test_patch.py", "backend/tests/missing.py"]}))
    run_hook(RELATED, stop_payload(job), job["env"])
    assert calls(job["log"])[0]["argv"][12:] == ["backend/tests/unit/test_patch.py"]
    assert "backend/tests/missing.py does not exist" in report(job)


def test_related_nothing_to_run(job):
    (job["wt"] / "docs" / "readme.md").write_text("y\n")
    r = run_hook(RELATED, stop_payload(job), job["env"])
    assert r.stdout == "" and report(job).startswith("RELATED: SKIPPED no changed file maps to a test")


def test_related_rejects_job_folder_outside_jobs(job):
    change_foo(job)
    evil = job["root"] / "elsewhere"
    evil.mkdir()
    job["set_prompt"](BUILDER_PROMPT.format(folder=evil, wt=job["wt"], job=JOB))
    run_hook(RELATED, stop_payload(job), job["env"])
    assert not (evil / "related-tests.md").exists()
    assert report(job).startswith("RELATED: GREEN")


def test_related_requires_factory_worktree(job):
    job["set_prompt"](BUILDER_PROMPT.format(folder=job["folder"], wt=job["root"] / "repo", job=JOB))
    r = run_hook(RELATED, stop_payload(job), job["env"])
    assert r.returncode == 0 and r.stdout == "" and "no existing factory worktree" in r.stderr


def test_related_internal_error_allows_stop(job):
    r = run_hook(RELATED, stop_payload(job, agent_id={"x": 1}, agent_transcript_path=3), job["env"])
    assert r.returncode == 0 and r.stdout == ""


# =============================================================== settings.json


def hook_command(event: str, needle: str) -> dict:
    settings = json.loads(SETTINGS.read_text())
    for group in settings["hooks"][event]:
        for h in group["hooks"]:
            if needle in h["command"]:
                return {"matcher": group.get("matcher"), **h}
    raise AssertionError(f"no {event} hook with {needle}")


def test_settings_register_guards_and_builder_hooks():
    assert hook_command("PreToolUse", "gh-guard")["matcher"] == "Bash"
    # GOO-872: the Linear matcher covers every server's tools, not one name
    matcher = hook_command("PreToolUse", "linear-guard")["matcher"]
    assert re.search(matcher, "mcp__claude_ai_Linear__save_comment")
    assert re.search(matcher, "mcp__linear-server__merge_diff")
    e = hook_command("PostToolUse", "factory-edit-check")
    assert e["matcher"] == "Edit|Write|MultiEdit" and e["timeout"] >= 125
    s = hook_command("SubagentStop", "factory-related-tests")
    assert s["matcher"] is None and s["timeout"] == 900


@pytest.fixture
def fake_home(root):
    home = root / "fakehome"
    (home / ".claude" / "factory" / "bin").mkdir(parents=True)
    for name in ("factory-edit-check", "factory-related-tests"):
        os.symlink(EDIT.parent / name, home / ".claude" / "factory" / "bin" / name)
    return home


def sh(command: str, payload: dict, env: dict):
    full = dict(os.environ)
    full.update(env)
    return subprocess.run(["/bin/sh", "-c", command], input=json.dumps(payload), text=True,
                          capture_output=True, env=full, timeout=120)


def test_settings_edit_prefilter(ewt, fake_home):
    cmd = hook_command("PostToolUse", "factory-edit-check")["command"]
    env = dict(ewt["env"], HOME=str(fake_home), FAKE_RUFF_RC="1")
    t0 = time.perf_counter()
    r = sh(cmd, edit_payload("/Users/x/development/RAG_system/backend/src/a.py"), env)
    assert (r.returncode, r.stderr) == (0, "") and time.perf_counter() - t0 < 1
    assert not ewt["log"].exists()  # python never started
    r = sh(cmd, edit_payload(ewt["wt"] / "backend" / "src" / "x.py"), env)
    assert r.returncode == 2 and "F401" in r.stderr  # exit 2 survives the wrapper
    (fake_home / ".claude" / "factory" / "bin" / "factory-edit-check").unlink()
    r = sh(cmd, edit_payload(ewt["wt"] / "backend" / "src" / "x.py"), env)
    assert r.returncode == 0


def test_settings_stop_prefilter(job, fake_home):
    cmd = hook_command("SubagentStop", "factory-related-tests")["command"]
    change_foo(job)
    env = dict(job["env"], HOME=str(fake_home), FAKE_PYTEST_RC="1")
    r = sh(cmd, stop_payload(job, agent_type="Explore"), env)
    assert (r.returncode, r.stdout) == (0, "") and not job["log"].exists()
    r = sh(cmd, stop_payload(job), env)
    assert r.returncode == 0 and json.loads(r.stdout)["decision"] == "block"
    r = sh(cmd, stop_payload(job, agent_type=None, agent_id="a5"), env)
    assert json.loads(r.stdout)["decision"] == "block"  # no agent_type: python decides
    (fake_home / ".claude" / "factory" / "bin" / "factory-related-tests").unlink()
    r = sh(cmd, stop_payload(job, agent_id="a6"), env)
    assert (r.returncode, r.stdout) == (0, "")


# =============================================================== fix round: change set


def test_related_uncommitted_merge_diffs_against_merge_head(job):
    """Regression: during conflict rework (`git merge --no-commit
    origin/develop`) HEAD has not moved, so the merge-base diff held all of
    develop's delta: develop's tests ran and blocked the builder."""
    change_foo(job)
    git(job["wt"], "commit", "-qam", "round 1")
    git(job["wt"], "checkout", "-q", "-b", "newdevelop", "HEAD~1")
    for i in range(5):
        (job["wt"] / "backend" / "src" / "services" / f"m{i}.py").write_text("Z = 1\n")
        (job["wt"] / "backend" / "tests" / "unit" / f"test_m{i}.py").write_text(
            f"from src.services.m{i} import Z\n")
    git(job["wt"], "add", "-A")
    git(job["wt"], "commit", "-qm", "develop moves on")
    git(job["wt"], "update-ref", "refs/remotes/origin/develop", "HEAD")
    git(job["wt"], "checkout", "-q", "develop")
    git(job["wt"], "merge", "--no-commit", "--no-ff", "origin/develop")
    r = run_hook(RELATED, stop_payload(job), dict(job["env"], FAKE_PYTEST_RC="1"))
    rep = report(job)
    assert "(MERGE_HEAD (uncommitted merge))" in rep and "Changed files: 1 " in rep
    tests = calls(job["log"])[0]["argv"][12:]
    assert not any("test_m" in t for t in tests)
    assert "backend/tests/unit/services/test_foo.py" in tests
    assert json.loads(r.stdout)["decision"] == "block"  # the job's own red test still blocks
    ulog = [json.loads(ln) for ln in job["ulog"].read_text().splitlines()]
    linted = {a for c in ulog for a in c if a.endswith(".py")}
    assert linted == {"backend/src/services/foo.py"}


def test_related_git_diff_failure_is_named(job):
    change_foo(job)
    git(job["wt"], "update-ref", "-d", "refs/remotes/origin/develop")
    data = json.loads((job["folder"] / "job.json").read_text())
    data["base_sha"] = "deadbeef" * 5
    (job["folder"] / "job.json").write_text(json.dumps(data))
    r = run_hook(RELATED, stop_payload(job), job["env"])
    assert r.stdout == ""
    lines = report(job).splitlines()
    assert lines[:2] == ["RELATED: SKIPPED git diff failed", "LINT: SKIPPED git diff failed"]


def test_related_runs_root_scripts_tests(job):
    """CI runs tests/unit/scripts/ for scripts/ changes; backend/tests mapping
    never sees them."""
    (job["wt"] / "scripts" / "ci").mkdir(parents=True)
    (job["wt"] / "scripts" / "ci" / "check.py").write_text("A = 1\n")
    r = run_hook(RELATED, stop_payload(job), job["env"])
    assert r.stdout == "" and report(job).startswith("RELATED: GREEN")
    (call,) = calls(job["log"])
    assert call["argv"] == ["-m", "pytest", "tests/unit/scripts/", "--confcutdir=tests/unit/scripts", "-q", "-x",
                            "-p", "no:cacheprovider", "--color=no"]
    assert call["cwd"] == str(job["wt"])
    assert "## scripts" in report(job)
    # --no-cov only when the venv has pytest-cov (CI passes it; without the plugin it is a usage error)
    (job["home"] / "venvs" / JOB / "lib" / "python3.11" / "site-packages" / "pytest_cov").mkdir(parents=True)
    run_hook(RELATED, stop_payload(job, agent_id="a2"), dict(job["env"], FAKE_PYTEST_RC="1"))
    assert calls(job["log"])[-1]["argv"][-1] == "--no-cov"
    assert report(job).startswith("RELATED: RED")


# =============================================================== fix round: lint backstop


def test_related_lint_backstop_blocks_shell_written_python(job):
    """Regression: a builder writing through the shell never fires the
    PostToolUse hook; the stop hook now lints every changed .py file."""
    change_foo(job)
    (job["wt"] / "backend" / "src" / "services" / "new.py").write_text("import os\n")
    env = dict(job["env"], FAKE_RUFF_RC="1")
    r = run_hook(RELATED, stop_payload(job), env)
    out = json.loads(r.stdout)
    assert out["decision"] == "block" and "Lint:" in out["reason"] and "F401" in out["reason"]
    assert "block 1 of 3" in out["reason"]
    lines = report(job).splitlines()
    assert lines[0] == "RELATED: GREEN" and lines[1] == "LINT: FINDINGS ruff"
    ulog = [json.loads(ln) for ln in job["ulog"].read_text().splitlines()]
    ruff = [c for c in ulog if "check" in c]
    assert ruff and ruff[0][-2:] == ["backend/src/services/foo.py", "backend/src/services/new.py"]
    # same block cap as red tests
    for n in (2, 3):
        assert f"block {n} of 3" in json.loads(run_hook(RELATED, stop_payload(job), env).stdout)["reason"]
    r = run_hook(RELATED, stop_payload(job), env)
    assert r.stdout == "" and "the stop was allowed with lint findings" in report(job)


def test_related_lint_clean_and_unavailable_lines(job):
    change_foo(job)
    run_hook(RELATED, stop_payload(job), job["env"])
    assert report(job).splitlines()[1] == "LINT: CLEAN 1 python, 0 frontend file(s)"
    passed = "- ruff, black, isort: backend/src/services/foo.py"
    assert passed in report(job).splitlines()  # what a reviewer may cite
    run_hook(RELATED, stop_payload(job), dict(job["env"], FAKE_UNAVAILABLE="black"))
    line = report(job).splitlines()[1]
    assert passed not in report(job).splitlines()
    assert line.startswith("LINT: SKIPPED black==26.5.1 unavailable")
    ulog = [json.loads(ln) for ln in job["ulog"].read_text().splitlines()]
    assert all("--offline" in c for c in ulog)


def test_related_lint_eslint_only_app_and_src(job):
    write_exe(job["wt"] / "frontend" / "node_modules" / ".bin" / "vitest", FAKE_VITEST)
    write_exe(job["wt"] / "frontend" / "node_modules" / ".bin" / "eslint", FAKE_ESLINT)
    (job["wt"] / "frontend" / "src" / "a.ts").write_text("export const a = 2\n")
    (job["wt"] / "frontend" / "e2e").mkdir()
    (job["wt"] / "frontend" / "e2e" / "x.spec.ts").write_text("x\n")
    elog = job["root"] / "eslint.log"
    env = dict(job["env"], FAKE_ERRORS="1")
    env["FAKE_LOG"] = str(elog)  # the fake eslint logs here; no backend test runs
    r = run_hook(RELATED, stop_payload(job), env)
    out = json.loads(r.stdout)
    assert "frontend/src/a.ts:3:7 no-unused-vars" in out["reason"]
    assert "e2e" not in "".join(json.loads(ln)["argv"][-1] for ln in elog.read_text().splitlines())
    (call,) = [json.loads(ln) for ln in elog.read_text().splitlines()]
    assert call["argv"] == ["--format", "json", "--no-warn-ignored", "src/a.ts"]
    assert report(job).splitlines()[1] == "LINT: FINDINGS eslint"


def test_related_hoisted_root_node_modules_runs_vitest_and_eslint(job):
    """The repo's .npmrc sets pnpm node-linker=hoisted: vitest and eslint live in
    <worktree>/node_modules/.bin and frontend/node_modules/.bin holds only katex.
    No pnpm-install ask; vitest related runs from frontend/ and its result counts."""
    write_exe(job["wt"] / "frontend" / "node_modules" / ".bin" / "katex", "")
    write_exe(job["wt"] / "node_modules" / ".bin" / "vitest", FAKE_VITEST)
    write_exe(job["wt"] / "node_modules" / ".bin" / "eslint", FAKE_ESLINT)
    (job["wt"] / "frontend" / "src" / "a.ts").write_text("export const a = 2\n")
    elog = job["root"] / "eslint.log"
    env = dict(job["env"], FAKE_LOG=str(elog))
    r = run_hook(RELATED, stop_payload(job), env)
    assert r.stdout == "", r.stdout
    rep = report(job)
    assert rep.splitlines()[:2] == ["RELATED: GREEN", "LINT: CLEAN 0 python, 1 frontend file(s)"]
    assert "- eslint: frontend/src/a.ts" in rep.splitlines()
    assert ("<worktree>/node_modules/.bin/vitest related <worktree>/frontend/src/a.ts --run --passWithNoTests "
            "--root <worktree>/frontend") in rep
    (call,) = calls(job["vlog"])
    assert call["argv"] == ["related", "src/a.ts", "--run", "--passWithNoTests"]
    assert call["cwd"] == str(job["wt"] / "frontend") and call["ci"] == "1"
    (ecall,) = calls(elog)
    assert ecall["argv"] == ["--format", "json", "--no-warn-ignored", "src/a.ts"]
    assert ecall["cwd"] == str(job["wt"] / "frontend")
    assert not job["log"].exists()  # no backend change, no pytest
    r = run_hook(RELATED, stop_payload(job), dict(env, FAKE_VITEST_RC="1"))
    out = json.loads(r.stdout)
    assert out["decision"] == "block" and "FAIL src/a.test.ts > adds" in out["reason"]
    assert report(job).splitlines()[0] == "RELATED: RED"
    # a new tree (an unchanged RED tree would be answered from the report)
    (job["wt"] / "frontend" / "src" / "a.ts").write_text("export const a = 3\n")
    r = run_hook(RELATED, stop_payload(job), dict(env, FAKE_ERRORS="1"))
    out = json.loads(r.stdout)
    assert out["decision"] == "block"
    # factory-edit-check's `cd <dir> && eslint` fix hint is replaced by the standalone rerun
    assert "frontend/src/a.ts" in out["reason"] and "cd " not in out["reason"]
    assert f"  fix: edit the lines above, then rerun the check: ~/.claude/factory/bin/factory-related-tests --check {JOB}" \
        in out["reason"]
    assert report(job).splitlines()[:2] == ["RELATED: GREEN", "LINT: FINDINGS eslint"]


def test_related_no_node_modules_anywhere_asks_then_skips(job):
    write_exe(job["wt"] / "frontend" / "node_modules" / ".bin" / "katex", "")
    (job["wt"] / "frontend" / "src" / "a.ts").write_text("export const a = 2\n")
    r = run_hook(RELATED, stop_payload(job), job["env"])
    out = json.loads(r.stdout)
    assert out["decision"] == "block" and "install --frozen-lockfile" in out["reason"] and "cd " not in out["reason"]
    assert report(job).splitlines()[0] == "RELATED: SKIPPED asked the builder for node_modules"
    r = run_hook(RELATED, stop_payload(job), job["env"])
    assert r.stdout == ""
    lines = report(job).splitlines()
    assert lines[0] == "RELATED: SKIPPED frontend: node_modules not found in frontend/ or the worktree root"
    assert lines[1] == "LINT: SKIPPED node_modules not found in frontend/ or the worktree root; eslint skipped"
    assert not job["vlog"].exists()


# =============================================================== fix round: cancellation


def gone(pid: int, wait: float = 30.0) -> bool:
    """Is pid gone (or a zombie) within `wait` s? GOO-1043: a long default;
    a test that wants "still there" passes a short one."""
    end = time.time() + wait
    while time.time() < end:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return True
        st = subprocess.run(["ps", "-o", "stat=", "-p", str(pid)], capture_output=True, text=True).stdout.strip()
        if not st or st.startswith("Z"):
            return True
        time.sleep(0.1)
    return False


def wait_file(path: Path, wait: float = 60.0) -> str:
    end = time.time() + wait
    while time.time() < end:
        if path.exists() and path.read_text().strip():
            return path.read_text().strip()
        time.sleep(0.05)
    raise AssertionError(f"{path} never appeared")


def cleanup(*pids):
    import signal

    for pid in pids:
        try:
            os.kill(pid, signal.SIGKILL)
        except OSError:
            pass


def records(folder: Path) -> list:
    d = folder / "hook-groups"
    return [json.loads(p.read_text()) for p in d.glob("*.json")] if d.exists() else []


def start_wrapped(cmd: str, payload: dict, env: dict, root: Path):
    full = dict(os.environ)
    full.update(env)
    inp = root / f"payload-{uuid.uuid4().hex[:6]}.json"
    inp.write_text(json.dumps(payload))
    return subprocess.Popen(["/bin/sh", "-c", cmd], stdin=open(inp), stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, env=full, start_new_session=True)


@pytest.mark.parametrize("how", ["sigterm-pid", "sigterm-group", "sighup-pid", "sigint-pid"])
def test_related_cancel_kills_test_groups_and_writes_nothing(job, fake_home, how):
    """Regression: a cancelled hook left pytest (and the hook) running and
    later wrote the report and a block count nobody received."""
    import signal

    cmd = hook_command("SubagentStop", "factory-related-tests")["command"]
    change_foo(job)
    pidfile = job["root"] / "pids"
    env = dict(job["env"], HOME=str(fake_home), FAKE_SLEEP="60", FAKE_PIDFILE=str(pidfile), FAKE_PYTEST_RC="1")
    p = start_wrapped(cmd, stop_payload(job), env, job["root"])
    pids = []
    try:
        pids = [int(x) for x in wait_file(pidfile).split()]
        recs = records(job["folder"])
        assert any(r["owner"] == p.pid for r in recs)  # the wrapper exec'd python: same pid
        assert any(g["pgid"] == pids[0] for r in recs for g in r["groups"])
        mk = json.loads((job["folder"] / "related-tests.running").read_text())
        assert mk["pid"] == p.pid and mk["mode"] == "stop"
        sig = {"sighup-pid": signal.SIGHUP, "sigint-pid": signal.SIGINT}.get(how, signal.SIGTERM)
        if how == "sigterm-group":
            os.killpg(p.pid, sig)
        else:
            os.kill(p.pid, sig)
        out, _ = p.communicate(timeout=60)
        assert p.returncode == 0 and out == b""
        assert gone(pids[0]) and gone(pids[1])  # pytest and its grandchild
        assert not (job["folder"] / "related-tests.md").exists()
        assert not (job["folder"] / "related-tests.state.json").exists()
        assert records(job["folder"]) == []
        assert not (job["folder"] / "related-tests.running").exists()  # signal path removes the marker
    finally:
        cleanup(*pids)
        if p.poll() is None:
            p.kill()


# Runs the hook in this process and delivers the signal to a worker thread.
# The kernel may run a process signal's handler on any thread; Python then
# runs the hook's own handler only when the main thread next runs bytecode.
WORKER_SIGNAL_DRIVER = r'''
import os, runpy, signal, sys, threading, time
hook, pidfile, signame = sys.argv[1:4]

def inject():
    # GOO-1043: wait for a lane's worker thread to exist (not a fixed
    # sleep): the signal must land on a thread other than the main one.
    skip = (threading.main_thread().ident, threading.get_ident())
    end = time.monotonic() + 60
    while time.monotonic() < end:
        workers = [t for t in threading.enumerate() if t.ident not in skip]
        if workers and os.path.exists(pidfile) and open(pidfile).read().strip():
            break
        time.sleep(0.02)
    else:
        os._exit(5)  # no worker thread and test pid after 60 s
    signal.pthread_kill(workers[0].ident, getattr(signal, signame))

threading.Thread(target=inject, daemon=True).start()
sys.argv = [hook]
runpy.run_path(hook, run_name="__main__")
'''


@pytest.mark.parametrize("signame", ["SIGTERM", "SIGINT"])
def test_related_cancel_when_a_worker_thread_takes_the_signal(job, signame):
    """Regression (GOO-901): the hook's main thread waited for its lanes in a
    lock. A signal whose handler ran on a worker thread did not wake it, so
    the hook kept running until the tests ended."""
    change_foo(job)
    pidfile = job["root"] / "pids"
    driver = job["root"] / "driver.py"
    driver.write_text(WORKER_SIGNAL_DRIVER)
    env = dict(os.environ, **job["env"], FAKE_SLEEP="60", FAKE_PIDFILE=str(pidfile), FAKE_PYTEST_RC="1")
    inp = job["root"] / "payload.json"
    inp.write_text(json.dumps(stop_payload(job)))
    p = subprocess.Popen([PY39, "-I", str(driver), str(RELATED), str(pidfile), signame], stdin=open(inp),
                         stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env, start_new_session=True)
    pids = []
    try:
        pids = [int(x) for x in wait_file(pidfile).split()]
        out, err = p.communicate(timeout=60)
        assert p.returncode == 0 and out == b"", err
        assert gone(pids[0]) and gone(pids[1])
        assert not (job["folder"] / "related-tests.md").exists()
        assert records(job["folder"]) == []
        assert not (job["folder"] / "related-tests.running").exists()
    finally:
        cleanup(*pids)
        if p.poll() is None:
            p.kill()


# Procs.cancel() ends the process with os._exit, so these run in a child.
# argv: factory-edit-check, a file that records each Popen call, the case.
PROCS_CANCEL_DRIVER = r'''
import importlib.machinery, importlib.util, os, subprocess, sys, threading, time
path, spawned, case = sys.argv[1:4]
loader = importlib.machinery.SourceFileLoader("factory_edit_check", path)
lib = importlib.util.module_from_spec(importlib.util.spec_from_loader("factory_edit_check", loader))
loader.exec_module(lib)
procs = lib.Procs(None, "t")
procs.exit_code = 7
real = subprocess.Popen

def popen(*a, **kw):
    open(spawned, "a").write("x")
    if case == "oserror":
        procs.cancelled = True  # as the signal handler does while the main thread spawns
        raise OSError("no such command")
    return real(*a, **kw)

subprocess.Popen = popen
if case == "oserror":
    procs.run(["/bin/sleep", "30"], "/", 30)
else:
    procs.lock.acquire()  # a cancel on this thread holds the lock while it kills the groups

    class Waited:
        """GOO-1043: the lock, noting when the worker reaches `with
        self.lock`, after run()'s first cancelled check (not a fixed sleep)."""
        def __init__(self, lock):
            self.lock, self.reached = lock, threading.Event()
        def __enter__(self):
            if threading.current_thread() is not threading.main_thread():
                self.reached.set()
            return self.lock.__enter__()
        def __exit__(self, *a):
            return self.lock.__exit__(*a)
        def acquire(self, *a, **k):
            return self.lock.acquire(*a, **k)
        def release(self):
            return self.lock.release()
    real_lock, procs.lock = procs.lock, Waited(procs.lock)
    t = threading.Thread(target=procs.run, args=(["/bin/sleep", "30"], "/", 30))
    t.start()
    if not procs.lock.reached.wait(60):
        os._exit(4)  # the worker never reached the lock
    procs.cancelled = True
    real_lock.release()
    t.join(60)
os._exit(3)  # run() came back, or the worker never cancelled
'''


def run_procs_cancel(root: Path, case: str):
    driver, spawned = root / "procs-driver.py", root / "spawned"
    driver.write_text(PROCS_CANCEL_DRIVER)
    r = subprocess.run([PY39, "-I", str(driver), str(EDIT), str(spawned), case], capture_output=True,
                       text=True, timeout=60)
    return r, spawned


def test_procs_run_starts_nothing_after_a_cancel_released_the_lock(root):
    """Regression (GOO-902): a worker that waited for Procs.lock during a
    cancel started one more command after the cancel had killed the groups."""
    r, spawned = run_procs_cancel(root, "worker")
    assert r.returncode == 7, r.stderr
    assert not spawned.exists()


def test_procs_run_cancels_when_the_command_cannot_start(root):
    """Regression (GOO-902): the `cannot start` return skipped the cancelled check."""
    r, spawned = run_procs_cancel(root, "oserror")
    assert r.returncode == 7, r.stderr
    assert spawned.read_text() == "x"


def watchdogs(hook_pid: int) -> list:
    out = subprocess.run(["ps", "-axo", "pid=,command="], capture_output=True, text=True).stdout
    return [int(ln.split(None, 1)[0]) for ln in out.splitlines()
            if f"--watchdog {hook_pid} " in ln and "factory-edit-check" in ln]


def test_related_sigkilled_hook_groups_killed_by_watchdog(job, fake_home):
    """Regression (fix round 2): a SIGKILLed hook left its test groups running
    until the next hook start. The watchdog reaps them at once, even while
    the dead hook is still an unreaped zombie."""
    import signal

    cmd = hook_command("SubagentStop", "factory-related-tests")["command"]
    change_foo(job)
    pidfile = job["root"] / "pids"
    env = dict(job["env"], HOME=str(fake_home), FAKE_SLEEP="60", FAKE_PIDFILE=str(pidfile))
    p = start_wrapped(cmd, stop_payload(job), env, job["root"])
    pids = []
    try:
        pids = [int(x) for x in wait_file(pidfile).split()]
        (wd,) = watchdogs(p.pid)
        assert (job["folder"] / "related-tests.running").exists()
        os.kill(p.pid, signal.SIGKILL)  # not reaped yet: the hook is a zombie
        assert gone(pids[0], wait=5) and gone(pids[1])
        assert gone(wd, wait=5)
        assert records(job["folder"]) == []
        assert not (job["folder"] / "related-tests.running").exists()  # the watchdog removed it
        assert not (job["folder"] / "related-tests.md").exists()
        p.wait(timeout=60)
    finally:
        cleanup(*pids)
        if p.poll() is None:
            p.kill()


def test_related_sigkilled_hook_and_watchdog_reaped_next_start(job, fake_home):
    """Fallback when the watchdog dies too: the next hook start reaps."""
    import signal

    cmd = hook_command("SubagentStop", "factory-related-tests")["command"]
    change_foo(job)
    pidfile = job["root"] / "pids"
    env = dict(job["env"], HOME=str(fake_home), FAKE_SLEEP="60", FAKE_PIDFILE=str(pidfile))
    p = start_wrapped(cmd, stop_payload(job), env, job["root"])
    pids = []
    try:
        pids = [int(x) for x in wait_file(pidfile).split()]
        for wd in watchdogs(p.pid):
            os.kill(wd, signal.SIGKILL)
        os.kill(p.pid, signal.SIGKILL)
        p.wait(timeout=60)
        time.sleep(0.6)
        assert not gone(pids[0], wait=0.3)  # nobody left to clean up
        assert records(job["folder"])
        r = run_hook(RELATED, stop_payload(job, agent_id="a2"), job["env"])
        assert r.returncode == 0
        assert gone(pids[0]) and gone(pids[1])
        assert records(job["folder"]) == []
    finally:
        cleanup(*pids)


def test_watchdog_exits_with_the_hook_and_holds_no_pipe(ewt, fake_home):
    """A normal run: the watchdog never holds the hook's stdout/stderr (the
    run returns at once) and is gone right after the hook exits."""
    cmd = hook_command("PostToolUse", "factory-edit-check")["command"]
    env = dict(ewt["env"], HOME=str(fake_home), FAKE_UVX_SLEEP="2", FAKE_PIDFILE=str(ewt["root"] / "upid"))
    p = start_wrapped(cmd, edit_payload(ewt["wt"] / "backend" / "src" / "x.py"), env, ewt["root"])
    try:
        wait_file(ewt["root"] / "upid")
        (wd,) = watchdogs(p.pid)
        t0 = time.time()
        p.communicate(timeout=30)  # EOF on both pipes: the watchdog does not hold them
        assert p.returncode == 0 and time.time() - t0 < 10
        assert gone(wd, wait=3)
        assert records(ewt["home"] / "jobs" / JOB) == []
    finally:
        if p.poll() is None:
            p.kill()


def test_related_parent_death_cancels(job, fake_home):
    """Claude Code itself dying (SIGKILL): the hook is reparented and stops."""
    import signal

    cmd = hook_command("SubagentStop", "factory-related-tests")["command"]
    change_foo(job)
    pidfile = job["root"] / "pids"
    env = dict(os.environ, **job["env"], HOME=str(fake_home), FAKE_SLEEP="60", FAKE_PIDFILE=str(pidfile))
    inp = job["root"] / "payload.json"
    inp.write_text(json.dumps(stop_payload(job)))
    launcher = subprocess.Popen([PY39, "-c", "import subprocess, sys, time\n"
                                 "subprocess.Popen(['/bin/sh', '-c', sys.argv[1]], stdin=open(sys.argv[2]))\n"
                                 "time.sleep(120)", cmd, str(inp)], env=env, start_new_session=True)
    pids = []
    try:
        pids = [int(x) for x in wait_file(pidfile).split()]
        os.kill(launcher.pid, signal.SIGKILL)
        launcher.wait(timeout=60)
        assert gone(pids[0], wait=10) and gone(pids[1])
        assert not (job["folder"] / "related-tests.md").exists()
    finally:
        cleanup(*pids)


def test_related_budget_timeout_kills_grandchildren(job):
    change_foo(job)
    pidfile = job["root"] / "pids"
    env = dict(job["env"], FAKE_SLEEP="60", FAKE_PIDFILE=str(pidfile), FACTORY_RELATED_BUDGET="3")
    t0 = time.time()
    r = run_hook(RELATED, stop_payload(job), env)
    pids = [int(x) for x in pidfile.read_text().split()]
    try:
        assert time.time() - t0 < 15 and r.stdout == ""
        assert gone(pids[0]) and gone(pids[1])
        assert report(job).startswith("RELATED: SKIPPED backend: timed out")
        assert records(job["folder"]) == []
    finally:
        cleanup(*pids)


def test_edit_cancel_kills_tool_group(ewt, fake_home):
    import signal

    cmd = hook_command("PostToolUse", "factory-edit-check")["command"]
    pidfile = ewt["root"] / "upid"
    env = dict(ewt["env"], HOME=str(fake_home), FAKE_UVX_SLEEP="60", FAKE_PIDFILE=str(pidfile))
    p = start_wrapped(cmd, edit_payload(ewt["wt"] / "backend" / "src" / "x.py"), env, ewt["root"])
    pid = 0
    try:
        pid = int(wait_file(pidfile))
        folder = ewt["home"] / "jobs" / JOB
        assert any(r["owner"] == p.pid for r in records(folder))
        os.kill(p.pid, signal.SIGTERM)
        p.communicate(timeout=60)
        assert p.returncode == 0 and gone(pid)
        assert records(folder) == []
    finally:
        cleanup(pid)
        if p.poll() is None:
            p.kill()


def test_edit_deadline_bounds_worst_case(ewt):
    """Regression: probes (60 s + 60 s) plus the run could exceed the 150 s
    settings timeout. Now one deadline covers everything."""
    pidfile = ewt["root"] / "upid"
    env = dict(ewt["env"], FAKE_UVX_SLEEP="60", FAKE_PIDFILE=str(pidfile), FACTORY_EDIT_DEADLINE="2")
    t0 = time.time()
    r = run_hook(EDIT, edit_payload(ewt["wt"] / "backend" / "src" / "x.py"), env)
    try:
        assert time.time() - t0 < 8
        assert r.returncode == 0 and "timed out" in r.stderr
        assert gone(int(pidfile.read_text()))
    finally:
        cleanup(int(pidfile.read_text()))


def test_settings_timeout_above_edit_deadline():
    mod = load("edit_check_deadline", EDIT)
    assert hook_command("PostToolUse", "factory-edit-check")["timeout"] >= mod.edit_deadline() + 20
    assert mod.PROBE_OFFLINE <= 5


def test_reap_only_kills_matching_groups(ewt, fake_home):
    """Stale records (owner dead) are reaped, but only groups whose leader
    start time matches the record; a live owner's record is left alone."""
    folder = ewt["home"] / "jobs" / JOB
    rdir = folder / "hook-groups"
    rdir.mkdir(parents=True, exist_ok=True)
    dead = subprocess.Popen(["/usr/bin/true"])
    dead.wait()
    ours = subprocess.Popen(["/bin/sleep", "60"], start_new_session=True)
    reused = subprocess.Popen(["/bin/sleep", "60"], start_new_session=True)
    live_owner = subprocess.Popen(["/bin/sleep", "60"], start_new_session=True)
    try:
        now = time.time()
        (rdir / "related-tests-1.json").write_text(json.dumps(
            {"owner": dead.pid, "groups": [{"pgid": ours.pid, "t": now}, {"pgid": reused.pid, "t": now - 600}]}))
        (rdir / "edit-check-2.json").write_text(json.dumps(
            {"owner": os.getpid(), "groups": [{"pgid": live_owner.pid, "t": now}]}))
        r = run_hook(EDIT, edit_payload(ewt["wt"] / "backend" / "src" / "x.py"), ewt["env"])
        assert r.returncode == 0
        assert ours.wait(timeout=60) == -9
        assert reused.poll() is None and live_owner.poll() is None
        assert not (rdir / "related-tests-1.json").exists() and (rdir / "edit-check-2.json").exists()
    finally:
        for proc in (ours, reused, live_owner):
            proc.kill()
            proc.wait()


def test_settings_wrapper_passes_odd_payload_bytes(ewt, fake_home):
    """The heredoc wrapper must hand python the payload unchanged: backslashes,
    $vars, backticks and a line equal to the heredoc delimiter."""
    cmd = hook_command("PostToolUse", "factory-edit-check")["command"]
    payload = edit_payload(ewt["wt"] / "backend" / "src" / "x.py")
    payload["tool_input"]["new_string"] = "a\\nb $HOME `id` \\\\ \"q\"\nFACTORY_HOOK_INPUT\n$(echo hi)"
    r = sh(cmd, payload, dict(ewt["env"], HOME=str(fake_home), FAKE_RUFF_RC="1"))
    assert r.returncode == 2 and "F401" in r.stderr


# =============================================================== fix round 2


def write_live_job(j, rnd, max_rounds=3, base_sha="0" * 40):
    """The shape the live factory helper writes: round, max_rounds and
    base_sha only under `cache`."""
    data = {"worktree": str(j["wt"]), "folder": str(j["folder"]), "port": 4450, "id": JOB,
            "cache": {"id": JOB, "round": rnd, "max_rounds": max_rounds, "base_sha": base_sha,
                      "phase": "build", "schema": 2},
            "cache_at": 1764000000}
    (j["folder"] / "job.json").write_text(json.dumps(data))


def test_related_round_budget_from_live_job_json_cache(job):
    """Regression (fix round 2): round/max_rounds were read only from the top
    level, so on live job.json (round under cache) a resumed builder (one
    `Round: 1` prompt) shared one budget of 3 blocks across every round."""
    change_foo(job)
    env = dict(job["env"], FAKE_PYTEST_RC="1")
    write_live_job(job, 1)
    outs = [bool(run_hook(RELATED, stop_payload(job), env).stdout) for _ in range(4)]
    assert outs == [True, True, True, False]
    assert "Round: 1" in report(job)
    write_live_job(job, 2)  # the orchestrator moves the round; same agent id, same prompt
    r = run_hook(RELATED, stop_payload(job), env)
    out = json.loads(r.stdout)
    assert out["decision"] == "block" and "round 2" in out["reason"]
    assert "Round: 2" in report(job)
    # max_rounds from cache: 4 rounds x 3 = 12 lifetime blocks, so round 4 still blocks
    for rnd in (2, 3):
        write_live_job(job, rnd, max_rounds=4)
        while run_hook(RELATED, stop_payload(job), env).stdout:
            pass
    write_live_job(job, 4, max_rounds=4)
    assert json.loads(run_hook(RELATED, stop_payload(job), env).stdout)["decision"] == "block"
    state = json.loads((job["folder"] / "related-tests.state.json").read_text())
    assert sorted(state["rounds"]) == ["1", "2", "3", "4"]
    assert state["agents"]["a1"]["blocks"] == 10


def test_related_top_level_round_wins_over_cache(job):
    change_foo(job)
    data = {"worktree": str(job["wt"]), "id": JOB, "round": 5, "max_rounds": 6,
            "cache": {"round": 1, "max_rounds": 3}}
    (job["folder"] / "job.json").write_text(json.dumps(data))
    r = run_hook(RELATED, stop_payload(job), dict(job["env"], FAKE_PYTEST_RC="1"))
    assert "round 5" in json.loads(r.stdout)["reason"] and "Round: 5" in report(job)


def test_related_git_warnings_on_stderr_are_not_parsed(job):
    """Regression (fix round 2): git stderr was merged into the parsed output;
    core.autocrlf's CRLF warning ate the first changed file name."""
    git(job["wt"], "config", "core.autocrlf", "input")
    (job["wt"] / "backend" / "src" / "services" / "foo.py").write_bytes(b"X = 2\r\n")
    (job["wt"] / "backend" / "src" / "services" / "other.py").write_text("Y = 2\n")
    r = run_hook(RELATED, stop_payload(job), job["env"])
    assert r.returncode == 0, r.stderr
    rep = report(job)
    assert "Changed files: 2" in rep and rep.splitlines()[0] == "RELATED: GREEN"
    assert "backend/tests/unit/services/test_foo.py" in calls(job["log"])[0]["argv"]
    assert re.search(r"^Base: [0-9a-f]{40} ", rep, re.M)


def test_related_pipe_held_by_detached_helper_does_not_hang(job):
    """Regression (fix round 2): a test that exits 0 but leaves a process in
    its own session holding stdout kept the hook waiting until that process
    exited, and was then reported as timed out."""
    change_foo(job)
    dpid = job["root"] / "dpid"
    env = dict(job["env"], FAKE_DETACH="30", FAKE_DPIDFILE=str(dpid), FACTORY_RELATED_BUDGET="20")
    t0 = time.time()
    r = run_hook(RELATED, stop_payload(job), env)
    took = time.time() - t0
    cleanup(int(dpid.read_text()))
    assert r.returncode == 0 and r.stdout == ""
    assert took < 12, took
    rep = report(job)
    assert rep.splitlines()[0] == "RELATED: GREEN" and "Exit: 0" in rep
    assert records(job["folder"]) == []


def test_related_timeout_kill_drain_is_bounded(job):
    """After the budget kills the group, reading the pipes is bounded too, even
    when a detached helper still holds them."""
    change_foo(job)
    pidfile, dpid = job["root"] / "pids", job["root"] / "dpid"
    env = dict(job["env"], FAKE_DETACH="60", FAKE_DPIDFILE=str(dpid), FAKE_SLEEP="60",
               FAKE_PIDFILE=str(pidfile), FACTORY_RELATED_BUDGET="3")
    t0 = time.time()
    r = run_hook(RELATED, stop_payload(job), env)
    took = time.time() - t0
    pids = [int(x) for x in pidfile.read_text().split()] + [int(dpid.read_text())]
    try:
        assert took < 3 + 5 + 6, took
        assert r.returncode == 0 and report(job).startswith("RELATED: SKIPPED backend: timed out")
        assert gone(pids[0]) and gone(pids[1])
    finally:
        cleanup(*pids)


def test_procs_run_keeps_partial_output_when_pipe_held(ewt):
    """Unit level: the exited command's real exit code and what it printed
    survive; stderr is separate unless merged."""
    mod = load("edit_check_procs", EDIT)
    procs = mod.Procs(None, "t")
    dpid = ewt["root"] / "dpid"
    helper = write_exe(ewt["root"] / "detach", "import subprocess, sys\n"
                       "d = subprocess.Popen(['/bin/sleep', '20'], start_new_session=True)\n"
                       "open(sys.argv[1], 'w').write(str(d.pid))\n")
    t0 = time.time()
    rc, out, err = procs.run(["/bin/sh", "-c", f"echo hello; echo warn >&2; {helper} {dpid}; exit 3"],
                             str(ewt["root"]), 30)
    took = time.time() - t0
    cleanup(int(dpid.read_text()))
    assert took < 10, took
    assert rc == 3 and out.strip() == "hello" and err.startswith("warn")
    assert "reading stopped" in err


# =============================================================== fix round 4 (live test)


def run_check(*args, env: dict, timeout=60, cwd=None):
    full = dict(os.environ)
    full.update(env)
    return subprocess.run([PY39, "-I", str(RELATED), *args], capture_output=True, text=True,
                          env=full, cwd=cwd, timeout=timeout, stdin=subprocess.DEVNULL)


def marker(j) -> Path:
    return j["folder"] / "related-tests.running"


def pytest_calls(j) -> int:
    return len(calls(j["log"]))


def bump_build_md(j):
    """build.md rewritten after the last report (a builder's new hand-back)."""
    time.sleep(0.02)
    (j["folder"] / "build.md").write_text("STATUS: READY\nCOMMIT: x\n")


def handback_payload(j, agent_id="a1", agent_type="factory-builder", nested=False, **kw):
    """PreToolUse on SubagentHandback inside a subagent: transcript_path is the
    main session's; the subagent's own transcript sits in <session>/subagents/."""
    proj = j["root"] / "proj"
    main = proj / "sess-1.jsonl"
    sub = proj / "sess-1" / "subagents" / ("workflows/run-1" if nested else "")
    sub.mkdir(parents=True, exist_ok=True)
    main.write_text("")
    shutil.copy(j["transcript"], sub / f"agent-{agent_id}.jsonl")
    p = {"session_id": "s", "transcript_path": str(main), "cwd": str(REPO), "permission_mode": "auto",
         "hook_event_name": "PreToolUse", "tool_name": "SubagentHandback",
         "tool_input": {"message": "STATUS: READY"}, "tool_use_id": "toolu_9", "agent_id": agent_id}
    if agent_type is not None:
        p["agent_type"] = agent_type
    p.update(kw)
    return p


# ---- N3: a full revert is a pass


def test_related_full_revert_reports_skipped_no_changes(job):
    """Live test N3: after a block the builder restored the file exactly; the
    report said `SKIPPED no changed file maps to a test` with an empty
    `Changed:` heading. Now: `RELATED: SKIPPED no changes`, no heading, and
    --check counts it as a pass."""
    change_foo(job)
    env = dict(job["env"], FAKE_PYTEST_RC="1")
    assert json.loads(run_hook(RELATED, stop_payload(job), env).stdout)["decision"] == "block"
    (job["wt"] / "backend" / "src" / "services" / "foo.py").write_text("X = 1\n")  # exact revert
    r = run_hook(RELATED, stop_payload(job, stop_hook_active=True), env)
    assert (r.returncode, r.stdout) == (0, "")
    rep = report(job)
    assert rep.splitlines()[:2] == ["RELATED: SKIPPED no changes", "LINT: CLEAN 0 python, 0 frontend file(s)"]
    assert "Changed:" not in rep and "Changed files: 0 " in rep
    assert pytest_calls(job) == 1  # nothing ran for the revert
    r = run_check("--check", JOB, env=env)
    assert r.returncode == 0, r.stdout + r.stderr
    assert r.stdout.splitlines()[0] == "RELATED: SKIPPED no changes"


# ---- --check: usage


def test_check_usage_and_bad_jobs(job):
    r = run_check("--help", env=job["env"])
    assert r.returncode == 0 and "--check <job-id>" in r.stdout and "exit 3" in r.stdout
    for args in (("--check",), ("--check", JOB, "x"), ("--bogus", JOB), ("--check", "../etc"),
                 ("--check", "2026-11-24-no-such-job")):
        r = run_check(*args, env=job["env"])
        assert r.returncode == 2, (args, r.stdout, r.stderr)
        assert "usage: factory-related-tests --check <job-id>" in r.stderr
    data = json.loads((job["folder"] / "job.json").read_text())
    data["worktree"] = str(job["root"] / "repo" / ".claude" / "worktrees" / "factory-2026-11-24-other-job")
    (job["folder"] / "job.json").write_text(json.dumps(data))
    r = run_check("--check", JOB, env=job["env"])
    assert r.returncode == 2 and "no existing factory worktree" in r.stderr
    assert not job["log"].exists()


# ---- --check: runs the same checks, without any block


def test_check_staged_runs_fresh_and_requires_the_commit_worktree(job):
    change_foo(job)
    git(job["wt"], "add", "backend/src/services/foo.py")
    assert run_check("--check", JOB, env=job["env"]).returncode == 0
    env = dict(job["env"], FAKE_PYTEST_RC="1")
    reused = run_check("--check", JOB, env=env)
    assert reused.returncode == 0 and "reused" in reused.stdout
    wrong = run_check("--check-staged", JOB, env=env, cwd=job["root"])
    assert wrong.returncode == 2 and "differs from job.json" in wrong.stderr
    fresh = run_check("--check-staged", JOB, env=env, cwd=job["wt"])
    assert fresh.returncode == 1 and "RELATED: RED" in fresh.stdout
    assert "How: ran the checks" in fresh.stdout and pytest_calls(job) == 2
    assert "Report-SHA256" not in fresh.stdout
    passed = run_check("--check-staged", JOB, env=job["env"], cwd=job["wt"])
    want = hashlib.sha256(report(job).encode()).hexdigest()
    assert passed.returncode == 0 and f"Report-SHA256: {want}" in passed.stdout.splitlines()


def test_check_green_red_and_no_block_state(job):
    change_foo(job)
    r = run_check("--check", JOB, env=job["env"])
    assert r.returncode == 0, r.stderr
    out = r.stdout.splitlines()
    assert out[:2] == ["RELATED: GREEN", "LINT: CLEAN 1 python, 0 frontend file(s)"]
    assert "How: ran the checks" in r.stdout and "{" not in r.stdout  # no hook JSON
    rep = report(job)
    assert "Mode: check" in rep and re.search(r"^Tree: diff=[0-9a-f]{24} untracked=[0-9a-f]{24}$", rep, re.M)
    (call,) = calls(job["log"])
    assert "backend/tests/unit/services/test_foo.py" in call["argv"]
    # red: exit 1, the failing test printed, no block counted anywhere
    change_foo(job)
    (job["wt"] / "backend" / "src" / "services" / "foo.py").write_text("X = 3\n")
    r = run_check("--check", JOB, env=dict(job["env"], FAKE_PYTEST_RC="1"))
    assert r.returncode == 1
    assert r.stdout.splitlines()[0] == "RELATED: RED"
    assert "FAILED backend/tests/unit/services/test_foo.py::test_bar" in r.stdout
    assert "Block cap" not in report(job) and "Failure tail:" in report(job)
    assert not (job["folder"] / "related-tests.state.json").exists()
    assert not marker(job).exists() and records(job["folder"]) == []
    # lint findings alone are exit 1 too
    (job["wt"] / "backend" / "src" / "services" / "foo.py").write_text("X = 4\n")
    r = run_check("--check", JOB, env=dict(job["env"], FAKE_RUFF_RC="1"))
    assert r.returncode == 1 and r.stdout.splitlines()[:2] == ["RELATED: GREEN", "LINT: FINDINGS ruff"]


def test_check_missing_venv_is_skipped_not_asked(job):
    change_foo(job)
    shutil.rmtree(job["home"] / "venvs")
    r = run_check("--check", JOB, env=job["env"])
    assert r.returncode == 0 and r.stdout.splitlines()[0] == "RELATED: SKIPPED backend: no job venv"
    assert not (job["folder"] / "related-tests.state.json").exists()


def test_check_blocked_build_is_skipped(job):
    change_foo(job)
    (job["folder"] / "build.md").write_text("STATUS: BLOCKED\n")
    r = run_check("--check", JOB, env=dict(job["env"], FAKE_PYTEST_RC="1"))
    assert r.returncode == 0 and r.stdout.startswith("RELATED: SKIPPED build.md is STATUS: BLOCKED")


# ---- --check: reuse of a hook's report


def test_check_reuses_fresh_hook_report(job):
    """F1: the hook's RED report for this exact tree, newer than build.md,
    stands; --check does not run the tests again and exits 1."""
    change_foo(job)
    r = run_hook(RELATED, stop_payload(job), dict(job["env"], FAKE_PYTEST_RC="1"))
    assert json.loads(r.stdout)["decision"] == "block"
    r = run_check("--check", JOB, env=job["env"])  # would be GREEN if it ran
    assert r.returncode == 1, r.stdout
    assert "reused the stop run's report" in r.stdout and pytest_calls(job) == 1
    assert "FAILED backend/tests/unit/services/test_foo.py::test_bar" in r.stdout
    # build.md rewritten after the report: the report is stale, --check runs
    bump_build_md(job)
    r = run_check("--check", JOB, env=job["env"])
    assert r.returncode == 0 and "How: ran the checks" in r.stdout and pytest_calls(job) == 2
    # its own report is reused next time
    r = run_check("--check", JOB, env=dict(job["env"], FAKE_PYTEST_RC="1"))
    assert r.returncode == 0 and "reused the check run's report" in r.stdout and pytest_calls(job) == 2


def test_check_reruns_when_tree_changed_after_hook_report(job):
    """The tree moved after the hook's report (a tracked edit, then an
    untracked file's bytes): the report is not reused."""
    change_foo(job)
    r = run_hook(RELATED, stop_payload(job), job["env"])
    assert r.stdout == "" and report(job).startswith("RELATED: GREEN")
    tree1 = re.search(r"^Tree: (.+)$", report(job), re.M).group(1)
    (job["wt"] / "backend" / "src" / "services" / "foo.py").write_text("X = 99\n")
    r = run_check("--check", JOB, env=dict(job["env"], FAKE_PYTEST_RC="1"))
    assert r.returncode == 1 and "How: ran the checks" in r.stdout and pytest_calls(job) == 2
    tree2 = re.search(r"^Tree: (.+)$", report(job), re.M).group(1)
    assert tree1.split()[0] != tree2.split()[0] and tree1.split()[1] == tree2.split()[1]
    # untracked file: same name, new bytes -> rerun
    new = job["wt"] / "backend" / "tests" / "unit" / "test_new.py"
    new.write_text("def test_a():\n    pass\n")
    assert run_check("--check", JOB, env=job["env"]).returncode == 0 and pytest_calls(job) == 3
    assert "reused" in run_check("--check", JOB, env=job["env"]).stdout and pytest_calls(job) == 3
    new.write_text("def test_b():\n    pass\n")
    r = run_check("--check", JOB, env=job["env"])
    assert "How: ran the checks" in r.stdout and pytest_calls(job) == 4
    # a commit with the same content still moves the fingerprint (HEAD is in it)
    git(job["wt"], "add", "-A")
    git(job["wt"], "commit", "-qm", "round")
    r = run_check("--check", JOB, env=job["env"])
    assert "How: ran the checks" in r.stdout and pytest_calls(job) == 5


def test_check_does_not_reuse_environment_dependent_reports(job):
    """A SKIPPED report for a missing venv depends on more than the tree."""
    change_foo(job)
    venv = job["home"] / "venvs"
    shutil.move(str(venv), str(job["root"] / "venvs-away"))
    run_hook(RELATED, stop_payload(job), job["env"])  # asks for the venv
    assert report(job).startswith("RELATED: SKIPPED asked the builder for venv")
    shutil.move(str(job["root"] / "venvs-away"), str(venv))
    r = run_check("--check", JOB, env=dict(job["env"], FAKE_PYTEST_RC="1"))
    assert r.returncode == 1 and "How: ran the checks" in r.stdout


# ---- --check: a hook still running (N2)


@pytest.mark.parametrize("event,rc", [("stop", 0), ("handback", 1)])
def test_hook_joins_running_cli_check(job, event, rc):
    """A late stop or handback must see the CLI's verdict, even a failure."""
    change_foo(job)
    meta = job["folder"] / "job.json"
    meta.write_text(json.dumps(dict(json.loads(meta.read_text()), round=1)))
    pidfile = job["root"] / "pids"
    env = dict(os.environ, **job["env"], FAKE_SLEEP="2", FAKE_PIDFILE=str(pidfile),
               FAKE_PYTEST_RC=str(rc))
    with subprocess.Popen([PY39, "-I", str(RELATED), "--check", JOB], env=env,
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True) as p:
        wait_file(pidfile)
        assert json.loads(marker(job).read_text())["pid"] == p.pid
        payload = stop_payload(job) if event == "stop" else handback_payload(job)
        result = run_hook(RELATED, payload, dict(job["env"], FAKE_PYTEST_RC=str(1 - rc)))
        out, err = p.communicate(timeout=30)
        assert p.returncode == rc, out + err
    assert result.returncode == 0 and pytest_calls(job) == 1
    assert "Mode: check" in report(job) and not marker(job).exists()
    if rc:
        assert json.loads(result.stdout)["hookSpecificOutput"]["permissionDecision"] == "deny"
    else:
        assert result.stdout == ""


def test_cli_rechecks_an_unchanged_tree_in_a_new_round(job):
    change_foo(job)
    meta = job["folder"] / "job.json"
    for rnd in (1, 2):
        meta.write_text(json.dumps(dict(json.loads(meta.read_text()), cache={"round": rnd})))
        assert run_check("--check", JOB, env=job["env"]).returncode == 0
        assert f"Round: {rnd}" in report(job)
    assert pytest_calls(job) == 2


def test_hook_times_out_without_touching_active_report_or_marker(job):
    import fcntl

    change_foo(job)
    fd = os.open(job["folder"], os.O_RDONLY | os.O_DIRECTORY)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        # The owner acquired the lock but has not yet published a marker.
        env = dict(job["env"], FACTORY_RELATED_BUDGET="0.1")
        r = run_hook(RELATED, stop_payload(job), env)
        assert json.loads(r.stdout)["decision"] == "block"
        assert run_check("--check", JOB, env=env).returncode == 3
        assert not marker(job).exists() and not (job["folder"] / "related-tests.md").exists()
        assert pytest_calls(job) == 0
    finally:
        os.close(fd)
    assert run_check("--check", JOB, env=job["env"]).returncode == 0


def test_check_waits_for_running_hook_then_reuses_its_report(job, fake_home):
    """N2: the hand-back reached the orchestrator while the stop hook was
    still running pytest. --check waits for the marker's owner, then reuses
    the report it wrote (RED), without running pytest itself."""
    cmd = hook_command("SubagentStop", "factory-related-tests")["command"]
    change_foo(job)
    pidfile = job["root"] / "pids"
    henv = dict(job["env"], HOME=str(fake_home), FAKE_SLEEP="3", FAKE_PIDFILE=str(pidfile), FAKE_PYTEST_RC="1")
    p = start_wrapped(cmd, stop_payload(job), henv, job["root"])
    c = None
    try:
        wait_file(pidfile)
        assert json.loads(marker(job).read_text())["pid"] == p.pid
        full = dict(os.environ, **job["env"])  # --check alone would be GREEN
        c = subprocess.Popen([PY39, "-I", str(RELATED), "--check", JOB], stdout=subprocess.PIPE,
                             stderr=subprocess.PIPE, text=True, env=full, stdin=subprocess.DEVNULL)
        time.sleep(1.0)
        assert c.poll() is None  # still waiting for the hook
        hout, _ = p.communicate(timeout=30)
        assert json.loads(hout)["decision"] == "block"
        out, err = c.communicate(timeout=30)
        assert c.returncode == 1, out + err
        assert "reused the stop run's report" in out and "waited" in out
        assert pytest_calls(job) == 1
        assert not marker(job).exists()
    finally:
        cleanup(*[int(x) for x in pidfile.read_text().split()] if pidfile.exists() else [])
        for proc in (p, c):
            if proc is not None and proc.poll() is None:
                proc.kill()


def test_check_runs_itself_when_hook_report_is_for_another_tree(job, fake_home):
    """The hook finishes while --check waits, but the builder changed the tree
    after the hook took its fingerprint: --check runs the tests itself."""
    cmd = hook_command("SubagentStop", "factory-related-tests")["command"]
    change_foo(job)
    pidfile = job["root"] / "pids"
    henv = dict(job["env"], HOME=str(fake_home), FAKE_SLEEP="2", FAKE_PIDFILE=str(pidfile))
    p = start_wrapped(cmd, stop_payload(job), henv, job["root"])
    try:
        wait_file(pidfile)
        (job["wt"] / "backend" / "src" / "services" / "foo.py").write_text("X = 7\n")  # after the fingerprint
        r = run_check("--check", JOB, env=dict(job["env"], FAKE_PYTEST_RC="1"))
        p.communicate(timeout=30)
        assert r.returncode == 1 and "How: ran the checks" in r.stdout and "waited" in r.stdout
        assert pytest_calls(job) == 2
    finally:
        cleanup(*[int(x) for x in pidfile.read_text().split()])
        if p.poll() is None:
            p.kill()


def test_check_exit_3_when_run_stays_in_progress(job):
    change_foo(job)
    owner = subprocess.Popen(["/bin/sleep", "30"], start_new_session=True)
    try:
        time.sleep(0.2)
        marker(job).write_text(json.dumps({"pid": owner.pid, "start": time.time(), "mode": "stop"}))
        t0 = time.time()
        r = run_check("--check", JOB, env=dict(job["env"], FACTORY_RELATED_BUDGET="1"))
        assert r.returncode == 3 and "another run is in progress" in r.stderr
        assert time.time() - t0 < 8
        assert not job["log"].exists()
        assert json.loads(marker(job).read_text())["pid"] == owner.pid  # not ours: left alone
    finally:
        owner.kill()
        owner.wait()


def test_check_ignores_dead_and_reused_pid_markers(job):
    change_foo(job)
    dead = subprocess.Popen(["/usr/bin/true"])
    dead.wait()
    marker(job).write_text(json.dumps({"pid": dead.pid, "start": time.time(), "mode": "stop"}))
    r = run_check("--check", JOB, env=dict(job["env"], FACTORY_RELATED_BUDGET="5"))
    assert r.returncode == 0 and "waited" not in r.stdout and not marker(job).exists()
    # a live pid that started well after the marker was written is a reused pid
    other = subprocess.Popen(["/bin/sleep", "30"], start_new_session=True)
    try:
        marker(job).write_text(json.dumps({"pid": other.pid, "start": time.time() - 100, "mode": "stop"}))
        (job["wt"] / "backend" / "src" / "services" / "foo.py").write_text("X = 5\n")
        r = run_check("--check", JOB, env=dict(job["env"], FACTORY_RELATED_BUDGET="5"))
        assert r.returncode == 0 and "waited" not in r.stdout
    finally:
        other.kill()
        other.wait()


@pytest.mark.parametrize("full_backend", [False, True])
def test_check_sigterm_exits_4_and_cleans_up(job, full_backend):
    import signal

    if full_backend:
        (job["wt"] / "backend/requirements.txt").write_text("x==1\n")
    else:
        change_foo(job)
    pidfile = job["root"] / "pids"
    full = dict(os.environ, **job["env"], FAKE_SLEEP="60", FAKE_PIDFILE=str(pidfile))
    c = subprocess.Popen([PY39, "-I", str(RELATED), "--check", JOB], stdout=subprocess.PIPE,
                         stderr=subprocess.PIPE, text=True, env=full, stdin=subprocess.DEVNULL)
    pids = []
    try:
        pids = [int(x) for x in wait_file(pidfile).split()]
        assert json.loads(marker(job).read_text())["mode"] == "check"
        assert ("backend/tests" in calls(job["log"])[0]["argv"]) == full_backend
        c.send_signal(signal.SIGTERM)
        c.communicate(timeout=60)
        assert c.returncode == 4
        assert gone(pids[0]) and gone(pids[1])
        assert not marker(job).exists() and records(job["folder"]) == []
        assert not (job["folder"] / "related-tests.md").exists()
    finally:
        cleanup(*pids)
        if c.poll() is None:
            c.kill()


# ---- PreToolUse on SubagentHandback (F1)


def test_handback_denied_while_red_then_allowed(job):
    """F1: a builder that hands back first never receives the SubagentStop
    block. The hand-back itself is now denied with the failing tests."""
    change_foo(job)
    env = dict(job["env"], FAKE_PYTEST_RC="1")
    r = run_hook(RELATED, handback_payload(job), env)
    assert r.returncode == 0, r.stderr
    hso = json.loads(r.stdout)["hookSpecificOutput"]
    assert hso["hookEventName"] == "PreToolUse" and hso["permissionDecision"] == "deny"
    reason = hso["permissionDecisionReason"]
    assert "FAILED backend/tests/unit/services/test_foo.py::test_bar" in reason
    assert "cannot hand back yet" in reason and "then hand back again" in reason and "block 1 of 3" in reason
    rep = report(job)
    assert rep.splitlines()[0] == "RELATED: RED" and "Mode: handback" in rep
    assert not marker(job).exists()
    # the stop hook shares the budget (same agent id)
    r = run_hook(RELATED, stop_payload(job), env)
    assert "block 2 of 3" in json.loads(r.stdout)["reason"]
    # fixed (a new tree): the hand-back passes silently
    (job["wt"] / "backend" / "src" / "services" / "foo.py").write_text("X = 3\n")
    r = run_hook(RELATED, handback_payload(job), job["env"])
    assert (r.returncode, r.stdout) == (0, "")
    assert report(job).startswith("RELATED: GREEN")


def test_handback_cap_then_allowed(job):
    change_foo(job)
    env = dict(job["env"], FAKE_PYTEST_RC="1")
    outs = [bool(run_hook(RELATED, handback_payload(job), env).stdout) for _ in range(4)]
    assert outs == [True, True, True, False]
    assert "the hand-back was allowed with RED tests" in report(job)
    # the orchestrator's gate still sees it
    assert run_check("--check", JOB, env=job["env"]).returncode == 1


def test_stop_after_passing_handback_keeps_its_report(job):
    """The hand-back check of this tree passed: the SubagentStop that follows
    does not run everything again. A changed tree runs again."""
    change_foo(job)
    assert run_hook(RELATED, handback_payload(job), job["env"]).stdout == ""
    assert pytest_calls(job) == 1
    r = run_hook(RELATED, stop_payload(job), dict(job["env"], FAKE_PYTEST_RC="1"))
    assert (r.returncode, r.stdout) == (0, "") and pytest_calls(job) == 1
    assert "Mode: handback" in report(job) and "report kept" in r.stderr
    (job["wt"] / "backend" / "src" / "services" / "foo.py").write_text("X = 8\n")
    r = run_hook(RELATED, stop_payload(job), dict(job["env"], FAKE_PYTEST_RC="1"))
    assert json.loads(r.stdout)["decision"] == "block" and pytest_calls(job) == 2
    # a stop after a stop never reuses a passing report (unchanged behaviour)
    (job["wt"] / "backend" / "src" / "services" / "foo.py").write_text("X = 9\n")
    r = run_hook(RELATED, stop_payload(job, agent_id="a7"), job["env"])
    assert r.stdout == "" and pytest_calls(job) == 3 and "Mode: stop" in report(job)
    r = run_hook(RELATED, stop_payload(job, agent_id="a7"), dict(job["env"], FAKE_PYTEST_RC="1"))
    assert json.loads(r.stdout)["decision"] == "block" and pytest_calls(job) == 4


def test_handback_finds_nested_transcript_and_ignores_others(job):
    change_foo(job)
    env = dict(job["env"], FAKE_PYTEST_RC="1")
    r = run_hook(RELATED, handback_payload(job, agent_id="w1", nested=True), env)
    assert json.loads(r.stdout)["hookSpecificOutput"]["permissionDecision"] == "deny"
    n = pytest_calls(job)
    for payload in (handback_payload(job, agent_type="Explore"), handback_payload(job, agent_type=None),
                    handback_payload(job, agent_id="a8", transcript_path="/nonexistent/x.jsonl"),
                    dict(handback_payload(job), tool_name="Bash")):
        r = run_hook(RELATED, payload, env)
        assert (r.returncode, r.stdout) == (0, ""), payload
    assert pytest_calls(job) == n
    # a reviewer's hand-back (transcript_path fallback finds a reviewer prompt)
    job["set_prompt"](REVIEWER_PROMPT.format(folder=job["folder"], wt=job["wt"], job=JOB))
    r = run_hook(RELATED, handback_payload(job, agent_id="r1", agent_type=None), env)
    assert r.stdout == "" and pytest_calls(job) == n


def test_settings_handback_hook_runs_only_for_builder(job, fake_home):
    h = hook_command("PreToolUse", "factory-related-tests")
    assert h["matcher"] == "SubagentHandback" and h["timeout"] == 900
    settings = json.loads(SETTINGS.read_text())
    pre = json.dumps(settings["hooks"]["PreToolUse"])
    assert "gh-guard" in pre and "linear-guard" in pre  # existing groups kept
    change_foo(job)
    env = dict(job["env"], HOME=str(fake_home), FAKE_PYTEST_RC="1")
    r = sh(h["command"], handback_payload(job, agent_type="Explore"), env)
    assert (r.returncode, r.stdout) == (0, "") and not job["log"].exists()
    r = sh(h["command"], handback_payload(job, agent_type=None), env)  # main session: no agent_type
    assert (r.returncode, r.stdout) == (0, "") and not job["log"].exists()
    r = sh(h["command"], handback_payload(job), env)
    assert json.loads(r.stdout)["hookSpecificOutput"]["permissionDecision"] == "deny"


# =============================================================== fix round 5 (review of round 4)

CHANGES = Path(__file__).resolve().parents[3] / "changes-hooks.md"


def ulog_lines(j) -> int:
    return len(j["ulog"].read_text().splitlines()) if j["ulog"].exists() else 0


# ---- 1: deletions are changes; a deleted backend module maps to its importers


def test_related_deleted_module_maps_to_its_importers(job):
    """Review 4 P5: with other.py deleted (two tests import it) the report
    said `RELATED: SKIPPED no changes`, nothing ran and --check exited 0."""
    (job["wt"] / "backend" / "src" / "services" / "other.py").unlink()
    env = dict(job["env"], FAKE_PYTEST_RC="1")
    r = run_hook(RELATED, stop_payload(job), env)
    assert json.loads(r.stdout)["decision"] == "block", r.stderr
    importers = {"backend/tests/unit/test_unrelated.py", "backend/tests/unit/test_from_pkg.py"}
    assert set(calls(job["log"])[0]["argv"][12:]) == importers
    lines = report(job).splitlines()
    assert lines[:2] == ["RELATED: RED", "LINT: CLEAN 0 python, 0 frontend file(s)"]  # nothing left to lint
    assert "Changed files: 1 (frontend sources 0; deleted 1)" in report(job)  # REPORT2 N4: deletions count
    assert run_check("--check", JOB, env=env).returncode == 1
    # a committed deletion maps the same way
    git(job["wt"], "commit", "-qam", "drop other")
    bump_build_md(job)
    r = run_check("--check", JOB, env=env)
    assert r.returncode == 1 and "How: ran the checks" in r.stdout
    assert set(calls(job["log"])[-1]["argv"][12:]) == importers


def test_related_preview_index_matches_pending_commit(job):
    """A test that opens every tracked file must see the builder's deletions."""
    wt = job["wt"]
    (wt / "backend/src/services/other.py").unlink()
    (wt / "staged.txt").write_text("first")
    git(wt, "add", "staged.txt")
    (wt / "staged.txt").write_text("second")
    (wt / "new file.txt").write_text("new")
    index = wt / ".git/index"
    before = index.read_bytes()
    write_exe(job["venv_py"], r'''
from pathlib import Path
import subprocess
def git(*args):
    return subprocess.check_output(["git", *args], text=True)
files = git("ls-files", "-z").strip("\0").split("\0")
for name in files:
    Path(name).read_bytes()
assert "backend/src/services/other.py" not in files
assert git("-C", str(Path.cwd()), "ls-files", "-z") == git("ls-files", "-z")
assert git("--no-pager", "ls-files", "-z") == git("ls-files", "-z")
assert git("-c", "core.quotepath=false", "ls-files", "-z") == git("ls-files", "-z")
assert git("--no-pager", "-C", str(Path.cwd()), "ls-files", "-z") == git("ls-files", "-z")
assert git("show", ":staged.txt") == "second"
assert git("show", ":new file.txt") == "new"
import tempfile
with tempfile.TemporaryDirectory() as tmp:
    subprocess.run(["git", "init", "-q"], cwd=tmp, check=True)
    Path(tmp, "unrelated").write_text("separate")
    subprocess.run(["git", "add", "unrelated"], cwd=tmp, check=True)
    assert subprocess.check_output(["git", "ls-files"], cwd=tmp, text=True) == "unrelated\n"
    assert git("-C", tmp, "ls-files") == "unrelated\n"
    assert git("-C", str(Path.cwd()), "-C", tmp, "ls-files") == "unrelated\n"
assert "unrelated" not in git("ls-files").splitlines()
print("3 passed in 0.10s")
''')
    result = run_check("--check", JOB, env=job["env"])
    assert index.read_bytes() == before
    assert result.returncode == 0 and "RELATED: GREEN" in result.stdout, report(job)
    assert git(wt, "show", ":staged.txt") == "first"
    assert git(wt, "ls-files", "new file.txt") == ""


def test_related_preview_failure_never_runs_tests_on_old_index(job):
    wt = job["wt"]
    (wt / "backend/src/services/other.py").unlink()
    # Git cannot stage a nested repository with no commit. The preview
    # must fail, even though the synthetic pytest runner would pass.
    git(wt, "init", "-q", "empty-repository")
    result = run_check("--check", JOB, env=job["env"])
    assert result.returncode == 1 and "did not start" in result.stdout, report(job)
    assert not job["log"].exists()
    assert git(wt, "diff", "--cached", "--name-only") == ""


def test_related_check_staged_does_not_project_unstaged_deletions(job):
    wt = job["wt"]
    (wt / "backend/src/services/other.py").unlink()
    change_foo(job)
    git(wt, "add", "backend/src/services/foo.py")
    write_exe(job["venv_py"], r'''
import os, subprocess
assert "GIT_INDEX_FILE" not in os.environ
assert subprocess.check_output(["git", "ls-files", "backend/src/services/other.py"]).strip()
print("1 passed in 0.10s")
''')
    result = run_check("--check-staged", JOB, env=job["env"], cwd=wt)
    assert result.returncode == 0 and "RELATED: GREEN" in result.stdout, report(job)


def test_related_deleted_unmapped_file_is_not_no_changes(job):
    """`no changes` only when the raw diff and the untracked list are both
    empty; a deletion that maps to no test keeps the old label."""
    (job["wt"] / "docs" / "readme.md").unlink()
    r = run_hook(RELATED, stop_payload(job), job["env"])
    assert (r.returncode, r.stdout) == (0, "")
    rep = report(job)
    assert rep.splitlines()[0] == "RELATED: SKIPPED no changed file maps to a test"
    assert "- docs/readme.md (deleted)" in rep and not job["log"].exists()
    mod = load("frt_r5_del", RELATED)

    class Plain:  # git without process groups or a watchdog tied to pytest
        def run_worktree(self, cmd, root, cwd, timeout, **kwargs):
            r = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, timeout=timeout)
            return r.returncode, r.stdout, r.stderr

    mod.PROCS = Plain()
    assert mod.changed_files(str(job["wt"]), "HEAD") == ([], ["docs/readme.md"])
    git(job["wt"], "checkout", "--", "docs/readme.md")
    assert mod.changed_files(str(job["wt"]), "HEAD") == ([], [])


# ---- 3: a repeat call on an unchanged failing tree reuses the report


def test_repeat_handback_on_unchanged_red_tree_reuses_report(job):
    """Review 4 P13: four hand-backs on one RED tree ran pytest four times,
    and the stop after the cap-allowed hand-back ran it a fifth time."""
    change_foo(job)
    env = dict(job["env"], FAKE_PYTEST_RC="1")
    reasons = []
    for n in (1, 2, 3):
        r = run_hook(RELATED, handback_payload(job), env)
        hso = json.loads(r.stdout)["hookSpecificOutput"]
        assert hso["permissionDecision"] == "deny"
        reason = hso["permissionDecisionReason"]
        assert f"block {n} of 3" in reason and "then hand back again" in reason
        assert "FAILED backend/tests/unit/services/test_foo.py::test_bar" in reason
        assert "--- backend (exit 1), last 40 lines ---" in reason and "line 59" in reason
        assert pytest_calls(job) == 1  # only the first call ran the checks
        reasons.append(reason)
    assert "Nothing changed since the last check" not in reasons[0]
    assert "Nothing changed since the last check" in reasons[1] and "Nothing changed" in reasons[2]
    state = json.loads((job["folder"] / "related-tests.state.json").read_text())
    assert state["rounds"]["1"]["agents"]["a1"]["blocks"] == 3 and state["rounds"]["1"]["total"] == 3
    # the cap: allowed from the report, still without running anything
    r = run_hook(RELATED, handback_payload(job), env)
    assert (r.returncode, r.stdout) == (0, "") and pytest_calls(job) == 1
    rep = report(job)
    assert rep.splitlines()[0] == "RELATED: RED"
    assert "Block cap reached (3 per builder agent in round 1): the hand-back was allowed with RED tests" in rep
    # the stop that follows keeps the cap-allowed hand-back report
    r = run_hook(RELATED, stop_payload(job, stop_hook_active=True), env)
    assert (r.returncode, r.stdout) == (0, "") and pytest_calls(job) == 1
    assert "Mode: handback" in report(job) and report(job).count("Block cap reached") == 1
    # no report delivered (the builder ended after the denials): --check still gates
    r = run_check("--check", JOB, env=job["env"])
    assert r.returncode == 1 and "reused the handback run's report" in r.stdout and pytest_calls(job) == 1
    # build.md rewritten after the report: a new builder's call runs again
    bump_build_md(job)
    r = run_hook(RELATED, handback_payload(job, agent_id="a2"), env)
    assert "Nothing changed" not in json.loads(r.stdout)["hookSpecificOutput"]["permissionDecisionReason"]
    assert pytest_calls(job) == 2


def test_repeat_stop_on_unchanged_lint_findings_reuses_report(job):
    change_foo(job)
    env = dict(job["env"], FAKE_RUFF_RC="1")
    assert json.loads(run_hook(RELATED, stop_payload(job), env).stdout)["decision"] == "block"
    n_uvx, n_py = ulog_lines(job), pytest_calls(job)
    reason = json.loads(run_hook(RELATED, stop_payload(job), env).stdout)["reason"]
    assert "block 2 of 3" in reason and "Lint:" in reason and "F401" in reason
    assert "Nothing changed since the last check" in reason
    assert (ulog_lines(job), pytest_calls(job)) == (n_uvx, n_py)
    # a new tree runs again
    (job["wt"] / "backend" / "src" / "services" / "foo.py").write_text("X = 5\n")
    run_hook(RELATED, stop_payload(job), env)
    assert pytest_calls(job) == n_py + 1


def test_repeat_call_never_reuses_environment_dependent_reports(job):
    """An ask (line 1 SKIPPED) with lint findings is not answered from the
    report: once the venv exists the tests must run."""
    change_foo(job)
    venv = job["home"] / "venvs"
    shutil.move(str(venv), str(job["root"] / "venvs-away"))
    env = dict(job["env"], FAKE_RUFF_RC="1", FAKE_PYTEST_RC="1")
    run_hook(RELATED, stop_payload(job), env)
    assert report(job).splitlines()[:2] == ["RELATED: SKIPPED asked the builder for venv", "LINT: FINDINGS ruff"]
    shutil.move(str(job["root"] / "venvs-away"), str(venv))
    r = run_hook(RELATED, stop_payload(job), env)
    assert json.loads(r.stdout)["decision"] == "block" and pytest_calls(job) == 1
    assert report(job).splitlines()[0] == "RELATED: RED"


def test_repeat_call_after_round_moved_runs_again(job):
    change_foo(job)
    env = dict(job["env"], FAKE_PYTEST_RC="1")
    set_round(job, 1)
    run_hook(RELATED, stop_payload(job), env)
    set_round(job, 2)
    r = run_hook(RELATED, stop_payload(job), env)
    assert "round 2" in json.loads(r.stdout)["reason"] and pytest_calls(job) == 2
    assert "Round: 2" in report(job)


# ---- 4: --check fails closed


def test_check_exit_fails_closed():
    mod = load("frt_r5_exit", RELATED)
    clean = "LINT: CLEAN 1 python, 0 frontend file(s)"
    cases = [
        (("RELATED: GREEN", clean), 0),
        (("RELATED: SKIPPED no changes", "LINT: CLEAN 0 python, 0 frontend file(s)"), 0),
        # round 6: a pin uv could not provide is a lint tool that did not run (exit 1);
        # only a missing uvx / node_modules passes, like line 1's missing venv
        (("RELATED: SKIPPED backend: no job venv", "LINT: SKIPPED black==26.5.1 unavailable"), 0),
        (("RELATED: SKIPPED backend: no job venv", "LINT: SKIPPED uvx not found; python lint skipped"), 0),
        (("RELATED: SKIPPED build.md is STATUS: BLOCKED", "LINT: SKIPPED build.md is STATUS: BLOCKED"), 0),
        (("RELATED: RED", clean), 1),
        (("RELATED: GREEN", "LINT: FINDINGS ruff"), 1),
        (("RELATED: SKIPPED backend: timed out or did not start", clean), 1),
        (("RELATED: SKIPPED frontend: x; scripts: timed out or did not start", clean), 1),
        (("RELATED: SKIPPED git diff failed", "LINT: SKIPPED git diff failed"), 1),
        (("", ""), 2),
        (("RELATED: GREEN", ""), 2),
        (("RELATED: GREEN", "LINT: WHAT"), 2),
        (("RELATED: GREENISH", clean), 2),
        (("RELATED: SKIPPED", clean), 2),
        (("garbled", clean), 2),
        (("RELATED: REDUX", clean), 2),
    ]
    for (first, lint), want in cases:
        assert mod.check_exit(first, lint) == want, (first, lint)


def test_check_summary_uses_checked_lines_not_the_file(tmp_path, capsys):
    """summary() no longer reads the report again: a run that replaced it
    after fresh_report() cannot change the exit code."""
    mod = load("frt_r5_sum", RELATED)
    (tmp_path / "related-tests.md").write_text("RELATED: GREEN\nLINT: CLEAN 0 python, 0 frontend file(s)\n")
    text = "RELATED: RED\nLINT: CLEAN 1 python, 0 frontend file(s)\nFAILED backend/tests/x.py::t - boom\n"
    assert mod.summary(str(tmp_path), JOB, "reused", "RELATED: RED", "LINT: CLEAN 1 python, 0 frontend file(s)",
                       text) == 1
    out = capsys.readouterr().out
    assert out.splitlines()[0] == "RELATED: RED" and "- FAILED backend/tests/x.py::t" in out
    assert mod.summary(str(tmp_path / "missing"), JOB, "x", "RELATED: ???", "LINT: CLEAN 0 python", "") == 2
    assert "treated as a failure (exit 2)" in capsys.readouterr().out


def test_check_timeout_and_git_diff_failure_exit_1(job):
    change_foo(job)
    pidfile = job["root"] / "pids"
    env = dict(job["env"], FAKE_SLEEP="60", FAKE_PIDFILE=str(pidfile), FACTORY_RELATED_BUDGET="3")
    r = run_check("--check", JOB, env=env)
    pids = [int(x) for x in pidfile.read_text().split()] if pidfile.exists() else []
    try:
        assert r.returncode == 1, r.stdout + r.stderr
        assert r.stdout.splitlines()[0] == "RELATED: SKIPPED backend: timed out or did not start"
        assert gone(pids[0]) and gone(pids[1])
    finally:
        cleanup(*pids)
    git(job["wt"], "update-ref", "-d", "refs/remotes/origin/develop")
    data = json.loads((job["folder"] / "job.json").read_text())
    data["base_sha"] = "deadbeef" * 5
    (job["folder"] / "job.json").write_text(json.dumps(data))
    r = run_check("--check", JOB, env=job["env"])
    assert r.returncode == 1 and r.stdout.splitlines()[0] == "RELATED: SKIPPED git diff failed"
    assert not marker(job).exists()


# ---- 2 and 5: the proposed text (staging copy only; the installed tests have no change log)


@pytest.mark.skipif(not CHANGES.exists(), reason="change log not next to the staging copy")
def test_round5_proposed_text():
    text = CHANGES.read_text()
    assert "## Fix round 5" in text
    r5 = " ".join(text.split("## Fix round 5", 1)[1].split())  # phrases may wrap
    # 2: the documented limits, and what to do when no report was delivered
    assert "Provided only in auto mode" in r5 and "up to three times" in r5
    assert "no report was delivered" in r5 and "still read `<folder>/build.md`" in r5
    # 1: the corrected meaning of `no changes`
    assert "means an empty diff (a full revert)" not in r5
    assert "the raw `git diff --name-only <base>` output and the untracked list are both empty" in r5
    # 5: step 4 covers exits 2 and 4; the builder sentence, verbatim
    assert "exit 2 or 4: as in step 3" in r5
    assert ("The same check runs when you call SubagentHandback; a refused hand-back means fix the "
            "listed failures first, then hand back again.") in r5


# =============================================================== fix round 6 (review of round 5)


class ScriptedGit:
    """PROCS stand-in: answers each git subcommand from a table; (rc, stdout)."""

    def __init__(self, answers: dict):
        self.answers = answers
        self.calls = []

    def run_worktree(self, cmd, root, cwd, timeout, **kwargs):
        sub = cmd[5]  # git -c core.quotepath=off -c core.fsmonitor=false <sub> ...
        self.calls.append(sub)
        rc, out = self.answers[sub]
        return rc, out, ("fatal: boom" if rc not in (0, 1) else "")


class PlainProcs:
    """PROCS stand-in: real commands, no process groups or watchdog."""

    def run_worktree(self, cmd, root, cwd, timeout, **kwargs):
        r = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, timeout=timeout)
        return r.returncode, r.stdout, r.stderr


# ---- 1: --check fails closed on git trouble


@pytest.mark.parametrize("rc,stderr,blocked", [
    (71, "sandbox-exec: sandbox_apply: Operation not permitted\n", True),
    (71, "fatal: something else\n", False),
    (128, "sandbox-exec: sandbox_apply: Operation not permitted", False),
])
def test_check_distinguishes_host_sandbox_from_git_failure(rc, stderr, blocked, capsys):
    mod = load("frt_host_sandbox", RELATED)

    class FailedProbe:
        def run_worktree(self, *args, **kwargs):
            assert kwargs["git_only"]
            return rc, "", stderr

    mod.PROCS = FailedProbe()
    base, reason = mod.base_commit("/nowhere", {"base_sha": "a" * 40})
    assert base is None
    first, lint = "RELATED: SKIPPED " + reason, "LINT: SKIPPED " + reason
    assert mod.summary("/job", JOB, "ran the checks", first, lint, "") == 1
    out = capsys.readouterr().out
    assert ("Host blocked" in out) == blocked
    assert ("How: ran the checks" in out) != blocked
    assert "fatal: something else" not in out
    assert mod.check_exit(first, lint, staged=True) == 1


def test_check_unwritable_marker_stops_before_git(job, monkeypatch, capsys):
    mod = load("frt_marker_denied", RELATED)
    monkeypatch.setenv("FACTORY_HOME", str(job["home"]))
    lib, _ = mod.load_lib()
    monkeypatch.setattr(lib.Procs, "install_signal_handlers", lambda self: None)
    monkeypatch.setattr(mod, "load_lib", lambda: (lib, None))
    original = mod.write_atomic

    def deny_marker(path, text):
        if path.endswith(mod.RUNNING):
            raise PermissionError("read-only job directory")
        original(path, text)

    monkeypatch.setattr(mod, "write_atomic", deny_marker)
    monkeypatch.setattr(mod, "tree_fingerprint", lambda *a: pytest.fail("started Git without a marker"))
    assert mod.check_main(JOB) == 2
    assert "Host blocked" in capsys.readouterr().err
    assert not marker(job).exists()


def test_base_commit_tells_git_failure_from_no_merge_base():
    """Review 5 T2: with git failing and no base_sha, base_commit() returned
    None, the report said `no merge-base` and --check exited 0."""
    mod = load("frt_r6_base", RELATED)
    sha, other = "a" * 40, "b" * 40
    mb = "git merge-base origin/develop HEAD"
    mh = "git rev-parse -q --verify MERGE_HEAD^{commit}"
    cases = [
        # (MERGE_HEAD probe, merge-base, job.json) -> result
        ((1, ""), (1, ""), {}, (None, mod.NO_MERGE_BASE)),
        ((1, ""), (128, ""), {}, (None, f"git failed: {mb} (exit 128)")),
        ((1, ""), (None, ""), {}, (None, f"git failed: {mb} (did not run)")),
        ((128, ""), None, {"base_sha": sha}, (None, f"git failed: {mh} (exit 128)")),
        ((None, ""), None, {}, (None, f"git failed: {mh} (did not run)")),
        ((1, ""), (128, ""), {"cache": {"base_sha": sha}}, (sha, f"job.json base_sha; git failed: {mb} (exit 128)")),
        ((1, ""), (1, ""), {"cache": {"base_sha": sha}}, (sha, "job.json base_sha")),
        ((1, ""), (0, other + "\n"), {}, (other, "merge-base(origin/develop, HEAD)")),
        # a found MERGE_HEAD is checked against the base first: test_goo864_merge_head_rule
    ]
    for probe, base, job, want in cases:
        answers = {"rev-parse": probe}
        if base is not None:
            answers["merge-base"] = base
        mod.PROCS = ScriptedGit(answers)
        assert mod.base_commit("/nowhere", job) == want, (probe, base, job)
        if base is None:
            assert mod.PROCS.calls == ["rev-parse"]  # a failed MERGE_HEAD probe stops there
    clean = "LINT: CLEAN 1 python, 0 frontend file(s)"
    for why in (f"git failed: {mb} (exit 128)", f"git failed: {mh} (did not run)", mod.NO_MERGE_BASE):
        assert mod.check_exit(f"RELATED: SKIPPED {why}", f"LINT: SKIPPED {why}") == 1, why
        assert mod.check_exit(f"RELATED: SKIPPED {why}", clean) == 1, why


def test_check_git_failure_and_no_merge_base_exit_1(job):
    change_foo(job)
    # origin/develop missing: merge-base exits 128, no base_sha in job.json
    git(job["wt"], "update-ref", "-d", "refs/remotes/origin/develop")
    r = run_check("--check", JOB, env=job["env"])
    assert r.returncode == 1, r.stdout + r.stderr
    assert r.stdout.splitlines()[:2] == [
        "RELATED: SKIPPED git failed: git merge-base origin/develop HEAD (exit 128)",
        "LINT: SKIPPED git failed: git merge-base origin/develop HEAD (exit 128)"]
    # unrelated history: merge-base answers "none" (exit 1)
    empty_tree = git(job["wt"], "hash-object", "-t", "tree", "-w", "/dev/null")
    orphan = git(job["wt"], "commit-tree", empty_tree, "-m", "orphan")
    git(job["wt"], "update-ref", "refs/remotes/origin/develop", orphan)
    r = run_check("--check", JOB, env=job["env"])
    assert r.returncode == 1, r.stdout + r.stderr
    assert r.stdout.splitlines()[0] == \
        "RELATED: SKIPPED no merge-base with origin/develop and no base_sha in job.json"
    # git not on PATH at all
    nogit = job["root"] / "empty-path"
    nogit.mkdir()
    r = run_check("--check", JOB, env=dict(job["env"], PATH=str(nogit)))
    assert r.returncode == 1, r.stdout + r.stderr
    assert r.stdout.splitlines()[0] == \
        "RELATED: SKIPPED git failed: git rev-parse -q --verify MERGE_HEAD^{commit} (did not run)"
    assert pytest_calls(job) == 0 and not marker(job).exists()


# ---- 2: a deleted frontend source runs the tests that import it


FRONT_FILES = {
    "frontend/src/lib/util.ts": "export const u = 1\n",
    "frontend/src/lib/util.test.ts": "import { u } from './util.js'\n",
    "frontend/src/components/card/index.tsx": "export default function Card() { return null }\n",
    "frontend/app/page.spec.tsx": "import Card from '@/components/card'\n",
    "frontend/src/components/other.test.tsx": 'vi.mock("../lib/util")\nimport C from "@/components/card/index"\n',
    "frontend/src/utility.ts": "export const x = 1\n",
    "frontend/src/unrelated.test.ts": "import { x } from './utility'\n",
    "frontend/src/lonely.ts": "export const l = 1\n",
}


def front_job(j):
    for rel, body in FRONT_FILES.items():
        p = j["wt"] / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(body)
    git(j["wt"], "add", "-A")
    git(j["wt"], "commit", "-qm", "frontend files")
    git(j["wt"], "update-ref", "refs/remotes/origin/develop", "HEAD")
    write_exe(j["wt"] / "frontend" / "node_modules" / ".bin" / "vitest", FAKE_VITEST)


def test_related_deleted_frontend_source_runs_its_importing_tests(job):
    """Review 5 T4: a deleted frontend module that a test imports gave
    `RELATED: SKIPPED no changed file maps to a test`, vitest never ran and
    --check exited 0."""
    front_job(job)
    (job["wt"] / "frontend" / "src" / "lib" / "util.ts").unlink()
    r = run_check("--check", JOB, env=dict(job["env"], FAKE_VITEST_RC="1"))
    assert r.returncode == 1, r.stdout + r.stderr
    assert r.stdout.splitlines()[0] == "RELATED: RED" and "- FAIL src/a.test.ts > adds" in r.stdout
    (call,) = calls(job["vlog"])
    # GOO-864 6: mapped test files, so no --passWithNoTests
    assert call["argv"][0] == "run" and "--passWithNoTests" not in call["argv"]
    # './util.js' (an extension) and '../lib/util' (vi.mock); './utility' is not 'util'
    assert set(call["argv"][1:]) == {"src/lib/util.test.ts", "src/components/other.test.tsx"}
    assert call["cwd"] == str(job["wt"] / "frontend") and call["ci"] == "1"
    rep = report(job)
    assert "## frontend-deleted" in rep and "<worktree>/frontend/node_modules/.bin/vitest run <worktree>/frontend/src/" in rep
    assert "Changed files: 1 (frontend sources 0; deleted 1)" in rep and pytest_calls(job) == 0
    # the hook blocks on it too, and the deny reason carries the tail
    out = json.loads(run_hook(RELATED, stop_payload(job), dict(job["env"], FAKE_VITEST_RC="1")).stdout)
    assert out["decision"] == "block" and "--- frontend-deleted (exit 1)" in out["reason"]
    # green once the tests pass
    bump_build_md(job)
    r = run_check("--check", JOB, env=job["env"])
    assert r.returncode == 0 and r.stdout.splitlines()[0] == "RELATED: GREEN", r.stdout
    # an index file: '@/components/card' and '@/components/card/index'
    git(job["wt"], "checkout", "--", "frontend/src/lib/util.ts")
    (job["wt"] / "frontend" / "src" / "components" / "card" / "index.tsx").unlink()
    bump_build_md(job)
    r = run_check("--check", JOB, env=job["env"])
    assert r.returncode == 0, r.stdout + r.stderr
    assert set(calls(job["vlog"])[-1]["argv"][1:]) == {"app/page.spec.tsx", "src/components/other.test.tsx"}


def test_related_deleted_frontend_source_without_importers_says_so(job):
    front_job(job)
    (job["wt"] / "frontend" / "src" / "lonely.ts").unlink()
    r = run_check("--check", JOB, env=job["env"])
    assert r.returncode == 0, r.stdout + r.stderr
    assert r.stdout.splitlines()[:2] == ["RELATED: SKIPPED deleted frontend source(s) not mapped: frontend/src/lonely.ts",
                                         "LINT: CLEAN 0 python, 0 frontend file(s)"]
    assert not job["vlog"].exists()
    assert "- frontend/src/lonely.ts (deleted)" in report(job)
    # a deleted test file is not a source: nothing maps, the old label stays
    git(job["wt"], "checkout", "--", "frontend/src/lonely.ts")
    (job["wt"] / "frontend" / "src" / "unrelated.test.ts").unlink()
    bump_build_md(job)
    r = run_check("--check", JOB, env=job["env"])
    assert r.returncode == 0 and r.stdout.splitlines()[0] == "RELATED: SKIPPED no changed file maps to a test"
    # mapped and unmapped together: the mapped tests run, line 1 names the rest
    git(job["wt"], "checkout", "--", "frontend/src/unrelated.test.ts")
    for rel in ("frontend/src/lonely.ts", "frontend/src/utility.ts"):
        (job["wt"] / rel).unlink()
    bump_build_md(job)
    r = run_check("--check", JOB, env=job["env"])
    assert r.returncode == 0, r.stdout + r.stderr
    assert r.stdout.splitlines()[0] == "RELATED: SKIPPED deleted frontend source(s) not mapped: frontend/src/lonely.ts"
    assert calls(job["vlog"])[-1]["argv"][1:] == ["src/unrelated.test.ts"]


def test_import_stem_and_specifiers():
    mod = load("frt_r6_stem", RELATED)
    for path, stem in (("frontend/src/lib/util.ts", "util"), ("./util.js", "util"), ("@/lib/util", "util"),
                       ("frontend/src/components/card/index.tsx", "card"), ("@/components/card/index", "card"),
                       ("frontend/src/x.d.ts", "x.d"), ("react", "react"), ("", "")):
        assert mod.import_stem(path) == stem, path
    body = ("import a from './a'\nimport './b.css'\nexport * from \"../c\"\nconst d = await import('./d')\n"
            "require( './e' )\nvi.mock('@/f', () => ({}))\nvi.importActual('./g')\n")
    assert [m.group(2) for m in mod.IMPORT_SPEC_RE.finditer(body)] == \
        ["./a", "./b.css", "../c", "./d", "./e", "@/f", "./g"]


# ---- 3: the tree fingerprint never opens a device or a FIFO


def test_tree_fingerprint_lstats_untracked_names(job):
    """Review 5 T9/T8: an untracked `zero.bin -> /dev/zero` made --check read
    forever; a symlink to a file outside the worktree hashed that file."""
    import threading

    wt = job["wt"]
    mod = load("frt_r6_fp", RELATED)
    mod.PROCS = PlainProcs()
    outside = job["root"] / "outside.txt"
    outside.write_text("one\n")
    os.symlink(str(outside), str(wt / "data.link"))
    (wt / "new.txt").write_text("a\n")
    fp1 = mod.tree_fingerprint(str(wt))
    outside.write_text("two\n")  # the link's target text is unchanged
    assert mod.tree_fingerprint(str(wt)) == fp1
    os.unlink(str(wt / "data.link"))
    os.symlink(str(outside) + ".x", str(wt / "data.link"))  # a new target text
    fp2 = mod.tree_fingerprint(str(wt))
    assert fp2 != fp1
    (wt / "new.txt").write_text("b\n")  # a regular file's bytes still count
    assert mod.tree_fingerprint(str(wt)) != fp2
    # devices and FIFOs, directly and through links
    os.mkfifo(str(wt / "pipe.fifo"))
    os.symlink("pipe.fifo", str(wt / "pipe.link"))
    os.symlink("/dev/zero", str(wt / "zero.bin"))
    assert "zero.bin" in git(wt, "ls-files", "--others", "--exclude-standard")
    got = []
    t = threading.Thread(target=lambda: got.append(mod.tree_fingerprint(str(wt))), daemon=True)
    t.start()
    t.join(20)
    assert got and re.fullmatch(r"diff=[0-9a-f]{24} untracked=[0-9a-f]{24}", got[0]), "tree_fingerprint hung"


def test_check_with_device_and_fifo_links_finishes(job):
    wt = job["wt"]
    change_foo(job)
    os.mkfifo(str(job["root"] / "fifo"))
    os.symlink("/dev/zero", str(wt / "zero.bin"))
    os.symlink(str(job["root"] / "fifo"), str(wt / "pipe.link"))
    # a FIFO behind a test file name: the importer scan must not open it either
    os.symlink(str(job["root"] / "fifo"), str(wt / "backend" / "tests" / "unit" / "test_pipe.py"))
    t0 = time.monotonic()
    r = run_check("--check", JOB, env=job["env"], timeout=60)
    assert r.returncode == 0, r.stdout + r.stderr
    assert r.stdout.splitlines()[0] == "RELATED: GREEN" and time.monotonic() - t0 < 30
    assert re.search(r"^Tree: diff=[0-9a-f]{24} untracked=[0-9a-f]{24}$", report(job), re.M)
    # GOO-1111: zero.bin and pipe.link map to no test, so the unit lane runs,
    # and it holds foo's tests
    assert calls(job["log"])[0]["argv"][12:] == ["backend/tests"]
    assert "no test maps to zero.bin, pipe.link: ran the unit lane" in report(job) \
        or "no test maps to pipe.link, zero.bin: ran the unit lane" in report(job)


# ---- 4: a shared library older than the script is refused, not half-used


def old_bin(j) -> Path:
    """factory-related-tests next to a round-3 factory-edit-check (Procs
    without on_cancel / exit_code), the live state the review found."""
    d = j["root"] / "oldbin"
    d.mkdir()
    shutil.copy(RELATED, d / "factory-related-tests")
    text = EDIT.read_text()
    old = "".join(ln for ln in text.splitlines(keepends=True)
                  if "self.on_cancel = []" not in ln and "self.exit_code = 0" not in ln)
    assert old != text
    (d / "factory-edit-check").write_text(old)
    return d


def test_old_shared_library_is_refused_with_a_clear_note(job):
    """Review 5 (install notes): the staged script next to the live round-3
    factory-edit-check failed with AttributeError and checked nothing."""
    d = old_bin(job)
    change_foo(job)
    env = dict(job["env"], FAKE_PYTEST_RC="1")
    want = ("factory-edit-check is older than this script (it has no Procs.on_cancel, Procs.exit_code): "
            "install factory-edit-check and factory-related-tests together")
    r = run_hook(d / "factory-related-tests", stop_payload(job), env)
    assert (r.returncode, r.stdout) == (0, ""), r.stderr
    assert want in r.stderr and "AttributeError" not in r.stderr and "nothing checked" in r.stderr
    assert pytest_calls(job) == 0 and not (job["folder"] / "related-tests.md").exists()
    r = subprocess.run([PY39, "-I", str(d / "factory-related-tests"), "--check", JOB], capture_output=True,
                       text=True, env=dict(os.environ, **env), timeout=60, stdin=subprocess.DEVNULL)
    assert r.returncode == 2 and want in r.stderr and r.stdout == "", r.stderr
    assert pytest_calls(job) == 0 and not marker(job).exists()
    # a missing library is named as missing
    (d / "factory-edit-check").unlink()
    r = subprocess.run([PY39, "-I", str(d / "factory-related-tests"), "--check", JOB], capture_output=True,
                       text=True, env=dict(os.environ, **env), timeout=60, stdin=subprocess.DEVNULL)
    assert r.returncode == 2 and "is missing next to this script" in r.stderr
    # the staged pair fits
    lib, why = load("frt_r6_lib", RELATED).load_lib()
    assert lib is not None and why is None


def test_shared_library_is_never_loaded_from_a_planted_bytecode_cache(tmp_path):
    """GOO-911: an unchecked-hash .pyc at factory-edit-check's cache path
    would run in place of the source, which still matches the lock."""
    import py_compile
    d = tmp_path / "bin"
    d.mkdir()
    shutil.copy(RELATED, d / "factory-related-tests")
    shutil.copy(EDIT, d / "factory-edit-check")
    stub = tmp_path / "stub.py"
    stub.write_text(EDIT.read_text() + "\nPLANTED = True\n")
    py_compile.compile(str(stub), cfile=importlib.util.cache_from_source(str(d / "factory-edit-check")),
                       doraise=True, invalidation_mode=py_compile.PycInvalidationMode.UNCHECKED_HASH)
    lib, why = load("frt_pyc", d / "factory-related-tests").load_lib()
    assert lib is not None and why is None
    assert not hasattr(lib, "PLANTED") and lib.__file__ == str(d / "factory-edit-check")


# ---- 5: a lint tool that failed does not pass --check


def test_check_exit_lint_tool_failures():
    """Review 5 T3: check_exit('RELATED: GREEN', 'LINT: SKIPPED ruff timed
    out after 60s') returned 0."""
    mod = load("frt_r6_lint", RELATED)
    nm = "node_modules not found in frontend/ or the worktree root; eslint skipped"
    cases = [
        ("LINT: SKIPPED uvx timed out after 60s", 1),
        ("LINT: SKIPPED eslint did not run", 1),
        ("LINT: SKIPPED ruff did not run", 1),
        ("LINT: SKIPPED cannot start /x/uvx: [Errno 2] No such file or directory", 1),
        ("LINT: SKIPPED ruff exited 2: bad config", 1),
        ("LINT: SKIPPED eslint printed no JSON report", 1),
        ("LINT: SKIPPED ruff: no time left in the hook deadline", 1),
        ("LINT: SKIPPED black==26.5.1 not in the uv cache and no time left to download it", 1),
        ("LINT: SKIPPED black==26.5.1 unavailable (error: no solution found)", 0),
        ("LINT: SKIPPED uvx not found; python lint skipped; eslint timed out after 60s", 1),
        ("LINT: SKIPPED ", 1),
        ("LINT: SKIPPED uvx not found; python lint skipped", 0),
        (f"LINT: SKIPPED {nm}", 0),
        (f"LINT: SKIPPED uvx not found; python lint skipped; {nm}", 0),
        ("LINT: CLEAN 1 python, 0 frontend file(s)", 0),
    ]
    for lint, want in cases:
        for first in ("RELATED: GREEN", "RELATED: SKIPPED backend: no job venv"):
            assert mod.check_exit(first, lint) == want, (first, lint)


def test_lint_env_notes_match_the_library(root, monkeypatch):
    """The two notes that still pass are the ones factory-edit-check writes."""
    mod = load("frt_r6_notes", RELATED)
    lib = load("fec_r6_notes", EDIT)
    monkeypatch.setenv("FACTORY_UVX", str(root / "no-uvx"))
    assert lib.check_python(None, str(root), ["x.py"], time.monotonic() + 5) == ([], [mod.LINT_ENV_NOTES[0]])
    assert lib.check_frontend(None, str(root), ["frontend/src/a.ts"], time.monotonic() + 5) == \
        ([], [mod.LINT_ENV_NOTES[1]])


def test_check_lint_tool_failure_exit_1_and_missing_uvx_exit_0(job):
    change_foo(job)
    r = run_check("--check", JOB, env=dict(job["env"], FAKE_UNAVAILABLE="black"))
    assert r.returncode == 0, r.stdout + r.stderr  # a pin uv cannot provide is machine state (round 7)
    assert r.stdout.splitlines()[0] == "RELATED: GREEN"
    assert r.stdout.splitlines()[1].startswith("LINT: SKIPPED black==26.5.1 unavailable")
    # every lint tool hangs: the budget kills them, and the gate fails
    pidfile = job["root"] / "upid"
    r = run_check("--check", JOB, env=dict(job["env"], FAKE_UVX_SLEEP="30", FAKE_PIDFILE=str(pidfile),
                                           FACTORY_RELATED_BUDGET="3"))
    pid = int(pidfile.read_text()) if pidfile.exists() else 0
    try:
        assert r.returncode == 1, r.stdout + r.stderr
        assert r.stdout.splitlines()[0] == "RELATED: GREEN" and "timed out" in r.stdout.splitlines()[1]
        assert pid and gone(pid)
    finally:
        if pid > 0:  # never kill(0): that is our own process group
            cleanup(pid)
    # no uvx at all: nothing to lint with, like a missing venv: still exit 0
    r = run_check("--check", JOB, env=dict(job["env"], FACTORY_UVX=str(job["root"] / "no-uvx")))
    assert r.returncode == 0, r.stdout + r.stderr
    assert r.stdout.splitlines()[:2] == ["RELATED: GREEN", "LINT: SKIPPED uvx not found; python lint skipped"]


def test_check_runs_mypy_on_added_files_only_tests_included(job):
    """CI's changed-file gate type-checks ADDED .py files one at a time
    (evals/ excluded); a builder that ran only ruff/black/isort handed CI a
    red mypy (GOO-815)."""
    change_foo(job)  # modified: ruff/black/isort, never mypy
    for rel in ("backend/src/services/fresh.py", "backend/tests/unit/test_fresh.py", "evals/e/run.py"):
        (job["wt"] / rel).parent.mkdir(parents=True, exist_ok=True)
        (job["wt"] / rel).write_text("def f() -> int:\n    pass\n")
    r = run_check("--check", JOB, env=dict(job["env"], FAKE_MYPY_RC="1"))
    assert r.returncode == 1, r.stdout + r.stderr
    assert r.stdout.splitlines()[:2] == ["RELATED: GREEN", "LINT: FINDINGS mypy"]
    runs = [c for c in calls(job["ulog"]) if "mypy" in c and "--follow-imports=silent" in c]
    assert sorted(c[-1] for c in runs) == ["backend/src/services/fresh.py", "backend/tests/unit/test_fresh.py"]
    assert all("--with" in c and "types-redis==4.6.0.20241004" in c and "--cache-dir=/dev/null" in c for c in runs)
    text = report(job)
    assert "mypy backend/tests/unit/test_fresh.py (1 error(s)" in text and "Missing return statement" in text
    # green mypy: the lint is clean again (a new tree: the same one reuses its report)
    (job["wt"] / "backend" / "src" / "services" / "foo.py").write_text("X = 3\n")
    r = run_check("--check", JOB, env=job["env"])
    assert r.returncode == 0 and r.stdout.splitlines()[1].startswith("LINT: CLEAN"), r.stdout


def test_check_runs_bandit_and_spares_baselined_issues(job):
    change_foo(job)
    old = {"filename": "backend/src/services/foo.py", "test_id": "B108", "issue_text": "tmp dir",
           "issue_severity": "MEDIUM", "issue_confidence": "MEDIUM", "line_number": 9}
    (job["wt"] / "backend" / ".bandit-baseline.json").write_text(json.dumps({"results": [old]}))
    found = [dict(old, filename="./backend/src/services/foo.py", line_number=12),
             {"filename": "./backend/src/services/foo.py", "test_id": "B602", "issue_text": "shell=True",
              "issue_severity": "HIGH", "issue_confidence": "HIGH", "line_number": 3}]
    r = run_check("--check", JOB, env=dict(job["env"], FAKE_BANDIT_RESULTS=json.dumps(found)))
    assert r.returncode == 1 and r.stdout.splitlines()[:2] == ["RELATED: GREEN", "LINT: FINDINGS bandit"], r.stdout
    text = report(job)
    assert "bandit (1 new issue(s)" in text and "B602 [HIGH] shell=True" in text and "B108" not in text
    runs = [c for c in calls(job["ulog"]) if "bandit" in c and "-ll" in c]
    assert runs and runs[-1][-1] == "backend/src/services/foo.py"
    # only the baselined issue: clean (a moved line is still the same issue)
    (job["wt"] / "backend" / "src" / "services" / "foo.py").write_text("X = 3\n")
    r = run_check("--check", JOB, env=dict(job["env"], FAKE_BANDIT_RESULTS=json.dumps(found[:1])))
    assert r.returncode == 0 and r.stdout.splitlines()[1].startswith("LINT: CLEAN"), r.stdout


# ---- 4: the install notes (staging copy only)


@pytest.mark.skipif(not CHANGES.exists(), reason="change log not next to the staging copy")
def test_round6_install_notes():
    text = CHANGES.read_text()
    head = "\n## Install (live state = round 3)\n"  # the heading, not a mention of it
    assert "\n## Fix round 6\n" in text and head in text
    inst = text.split(head, 1)[1]
    flat = " ".join(inst.split())
    for f in ("factory-edit-check", "factory-related-tests", "test_hooks.py"):
        assert f"stage-l12/factory/bin/{f}" in inst or f"stage-l12/factory/tests/{f}" in inst, f
    assert "chmod 755" in inst and "together" in flat
    assert '"Bash(~/.claude/factory/bin/factory-related-tests:*)"' in inst
    settings = json.loads(SETTINGS.read_text())
    (group,) = [g for g in settings["hooks"]["PreToolUse"] if g.get("matcher") == "SubagentHandback"]
    assert json.dumps(group, indent=2) in inst  # the exact staged JSON
    assert "Final text to apply (round 6)" in flat
    r6 = text.split("\n## Fix round 6\n", 1)[1].split(head, 1)[0]
    assert "### Final text to apply (round 6)" in r6
    for marker_text in ("**A.", "**B.", "**C.", "**D."):
        assert marker_text in r6, marker_text


def test_unavailable_pin_passes_but_other_lint_failures_do_not():
    """Owner-side change after round 6: a pin uv cannot provide offline is the
    machine's state (exit 0, note carried into the PR); a hang still fails."""
    mod = load("related_tests_r7", RELATED)
    assert mod.check_exit("RELATED: GREEN", "LINT: SKIPPED black==26.5.1 unavailable (error: no solution found)") == 0
    assert mod.check_exit("RELATED: GREEN", "LINT: SKIPPED ruff==0.15.15 unavailable; isort==5.13.2 unavailable (x (y))") == 0
    assert mod.check_exit("RELATED: GREEN", "LINT: SKIPPED black==26.5.1 unavailable; ruff timed out after 60s") == 1
    assert mod.check_exit("RELATED: GREEN", "LINT: SKIPPED ruff timed out after 60s") == 1


# =============================================================== round 8: builder test reruns

CHECK_LINE = f"~/.claude/factory/bin/factory-related-tests --check {JOB}"


def no_chain(text: str) -> None:
    """A rerun a builder copies must be one standalone command (REPORT2 N1:
    the auto mode classifier refused `cd ... && pytest ...; git status`)."""
    assert "cd " not in text and " && " not in text and "rerun the command(s) in" not in text


def test_deny_reason_gives_check_and_standalone_backend_rerun(job):
    change_foo(job)
    env = dict(job["env"], FAKE_PYTEST_RC="1")
    wt, py = str(job["wt"]), str(job["venv_py"])
    want = (f"{py} -P -m pytest -c {wt}/backend/pytest.ini --rootdir={wt}/backend "
            "-m 'unit or not (integration or e2e or slow)' -q -x -p no:cacheprovider --color=no "
            f"{wt}/backend/tests/unit/services/test_foo.py")
    r1 = json.loads(run_hook(RELATED, handback_payload(job), env).stdout)["hookSpecificOutput"]["permissionDecisionReason"]
    # the repeat call on the unchanged tree answers from the report, with the paths put back
    r2 = json.loads(run_hook(RELATED, handback_payload(job), env).stdout)["hookSpecificOutput"]["permissionDecisionReason"]
    assert "Nothing changed since the last check" in r2
    for reason in (r1, r2):
        no_chain(reason)
        assert f"\n  {CHECK_LINE}   (the whole check" in reason
        assert "one Bash call each, with nothing chained (no cd, no &&, no ;, no |)" in reason
        assert "or only the failing tests:\n  " + want in reason
        assert "then hand back again" in reason
    rep = report(job)
    assert want.replace(py, "<venv>/bin/python").replace(wt, "<worktree>") in rep
    assert wt not in rep and str(job["home"]) not in rep


def test_shown_backend_command_runs_from_another_directory(job):
    """The printed form is runnable as is: same interpreter and options, and
    absolute paths, so no `cd` is needed (the live run of this form against a
    real worktree is in the round-8 change log)."""
    import shlex

    change_foo(job)
    reason = json.loads(run_hook(RELATED, stop_payload(job), dict(job["env"], FAKE_PYTEST_RC="1")).stdout)["reason"]
    line = next(ln for ln in reason.splitlines() if ln.startswith(f"  {job['venv_py']} "))
    hook_call = calls(job["log"])[-1]
    elsewhere = job["root"] / "elsewhere"
    elsewhere.mkdir()
    full = dict(os.environ, **job["env"])
    subprocess.run(shlex.split(line), cwd=elsewhere, env=full, capture_output=True, timeout=30)
    rerun = calls(job["log"])[-1]
    assert rerun["cwd"] == str(elsewhere)
    wt = str(job["wt"])
    assert rerun["argv"][:6] == ["-P", "-m", "pytest", "-c", f"{wt}/backend/pytest.ini", f"--rootdir={wt}/backend"]
    assert rerun["argv"][6:13] == hook_call["argv"][5:12]  # -m <mark> -q -x -p no:cacheprovider --color=no
    assert rerun["argv"][13:] == [f"{wt}/{t}" for t in hook_call["argv"][12:]]


def test_deny_reason_frontend_rerun_is_standalone_vitest(job):
    write_exe(job["wt"] / "node_modules" / ".bin" / "vitest", FAKE_VITEST)
    (job["wt"] / "frontend" / "src" / "a.ts").write_text("export const a = 2\n")
    out = json.loads(run_hook(RELATED, stop_payload(job), dict(job["env"], FAKE_VITEST_RC="1")).stdout)
    wt = str(job["wt"])
    no_chain(out["reason"])
    assert (f"  {wt}/node_modules/.bin/vitest related {wt}/frontend/src/a.ts --run --passWithNoTests "
            f"--root {wt}/frontend") in out["reason"]
    assert CHECK_LINE in out["reason"]
    (call,) = calls(job["vlog"])  # the hook itself still runs from frontend/ with relative paths
    assert call["argv"] == ["related", "src/a.ts", "--run", "--passWithNoTests"]
    assert call["cwd"] == str(job["wt"] / "frontend")


def test_scripts_side_has_no_standalone_rerun(job):
    """tests/unit/scripts read paths relative to the worktree root
    (Path("scripts/nous")); from the main checkout they would read its files.
    The reason names only --check for them; the report says where they ran."""
    (job["wt"] / "scripts" / "ci").mkdir(parents=True)
    (job["wt"] / "scripts" / "ci" / "check.py").write_text("A = 1\n")
    out = json.loads(run_hook(RELATED, stop_payload(job), dict(job["env"], FAKE_PYTEST_RC="1")).stdout)
    no_chain(out["reason"])
    assert CHECK_LINE in out["reason"] and "or only the failing tests" not in out["reason"]
    assert "tests/unit/scripts/" not in out["reason"].split("--- scripts", 1)[0]
    rep = report(job)
    assert "(in <worktree>) <venv>/bin/python -m pytest tests/unit/scripts/ --confcutdir=tests/unit/scripts" in rep
    assert calls(job["log"])[-1]["cwd"] == str(job["wt"])


def test_lint_only_block_points_at_check_without_cd(job):
    change_foo(job)
    out = json.loads(run_hook(RELATED, stop_payload(job), dict(job["env"], FAKE_RUFF_RC="1")).stdout)
    assert "F401" in out["reason"]
    no_chain(out["reason"])
    assert f"  fix: edit the lines above, then rerun the check: {CHECK_LINE}" in out["reason"]
    assert out["reason"].count("fix: edit the lines above, then rerun the check") == 1
    # factory-edit-check's own hint stays in the report (for the orchestrator)
    assert "fix: cd " in report(job)


def test_changed_files_total_counts_deletions(job):
    """REPORT2 N4: a deletion-only change said `Changed files: 0 (...; deleted 1)`."""
    (job["wt"] / "docs" / "readme.md").unlink()
    change_foo(job)
    run_hook(RELATED, stop_payload(job), job["env"])
    assert "Changed files: 2 (frontend sources 0; deleted 1)" in report(job)


def test_setup_documents_a_scoped_builder_check_allow_rule():
    setup = SETTINGS.parent / "skills" / "factory-setup" / "SKILL.md"
    guide = setup.read_text()
    rules = re.findall(r"`(Bash\([^\n`]+\))`", guide)
    assert "`permissions.allow`" in guide
    assert "Bash(~/.claude/factory/bin/factory-related-tests:*)" in rules
    assert not any("/venvs/" in rule or "node_modules/.bin" in rule for rule in rules)
    assert "`~/.claude/factory/bin/factory-related-tests --check <job-id>`" in BUILDER_MD.read_text()


BUILDER_MD = SETTINGS.parent / "agents" / "factory-builder.md"


@pytest.mark.skipif(not BUILDER_MD.exists(), reason="builder agent file not next to settings.json")
def test_builder_guidance_matches_the_deny_reason():
    text = BUILDER_MD.read_text()
    rerun = text.split("\n## Rerun tests\n", 1)[1].split("\n## ", 1)[0]
    flat = " ".join(rerun.split())
    mod = load("related_tests_r8", RELATED)
    assert f"`{mod.CHECK_CMD.format(job='<job-id>')}`" in rerun
    for s in ("One command per Bash call", "no `cd`", "`git -C <worktree> status --porcelain`",
              "-P -m pytest -c <worktree>/backend/pytest.ini --rootdir=<worktree>/backend",
              "--root <worktree>/frontend", "eslint --flag v10_config_lookup_from_file",
              "`tests/unit/scripts/`", "NOT RUN (<the exact refusal text>)", "do not try other forms",
              "Bash tool's `timeout: 600000`", "Exit 2 means no such job, or an unknown result: report it, "
              "do not retry.", "Exit 4 means it was stopped by a signal or timeout: run it once more.",
              "If a standalone form is refused, run "
              f"`{mod.CHECK_CMD.format(job='<job-id>')}` instead. If that is refused too",
              "eslint started outside `frontend/` finds no config and fails",
              "`--check` (which runs from the worktree root, like the hooks) is the result of record"):
        assert s in flat, s
    assert "do not retry it in another form" not in flat


@pytest.mark.skipif(sys.platform != "darwin" or not Path("/usr/bin/sandbox-exec").exists(),
                    reason="requires the macOS builder sandbox")
def test_edit_eslint_runs_inside_builder_sandbox(root):
    outside = root / "outside"
    outside.write_text("synthetic secret")
    wt = root / "repo" / ".claude" / "worktrees" / f"factory-{JOB}"
    rel = wt / "frontend" / "src" / "sample.ts"
    rel.parent.mkdir(parents=True)
    rel.write_text("export const ok = true\n")
    # A configured operator runtime is readable, but its neighboring files are not.
    node = root / "toolchain" / "bin" / "node"
    node.parent.mkdir(parents=True)
    node.write_text('#!/bin/sh\nexec python3 "$@"\n')
    node.chmod(0o755)
    eslint = write_exe(wt / "node_modules" / ".bin" / "eslint", f"""
import errno, json, os, pathlib, socket
outside = pathlib.Path({str(outside)!r})
assert not os.environ.get("FACTORY_TEST_CREDENTIAL")
try:
    outside.read_text()
except PermissionError:
    pass
else:
    raise AssertionError("read the operator fixture")
try:
    socket.socket().bind(("127.0.0.1", 0))
except OSError as e:
    assert e.errno in (errno.EPERM, errno.EACCES)
else:
    raise AssertionError("opened a listener")
pathlib.Path("ran-eslint").write_text("yes")
print(json.dumps([{{"filePath": str(pathlib.Path("src/sample.ts").resolve()),
                   "messages": [{{"severity": 2, "message": "sandboxed finding", "ruleId": "fixture"}}]}}]))
""")
    eslint.write_text(eslint.read_text().replace(f"#!{PY39}", "#!/usr/bin/env node", 1))
    result = run_hook(EDIT, edit_payload(rel), {"FACTORY_TEST_CREDENTIAL": "synthetic credential",
                                             "FACTORY_NODE_BIN": str(node.parent)})
    assert result.returncode == 2, result.stderr
    assert "sandboxed finding" in result.stderr
    assert (wt / "frontend" / "ran-eslint").read_text() == "yes"


def test_builder_sandbox_reads_both_homebrew_openssl_configs():
    """Homebrew Node needs openssl@4/openssl.cnf at startup."""
    edit = load("factory_edit_openssl", EDIT)
    rules = edit.sandbox_profile("/tmp/fixture-tree", "/tmp/fixture-scratch", ()).splitlines()
    allow = next(r for r in rules if r.startswith("(allow file-read* "))
    assert '(subpath "/opt/homebrew/etc/openssl@3")' in allow
    assert '(literal "/opt/homebrew/etc/openssl@4/openssl.cnf")' in allow
    assert '(subpath "/opt/homebrew/etc/openssl@4")' not in allow
    assert '(subpath "/opt/homebrew/etc")' not in allow


@pytest.mark.skipif(sys.platform != "darwin" or not Path("/usr/bin/sandbox-exec").exists()
                    or not Path("/opt/homebrew/etc/openssl@4/openssl.cnf").exists(),
                    reason="requires the macOS builder sandbox and Homebrew's openssl@4")
def test_builder_sandbox_lets_a_command_read_openssl4_config(tmp_path):
    """GOO-609, on a Mac that has it: the file node failed to open is readable
    inside the builder sandbox profile."""
    edit = load("factory_edit_openssl_live", EDIT)
    tree, scratch = tmp_path / "tree", tmp_path / "scratch"
    tree.mkdir()
    scratch.mkdir()
    profile = edit.sandbox_profile(str(tree), str(scratch), ())
    r = subprocess.run([edit.SANDBOX_EXEC, "-p", profile, "/bin/cat",
                        "/opt/homebrew/etc/openssl@4/openssl.cnf"],
                       capture_output=True, text=True, cwd=str(tree))
    assert r.returncode == 0, r.stderr


def _capture_worktree_run(edit, monkeypatch, root, **kw):
    """Run Procs.run_worktree and return the argv and env it would spawn."""
    monkeypatch.setattr(edit, "sandbox_available", lambda: True)
    monkeypatch.setattr(edit, "developer_directory", lambda: None)
    wt = root / "repo" / ".claude" / "worktrees" / f"factory-{JOB}"
    wt.mkdir(parents=True, exist_ok=True)
    proc = edit.Procs(None, "test")
    seen = {}

    def spawn(cmd, cwd, timeout, env=None, merge_stderr=False):
        seen.update(cmd=cmd, env=env)
        return 0, "", ""

    monkeypatch.setattr(proc, "run", spawn)
    seen["result"] = proc.run_worktree(["/bin/true"], str(wt), str(wt), 1, **kw)
    return seen


@pytest.mark.skipif(sys.platform != "darwin" or not Path("/usr/bin/sandbox-exec").exists(),
                    reason="requires the macOS builder sandbox")
def test_builder_sandbox_private_index_in_linked_worktree(root):
    edit = load("factory_edit_index", EDIT)
    repo = root / "repo"
    repo.mkdir()
    git(repo, "init", "-q")
    (repo / "gone").write_text("original")
    git(repo, "add", "gone")
    git(repo, "commit", "-qm", "initial")
    wt = repo / ".claude" / "worktrees" / f"factory-{JOB}"
    git(repo, "worktree", "add", "-q", "--detach", str(wt))
    (wt / "gone").unlink()
    (wt / "added").write_text("pending")
    index = Path(git(wt, "rev-parse", "--path-format=absolute", "--git-path", "index"))
    before = index.read_bytes()
    proc = edit.Procs(None, "test")
    rc, out, err = proc.run_worktree(["/usr/bin/git", "ls-files"], str(wt), str(wt), 30,
                                      preview_index=True)
    assert (rc, out) == (0, "added\n"), err
    assert index.read_bytes() == before and git(wt, "ls-files") == "gone"
    oid = git(wt, "hash-object", "added")
    assert subprocess.run(["git", "cat-file", "-e", oid], cwd=wt).returncode != 0


def test_builder_sandbox_env_extra_adds_but_never_replaces(root, monkeypatch):
    """GOO-1033: the related-tests gate passes TIKTOKEN_CACHE_DIR through
    env_extra. It adds to the sandbox's fixed environment; replacing one of
    its variables (HOME, TMPDIR, PATH...) would undo the sandbox's setup, so
    that is refused before anything starts."""
    edit = load("factory_edit_env_extra", EDIT)
    seen = _capture_worktree_run(edit, monkeypatch, root)
    assert "TIKTOKEN_CACHE_DIR" not in seen["env"]
    sqlite_tmp = Path(seen["env"]["SQLITE_TMPDIR"])
    assert sqlite_tmp.parent == Path(seen["env"]["TMPDIR"])
    assert not sqlite_tmp.exists()  # removed with this command's scratch directory
    seen = _capture_worktree_run(edit, monkeypatch, root, env_extra={"TIKTOKEN_CACHE_DIR": "/c"},
                                 reads=("/c",))
    assert seen["env"]["TIKTOKEN_CACHE_DIR"] == "/c" and '(subpath "/c")' in seen["cmd"][2]
    for key in ("HOME", "TMPDIR", "SQLITE_TMPDIR", "PATH"):
        seen = _capture_worktree_run(edit, monkeypatch, root, env_extra={key: "/elsewhere"})
        assert seen["result"] == (None, "", f"builder command env may not override {key}")
        assert "cmd" not in seen


def test_tiktoken_cache_is_the_factory_homes_real_folder(root, monkeypatch):
    """The cache verify-prep seeds, only as a real folder: a link anywhere
    under the factory home would turn the grant into a read of what it names."""
    edit = load("factory_edit_tiktoken", EDIT)
    home = root / "factory-home"
    monkeypatch.setenv("FACTORY_HOME", str(home))
    assert edit.tiktoken_cache() is None
    cache = home / "cache" / "tiktoken"
    cache.mkdir(parents=True)
    assert edit.tiktoken_cache() == os.path.realpath(cache)
    elsewhere = root / "private"
    elsewhere.mkdir()
    cache.rmdir()
    cache.symlink_to(elsewhere)
    assert edit.tiktoken_cache() is None
    cache.unlink()
    (home / "cache").rename(root / "real-cache")
    (root / "real-cache" / "tiktoken").mkdir()
    (home / "cache").symlink_to(root / "real-cache")
    assert edit.tiktoken_cache() is None


@pytest.mark.skipif(sys.platform != "darwin" or not Path("/usr/bin/sandbox-exec").exists(),
                    reason="requires the macOS builder sandbox")
def test_builder_sandbox_command_reads_the_tiktoken_cache_live(root, monkeypatch):
    """On the real sandbox: with the grant a command reads the cache through
    TIKTOKEN_CACHE_DIR; without it the same read is denied."""
    edit = load("factory_edit_tiktoken_live", EDIT)
    home = root / "factory-home"
    (home / "cache" / "tiktoken").mkdir(parents=True)
    (home / "cache" / "tiktoken" / "9b5ad71b2ce5302211f9c61530b329a4922fc6a4").write_text("seeded\n")
    monkeypatch.setenv("FACTORY_HOME", str(home))
    cache = edit.tiktoken_cache()
    wt = root / "repo" / ".claude" / "worktrees" / f"factory-{JOB}"
    wt.mkdir(parents=True)
    read = ["/bin/sh", "-c", f'cat "{cache}/9b5ad71b2ce5302211f9c61530b329a4922fc6a4"']
    rc, out, err = edit.Procs(None, "test").run_worktree(
        ["/bin/sh", "-c", 'cat "$TIKTOKEN_CACHE_DIR/9b5ad71b2ce5302211f9c61530b329a4922fc6a4"'],
        str(wt), str(wt), 30, reads=(cache,), env_extra={"TIKTOKEN_CACHE_DIR": cache})
    assert (rc, out) == (0, "seeded\n"), err
    rc, out, err = edit.Procs(None, "test").run_worktree(read, str(wt), str(wt), 30)
    assert rc != 0 and out == "", (rc, out, err)


@pytest.mark.skipif(sys.platform != "darwin" or not Path("/usr/bin/sandbox-exec").exists(),
                    reason="requires the macOS builder sandbox")
def test_builder_sandbox_sqlite_can_spill_to_disk(root):
    """Force a disk spill in the Python SQLite library used by backend tests."""
    edit = load("factory_edit_sqlite", EDIT)
    wt = root / "repo" / ".claude" / "worktrees" / f"factory-{JOB}"
    wt.mkdir(parents=True)
    probe = """
import sqlite3
db = sqlite3.connect(":memory:")
db.executescript("PRAGMA temp_store=FILE; PRAGMA temp.cache_size=4; CREATE TEMP TABLE spill(data);")
db.execute("INSERT INTO spill VALUES (zeroblob(1048576))")
print(db.execute("SELECT length(data) FROM spill").fetchone()[0])
"""
    rc, out, err = edit.Procs(None, "test").run_worktree(
        [os.path.realpath(sys.executable), "-IS", "-c", probe], str(wt), str(wt), 30,
        reads=(os.path.realpath(sys.base_prefix),))
    assert (rc, out.strip()) == (0, "1048576"), err


def test_builder_worktree_runner_refuses_unsupported_host(root, monkeypatch):
    edit = load("factory_edit_sandbox", EDIT)
    monkeypatch.setattr(edit, "sandbox_available", lambda: False)
    proc = edit.Procs(None, "test")

    def unexpected(*args, **kwargs):
        pytest.fail("would have spawned a worktree command without the sandbox")

    monkeypatch.setattr(proc, "run", unexpected)
    assert proc.run_worktree(["/usr/bin/true"], str(root), str(root), 1) == (
        None, "", edit.SANDBOX_UNAVAILABLE)


@pytest.mark.parametrize(("selected", "expected"), [
    ("/Library/Developer/CommandLineTools", "/Library/Developer/CommandLineTools"),
    ("/Applications/Xcode_16.4.app/Contents/Developer", "/Applications/Xcode_16.4.app/Contents/Developer"),
    ("/Users/operator/private/Developer", None),
])
def test_builder_sandbox_limits_selected_developer_directory(monkeypatch, selected, expected):
    edit = load("factory_edit_xcode", EDIT)
    monkeypatch.setattr(os.path, "realpath", lambda path: path)

    def xcode_select(argv, **kwargs):
        assert argv == ["/usr/bin/xcode-select", "--print-path"]
        assert kwargs["cwd"] == "/" and kwargs["env"] == {"PATH": "/usr/bin:/bin"}
        return subprocess.CompletedProcess(argv, 0, selected + "\n", "")

    monkeypatch.setattr(subprocess, "run", xcode_select)
    assert edit.developer_directory() == expected



def test_shell_fixture_prefers_developer_git_without_a_new_file_grant(monkeypatch):
    edit = load("factory_edit_shell_git", EDIT)
    developer = "/Library/Developer/CommandLineTools"
    monkeypatch.setattr(os, "access", lambda path, mode: path == developer + "/usr/bin/git")
    env = dict(edit.builder_env("/tmp/fixture"), RUN_CI_BASH="/job/venv/bin/bash")
    argv, paths = edit.developer_runtime(env, ["/job/venv/bin/python"], developer)
    assert argv == ["/job/venv/bin/python"] and paths == (developer,)
    assert env["PATH"].split(":")[0] == developer + "/usr/bin"
    default = edit.builder_env("/tmp/fixture")
    edit.developer_runtime(default, argv, developer)
    assert default["PATH"].split(":")[0] == edit.SYSTEM_PATH.split(":")[0]


def test_builder_sandbox_selects_direct_tools_from_xcode(monkeypatch):
    edit = load("factory_edit_xcode_tools", EDIT)
    developer = "/Applications/Xcode_16.4.app/Contents/Developer"
    git = developer + "/usr/bin/git"
    monkeypatch.setattr(os.path, "realpath", lambda path: path)
    monkeypatch.setattr(os, "access", lambda path, mode: path == git and mode == os.X_OK)
    env = edit.builder_env("/tmp/fixture")
    argv, paths = edit.developer_runtime(env, ["/usr/bin/git", "rev-parse", "HEAD"], developer)
    assert argv == [git, "rev-parse", "HEAD"]
    assert paths == ("/Applications/Xcode_16.4.app",)
    assert env["PATH"].split(":").index(developer + "/usr/bin") < env["PATH"].split(":").index("/usr/bin")


# =============================================================== GOO-864: the commit gate


def test_goo864_conftest_change_runs_its_directory(job):
    """GOO-864 1: a conftest.py change mapped to no test, the report said
    `RELATED: SKIPPED no changed file maps to a test` and the commit gate
    passed with every test under it broken. Now its directory runs."""
    (job["wt"] / "backend" / "tests" / "unit" / "conftest.py").write_text("raise RuntimeError\n")
    git(job["wt"], "add", "-A")
    r = run_check("--check-staged", JOB, env=dict(job["env"], FAKE_PYTEST_RC="1"), cwd=job["wt"])
    assert r.returncode == 1 and r.stdout.splitlines()[0] == "RELATED: RED", r.stdout + r.stderr
    assert calls(job["log"])[-1]["argv"][12:] == ["backend/tests/unit"]
    # a test helper (not a test file) runs its directory too, with the mapped tests
    git(job["wt"], "rm", "-q", "--cached", "backend/tests/unit/conftest.py")
    (job["wt"] / "backend" / "tests" / "unit" / "conftest.py").unlink()
    (job["wt"] / "backend" / "tests" / "unit" / "services" / "helpers.py").write_text("H = 1\n")
    change_foo(job)
    r = run_check("--check-staged", JOB, env=job["env"], cwd=job["wt"])
    assert r.returncode == 0 and r.stdout.splitlines()[0] == "RELATED: GREEN", r.stdout + r.stderr
    targets = calls(job["log"])[-1]["argv"][12:]
    assert targets[0] == "backend/tests/unit/services"
    assert "backend/tests/unit/services/test_foo.py" not in targets  # the directory runs it
    assert "backend/tests/unit/test_uses_foo.py" in targets


def test_goo864_unmapped_non_doc_change_runs_the_unit_lane(job):
    """GOO-864 1: anything outside backend/src/*.py and frontend JS/TS mapped
    to nothing and passed. Now a non-doc change nothing maps runs the unit
    lane (backend/tests; the whole vitest suite for frontend files); docs
    only still skip."""
    ci = job["wt"] / ".github" / "workflows" / "ci.yml"
    ci.parent.mkdir(parents=True)
    ci.write_text("on: push\n")
    (job["wt"] / "backend" / "requirements.txt").write_text("x==1\n")
    r = run_check("--check-staged", JOB, env=dict(job["env"], FAKE_PYTEST_RC="1"), cwd=job["wt"])
    assert r.returncode == 1 and r.stdout.splitlines()[0] == "RELATED: RED", r.stdout + r.stderr
    assert calls(job["log"])[-1]["argv"][12:] == ["backend/tests"]
    assert "ran the unit lane" in report(job)
    # a frontend file vitest related does not take: the whole frontend suite
    ci.unlink()
    (job["wt"] / "backend" / "requirements.txt").unlink()
    write_exe(job["wt"] / "frontend" / "node_modules" / ".bin" / "vitest", FAKE_VITEST)
    (job["wt"] / "frontend" / "src" / "app.css").write_text("a {}\n")
    n = pytest_calls(job)
    r = run_check("--check-staged", JOB, env=dict(job["env"], FAKE_VITEST_RC="1"), cwd=job["wt"])
    assert r.returncode == 1 and r.stdout.splitlines()[0] == "RELATED: RED", r.stdout + r.stderr
    assert calls(job["vlog"])[-1]["argv"] == ["run"] and pytest_calls(job) == n
    # docs only (docs/** and *.md): nothing to run, still a pass
    (job["wt"] / "frontend" / "src" / "app.css").unlink()
    (job["wt"] / "docs" / "readme.md").write_text("y\n")
    (job["wt"] / "NOTES.md").write_text("n\n")
    env = dict(job["env"], FAKE_PYTEST_RC="1", FAKE_VITEST_RC="1")
    r = run_check("--check-staged", JOB, env=env, cwd=job["wt"])
    assert r.returncode == 0, r.stdout + r.stderr
    assert r.stdout.splitlines()[0] == "RELATED: SKIPPED no changed file maps to a test"
    assert pytest_calls(job) == n and len(calls(job["vlog"])) == 1


def test_goo1111_an_unmapped_path_runs_the_unit_lane_beside_mapped_tests(job):
    """GOO-1111 (owner decision, 2026-12-18): when part of a change mapped to
    tests, its other paths ran no test at all. Now every path that maps to
    no test adds the unit lane, as a change of only such paths does."""
    change_foo(job)
    ci = job["wt"] / ".github" / "workflows" / "ci.yml"
    ci.parent.mkdir(parents=True)
    ci.write_text("on: push\n")
    r = run_check("--check-staged", JOB, env=job["env"], cwd=job["wt"])
    assert r.returncode == 0 and r.stdout.splitlines()[0] == "RELATED: GREEN", r.stdout + r.stderr
    assert calls(job["log"])[-1]["argv"][12:] == ["backend/tests"]  # it holds foo's tests too
    assert "no test maps to .github/workflows/ci.yml: ran the unit lane (backend/tests)" in report(job)
    # a backend module no test imports, beside a module that maps
    ci.unlink()
    lonely = job["wt"] / "backend" / "src" / "services" / "lonely.py"
    lonely.write_text("Y = 1\n")
    r = run_check("--check-staged", JOB, env=dict(job["env"], FAKE_PYTEST_RC="1"), cwd=job["wt"])
    assert r.returncode == 1 and r.stdout.splitlines()[0] == "RELATED: RED", r.stdout + r.stderr
    assert calls(job["log"])[-1]["argv"][12:] == ["backend/tests"]
    assert "no test maps to backend/src/services/lonely.py: ran the unit lane" in report(job)
    # only paths that map: their tests alone, as before
    lonely.unlink()
    r = run_check("--check-staged", JOB, env=job["env"], cwd=job["wt"])
    assert r.returncode == 0 and r.stdout.splitlines()[0] == "RELATED: GREEN", r.stdout + r.stderr
    targets = calls(job["log"])[-1]["argv"][12:]
    assert "backend/tests" not in targets and "backend/tests/unit/services/test_foo.py" in targets
    assert "ran the unit lane" not in report(job)


@pytest.mark.parametrize("mode,lane,override,limit", [
    ("stop", "full", None, 870),
    ("handback", "full", None, 870),
    ("--check", "targeted", None, 870),
    ("--check-staged", "targeted", None, 870),
    ("--check", "other", None, 870),
    ("--check", "full", None, 1800),
    ("--check-staged", "full", None, 1800),
    ("--check", "fallback", None, 1800),
    ("--check", "fallback", "900", 900),
    ("--check-staged", "full", "2400", 2400),
    ("--check", "docs", None, 1800),
])
def test_goo1124_backend_budget(job, monkeypatch, mode, lane, override, limit):
    """Simulate the 24-minute NOUS unit lane reported in GOO-1111.
    Mapping and a deselected first attempt consume part of the same budget."""
    mod = load("related_budget", RELATED)
    lib, why = mod.load_lib()
    assert lib, why
    monkeypatch.delenv("FACTORY_RELATED_BUDGET", raising=False)
    if override:
        monkeypatch.setenv("FACTORY_RELATED_BUDGET", override)
    if lane == "other":  # another profile using NOUS mapping
        monkeypatch.setattr(mod, "job_profile", lambda *_: ({"related_tests": {"mapping": "nous"}}, ""))
    if lane == "docs":
        doc_job(job)
    clock = 1000
    seen = []

    def changes(*_):
        nonlocal clock
        clock += 10
        # A deleted module maps to its importers but needs no lint.
        if lane in ("targeted", "fallback"):
            return [], ["backend/src/services/foo.py"]
        return ["backend/requirements.txt"] + (["README.md"] if lane == "docs" else []), []

    def run(cmd, root, cwd, timeout, *args, **kwargs):
        nonlocal clock
        if DOC_SCRIPT in cmd:
            seen.append(("docs", timeout))
            clock += 15
            return 0, ""
        assert "backend/pytest.ini" in cmd
        full = "backend/tests" in cmd
        seen.append(("full" if full else "targeted", timeout))
        if lane == "fallback" and not full:
            clock += 45
            return 5, "1 deselected in 45s"
        clock += min(1440, timeout)
        return (0, "1 passed in 1440s") if timeout >= 1440 else (None, "timed out")

    monkeypatch.setattr(time, "monotonic", lambda: clock)
    monkeypatch.setattr(mod, "git", lambda *_: "head")
    monkeypatch.setattr(mod, "base_commit", lambda *_: ("base", "fixture"))
    monkeypatch.setattr(mod, "changed_files", changes)
    monkeypatch.setattr(mod, "run", run)
    # Hooks share their deadline with the lock wait. The CLI waits separately.
    hook = mode in ("stop", "handback")
    waited = 30 if hook else 0
    mod.checked(lib, {}, "", str(job["wt"]), JOB, str(job["folder"]), {}, str(job["home"]),
                mode if hook else "check", snapshot=(None, None), staged=mode == "--check-staged", waited=waited)
    left = limit - waited - 10
    if lane == "fallback":
        assert seen == [("targeted", int(override or 870) - 10), ("full", left - 45)]
    elif lane == "docs":
        assert seen == [("docs", 120), ("full", left - 15)]
    else:
        assert seen == [("targeted" if lane == "targeted" else "full", left)]
    green = limit >= 1440
    assert report(job).startswith("RELATED: GREEN" if green else "RELATED: SKIPPED backend: timed out")
    assert mod.check_exit(*report(job).splitlines()[:2], staged=mode == "--check-staged") == int(not green)


def test_goo864_forged_merge_head_is_not_the_diff_base(job):
    """GOO-864 2: any MERGE_HEAD was trusted as the diff base. A commit of
    the current tree written there gave `SKIPPED no changes` and exit 0."""
    change_foo(job)
    git(job["wt"], "commit", "-qam", "round 1")
    forged = git(job["wt"], "commit-tree", git(job["wt"], "write-tree"), "-p", "HEAD", "-m", "forged")
    (job["wt"] / ".git" / "MERGE_HEAD").write_text(forged + "\n")
    r = run_check("--check-staged", JOB, env=dict(job["env"], FAKE_PYTEST_RC="1"), cwd=job["wt"])
    assert r.returncode == 1 and r.stdout.splitlines()[0] == "RELATED: RED", r.stdout + r.stderr
    rep = report(job)
    assert f"MERGE_HEAD {forged[:12]} ignored" in rep and "merge-base(origin/develop, HEAD)" in rep
    assert "backend/tests/unit/services/test_foo.py" in calls(job["log"])[-1]["argv"]


class GitTable:
    """PROCS stand-in: answers git by its arguments after the subcommand's
    name, e.g. ("merge-base", "--is-ancestor", sha, ref); (rc, stdout)."""

    def __init__(self, answers: dict):
        self.answers, self.calls = answers, []

    def run_worktree(self, cmd, root, cwd, timeout, **kwargs):
        key = tuple(cmd[5:])
        self.calls.append(key)
        rc, out = self.answers[key]
        return rc, out, ("fatal: boom" if rc not in (0, 1) else "")


def test_goo864_merge_head_rule():
    """MERGE_HEAD is the base only when the job's base ref holds it and HEAD
    does not (the merge brings the base's new commits in)."""
    mod = load("frt_goo864_mh", RELATED)
    mh, mb = "c" * 40, "d" * 40
    probe = ("rev-parse", "-q", "--verify", "MERGE_HEAD^{commit}")
    in_base = ("merge-base", "--is-ancestor", mh, "origin/main")
    in_head = ("merge-base", "--is-ancestor", mh, "HEAD")
    fork = ("merge-base", "origin/main", "HEAD")
    job = {"cache": {"base": "origin/main"}}
    for base_rc, head_rc, want in ((0, 1, (mh, "MERGE_HEAD (uncommitted merge)")),
                                   (1, 1, None), (0, 0, None), (128, 1, None), (0, 128, None)):
        mod.PROCS = GitTable({probe: (0, mh + "\n"), in_base: (base_rc, ""), in_head: (head_rc, ""),
                              fork: (0, mb + "\n")})
        got = mod.base_commit("/nowhere", job)
        if want:
            assert got == want, (base_rc, head_rc)
        else:
            assert got == (mb, f"merge-base(origin/main, HEAD); MERGE_HEAD {mh[:12]} ignored: "
                               "not a commit of origin/main that HEAD lacks"), (base_rc, head_rc)


def test_goo864_check_staged_fails_without_the_runner_for_mapped_tests(job):
    """GOO-864 3: a missing job venv or node_modules gave `RELATED: SKIPPED
    backend: no job venv` and exit 0 at the commit gate, tests mapped."""
    change_foo(job)
    shutil.rmtree(job["home"] / "venvs")
    r = run_check("--check-staged", JOB, env=job["env"], cwd=job["wt"])
    assert r.returncode == 1, r.stdout + r.stderr
    assert r.stdout.splitlines()[0] == "RELATED: SKIPPED backend: no job venv"
    assert run_check("--check", JOB, env=job["env"]).returncode == 0  # --check keeps it a pass
    git(job["wt"], "checkout", "--", "backend/src/services/foo.py")
    (job["wt"] / "frontend" / "src" / "a.ts").write_text("export const a = 2\n")
    r = run_check("--check-staged", JOB, env=job["env"], cwd=job["wt"])
    assert r.returncode == 1, r.stdout + r.stderr
    assert r.stdout.splitlines()[0].startswith("RELATED: SKIPPED frontend: node_modules not found")
    mod = load("frt_goo864_exit", RELATED)
    clean = "LINT: CLEAN 1 python, 0 frontend file(s)"
    for first, staged_want, check_want in (
            ("RELATED: GREEN", 0, 0),
            ("RELATED: SKIPPED no changes", 0, 0),
            ("RELATED: SKIPPED no changed file maps to a test", 0, 0),
            ("RELATED: SKIPPED deleted frontend source(s) not mapped: frontend/src/x.ts", 0, 0),
            ("RELATED: SKIPPED backend: no job venv", 1, 0),
            ("RELATED: SKIPPED scripts: no job venv", 1, 0),
            ("RELATED: SKIPPED frontend: node_modules not found in frontend/ or the worktree root", 1, 0),
            ("RELATED: SKIPPED deleted frontend source(s) not mapped: frontend/src/x.ts; backend: no job venv", 1, 0),
            ("RELATED: SKIPPED asked the builder for venv", 1, 0),
            ("RELATED: SKIPPED backend: timed out or did not start", 1, 1)):
        assert mod.check_exit(first, clean, staged=True) == staged_want, first
        assert mod.check_exit(first, clean) == check_want, first


def test_goo864_tests_of_modules_that_import_the_change_run(job):
    """GOO-864 4: tests were found only by name or a literal mention of the
    changed module: b imports a, test_beta imports b, a broken a gave
    SKIPPED. Now the reverse import closure in backend/src maps them."""
    files = {
        "backend/src/core/__init__.py": "",
        "backend/src/core/a.py": "A = 1\n",
        "backend/src/core/b.py": "from .a import A\n\nB = A\n",
        "backend/src/api/__init__.py": "",
        "backend/src/api/c.py": "from src.core import b\n",
        "backend/tests/unit/test_beta.py": "from src.core.b import B\n",
        "backend/tests/unit/api/test_gamma.py": "import src.api.c\n",
    }
    for rel, body in files.items():
        (job["wt"] / rel).parent.mkdir(parents=True, exist_ok=True)
        (job["wt"] / rel).write_text(body)
    git(job["wt"], "add", "-A")
    git(job["wt"], "commit", "-qm", "core")
    git(job["wt"], "update-ref", "refs/remotes/origin/develop", "HEAD")
    (job["wt"] / "backend" / "src" / "core" / "a.py").write_text("A = 'broken'\n")
    r = run_check("--check", JOB, env=dict(job["env"], FAKE_PYTEST_RC="1"))
    assert r.returncode == 1 and r.stdout.splitlines()[0] == "RELATED: RED", r.stdout + r.stderr
    assert set(calls(job["log"])[-1]["argv"][12:]) == {"backend/tests/unit/test_beta.py",
                                                       "backend/tests/unit/api/test_gamma.py"}


def test_goo864_py_imports():
    mod = load("frt_goo864_imp", RELATED)
    body = "import src.a.b\nfrom src.c import (\n    d,\n    e,\n)\nfrom . import f\nfrom ..g import h\n"
    assert mod.py_imports(body, "src.x.y") == {
        "src", "src.a", "src.a.b", "src.c", "src.c.d", "src.c.e", "src.x", "src.x.f", "src.g", "src.g.h"}
    assert mod.py_imports("from .a import A\n", "src.core", package=True) == {"src", "src.core", "src.core.a",
                                                                             "src.core.a.A"}
    assert mod.py_imports("from ...a import A\n", "src.x") == set()  # above the top package
    # a file this python cannot parse still gives its import statements
    broken = "from src.c import (\n    d,\n)\nimport src.a\n\ndef f(:\n    pass\n"
    assert mod.py_imports(broken) == {"src", "src.a", "src.c", "src.c.d"}


def test_goo864_frontend_deleted_overflow_runs_the_suite(job):
    """GOO-864 5: past 40 test files the rest were dropped and the run said
    GREEN. Now an overflow runs the whole suite (the backend side: test_related_caps_at_40_tests)."""
    front_job(job)
    for i in range(41):
        p = job["wt"] / "frontend" / "src" / "many" / f"t{i:02d}.test.ts"
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("import { u } from '../lib/util'\n")
    git(job["wt"], "add", "-A")
    git(job["wt"], "commit", "-qm", "many tests")
    git(job["wt"], "update-ref", "refs/remotes/origin/develop", "HEAD")
    (job["wt"] / "frontend" / "src" / "lib" / "util.ts").unlink()
    r = run_check("--check", JOB, env=job["env"])
    assert r.returncode == 0 and r.stdout.splitlines()[0] == "RELATED: GREEN", r.stdout + r.stderr
    assert calls(job["vlog"])[-1]["argv"] == ["run"]
    assert "43 test file(s) import them, over the cap of 40: ran the whole suite" in report(job)


@pytest.mark.parametrize("environment, unsafe", [
    ('{**os.environ, "PATH": f"{fakes}:{os.environ[\'PATH\']}", "FAKE_TOOL_LOG": log}', True),
    ('clean(PATH=f"{fakes}:{os.environ[\'PATH\']}", FAKE_TOOL_LOG=log)', True),
    ('clean(PATH=f"{fakes}:{tools}", FAKE_TOOL_LOG=log)', False),
    ('clean(PATH=os.getenv("PATH"), FAKE_TOOL_LOG=log)', True),
    ('{"FAKE_TOOL_LOG": log, "PATH": fakes + os.environ.get("PATH", "")}', True),
    ('clean(PATH=tools, FAKE_TOOL_LOG=log, LANG=os.environ.get("LANG"))', False),
    ('{"PATH": os.environ["PATH"]}', False),
])
def test_ci_fixture_checks_fake_path_before_pytest(job, environment, unsafe):
    (job["wt"] / "run-ci.sh").write_text("exit 0\n")
    regression = job["wt"] / "backend/tests/unit/ci/test_cli.py"
    regression.parent.mkdir()
    regression.write_text(f"def test_help():\n    subprocess.run(args, env={environment})\n")
    result = run_check("--check", JOB, env=job["env"])
    assert result.returncode == int(unsafe)
    assert pytest_calls(job) == int(not unsafe)
    if unsafe:
        assert "test_cli.py:2" in result.stdout and "host PATH" in result.stdout
        assert "pytest" not in report(job).split("## fixture")[1].split("Exit:")[0]


@pytest.mark.parametrize("base_result,head_result,matched", [
    ((1, "E   assert False\n1 failed, 1 passed in 0.2s"), (0, "2 passed in 0.3s"), True),
    ((1, "1 failed, 1 passed in 0.2s"), (0, "2 passed in 0.3s"), False),
    ((1, "E   assert False\n1 failed in 0.2s"), (0, "2 passed in 0.3s"), False),
    ((1, "E   assert False\n1 failed in 0.2s"), (0, "1 passed, 1 skipped in 0.3s"), False),
    ((1, "1 error in 0.2s"), (0, "1 passed in 0.3s"), False),
    ((0, "1 passed in 0.2s"), (0, "1 passed in 0.3s"), False),
    ((None, "timed out"), (0, "1 passed in 0.3s"), False),
])
def test_shell_replay_compares_only_the_script_in_two_disposable_trees(
        job, monkeypatch, base_result, head_result, matched):
    mod = load("related_replay", RELATED)
    test = "backend/tests/unit/ci/test_cli.py"
    blobs = {"base:run-ci.sh": "exit 1", ":run-ci.sh": "exit 0",
             ":" + test: "same regression", "base:scripts/ci/utils.sh": "helper"}

    def fake_git(wt, command, *args):
        if command == "ls-tree":
            return "scripts/ci/utils.sh\0scripts/ci/not-a-shell-file.py\0"
        assert command == "cat-file"
        return blobs[args[-1]]

    seen = []

    def fake_run(cmd, root, cwd, timeout, reads, env_extra):
        assert cmd[-1] == test and root == cwd and root != str(job["wt"])
        assert 0 < timeout <= 45 and env_extra == {"RUN_CI_BASH": "/fixture/bash"}
        folder = Path(root)
        assert (folder / test).read_text() == "same regression"
        assert (folder / "scripts/ci/utils.sh").read_text() == "helper"
        assert (folder / "run-ci.sh").read_text() == ("exit 0" if seen else "exit 1")
        seen.append(folder)
        return base_result if len(seen) == 1 else head_result

    monkeypatch.setattr(mod, "git", fake_git)
    monkeypatch.setattr(mod, "run", fake_run)

    def replay(paths):
        return mod.shell_replay(str(job["wt"]), "base", paths, "python", (),
                                {"RUN_CI_BASH": "/fixture/bash"}, time.monotonic() + 60)

    assert replay(["run-ci.sh", test, "backend/src/api.py"]) is None
    assert replay(["run-ci.sh", "backend/tests/unit/ci/../../test_cli.py"]) is None
    result = replay(["run-ci.sh", test])
    assert result.startswith("Shell replay: base" if matched else "Shell replay inconclusive")
    assert seen and all(not root.exists() for root in seen)


def test_shell_bash_homebrew_selection_and_cache(root, monkeypatch):
    rel = load("rel_brew", RELATED)
    venv = root.resolve() / "venv"
    prefix = root.resolve() / "brew"
    opt = prefix / "opt/bash"
    opt.parent.mkdir(parents=True)
    monkeypatch.setattr(rel, "BREW_PREFIXES", (str(prefix),))
    monkeypatch.setattr(rel, "base_commit", lambda *_: ("abc", "test"))
    monkeypatch.setenv("RUN_CI_BASH", "/unexpected/bash")

    def inputs(repo="nous"):
        return rel.validation_inputs(str(root), str(root), str(venv), {"repo": repo})

    missing, other = inputs(), inputs("other")
    assert missing is not None and not rel.brew_bash()
    one = write_exe(prefix / "Cellar/bash/5.2/bin/bash", "pass")
    opt.symlink_to(one.parent.parent)
    assert rel.brew_bash() == str(one)
    installed = inputs()
    assert installed != missing and inputs("other") == other
    two = write_exe(prefix / "Cellar/bash/5.3/bin/bash", "pass")
    opt.unlink()
    opt.symlink_to(two.parent.parent)
    assert rel.brew_bash() == str(two) and inputs() != installed
    two.chmod(0o644)
    assert not rel.brew_bash()
    two.unlink()
    two.symlink_to(write_exe(root / "outside", "pass"))
    assert not rel.brew_bash()


@pytest.mark.parametrize("passed", ["", "1 passed, "])
def test_shell_regression_needs_bash_not_a_full_backend_run(job, passed):
    (job["wt"] / "run-ci.sh").write_text("exit 0\n")
    regression = job["wt"] / "backend/tests/unit/ci/test_cli.py"
    regression.parent.mkdir()
    regression.write_text("def test_help(): pass\n")
    skip = "SKIPPED [1] backend/tests/unit/ci/test_cli.py:1: needs Bash >= 4.3; set RUN_CI_BASH to one"
    env = dict(job["env"], FAKE_PYTEST_SUMMARY=f"{skip}\n{passed}1 skipped in 0.1s")
    result = run_check("--check", JOB, env=env)
    assert result.returncode == 1 and "Shell regression skipped" in report(job)
    assert pytest_calls(job) == 1 and "-rs" in calls(job["log"])[0]["argv"]
    # The code tree stays unchanged. The missing interpreter result cannot
    # be reused after the builder supplies Bash.
    bash = job["home"] / "venvs" / JOB / "bin/bash"
    write_exe(bash, "pass")
    log = job["root"] / "reads.log"
    result = run_check("--check", JOB, env=dict(job["env"], FAKE_READS_LOG=str(log)))
    assert result.returncode == 0 and pytest_calls(job) == 2
    runs = [e for e in calls(log) if "backend/pytest.ini" in e["cmd"]]
    assert runs[0]["env_extra"]["RUN_CI_BASH"] == str(bash.resolve())
    # Losing the interpreter must invalidate a green result, too.
    bash.unlink()
    result = run_check("--check", JOB, env=env)
    assert result.returncode == 1 and pytest_calls(job) == 3
    assert "Shell regression skipped" in report(job)


def test_goo864_no_passed_test_is_not_green(job):
    """GOO-864 6: the venv python's exit code was believed: pytest exit 5
    (nothing collected) was GREEN, and so was an exit 0 with no tests run."""
    change_foo(job)
    r = run_check("--check", JOB, env=dict(job["env"], FAKE_PYTEST_RC="5"))
    assert r.returncode == 1 and r.stdout.splitlines()[0] == "RELATED: RED", r.stdout + r.stderr
    mapped, lane = [c["argv"][12:] for c in calls(job["log"])]
    assert "backend/tests/unit/services/test_foo.py" in mapped and lane == ["backend/tests"]
    assert "Exit: 5 (no test passed: no tests ran in 0.01s)" in report(job)
    # the mapped tests ran none in the unit lane (deselected), the unit lane passes: GREEN
    bump_build_md(job)
    r = run_check("--check", JOB, env=dict(job["env"], FAKE_PYTEST_RC="5", FAKE_LANE_RC="0"))
    assert r.returncode == 0 and r.stdout.splitlines()[0] == "RELATED: GREEN", r.stdout + r.stderr
    assert "ran the unit lane" in report(job)
    # exit 0 without pytest's summary (a python that only exits 0): RED, no lane
    for summary in ("", "all good"):
        bump_build_md(job)
        n = pytest_calls(job)
        r = run_check("--check", JOB, env=dict(job["env"], FAKE_PYTEST_SUMMARY=summary))
        assert r.returncode == 1 and r.stdout.splitlines()[0] == "RELATED: RED", r.stdout + r.stderr
        assert pytest_calls(job) == n + 1
    # exit 0 with every test skipped, the lane too: RED
    bump_build_md(job)
    r = run_check("--check", JOB, env=dict(job["env"], FAKE_PYTEST_SUMMARY="2 skipped in 0.1s"))
    assert r.returncode == 1 and "Exit: 0 (no test passed: 2 skipped in 0.1s)" in report(job)
    # the scripts side needs a passed test too
    git(job["wt"], "checkout", "--", "backend/src/services/foo.py")
    (job["wt"] / "scripts").mkdir()
    (job["wt"] / "scripts" / "x.py").write_text("A = 1\n")
    r = run_check("--check", JOB, env=dict(job["env"], FAKE_PYTEST_RC="5"))
    assert r.returncode == 1 and r.stdout.splitlines()[0] == "RELATED: RED", r.stdout + r.stderr


def test_goo864_pytest_summary_parsing():
    mod = load("frt_goo864_sum", RELATED)
    for out, want in (("x\n3 passed in 0.10s\n", 3),
                      ("1 failed, 2 passed, 1 deselected, 3 warnings in 1.20s (0:00:01)", 2),
                      ("==== 4 passed, 2 skipped in 0.5s ====", 4),
                      ("3 deselected in 0.01s", 0), ("no tests ran in 0.01s", 0), ("2 skipped in 0.1s", 0),
                      ("1 error in 0.2s", 0), ("", None), ("all passed", None), ("3 passed\nline 9\n", None)):
        assert mod.pytest_passed(out)[0] == want, out


def test_goo864_vitest_needs_tests_when_tests_are_mapped(job):
    """GOO-864 6: --passWithNoTests made a mapped test file that vitest never
    ran GREEN. It stays only for `related` over source files."""
    write_exe(job["wt"] / "frontend" / "node_modules" / ".bin" / "vitest", FAKE_VITEST)
    (job["wt"] / "frontend" / "src" / "a.test.ts").write_text("import { a } from './a'\n// more\n")
    r = run_check("--check", JOB, env=job["env"])
    assert r.returncode == 0, r.stdout + r.stderr
    assert calls(job["vlog"])[-1]["argv"] == ["related", "src/a.test.ts", "--run"]
    (job["wt"] / "frontend" / "src" / "a.ts").write_text("export const a = 2\n")
    git(job["wt"], "checkout", "--", "frontend/src/a.test.ts")
    bump_build_md(job)
    assert run_check("--check", JOB, env=job["env"]).returncode == 0
    assert calls(job["vlog"])[-1]["argv"] == ["related", "src/a.ts", "--run", "--passWithNoTests"]


# =============================================================== GOO-841: doc-snippet check

REPOS = BIN.parent / "repos"
DOC_SCRIPT = "scripts/docs/check_doc_snippets.py"
# The stand-in for NOUS's check: logs its argv, parses each `python` block
# as the real script does, and prints its failure lines (`<path>:<line>:
# python: ...`) and summary; --strict exits 1 on a failure. Review round 2,
# item 5: it reads and numbers a doc as the real script does (read_text's
# universal newlines; the block's opening fence line plus the error's line
# in the block), so a gate that numbers lines differently fails these tests.
FAKE_DOC_CHECK = r'''
import ast, json, os, re, sys, time
from pathlib import Path
args = sys.argv[1:]
open(os.environ["FAKE_DLOG"], "a").write(json.dumps({"argv": sys.argv, "cwd": os.getcwd()}) + "\n")
time.sleep(float(os.environ.get("FAKE_DOC_SLEEP", "0")))
OPEN = re.compile(r"^(\s*)(`{3,}|~{3,})(.*)$")
failed = 0
for a in (a for a in args if a.endswith(".md")):
    lines = [ln.rstrip("\r") for ln in Path(a).read_text(encoding="utf-8", errors="replace").split("\n")]
    i = 0
    while i < len(lines):
        m = OPEN.match(lines[i])
        if not m or (m.group(2)[0] == "`" and "`" in m.group(3)):
            i += 1
            continue
        fence, opener, body, info = m.group(2), i + 1, [], m.group(3).split()
        i += 1
        while i < len(lines):
            s = lines[i].strip()
            if s.startswith(fence) and set(s) == {fence[0]} and len(s) >= len(fence):
                break
            lead = len(lines[i]) - len(lines[i].lstrip())
            body.append(lines[i][min(lead, len(m.group(1))):])
            i += 1
        i += 1  # past the closing fence
        if info[:1] == ["python"] and "notest" not in info:
            try:
                ast.parse("\n".join(body) + "\n")
            except SyntaxError as e:
                failed += 1
                print("%s:%d: python: invalid syntax" % (a, opener + (e.lineno or 0)))
if os.environ.get("FAKE_DOC_JUNK"):
    print(os.environ["FAKE_DOC_JUNK"])
print("doc-snippets: %d file(s), %d failed" % (len(args) - 1, failed))
sys.exit(1 if failed and "--strict" in args else 0)
'''
BAD_SNIPPET = "# API\n\n```python\ndef f(:\n```\n"


def doc_job(j, *, key=True, script=True) -> dict:
    """GOO-841: the job's home gets the shipped nous profile (with its
    doc_snippets key unless `key` is false), and the base commit gets the
    fake check script unless `script` is false. The env with FAKE_DLOG."""
    (j["home"] / "repos").mkdir(exist_ok=True)
    prof = json.loads((REPOS / "nous.json").read_text())
    if not key:
        prof["related_tests"].pop("doc_snippets")
    (j["home"] / "repos" / "nous.json").write_text(json.dumps(prof))
    if script:
        (j["wt"] / "scripts" / "docs").mkdir(parents=True)
        (j["wt"] / DOC_SCRIPT).write_text(FAKE_DOC_CHECK)
        (j["wt"] / "README.md").write_text("# NOUS\n")
        git(j["wt"], "add", "-A")
        git(j["wt"], "commit", "-qm", "doc check")
        git(j["wt"], "update-ref", "refs/remotes/origin/develop", "HEAD")
    return dict(j["env"], FAKE_DLOG=str(j["root"] / "doc.log"))


def doc_calls(j):
    return calls(j["root"] / "doc.log")


def test_goo841_only_the_nous_profile_sets_the_doc_check():
    nous = json.loads((REPOS / "nous.json").read_text())["related_tests"]["doc_snippets"]
    assert nous["script"] == DOC_SCRIPT and nous["argv"][-2:] == [DOC_SCRIPT, "--strict"]
    assert nous["paths"] == ["README.md", "docs/guides/", "docs/api/", "docs/engineering/"]
    assert "doc_snippets" not in json.loads((REPOS / "swe-factory.json").read_text())["related_tests"]


def test_goo841_changed_docs_run_the_check_on_exactly_those_files(job):
    """A docs-only change: the check runs, strict, on the changed in-scope
    Markdown files only, in the worktree root; it passes, so does the gate."""
    env = doc_job(job)
    (job["wt"] / "README.md").write_text("# NOUS\n\n```python\nx = 1\n```\n")
    (job["wt"] / "docs" / "guides").mkdir(parents=True)
    (job["wt"] / "docs" / "guides" / "new.md").write_text("ok\n")
    (job["wt"] / "docs" / "archive").mkdir()
    (job["wt"] / "docs" / "archive" / "old.md").write_text(BAD_SNIPPET)  # out of scope
    (job["wt"] / "docs" / "readme.md").write_text("y\n")  # docs/ but not a checked folder
    (job["wt"] / "docs" / "guides" / "notes.txt").write_text("not Markdown\n")
    r = run_hook(RELATED, stop_payload(job), env)
    assert (r.returncode, r.stdout) == (0, ""), r.stderr
    (call,) = doc_calls(job)
    assert call["argv"] == [DOC_SCRIPT, "--strict", "README.md", "docs/guides/new.md"]
    assert call["cwd"] == str(job["wt"])
    rep = report(job)
    # review nit 2: line 1 says the doc check ran and passed
    assert rep.splitlines()[0] == ("RELATED: SKIPPED no changed file maps to a test; "
                                   "doc-snippets passed on 2 file(s)")
    assert ("## doc-snippets\n\n```\n(in <worktree>) python3 -I scripts/docs/check_doc_snippets.py --strict "
            "README.md docs/guides/new.md\n```\nExit: 0\n") in rep
    assert not job["log"].exists()  # docs only: no pytest
    r = run_check("--check-staged", JOB, env=env, cwd=job["wt"])
    assert r.returncode == 0, r.stdout + r.stderr
    assert r.stdout.splitlines()[0].endswith("; doc-snippets passed on 2 file(s)")
    assert len(doc_calls(job)) == 2
    # a code change too: GREEN, with nothing added
    change_foo(job)
    r = run_check("--check-staged", JOB, env=env, cwd=job["wt"])
    assert r.returncode == 0 and r.stdout.splitlines()[0] == "RELATED: GREEN", r.stdout + r.stderr


def test_goo841_a_failing_doc_check_fails_the_gate(job):
    """A snippet that does not parse is RED, as a failing test is: the
    builder is sent back with the check's output, and --check exits 1."""
    env = doc_job(job)
    change_foo(job)
    (job["wt"] / "docs" / "api").mkdir(parents=True)
    (job["wt"] / "docs" / "api" / "bad.md").write_text(BAD_SNIPPET)
    r = run_hook(RELATED, stop_payload(job), env)
    out = json.loads(r.stdout)
    assert out["decision"] == "block"
    assert "--- doc-snippets (exit 1), last 40 lines ---" in out["reason"]
    assert "docs/api/bad.md:4: python: invalid syntax" in out["reason"]
    assert "(in <worktree>) python3" not in out["reason"]  # no standalone rerun: --check
    rep = report(job)
    assert rep.splitlines()[0] == "RELATED: RED"
    assert "## backend" in rep and "## doc-snippets" in rep and "Failure tail:" in rep
    assert doc_calls(job)[0]["argv"] == [DOC_SCRIPT, "--strict", "docs/api/bad.md"]
    # the same tree again: blocked from the report, with the check's tail
    r = run_hook(RELATED, stop_payload(job), env)
    out = json.loads(r.stdout)
    assert out["decision"] == "block" and "Nothing changed since the last check" in out["reason"]
    assert "docs/api/bad.md:4: python: invalid syntax" in out["reason"]
    assert len(doc_calls(job)) == 1
    bump_build_md(job)
    r = run_check("--check", JOB, env=env)
    assert r.returncode == 1 and r.stdout.splitlines()[0] == "RELATED: RED", r.stdout + r.stderr
    r = run_check("--check-staged", JOB, env=env, cwd=job["wt"])
    assert r.returncode == 1, r.stdout + r.stderr
    # fixed: GREEN
    (job["wt"] / "docs" / "api" / "bad.md").write_text("# API\n")
    r = run_check("--check-staged", JOB, env=env, cwd=job["wt"])
    assert r.returncode == 0 and r.stdout.splitlines()[0] == "RELATED: GREEN", r.stdout + r.stderr


def test_goo841_no_doc_change_runs_no_doc_check(job):
    env = doc_job(job)
    change_foo(job)
    (job["wt"] / "docs" / "readme.md").write_text("y\n")
    r = run_hook(RELATED, stop_payload(job), env)
    assert (r.returncode, r.stdout) == (0, ""), r.stderr
    rep = report(job)
    assert rep.splitlines()[0] == "RELATED: GREEN" and "## doc-snippets" not in rep
    assert not doc_calls(job)


def test_goo841_a_profile_without_the_key_runs_no_doc_check(job):
    """No doc_snippets key (or no nous.json at all): as before GOO-841. A
    malformed key fails the gate: the hook cannot tell what to run."""
    env = doc_job(job, key=False)
    (job["wt"] / "README.md").write_text(BAD_SNIPPET)
    r = run_check("--check-staged", JOB, env=env, cwd=job["wt"])
    assert r.returncode == 0, r.stdout + r.stderr
    assert r.stdout.splitlines()[0] == "RELATED: SKIPPED no changed file maps to a test"
    assert "## doc-snippets" not in report(job) and not doc_calls(job)
    prof = json.loads((REPOS / "nous.json").read_text())
    prof["related_tests"]["doc_snippets"]["script"] = "../x.py"
    (job["home"] / "repos" / "nous.json").write_text(json.dumps(prof))
    r = run_check("--check", JOB, env=env)
    assert r.returncode == 1, r.stdout + r.stderr
    assert r.stdout.splitlines()[0] == ("RELATED: SKIPPED repo profile nous has a malformed "
                                        "related_tests doc_snippets")
    assert not doc_calls(job)


def test_goo841_a_checkout_without_the_script_skips_the_check(job):
    """A job on a base older than the check: reported as skipped, with the
    reason, and no gate fails on it."""
    env = doc_job(job, script=False)
    change_foo(job)
    (job["wt"] / "README.md").write_text(BAD_SNIPPET)
    r = run_hook(RELATED, stop_payload(job), env)
    assert (r.returncode, r.stdout) == (0, ""), r.stderr
    rep = report(job)
    assert rep.splitlines()[0] == ("RELATED: SKIPPED doc-snippets: scripts/docs/check_doc_snippets.py "
                                   "is not on the job's base")
    assert "Exit: SKIPPED (scripts/docs/check_doc_snippets.py is not on the job's base)" in rep
    assert "Exit: 0" in rep  # the backend tests still ran
    for mode in ("--check", "--check-staged"):
        bump_build_md(job)
        r = run_check(mode, JOB, env=env, cwd=job["wt"])
        assert r.returncode == 0, mode + r.stdout + r.stderr
    assert not doc_calls(job)
    mod = load("frt_goo841_exit", RELATED)
    clean = "LINT: CLEAN 1 python, 0 frontend file(s)"
    missing = "doc-snippets: scripts/docs/check_doc_snippets.py is not on the job's base"
    for first, want in ((f"RELATED: SKIPPED {missing}", 0),
                        (f"RELATED: SKIPPED no changed file maps to a test; {missing}", 0),
                        (f"RELATED: SKIPPED backend: no job venv; {missing}", 1),
                        ("RELATED: SKIPPED doc-snippets: timed out or did not start", 1),
                        ("RELATED: SKIPPED doc-snippets:  is not on the job's base", 1),
                        ("RELATED: SKIPPED no changed file maps to a test; doc-snippets passed on 3 file(s)", 0),
                        ("RELATED: SKIPPED no changed file maps to a test; doc-snippets passed on 0 file(s)", 1),
                        ("RELATED: SKIPPED no changed file maps to a test; doc-snippets: failed only in blocks "
                         "this change did not touch: docs/api/x.md:4", 0),
                        ("RELATED: SKIPPED doc-snippets: failed only in blocks this change did not touch: ", 1),
                        ("RELATED: SKIPPED doc-snippets: x.py is not in this checkout", 1)):
        assert mod.check_exit(first, clean, staged=True) == want, first


# ---- review M1: failures in blocks the change did not touch are not the job's

OLD_DOC = "docs/engineering/verification.md"
# a doc whose python block already fails on the base (line 4), then a bash block
OLD_BODY = "# Verification\n\n```python\ndef f(:\n```\n\nText.\n\n```bash\necho ok\n```\n"


def commit_base(j, files: dict) -> None:
    """Commit `files` on the job's base (origin/develop moves with it)."""
    for rel, text in files.items():
        (j["wt"] / rel).parent.mkdir(parents=True, exist_ok=True)
        (j["wt"] / rel).write_text(text)
    git(j["wt"], "add", "-A")
    git(j["wt"], "commit", "-qm", "base docs")
    git(j["wt"], "update-ref", "refs/remotes/origin/develop", "HEAD")


def test_goo841_doc_blocks_and_touched_lines():
    mod = load("frt_goo841_blocks", RELATED)
    text = "a\n```python\nx\n```\n````md\n```\n````\n```py`x`\n~~~\nopen"
    assert mod.fenced_blocks(text) == [(2, 4), (5, 7), (9, 11)]  # unclosed: to the end
    assert mod.touched_lines("@@ -1 +1 @@\n-a\n+b\n@@ -3,0 +4,2 @@\n+c\n+d\n") == {1, 4, 5}
    assert mod.touched_lines("@@ -5,2 +4,0 @@\n-x\n-y\n") == {4, 5}  # a deletion: both sides
    for diff in ("", "Binary files a/x.md and b/x.md differ\n", "old mode 100644\nnew mode 100755\n"):
        assert mod.touched_lines(diff) is None
    fails, odd = mod.doc_failures("doc-snippets: a.md: 1 checked\na.md:4: python: bad\nb:c.md:2: bash: x\n"
                                  "Traceback (most recent call last):\n\ndoc-snippets: 2 file(s)\n",
                                  ["a.md", "b:c.md"])
    assert fails == [("a.md", 4, "a.md:4: python: bad"), ("b:c.md", 2, "b:c.md:2: bash: x")]
    assert odd == ["Traceback (most recent call last):"]


def test_goo841_old_failure_in_an_untouched_block_is_not_the_jobs(job):
    """Review M1: a doc that already fails on the base no longer makes every
    job that touches it RED; the failure is reported as a passing reason."""
    env = doc_job(job)
    commit_base(job, {OLD_DOC: OLD_BODY})
    (job["wt"] / OLD_DOC).write_text(OLD_BODY + "\nA new sentence.\n")
    r = run_hook(RELATED, stop_payload(job), env)
    assert (r.returncode, r.stdout) == (0, ""), r.stderr
    rep = report(job)
    assert rep.splitlines()[0] == ("RELATED: SKIPPED no changed file maps to a test; doc-snippets: failed only "
                                   f"in blocks this change did not touch: {OLD_DOC}:4")
    assert "Exit: 1 (failed only in blocks this change did not touch)" in rep and "Failure tail:" not in rep
    # a change inside another block of that doc still leaves the old failure alone
    (job["wt"] / OLD_DOC).write_text(OLD_BODY.replace("echo ok", "echo fine"))
    for mode in ("--check", "--check-staged"):
        r = run_check(mode, JOB, env=env, cwd=job["wt"])
        assert r.returncode == 0, mode + r.stdout + r.stderr
        assert r.stdout.splitlines()[0].endswith(f"did not touch: {OLD_DOC}:4"), r.stdout


def test_goo841_lines_inserted_above_an_old_block_leave_it_old(job):
    """Review round 2, item 5: prose and a new good block above a block that
    already fails move it down; it is still that block, so still old."""
    env = doc_job(job)
    commit_base(job, {OLD_DOC: OLD_BODY})
    (job["wt"] / OLD_DOC).write_text(OLD_BODY.replace(
        "# Verification\n\n", "# Verification\n\nA new intro.\n\n```python\nx = 1\n```\n\n"))
    for mode in ("--check", "--check-staged"):
        bump_build_md(job)
        r = run_check(mode, JOB, env=env, cwd=job["wt"])
        assert r.returncode == 0, mode + r.stdout + r.stderr
        assert r.stdout.splitlines()[0].endswith(f"did not touch: {OLD_DOC}:10"), r.stdout


def test_goo841_an_old_failure_in_a_doc_named_with_a_semicolon_is_red(job):
    """Review round 2, item 6: line 1's reasons are split on "; ", so the
    commit gate could not read an old failure in such a doc and refused it
    while the hook and --check passed it. Every gate now agrees: RED."""
    env = doc_job(job)
    odd = "docs/api/a; b.md"
    commit_base(job, {odd: OLD_BODY})
    (job["wt"] / odd).write_text(OLD_BODY + "\nA new sentence.\n")
    r = run_hook(RELATED, stop_payload(job), env)
    out = json.loads(r.stdout)
    assert out["decision"] == "block" and f"- doc-snippets: {odd}:4: python: invalid syntax" in out["reason"]
    for mode in ("--check", "--check-staged"):
        bump_build_md(job)
        r = run_check(mode, JOB, env=env, cwd=job["wt"])
        assert r.returncode == 1 and r.stdout.splitlines()[0] == "RELATED: RED", mode + r.stdout + r.stderr


def test_goo841_failure_in_a_block_the_job_changed_is_red(job):
    env = doc_job(job)
    commit_base(job, {OLD_DOC: OLD_BODY})
    # a line added inside the failing block
    (job["wt"] / OLD_DOC).write_text(OLD_BODY.replace("def f(:\n", "x = 1\ndef f(:\n"))
    r = run_hook(RELATED, stop_payload(job), env)
    out = json.loads(r.stdout)
    assert out["decision"] == "block" and f"- doc-snippets: {OLD_DOC}:5: python: invalid syntax" in out["reason"]
    assert report(job).splitlines()[0] == "RELATED: RED"
    r = run_check("--check-staged", JOB, env=env, cwd=job["wt"])
    assert r.returncode == 1 and r.stdout.splitlines()[0] == "RELATED: RED", r.stdout + r.stderr
    # a line deleted inside it: the lines on both sides count as touched
    commit_base(job, {OLD_DOC: OLD_BODY.replace("def f(:\n", "x = 1\ndef f(:\n")})
    (job["wt"] / OLD_DOC).write_text(OLD_BODY)
    r = run_check("--check-staged", JOB, env=env, cwd=job["wt"])
    assert r.returncode == 1 and r.stdout.splitlines()[0] == "RELATED: RED", r.stdout + r.stderr


def test_goo841_base_blocks_match_whole_blocks_with_counts():
    """Review round 2, item 1: a block is old only when its text, fence to
    fence, is a block of the base doc; a second copy of one is not."""
    mod = load("frt_goo841_base_blocks", RELATED)
    was = "# A\n\n```python\ndef f(:\n```\n"
    assert mod.base_blocks(was, was) == [(3, 5)]
    # copied: only the first copy matches the one base block
    assert mod.base_blocks("# A\n\n```python\ndef f(:\n```\n\n```python\ndef f(:\n```\n", was) == [(3, 5)]
    # the same lines inside an outer fence on the base are no block of it
    wrapped = "# A\n\n``````markdown\n```python\ndef f(:\n```\n``````\n"
    assert mod.base_blocks("# A\n\nExample:\n```python\ndef f(:\n```\n``````\n", wrapped) == []
    assert mod.base_blocks("# A\n\n```python\ndef f(:\n```\n", "# A\n\n```py\ndef f(:\n```\n") == []


WRAPPED = "# V\n\n``````markdown\n```python\ndef f(:\n```\n``````\n"
HIDDEN = "# V\n~~~text\nSome text.\n\n```python\ndef f(:\n```\n~~~\n"


@pytest.mark.parametrize("was, now", [
    (WRAPPED, WRAPPED.replace("``````markdown\n", "Example:\n")),  # unwrapped: the outer opener is prose now
    (HIDDEN, HIDDEN.replace("~~~text\n", "")),  # the wrapper's opener is deleted
], ids=["unwrap", "deleted-wrapper"])
def test_goo841_a_fence_the_job_changed_around_an_old_block_is_red(job, was, now):
    """Review round 2, item 1: the job rewrites or deletes a fence outside
    the failing block, so the check now reads lines that were no block on
    the base. The diff touches no line of that block, but the failure is
    the job's."""
    env = doc_job(job)
    commit_base(job, {OLD_DOC: was})
    (job["wt"] / OLD_DOC).write_text(now)
    r = run_hook(RELATED, stop_payload(job), env)
    out = json.loads(r.stdout)
    assert out["decision"] == "block" and f"- doc-snippets: {OLD_DOC}:5: python: invalid syntax" in out["reason"]
    assert report(job).splitlines()[0] == "RELATED: RED"
    for mode in ("--check", "--check-staged"):
        bump_build_md(job)
        r = run_check(mode, JOB, env=env, cwd=job["wt"])
        assert r.returncode == 1 and r.stdout.splitlines()[0] == "RELATED: RED", mode + r.stdout + r.stderr


def test_goo841_a_lone_cr_does_not_shift_a_failure_into_an_old_block(job):
    """Review round 2, item 2: the check reads a doc with universal newlines,
    so a lone `\r` ends a line for it but not for git's diff. The gate
    numbers blocks as the check does, so the new failing block is found."""
    env = doc_job(job)
    commit_base(job, {OLD_DOC: "# T\n\nprose\n\n```python\nx = 1\n```\n"})
    (job["wt"] / OLD_DOC).write_bytes(b"# T\n\nprose\r\r\r\r\n```python\ndef f(:\n```\n\n```python\nx = 1\n```\n")
    r = run_hook(RELATED, stop_payload(job), env)
    out = json.loads(r.stdout)
    assert out["decision"] == "block" and f"- doc-snippets: {OLD_DOC}:8: python: invalid syntax" in out["reason"]
    r = run_check("--check-staged", JOB, env=env, cwd=job["wt"])
    assert r.returncode == 1 and r.stdout.splitlines()[0] == "RELATED: RED", r.stdout + r.stderr
    mod = load("frt_goo841_cr", RELATED)
    assert mod.fenced_blocks("a\r\r```python\r\nx\r```\n") == [(3, 5)]


def test_goo841_a_base_doc_git_cannot_show_is_red(job):
    """Fail closed: when git cannot show the base doc, no failure in the
    doc is old."""
    env = doc_job(job)
    commit_base(job, {OLD_DOC: OLD_BODY})
    (job["wt"] / OLD_DOC).write_text(OLD_BODY + "\nA new sentence.\n")
    r = run_check("--check-staged", JOB, env=env, cwd=job["wt"])
    assert r.returncode == 0, r.stdout + r.stderr  # shown: the failure is old
    wrap = job["root"] / "gitwrap"
    wrap.mkdir()
    (wrap / "git").write_text('#!/bin/sh\nfor a in "$@"; do [ "$a" = cat-file ] && exit 128; done\n'
                              f'exec {shutil.which("git")} "$@"\n')
    (wrap / "git").chmod(0o755)
    env = dict(env, PATH=f"{wrap}{os.pathsep}{os.environ['PATH']}")
    r = run_check("--check-staged", JOB, env=env, cwd=job["wt"])
    assert r.returncode == 1 and r.stdout.splitlines()[0] == "RELATED: RED", r.stdout + r.stderr
    assert f"{OLD_DOC}:4: python: invalid syntax" in report(job)


def test_goo841_failure_in_a_new_doc_is_red(job):
    """Every failure in a doc the change adds is its own, committed or not
    (the untracked case: test_goo841_a_failing_doc_check_fails_the_gate)."""
    env = doc_job(job)
    (job["wt"] / "docs" / "guides").mkdir(parents=True)
    (job["wt"] / "docs" / "guides" / "new.md").write_text("intro\n" + OLD_BODY)
    git(job["wt"], "add", "-A")
    git(job["wt"], "commit", "-qm", "new doc")
    r = run_check("--check-staged", JOB, env=env, cwd=job["wt"])
    assert r.returncode == 1 and r.stdout.splitlines()[0] == "RELATED: RED", r.stdout + r.stderr
    assert "docs/guides/new.md:5: python: invalid syntax" in report(job)


def test_goo841_an_output_line_the_gate_cannot_place_is_red(job):
    """Fail closed: an output line that is neither a summary nor a failure of
    a checked file (here a traceback) makes the run the job's."""
    env = dict(doc_job(job), FAKE_DOC_JUNK="Traceback (most recent call last):")
    commit_base(job, {OLD_DOC: OLD_BODY})
    (job["wt"] / OLD_DOC).write_text(OLD_BODY + "\nA new sentence.\n")
    r = run_check("--check-staged", JOB, env=env, cwd=job["wt"])
    assert r.returncode == 1 and r.stdout.splitlines()[0] == "RELATED: RED", r.stdout + r.stderr
    assert "Traceback (most recent call last):" in report(job)


def test_goo841_a_change_that_deletes_the_script_is_red(job):
    """Review M2: the base has the check script and the change deletes (or
    moves) it: that is not an older base, so the run is RED with the reason,
    never the passing skip."""
    env = doc_job(job)
    git(job["wt"], "rm", "-q", DOC_SCRIPT)
    (job["wt"] / "docs" / "api").mkdir(parents=True)
    (job["wt"] / "docs" / "api" / "bad.md").write_text(BAD_SNIPPET)
    r = run_check("--check-staged", JOB, env=env, cwd=job["wt"])
    assert r.returncode == 1 and r.stdout.splitlines()[0] == "RELATED: RED", r.stdout + r.stderr
    rep = report(job)
    assert ("Exit: not-run (scripts/docs/check_doc_snippets.py is on the job's base but not in this checkout: "
            "the change deleted or moved it)") in rep
    assert not doc_calls(job)
    # moved elsewhere: the same
    git(job["wt"], "reset", "-q", "HEAD", "--", DOC_SCRIPT)
    (job["wt"] / "scripts" / "docs").mkdir(parents=True, exist_ok=True)
    (job["wt"] / "scripts" / "docs" / "moved.py").write_text(FAKE_DOC_CHECK)
    r = run_check("--check", JOB, env=env)
    assert r.returncode == 1 and r.stdout.splitlines()[0] == "RELATED: RED", r.stdout + r.stderr


# ---- review L3


def test_goo841_an_unreadable_nous_profile_fails_the_gate(job):
    """No nous.json is NOUS as before; one that cannot be read fails the
    gate, as any unreadable profile does: the hook cannot tell whether the
    doc check should run."""
    env = doc_job(job)
    change_foo(job)
    (job["home"] / "repos" / "nous.json").write_text("{")
    r = run_check("--check", JOB, env=env)
    assert r.returncode == 1, r.stdout + r.stderr
    assert r.stdout.splitlines()[0] == "RELATED: SKIPPED repo profile nous cannot be read (JSONDecodeError)"
    assert not job["log"].exists() and not doc_calls(job)


def test_goo841_a_doc_check_past_its_timeout_fails_the_gate(job):
    env = dict(doc_job(job), FAKE_DOC_SLEEP="30")
    prof = json.loads((job["home"] / "repos" / "nous.json").read_text())
    prof["related_tests"]["doc_snippets"]["timeout"] = 1
    (job["home"] / "repos" / "nous.json").write_text(json.dumps(prof))
    (job["wt"] / "README.md").write_text("# NOUS, edited\n")
    t0 = time.monotonic()
    r = run_check("--check-staged", JOB, env=env, cwd=job["wt"])
    assert time.monotonic() - t0 < 20
    assert r.returncode == 1, r.stdout + r.stderr
    assert r.stdout.splitlines()[0] == ("RELATED: SKIPPED no changed file maps to a test; "
                                        "doc-snippets: timed out or did not start")
    assert "## doc-snippets" in report(job) and "Exit: none (timed out or did not start)" in report(job)
    assert len(doc_calls(job)) == 1  # it started, and was stopped
    r = run_check("--check", JOB, env=env)
    assert r.returncode == 1, r.stdout + r.stderr


def test_goo841_a_deleted_doc_is_not_passed_to_the_check(job):
    env = doc_job(job)
    commit_base(job, {"docs/guides/old.md": OLD_BODY, "docs/api/gone.md": "x\n"})
    git(job["wt"], "rm", "-q", "docs/guides/old.md")
    (job["wt"] / "docs" / "api" / "gone.md").unlink()  # deleted, not staged
    (job["wt"] / "README.md").write_text("# NOUS, edited\n")
    r = run_check("--check-staged", JOB, env=env, cwd=job["wt"])
    assert r.returncode == 0, r.stdout + r.stderr
    (call,) = doc_calls(job)
    assert call["argv"] == [DOC_SCRIPT, "--strict", "README.md"]
    # only deletions: nothing to check, no run
    git(job["wt"], "checkout", "--", "README.md")
    r = run_check("--check-staged", JOB, env=env, cwd=job["wt"])
    assert r.returncode == 0 and r.stdout.splitlines()[0] == "RELATED: SKIPPED no changed file maps to a test"
    assert len(doc_calls(job)) == 1
