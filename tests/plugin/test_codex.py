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


@pytest.mark.parametrize("guard", ["gh-guard", "linear-guard"])
def test_codex_guard_timeout_matches_claude_code(guard):
    # GOO-1049: the gh-guard hook's timeout leaves the guard's start and exit
    # room after its own deadline; Codex lets the tool run on a hook timeout
    # (it has no onFailure), so its gh-guard hook gets the same timeout as
    # the Claude Code entries in payload/settings/factory-hooks.json.
    # GOO-1054: linear-guard's too.
    src = json.loads((ROOT / "payload/settings/factory-hooks.json").read_text())["hooks"]
    claude = {k["timeout"] for e in src["PreToolUse"] for k in e["hooks"] if guard in k["command"]}
    groups = json.loads((ROOT / "codex/hooks.json").read_text())["hooks"]["PreToolUse"]
    codex = {k["timeout"] for g in groups for k in g["hooks"] if guard in k["command"]}
    assert len(claude) == 1 and codex == claude, (codex, claude)


@pytest.mark.parametrize("prefix", ["mcp__linear__", "mcp__codex_apps__linear_", "mcp__codex_apps__linear__"])
def test_native_linear_guard(tmp_path, prefix):
    root = "fac70a11-c393-4a2d-b646-9f600beec4ef"
    for args, denied in (({"body": "Factory job started."}, False), ({"body": "Owner: approve it"}, True),
                         ({"body": "retry", "parentId": root}, True),
                         ({"body": "Edit question", "id": root}, True),
                         ({"body": "comment", "parentId": "other"}, False)):
        result = hook(tmp_path, "PreToolUse", prefix + "save_comment", args)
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
    # A factory PR is merged, or marked ready, only by the helper, which checks
    # F evidence on its head first (as gh-guard denies `gh pr merge|ready`,
    # `gh pr merge --auto` and `gh pr ready --undo`).
    ("merge_pull_request", {"pr_number": 12}, True),
    ("merge_pull_request", {"pr_number": 12, "merge_method": "squash"}, True),
    ("merge_pull_request", {"pr_number": 70}, True),  # head factory/other, found by lookup
    ("merge_pull_request", {"pr_number": 99}, True),  # the lookup fails
    ("merge_pull_request", {"pr_number": 67}, False),
    ("merge_pull_request", {"pr_number": 67, "commit_title": "Merge feature"}, False),
    ("update_pull_request", {"pr_number": 12, "state": "closed"}, False),
    # The connector's own tools for ready, draft and auto-merge changes
    # (review of the Codex merge gate: none of them was hooked).
    ("mark_pull_request_ready_for_review", {"pr_number": 12}, True),
    ("mark_pull_request_ready_for_review", {"pr_number": 70}, True),
    ("mark_pull_request_ready_for_review", {"pr_number": 99}, True),
    ("mark_pull_request_ready_for_review", {"pr_number": 67}, False),
    ("convert_pull_request_to_draft", {"pr_number": 12}, True),
    ("convert_pull_request_to_draft", {"pr_number": 99}, True),
    ("convert_pull_request_to_draft", {"pr_number": 67}, False),
    ("enable_auto_merge", {"pr_number": 12, "merge_method": "squash"}, True),
    ("enable_auto_merge", {"pr_number": 70}, True),
    ("enable_auto_merge", {"pr_number": 99, "merge_method": None}, True),
    ("enable_auto_merge", {"pr_number": 67, "merge_method": "merge"}, False),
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
  "pr view") case "$3" in
      70) echo '{"headRefName":"factory/other"}' ;;
      99) exit 1 ;;
      *) echo '{"headRefName":"feature"}' ;;
    esac ;;
  *) exit 1 ;;
esac
""")
    gh.chmod(0o755)
    if action != "dismiss_pull_request_review":
        args = {"repository_full_name": "org/repo", **args}
    result = hook(tmp_path, "PreToolUse", "mcp__codex_apps__github_" + action, args)
    assert result.returncode == (2 if denied else 0), result.stderr
    if denied and action in {"merge_pull_request", "enable_auto_merge",
                             "mark_pull_request_ready_for_review", "convert_pull_request_to_draft"}:
        assert "F evidence" in result.stderr, result.stderr


def start_owner_bridge(home, forms=True, fixture=True):
    manifest = json.loads((ROOT / ".codex-plugin/plugin.json").read_text())
    servers = json.loads((ROOT / manifest["mcpServers"]).read_text())["mcpServers"]
    assert set(servers) == {"factory-owner"} and not (ROOT / ".mcp.json").exists()
    server = servers["factory-owner"]
    assert set(server) == {"command", "args", "cwd", "tool_timeout_sec"}
    assert server["tool_timeout_sec"] >= 120
    if fixture:
        # Only the test home is visible. No installed runtime, network, host
        # credentials or grant to act on a real job.
        runtime = home / ".claude/factory/bin/factory"
        runtime.parent.mkdir(parents=True)
        runtime.write_text("""
import sys
def codex_choice(job, thread, elicit):
    assert job == "Example.2" and thread == "00000000-0000-4000-8000-000000000001"
    print("private diagnostic")
    print("private diagnostic", file=sys.stderr)
    answer = elicit({"message": "Question for " + job, "requestedSchema": {
        "type": "object", "properties": {"custom": {"type": "string"}}, "required": ["custom"]}})
    if answer == {"action": "accept", "content": {"custom": "private decision"}}:
        return {"job": job, "status": "saved"}
    return {"job": job, "status": "cancelled"}
""")
    proc = subprocess.Popen([server["command"], *server["args"]], cwd=ROOT / server["cwd"],
                            env={"HOME": str(home), "PATH": os.defpath}, text=True,
                            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    caps = {"elicitation": {"form": {}}} if forms else {}
    bridge_send(proc, id=1, method="initialize", params={"capabilities": caps, "protocolVersion": "2025-06-18"})
    assert bridge_recv(proc)["result"]["capabilities"] == {"tools": {}}
    bridge_send(proc, method="notifications/initialized")
    bridge_send(proc, id=2, method="tools/list")
    tool, = bridge_recv(proc)["result"]["tools"]
    assert tool["name"] == "ask_owner"
    schema = tool["inputSchema"]
    assert set(schema["properties"]) == {"job"} and schema["required"] == ["job"]
    assert not schema["additionalProperties"]
    return proc


def bridge_send(proc, **params):
    proc.stdin.write(json.dumps({"jsonrpc": "2.0", **params}) + "\n")
    proc.stdin.flush()


def bridge_recv(proc):
    import select
    assert select.select([proc.stdout], [], [], 10)[0], "Codex choice request timed out"
    line = proc.stdout.readline()
    assert "private" not in line
    return json.loads(line)


def bridge_call(proc, args=None, meta=True, call=3):
    params = {"name": "ask_owner", "arguments": {"job": "Example.2"} if args is None else args}
    if meta:
        params["_meta"] = {"threadId": "00000000-0000-4000-8000-000000000001"}
    bridge_send(proc, id=call, method="tools/call", params=params)


def bridge_status(proc):
    response = bridge_recv(proc)
    assert response["id"] == 3
    return json.loads(response["result"]["content"][0]["text"])["status"]


@pytest.mark.parametrize("outcome", ["accept", "decline", "cancel", "interrupted", "error"])
def test_codex_owner_bridge_only_uses_correlated_response(tmp_path, outcome):
    with start_owner_bridge(tmp_path) as proc:
        bridge_call(proc)
        form = bridge_recv(proc)
        assert form["method"] == "elicitation/create" and "Example.2" in form["params"]["message"]
        result = {"action": "accept", "content": {"custom": "private decision"}}
        bridge_send(proc, id="old", result=result)
        bridge_send(proc, id=7, method="ping")
        assert bridge_recv(proc) == {"jsonrpc": "2.0", "id": 7, "result": {}}
        bridge_call(proc, call=8)
        assert bridge_recv(proc)["error"]["code"] == -32000
        if outcome == "interrupted":
            bridge_send(proc, method="notifications/cancelled", params={"requestId": 3})
            bridge_send(proc, id=form["id"], result=result)
        elif outcome == "error":
            bridge_send(proc, id=form["id"], error={"code": -1, "message": "private decision"})
        else:
            bridge_send(proc, id=form["id"], result=dict(result, action=outcome))
        assert bridge_status(proc) == ("saved" if outcome == "accept" else "cancelled")
        proc.stdin.close()
        assert proc.wait(timeout=10) == 0 and proc.stderr.read() == proc.stdout.read() == ""


@pytest.mark.parametrize("args, forms, meta, fixture, expected", [
    ({"job": "Example.2", "answer": "private decision"}, True, True, True, "rejected"),
    ({"job": "../Example.2"}, True, True, True, "rejected"),
    ({"job": "a" * 122}, True, True, True, "rejected"),
    ({"job": "Example.2\n"}, True, True, True, "rejected"),
    ({}, True, True, True, "rejected"),
    (None, False, True, True, "rejected"),
    (None, True, False, True, "rejected"),
    (None, True, True, False, "unconfirmed"),
])
def test_codex_owner_bridge_no_fallback_to_model_input(tmp_path, args, forms, meta, fixture, expected):
    with start_owner_bridge(tmp_path, forms, fixture) as proc:
        bridge_call(proc, args, meta)
        assert bridge_status(proc) == expected
        proc.stdin.close()
        assert proc.wait(timeout=10) == 0 and proc.stderr.read() == proc.stdout.read() == ""


def test_codex_picker_uses_the_shared_dependency_pass():
    skill = (ROOT / "codex/skills/swe-factory/SKILL.md").read_text()
    assert "`F --read-only shortlist --with-dependencies --compact` once" in skill
    assert "`scopePreview`" in skill and "fetch the full issue" in skill
    assert "`max_output_tokens`" in skill
    assert "final `complete` count" in " ".join(skill.split())
    assert "`F --read-only claimable`" not in skill


def test_owner_tool_workflow_never_requests_an_answer_as_an_argument():
    skill = (ROOT / "codex/skills/swe-factory/SKILL.md").read_text()
    section = skill.split("- `answers [<id>]`", 1)[1].split("\n- ", 1)[0]
    assert "`ask_owner` with just the exact job ID" in section
    assert "Never use it from an unattended pass" in section
    for status in ("saved", "applied", "pending", "superseded", "unconfirmed"):
        assert f"`{status}`" in section
    assert "without quoting the owner" in section
    assert "SENSITIVE" in section and "owner's terminal" in section


def test_blocked_retry_stops_before_a_dialog_or_reply_link():
    for path, prompt in (("payload/skills/swe-factory/job.md", "1. Run `F chat-ready`"),
                         ("codex/skills/swe-factory/SKILL.md", "`ask_owner` with just the exact job ID")):
        text = " ".join((ROOT / path).read_text().split())
        rule = text.split("Before requesting a DEFECT retry", 1)[1].split(prompt, 1)
        assert len(rule) == 2 and "open `blockedBy` issue" in rule[0]
        assert "no independent decision" in rule[0]
        assert "No dialog, Reply link, repost, retry request or claim about a saved answer" in rule[0]
