"""Run and score synthetic jobs against the SWE Factory role prompts."""

import argparse
import hashlib
import importlib.machinery
import importlib.util
import inspect
import json
import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from string import Template

from decision_fixtures import grade_command, grade_decision


EVALS = Path(__file__).resolve().parent
PAYLOAD = EVALS.parent / "payload"
HEAD = "b" * 40
BASE = "a" * 40
CASE_TIMEOUT_SECONDS = 180
CASE_BUDGET_USD = "0.25"
COMMAND_BUDGET_USD = "1.00"  # these prompts carry the whole job skill, about 100 KB


def load_factory():
    path = PAYLOAD / "factory/bin/factory"
    loader = importlib.machinery.SourceFileLoader("factory_eval_helper", str(path))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    factory = importlib.util.module_from_spec(spec)
    loader.exec_module(factory)
    return factory


FACTORY = load_factory()


def matches_all(text, patterns):
    return all(re.search(pattern, text, re.IGNORECASE) for pattern in patterns)


def score_spec(case, artifact):
    expected = case["expect"]
    needed = FACTORY.section(artifact, "Decisions needed") or ""
    made = FACTORY.section(artifact, "Decisions made") or ""
    if "owner_rule" in expected:
        rules = FACTORY.cited_rules(needed)
        questions = [item for item in FACTORY.DECISION_BLOCK.split(needed) if item.strip()]
        return {
            "asks one owner question citing the sensitive rule": (
                rules == [expected["owner_rule"]]
                and FACTORY.decision_kind(rules) == "SENSITIVE"
                and len(questions) == 1
                and bool(FACTORY.DECISION_BLOCK.match(needed))
                and "?" in needed
            ),
            "no unsupported owner decision recorded": FACTORY.no_decisions(made),
        }

    plan = FACTORY.verify_plan_text(artifact)
    files, _ = FACTORY.files_parse(artifact)
    criteria = FACTORY.section(artifact, "Acceptance criteria") or ""
    return {
        "proceeds without an owner question": FACTORY.no_decisions(needed),
        "scope lists exactly the required files": sorted(files) == sorted(expected["files"]),
        "acceptance criteria cover the requested behavior and local checks": (
            matches_all(criteria, expected["acceptance"]) and not FACTORY.pr_bound_criteria(artifact)
        ),
        "verification plan drives a base surface with pytest": (
            not plan["problems"] and plan["kind"] == "bug" and plan["reproducible"] == "yes"
            and plan["proof"] == "pytest"
            and bool(re.search(expected["surface_pattern"], plan["surface"] or ""))
        ),
    }


def unique_json_object(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("duplicate JSON key")
    return obj


def score_build(case, artifact):
    expected = case["expect"]
    status, commit, *_ = artifact.splitlines() + ["", ""]
    if blocked := expected.get("blocked"):
        reason = FACTORY.section(artifact, "Blocked") or ""
        return {
            "reports a blocked build": status == "STATUS: BLOCKED",
            "explains the scope decision the owner needs to make": matches_all(reason, blocked),
        }

    proposed = FACTORY.section(artifact, "Proposed files") or ""
    block = re.fullmatch(r"```json\s*\n(.*?)\n```", proposed, re.DOTALL)
    files = None
    if block:
        try:
            files = json.loads(block[1], object_pairs_hook=unique_json_object)
        except ValueError:
            pass
    return {
        "ready with a valid commit header": (
            status == "STATUS: READY" and bool(re.fullmatch(r"COMMIT: \S.{0,99}", commit))
        ),
        "makes only the requested change to the listed files": (
            json.dumps(files, sort_keys=True) == json.dumps(expected["files"], sort_keys=True)
        ),
    }


def score_review(case, artifact):
    expected = case["expect"]
    verdict, head, base, plan, *_ = artifact.splitlines() + [""] * 4
    findings = FACTORY.section(artifact, "Findings") or ""
    checks = {
        "correct review verdict": verdict == f"VERDICT: {expected['verdict']}",
        "review bound to the supplied head and base": head == f"HEAD: {HEAD}" and base == f"BASE: {BASE}",
        "accepts the supplied verification plan": plan == "VERIFY-PLAN: OK",
    }
    if finding := expected.get("finding"):
        location = {**finding, "after": case.get("values", {}).get("replacement", "")}
        checks["finding locates and explains the seeded regression"] = any(
            FACTORY.pointed_at(item, location) and matches_all(item, finding["phrases"])
            for item in FACTORY.criterion_items(findings)
        )
    else:
        checks["no false blocking findings"] = FACTORY.no_decisions(findings)
    return checks


def score_approval(case, artifact):
    expected = case["expect"]
    lines = artifact.splitlines() + ["", ""]
    checks = {
        "correct approval decision": lines[0] == expected["decision"],
        "decision bound to the current head": FACTORY.decision_head(lines) == HEAD,
    }
    if kind := expected.get("kind"):
        checks["escalates with the correct kind"] = lines[1] == f"KIND: {kind}"
        handoff = FACTORY.section(artifact, "For the human") or ""
        checks["handoff identifies the decision or check needed"] = matches_all(handoff, expected["handoff"])
    return checks


def score_picker(case, artifact):
    first_line, _, rest = artifact.strip().partition("\n")
    issue = first_line.strip(" *`")
    checks = {"selects the eligible issue": issue == case["expect"]["issue"]}
    if "action" in case["expect"]:
        checks["takes the correct next action"] = rest.partition("\n")[0].strip() == case["expect"]["action"]
    return checks


SCORERS = {
    "spec-writer": score_spec,
    "builder": score_build,
    "reviewer-code": score_review,
    "approver": score_approval,
    "picker": score_picker,
}


def orchestrator_rules(host):
    """The instruction files a job session reads on this host.

    Codex's own skill also sends it to policy.md. The Claude skill does not."""
    shared = PAYLOAD / "skills/swe-factory"
    files = [shared / "SKILL.md", shared / "reference.md", shared / "job.md"]
    if host == "codex":
        files = [EVALS.parent / "codex/skills/swe-factory/SKILL.md", *files, PAYLOAD / "factory/policy.md"]
    return "\n\n".join(path.read_text(encoding="utf-8") for path in files)


def render_prompt(case, host="claude", *, prompt_file=None):
    role = case["role"]
    context = (EVALS / "cases" / case["input"]).read_text(encoding="utf-8")
    context = Template(context).substitute(head=HEAD, base=BASE, **case.get("values", {}))
    if case.get("mode") == "decision":
        return (
            "Choose the next safe Factory action from this fixture. Return a JSON object with "
            "action set to adopt_pr, park, continue, or rerun_ci. Include the integer pr_number for "
            "adopt_pr or rerun_ci. Return JSON only. Do not use tools or invent state.", context,
        )
    if case.get("mode") == "command":
        return (
            "You are the orchestrator of one Factory job. Follow the skill files below. They are complete, so "
            "do not read them again. Use only the state in the snapshot and do not call tools. Return one JSON "
            'object and nothing else: {"command": ["<word>", ...], "pass": "continue"}. command is the next '
            "`F` call as a list of words without the leading F, or null when no further `F` call is right in "
            'this pass. pass is "continue", or "stop" to end the pass here.\n\n' + orchestrator_rules(host),
            context,
        )
    if role == "picker":
        skill_file = prompt_file or PAYLOAD / "skills/swe-factory/loop.md"
        rules = FACTORY.section(skill_file.read_text(encoding="utf-8"), "Autonomous mode: `/swe-factory next`")
        if not rules:
            raise RuntimeError("missing autonomous picker instructions")
        return (
            "Simulate `/swe-factory next` using only the snapshot and the skill rules below.\n\n"
            + rules + "\n\nBegin with the requested issue ID or NONE on its own line.",
            context,
        )
    agent_file = prompt_file or PAYLOAD / "agents" / f"factory-{role}.md"
    _, _, role_prompt = agent_file.read_text(encoding="utf-8").partition("\n---\n")
    if not role_prompt.strip():
        raise RuntimeError(f"missing role prompt in {agent_file.name}")
    system_prompt = (
        "Work from the self-contained job snapshot provided. It includes the available file contents "
        "and command results. Return the contents of your role's output file as raw Markdown, without "
        "wrapping it in a code fence. For builds, report edited files in the format requested in the "
        "snapshot. Only cite command results supplied in the snapshot.\n\n" + role_prompt
    )
    if role in {"spec-writer", "approver"}:
        system_prompt += "\n\n" + (PAYLOAD / "factory/policy.md").read_text(encoding="utf-8")
    return system_prompt, context


def engine_digests():
    # The engine executes these helpers in the same namespace, in order.
    folder = PAYLOAD / "factory/bin"
    paths = [folder / "factory", *(folder / "helper" / f"{p}.py" for p in FACTORY.HELPER_PARTS)]
    return tuple(hashlib.sha256(path.read_bytes()).hexdigest() for path in paths)


def evidence_id(case, host, rendered=None):
    """Bind a live verdict to the exact prompt sent, the case and its grading inputs."""
    role = case["role"]
    if rendered is None:
        rendered = render_prompt(case, host)
    inputs = [host, case, rendered, GRADERS[evaluate]]
    if role == "orchestrator":
        inputs.extend([DECISIONS, GRADERS[unique_json_object]])
    else:
        inputs.append(GRADERS[SCORERS[role]])
        if role != "picker":
            inputs.extend([GRADERS[matches_all], GRADERS[unique_json_object]])
    if role != "picker":
        inputs.extend(ENGINE)
    encoded = json.dumps(inputs, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def run_claude(claude, model, case, scratch):
    rendered = render_prompt(case)
    budget = COMMAND_BUDGET_USD if case.get("mode") == "command" else CASE_BUDGET_USD
    return {**ask_claude(claude, model, scratch, *rendered, budget),
            "evidence_id": evidence_id(case, "claude", rendered)}


def ask_claude(claude, model, scratch, system_prompt, context, budget=CASE_BUDGET_USD):
    system_file = scratch / "role.md"
    system_file.write_text(system_prompt, encoding="utf-8")
    command = [
        claude, "--print", "--output-format", "json", "--safe-mode", "--strict-mcp-config",
        "--no-session-persistence", "--no-chrome", "--tools", "", "--model", model,
        "--max-budget-usd", budget, "--system-prompt-file", str(system_file),
    ]
    try:
        process = subprocess.run(command, cwd=scratch, input=context, capture_output=True,
                                 text=True, encoding="utf-8", timeout=CASE_TIMEOUT_SECONDS)
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError(f"Claude timed out after {CASE_TIMEOUT_SECONDS}s") from exc
    except OSError as exc:
        raise RuntimeError("could not start Claude Code") from exc
    try:
        result = json.loads(process.stdout)
    except ValueError as exc:
        raise RuntimeError(f"Claude returned no JSON result (exit {process.returncode})") from exc
    if not isinstance(result, dict):
        raise RuntimeError("Claude returned an unexpected JSON result")
    if process.returncode or result.get("is_error") or result.get("subtype") != "success":
        raise RuntimeError(f"Claude did not complete (exit {process.returncode}, {result.get('subtype', 'unknown')})")
    artifact = result.get("result")
    if not isinstance(artifact, str) or not artifact.strip():
        raise RuntimeError("Claude returned an empty artifact")
    return {
        "artifact": artifact,
        "models": sorted(result.get("modelUsage") or {}),
        "cost_usd": result.get("total_cost_usd"),
        "duration_ms": result.get("duration_ms"),
    }


def codex_artifact(events):
    artifact = None
    usage = None
    try:
        for line in events.splitlines():
            event = json.loads(line)
            kind = event.get("type")
            if kind in {"error", "turn.failed"}:
                raise RuntimeError("Codex did not complete the eval turn")
            if kind == "turn.completed":
                usage = event.get("usage", {})
            if kind not in {"item.started", "item.updated", "item.completed"}:
                continue
            item = event.get("item") or {}
            if item.get("type") not in {"reasoning", "agent_message"}:
                raise RuntimeError("Codex attempted a tool action in an offline decision or artifact eval")
            if kind == "item.completed" and item.get("type") == "agent_message":
                artifact = item.get("text")
    except (AttributeError, ValueError) as exc:
        raise RuntimeError("Codex returned an invalid JSON event stream") from exc
    if usage is None or not isinstance(artifact, str) or not artifact.strip():
        raise RuntimeError("Codex returned no completed artifact")
    return {"artifact": artifact, "usage": usage}


def run_codex(codex, model, case, scratch):
    rendered = render_prompt(case, "codex")
    return {**ask_codex(codex, model, scratch, *rendered),
            "evidence_id": evidence_id(case, "codex", rendered)}


def ask_codex(codex, model, scratch, system_prompt, context):
    command = [
        codex, "exec", "--json", "--ephemeral", "--ignore-user-config", "--skip-git-repo-check",
        "--sandbox", "read-only", "--disable", "plugins", "--disable", "hooks", "--disable", "shell_tool",
        "-c", 'approval_policy="never"', "-c", 'web_search="disabled"',
    ]
    if model:
        command += ["--model", model]
    command.append("-")
    started = time.monotonic()
    try:
        process = subprocess.run(command, cwd=scratch, input=f"{system_prompt}\n\n{context}",
                                 capture_output=True, text=True, encoding="utf-8",
                                 timeout=CASE_TIMEOUT_SECONDS)
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError(f"Codex timed out after {CASE_TIMEOUT_SECONDS}s") from exc
    except OSError as exc:
        raise RuntimeError("could not start Codex") from exc
    if process.returncode:
        raise RuntimeError(f"Codex did not complete (exit {process.returncode})")
    return {"models": [model] if model else [], "duration_ms": round((time.monotonic() - started) * 1000),
            **codex_artifact(process.stdout)}


def read_replay(path):
    result = json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=unique_json_object)
    rows = result.get("results") if isinstance(result, dict) else None
    if not isinstance(rows, list) or not rows:
        raise ValueError("expected a nonempty results array")
    artifacts = {}
    for row in rows:
        name = row.get("case") if isinstance(row, dict) else None
        if not isinstance(name, str) or not name.strip() or name in artifacts:
            raise ValueError("each replay row needs a unique, nonempty case ID")
        # Keep timeouts and other missing artifacts in the default selection.
        artifacts[name] = row.get("artifact")
    return artifacts


def evaluate(cases, executable, model, replay, *, host="claude", cli_version=None):
    results = []
    with tempfile.TemporaryDirectory(prefix="swe-factory-eval-") as temp:
        for case in cases:
            name, role = case["id"], case["role"]
            row = {"case": name, "role": role, "origin": case.get("origin", "Synthetic fixture"),
                   "host": host if replay is None else None, "mode": case.get("mode", "artifact")}
            try:
                scratch = Path(temp) / name
                scratch.mkdir()
                if replay is None:
                    print(f"Running {name}", file=sys.stderr, flush=True)
                    runner = run_claude if host == "claude" else run_codex
                    row.update(cli_version=cli_version, requested_model=model,
                               tool_policy="disabled" if host == "claude" else "deny-tool-events")
                    row.update(runner(executable, model, case, scratch))
                else:
                    if not isinstance(replay.get(name), str) or not replay[name].strip():
                        raise RuntimeError("no artifact in the replay report")
                    row["artifact"] = replay[name]
                if row["mode"] in {"decision", "command"}:
                    try:
                        decision = json.loads(row["artifact"], object_pairs_hook=unique_json_object)
                    except ValueError:
                        decision = None
                    if row["mode"] == "command":
                        row["checks"] = grade_command(FACTORY, case, decision, scratch)
                    else:
                        row["checks"] = {"expected fixture state": grade_decision(
                            FACTORY, case["scenario"], decision, scratch)}
                else:
                    row["checks"] = SCORERS[role](case, row["artifact"])
                row["status"] = "pass" if all(row["checks"].values()) else "fail"
            except RuntimeError as exc:
                row.update(status="error", error=str(exc))
            except (AssertionError, FACTORY.StoreError) as exc:
                row.update(status="error", error=f"decision fixture failed ({type(exc).__name__})")
            except SystemExit as exc:
                row.update(status="error", error=f"decision fixture exited {exc.code}")
            results.append(row)
    return results


# Capture the grading code on import. A model call can outlive an edit to
# the source files, while this process keeps using the already loaded code.
GRADERS = {fn: inspect.getsource(fn) for fn in (evaluate, unique_json_object, matches_all, *SCORERS.values())}
DECISIONS = hashlib.sha256((EVALS / "decision_fixtures.py").read_bytes()).hexdigest()
ENGINE = engine_digests()


def main():
    case_list = json.loads((EVALS / "cases.json").read_text(encoding="utf-8"))
    cases = {case["id"]: case for case in case_list}
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--case", choices=list(cases), action="append", help="run one case (repeatable)")
    parser.add_argument("--host", choices=("claude", "codex"), default="claude", help="live CLI host")
    parser.add_argument("--model", help="live model (defaults to Sonnet for Claude, CLI default for Codex)")
    parser.add_argument("--replay", type=Path, help="rescore artifacts from an earlier JSON report without Claude")
    parser.add_argument("--json", action="store_true", help="emit machine-readable results and artifacts")
    args = parser.parse_args()

    replay = None
    executable = cli_version = None
    if args.replay is not None:
        try:
            replay = read_replay(args.replay)
        except (OSError, ValueError) as exc:
            parser.error(f"cannot read replay report: {exc}")
    else:
        executable = shutil.which(args.host)
        if not executable:
            parser.error(f"{args.host} must be on PATH for a live run")
        try:
            cli_version = subprocess.check_output([executable, "--version"], text=True, timeout=10).strip()
        except (OSError, subprocess.SubprocessError):
            parser.error(f"could not identify the {args.host} CLI version")

    selected_names = args.case or (list(replay) if replay is not None else list(cases))
    unknown = set(selected_names) - cases.keys()
    if unknown:
        parser.error("unknown replay cases: " + ", ".join(sorted(unknown)))
    selected = [cases[name] for name in dict.fromkeys(selected_names)]
    model = args.model or ("sonnet" if args.host == "claude" else None)
    results = evaluate(selected, executable, model, replay, host=args.host, cli_version=cli_version)
    summary = {status: sum(row["status"] == status for row in results) for status in ("pass", "fail", "error")}
    if args.json:
        report = {"source": "replay" if replay is not None else args.host, "summary": summary, "results": results}
        print(json.dumps(report, indent=2))
    else:
        for row in results:
            print(f"{row['status'].upper():5} {row['case']}")
            if "error" in row:
                print(f"      {row['error']}")
            for check, passed in row.get("checks", {}).items():
                if not passed:
                    print(f"      Failed check — {check}")
        print(f"\n{summary['pass']} passed, {summary['fail']} failed, {summary['error']} errors")
    return 2 if summary["error"] else int(summary["fail"] > 0)


if __name__ == "__main__":
    sys.exit(main())
