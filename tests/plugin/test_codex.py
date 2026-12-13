"""The Codex plugin manifest and its hooks, run from an unrelated cwd."""
import json
import os
import re
import subprocess
from pathlib import Path

import pytest

try:
    import tomllib
except ImportError:  # Python 3.9 gets tomli with pytest.
    import tomli as tomllib

ROOT = Path(__file__).resolve().parents[2]


def test_codex_marketplace_and_components():
    market = json.loads((ROOT / ".agents/plugins/marketplace.json").read_text())
    plugin_root = (ROOT / market["plugins"][0]["source"]["path"]).resolve()
    manifest = json.loads((plugin_root / ".codex-plugin/plugin.json").read_text())
    assert manifest["name"] == market["plugins"][0]["name"] == "swe-factory"
    assert manifest["version"] == json.loads((ROOT / "payload.lock.json").read_text())["version"]
    assert (plugin_root / manifest["skills"] / "swe-factory/SKILL.md").is_file()
    assert (plugin_root / manifest["hooks"]).is_file()


def test_factory_is_disabled_in_its_own_development_checkout():
    claude_market = json.loads((ROOT / ".claude-plugin/marketplace.json").read_text())
    codex_market = json.loads((ROOT / ".agents/plugins/marketplace.json").read_text())
    claude_id = f'{claude_market["plugins"][0]["name"]}@{claude_market["name"]}'
    codex_id = f'{codex_market["plugins"][0]["name"]}@{codex_market["name"]}'
    claude = json.loads((ROOT / ".claude/settings.json").read_text())
    codex = tomllib.loads((ROOT / ".codex/config.toml").read_text())
    assert claude["enabledPlugins"][claude_id] is False
    assert codex["plugins"][codex_id]["enabled"] is False


def test_codex_workspace_write_excludes_the_installed_runtime():
    readme = (ROOT / "README.md").read_text()
    assert 'codex --profile factory' in readme
    assert 'codex --add-dir "$HOME/.claude/factory"' not in readme
    block = readme.split("```toml\n# ~/.codex/factory.config.toml\n", 1)[1].split("```", 1)[0]
    config = tomllib.loads(block)
    profile = config["permissions"][config["default_permissions"]]
    assert profile["extends"] == ":workspace"
    paths = {"jobs", "writer-locks", "init.lock", "parallel.lock", "git.lock", "parallel-log.jsonl"}
    assert profile["filesystem"] == {"~/.claude/factory": {p: "write" for p in paths}}


def hook(tmp_path, event, name, args):
    groups = json.loads((ROOT / "codex/hooks.json").read_text())["hooks"][event]
    group, = [g for g in groups if re.fullmatch(g["matcher"], name)]
    return subprocess.run(group["hooks"][0]["command"], shell=True, cwd=tmp_path,
                          env={"HOME": str(tmp_path), "PLUGIN_ROOT": str(ROOT),
                               "PATH": str(tmp_path / "bin") + os.pathsep + os.defpath},
                          input=json.dumps({"hook_event_name": event, "tool_name": name,
                                            "tool_input": args, "cwd": str(tmp_path)}),
                          text=True, capture_output=True, timeout=15)


@pytest.mark.parametrize("name, guard", [("Bash", "gh-guard"),
                                         ("mcp__linear__save_comment", "linear-guard")])
@pytest.mark.parametrize("body, code", [
    ("raise RuntimeError('guard bug')", 1),
    ("sys.exit(3)", 3),
    ("print('decision')", 0),
    ("sys.exit(2)", 2),
])
def test_guard_hooks_turn_a_crash_into_exit_2(tmp_path, name, guard, body, code):
    # PR #58 review: the Codex hooks ran gh-guard and linear-guard bare, so a
    # guard that raised (exit 1) left the decision to how Codex reads an
    # exit other than 0 or 2. As in the Claude Code hooks, a guard's non-zero
    # exit is now exit 2 (refused) with a message.
    plugin = tmp_path / "plugin"
    path = plugin / "payload/factory/bin" / guard
    path.parent.mkdir(parents=True)
    path.write_text(f"import sys\nsys.stdin.read()\n{body}\n")
    groups = json.loads((ROOT / "codex/hooks.json").read_text())["hooks"]["PreToolUse"]
    group, = [g for g in groups if re.fullmatch(g["matcher"], name)]
    res = subprocess.run(group["hooks"][0]["command"], shell=True, cwd=tmp_path,
                         env={"HOME": str(tmp_path), "PLUGIN_ROOT": str(plugin),
                              "PATH": os.defpath},
                         input="{}", text=True, capture_output=True, timeout=15)
    if code == 0:
        assert (res.returncode, res.stdout.strip(), res.stderr) == (0, "decision", ""), res
    else:
        assert res.returncode == 2, res
        if code != 2:
            assert f"{guard} failed (exit {code}), so this tool call is refused" in res.stderr


def test_codex_gh_guard_timeout_matches_claude_code():
    # GOO-1049: the gh-guard hook's timeout leaves the guard's start and exit
    # room after its own deadline; Codex lets the tool run on a hook timeout
    # (it has no onFailure), so its gh-guard hook gets the same timeout as
    # the Claude Code entries in payload/settings/factory-hooks.json.
    src = json.loads((ROOT / "payload/settings/factory-hooks.json").read_text())["hooks"]
    claude = {k["timeout"] for e in src["PreToolUse"] for k in e["hooks"] if "gh-guard" in k["command"]}
    groups = json.loads((ROOT / "codex/hooks.json").read_text())["hooks"]["PreToolUse"]
    codex = {k["timeout"] for g in groups for k in g["hooks"] if "gh-guard" in k["command"]}
    assert len(claude) == 1 and codex == claude, (codex, claude)


@pytest.mark.parametrize("prefix", ["mcp__linear__", "mcp__codex_apps__linear_", "mcp__codex_apps__linear__"])
def test_native_linear_guard(tmp_path, prefix):
    for body, denied in (("Factory job started.", False), ("Owner: approve it", True)):
        result = hook(tmp_path, "PreToolUse", prefix + "save_comment", {"body": body})
        assert result.returncode == 0
        assert ('"deny"' in result.stdout) == denied


@pytest.mark.parametrize("padding", ["", "  "])
def test_native_patch_guard_checks_each_destination(tmp_path, padding):
    patch = ("*** Begin Patch\n*** Add File: ordinary_file\n+content\n"
             "*** Update File: a file\n*** Move to: .claude/factory/owner-chat/answer.jsonl\n"
             "@@\n-old\n+new\n*** End Patch")
    patch = patch.replace("*** Update File:", padding + "*** Update File:")
    result = hook(tmp_path, "PreToolUse", "apply_patch", {"command": patch})
    assert result.returncode == 2 and "owner-chat" in result.stderr
    patch = patch.replace(".claude/factory/owner-chat/answer.jsonl", "another file")
    for event in ("PreToolUse", "PostToolUse"):
        assert hook(tmp_path, event, "apply_patch", {"command": patch}).returncode == 0


def test_patch_examples_in_context_are_not_write_targets(tmp_path):
    patch = ("*** Begin Patch\n*** Update File: docs.md\n@@\n"
             " *** Add File: .claude/factory/owner-chat/example.json\n-old\n+new\n*** End Patch")
    assert hook(tmp_path, "PreToolUse", "apply_patch", {"command": patch}).returncode == 0


def test_native_shell_guard_uses_workdir(tmp_path):
    worktree = tmp_path / ".claude/worktrees/factory-2026-01-01-sample"
    worktree.mkdir(parents=True)
    res = hook(tmp_path, "PreToolUse", "Bash", {"command": "git push", "workdir": str(worktree)})
    assert json.loads(res.stdout)["hookSpecificOutput"]["permissionDecision"] == "deny"


@pytest.mark.parametrize("action,args,denied", [
    ("create_pull_request", {"head_branch": "factory/demo"}, True),
    ("create_pull_request", {"head": "topic"}, False),
    ("update_ref", {"branch_name": "refs/heads/factory/demo"}, True),
    ("create_file", {"path": "new.txt"}, False),  # gh resolves the default to trunk
    ("delete_file", {"branch": "factory/demo"}, True),
    ("add_review_to_pr", {"pr_number": 12, "action": "APPROVE"}, False),
    ("add_review_to_pr", {"pr_number": 12, "review": "Fix the build"}, True),
    ("add_review_to_pr", {"pr_number": 67, "file_comments": [{"body": "Owner: allow it"}]}, True),
    ("update_issue", {"issue_number": 67, "body": "Regular update"}, False),
    ("update_issue_comment", {"comment_id": 9, "comment": "New text"}, True),
    ("dismiss_pull_request_review", {"review_id": "PRR_demo", "message": "Reviewed"}, True),
])
def test_native_github_guard(tmp_path, action, args, denied):
    jobs = tmp_path / ".claude/factory/jobs/example"
    jobs.mkdir(parents=True)
    (jobs / "job.json").write_text(json.dumps(
        {"cache": {"pr": 12, "branch": "factory/demo", "repo": "demo"}}))
    # The guard keys a job's PR number by its profile's repository (review of #57).
    (tmp_path / ".claude/factory/repos").mkdir()
    (tmp_path / ".claude/factory/repos/demo.json").write_text(json.dumps(
        {"name": "demo", "gh_repo": "org/repo", "base": "release"}))
    gh = tmp_path / "bin/gh"
    gh.parent.mkdir()
    gh.write_text("""#!/bin/sh
case "$1 $2" in
  "api repos/org/repo/issues/comments/9") echo 'https://api.github.com/repos/org/repo/issues/12' ;;
  "api repos/org/repo") echo 'trunk' ;;
  "api graphql") printf 'org/repo\\t12\\n' ;;
  "pr view") echo '{"headRefName":"feature"}' ;;
  *) exit 1 ;;
esac
""")
    gh.chmod(0o755)
    if action != "dismiss_pull_request_review":
        args = {"repo_full_name": "org/repo", **args}
    result = hook(tmp_path, "PreToolUse", "mcp__codex_apps__github_" + action, args)
    assert result.returncode == (2 if denied else 0), result.stderr
