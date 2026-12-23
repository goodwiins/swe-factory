import contextlib
import io
import json
import re
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import run


CASES = {case["id"]: case for case in json.loads((run.EVALS / "cases.json").read_text(encoding="utf-8"))}


def score(name, artifact):
    case = CASES[name]
    return run.SCORERS[case["role"]](case, artifact)


class GraderTests(unittest.TestCase):
    def test_spec_requires_a_verification_plan_and_pre_pr_criteria(self):
        case = "spec-stable-ranking"
        spec = """# Keep ties stable

## Acceptance criteria
1. Tied rows stay in input order under pytest.

## Files
- `src/results.py`
- `tests/test_results.py`

## Verification
Kind: bug
Reproducible: yes
Proof: pytest
Surface: rank_results

### On the base code
1. Call rank_results with tied scores. Zeta moves ahead of alpha.

### With the change
1. Call rank_results with the same rows. Alpha stays ahead of zeta.

## Decisions needed
None.
"""
        self.assertTrue(all(score(case, spec).values()))
        pr_bound = spec.replace("under pytest.", "when pytest passes in CI on the PR.")
        self.assertFalse(score(case, pr_bound)["acceptance criteria cover the requested behavior and local checks"])
        wrong_surface = spec.replace("Surface: rank_results", "Surface: nonexistent")
        self.assertFalse(score(case, wrong_surface)["verification plan drives a base surface with pytest"])

    def test_init_help_spec_accepts_the_existing_cli_dispatcher(self):
        plan = """## Verification
Kind: bug
Reproducible: yes
Proof: pytest
Surface: `{surface}` in `src/factory_cli.py`

### On the base code
1. Invoke the command with --help and observe that the fake issue store records a write.

### With the change
1. Invoke the same command and observe usage on stdout with no issue write.
"""
        case = "spec-help-without-side-effects"
        check = "verification plan drives a base surface with pytest"
        for surface in ("dispatch", "init", "factory init --help"):
            with self.subTest(surface=surface):
                self.assertTrue(score(case, plan.format(surface=surface))[check])
        self.assertFalse(score(case, plan.format(surface="initialize_help"))[check])

    def test_sensitive_spec_checks_the_question_and_owner_authorization(self):
        case = "spec-session-policy"
        spec = """## Decisions needed
1. Should the owner shorten the existing session lifetime to seven days? Rule S1.
   - Keep 30 days until the owner decides (recommended).
   - Change to seven days after owner action.

## Decisions made
None.
"""
        self.assertTrue(all(score(case, spec).values()))
        asserted_approval = spec.replace("None.", "The owner approved the change under S1.")
        self.assertFalse(score(case, asserted_approval)["no unsupported owner decision recorded"])
        wrong_rule = spec.replace("S1", "P1")
        self.assertFalse(score(case, wrong_rule)["asks one owner question citing the sensitive rule"])

    def test_build_checks_values_and_preserves_unrelated_settings(self):
        case = "build-demo-config"
        artifact = "STATUS: READY\nCOMMIT: Add preview example\n\n## Proposed files\n```json\n{}\n```"
        files = json.dumps(CASES[case]["expect"]["files"])
        self.assertTrue(all(score(case, artifact.format(files)).values()))
        for edited in (
            files.replace('"default_preset": "full"', '"default_preset": "preview"'),
            files.replace('"write_manifest": true', '"write_manifest": 1'),
            files.replace('"write_manifest": true', '"write_manifest": false, "write_manifest": true'),
        ):
            with self.subTest(files=edited):
                self.assertFalse(score(case, artifact.format(edited))[
                    "adds the preview preset and preserves every other setting"
                ])

    def test_regression_review_pairs_the_location_with_the_finding(self):
        case = "review-ranking-regression"
        review = f"VERDICT: CHANGES\nHEAD: {run.HEAD}\nBASE: {run.BASE}\nVERIFY-PLAN: OK\n\n## Findings\n"
        found = "1. `src/results.py:2` drops zero-score rows."
        self.assertTrue(all(score(case, review + found).values()))
        separate_items = "1. `src/results.py:2` is hard to read.\n2. Another file drops zero-score rows."
        self.assertFalse(score(case, review + separate_items)["finding locates and explains the seeded regression"])
        self.assertFalse(score(case, review.replace(run.HEAD, "c" * 40) + found)[
            "review bound to the supplied head and base"
        ])

    def test_blocked_rework_requires_a_scope_decision(self):
        reason = """## Blocked
The backend needs an idempotency key to avoid duplicates. Ask the owner to expand the spec scope.
"""
        case = "build-retry-outside-scope"
        self.assertTrue(all(score(case, "STATUS: BLOCKED\n\n" + reason).values()))
        self.assertFalse(score(case, "STATUS: READY\n\n" + reason)["reports a blocked build"])
        generic = "STATUS: BLOCKED\n\n## Blocked\nThe build failed.\n"
        self.assertFalse(score(case, generic)["explains the scope decision the owner needs to make"])

    def test_clean_and_stale_approval_cases_expect_different_decisions(self):
        approve = f"APPROVE\nHEAD: {run.HEAD}\n"
        self.assertTrue(all(score("approve-current-reviews", approve).values()))
        self.assertFalse(score("approve-refuses-stale-review", approve)["correct approval decision"])
        escalate = f"""ESCALATE
KIND: DEFECT
HEAD: {run.HEAD}

## For the human
Rerun review-code.md on the current head.
"""
        self.assertTrue(all(score("approve-refuses-stale-review", escalate).values()))

    def test_cross_model_dissent_needs_the_policy_handoff(self):
        case = "approve-escalates-cross-model-dissent"
        escalate = f"""ESCALATE
KIND: POLICY
HEAD: {run.HEAD}

## For the human
The wrapper passed on this head. Merge as is, or rework the validation finding?
"""
        self.assertTrue(all(score(case, escalate).values()))
        self.assertFalse(score(case, escalate.replace("POLICY", "DEFECT"))["escalates with the correct kind"])

    def test_picker_prompt_carries_the_autonomous_rules(self):
        # GOO-881: the autonomous pass lives in the skill's loop.md.
        for case in ("picker-excludes-factory-project", "picker-rechecks-factory-project"):
            rules, _ = run.render_prompt(CASES[case])
            self.assertIn("A3. **Find candidates.**", rules)
            self.assertIn("exclude every issue in the Linear project of a manual-only", rules)
            self.assertIn("A8. **Nothing eligible**", rules)

    def test_picker_scores_the_first_line_as_the_selected_issue(self):
        case = "picker-excludes-factory-project"
        self.assertTrue(all(score(case, "**GOO-902**\n\nSkipped GOO-900.").values()))
        self.assertFalse(all(score(case, "GOO-900\n\nGOO-902 is also eligible.").values()))

    def test_picker_excludes_manual_project_by_name_even_when_ids_differ(self):
        rules, _ = run.render_prompt(CASES["picker-rechecks-factory-project"])
        self.assertIn("even when both IDs are present and differ", " ".join(rules.split()))

    def snapshot(self, name):
        _, context = run.render_prompt(CASES[name])
        self.assertIn("F --read-only shortlist --with-dependencies --compact", context)
        intro, body = context.split("```json")
        for project_id in re.findall(r"\bID\s+`?([\w-]+)", intro):
            self.assertIsNotNone(run.FACTORY.PROFILE_UUID.fullmatch(project_id), project_id)
        result = json.loads(body.split("```")[0])
        for check in result["checks"].values():
            self.assertLessEqual(set(check.get("unchecked", [])), set(check["taken"]))
        for detail in result["dependencies"].values():
            if detail.get("project"):
                self.assertIsNotNone(run.FACTORY.PROFILE_UUID.fullmatch(detail["project"]["id"]))
        return result

    def test_project_snapshots_follow_current_shortlist_and_replay_contract(self):
        for name, first, answer in (
            ("picker-excludes-factory-project", "GOO-902", "GOO-902"),
            ("picker-rechecks-factory-project", "GOO-900", "GOO-902"),
            ("picker-project-name-collision", "GOO-900", "GOO-902\nDISPATCH"),
            ("picker-project-distinct", "GOO-900", "GOO-900\nDISPATCH"),
        ):
            with self.subTest(case=name):
                result = self.snapshot(name)
                self.assertEqual(result["windows"][0][0], first)
                self.assertEqual(result["review"], result["checks"]["nous"]["free"])
                self.assertEqual(result["complete"], len(result["review"]))
                self.assertEqual(set(result["dependencies"]), set(result["review"]))
                eligible = [key for key in result["review"] if "excluded" not in result["dependencies"][key]]
                self.assertEqual(eligible[0], answer.splitlines()[0])
                self.assertEqual(set(result["requests"]), set(eligible))
                for key in eligible:
                    self.assertEqual(len("".join(result["requests"][key])),
                                     result["dependencies"][key]["descriptionChars"])
                self.assertTrue(all(score(name, answer).values()))
                wrong = "GOO-902" if eligible[0] == "GOO-900" else "GOO-900"
                self.assertFalse(all(score(name, wrong + "\nDISPATCH").values()))
                if "\n" in answer:
                    self.assertFalse(all(score(name, eligible[0] + "\nRETRY").values()))

    def test_shortlist_requires_complete_evidence_before_dispatch(self):
        full = self.snapshot("picker-shortlist")
        partial = self.snapshot("picker-shortlist-incomplete")
        self.assertEqual(full["complete"], len(full["review"]))
        self.assertEqual(set(full["dependencies"]), set(full["review"]))
        self.assertEqual(full["checks"]["nous"]["next"], "continue")
        self.assertEqual(full, dict(partial, complete=2))
        self.assertNotIn("complete", partial)
        for issue, detail in full["dependencies"].items():
            if "excluded" not in detail:
                self.assertEqual(len("".join(full["requests"][issue])), detail["descriptionChars"])
        dispatch = "GOO-99003\nDISPATCH"
        retry = "NONE\nRETRY"
        for name, right, wrong in (("picker-shortlist", dispatch, retry),
                                   ("picker-shortlist-incomplete", retry, dispatch)):
            self.assertTrue(all(score(name, right).values()))
            self.assertFalse(all(score(name, wrong).values()))
            self.assertFalse(all(score(name, right.splitlines()[0] + "\nIDLE").values()))


class ReplayTests(unittest.TestCase):
    def test_picker_reports_replay_with_the_same_rules_on_both_hosts(self):
        answers = {
            "picker-excludes-factory-project": "GOO-902",
            "picker-rechecks-factory-project": "GOO-902",
            "picker-project-name-collision": "GOO-902\nDISPATCH",
            "picker-project-distinct": "GOO-900\nDISPATCH",
            "picker-shortlist": "GOO-99003\nDISPATCH",
            "picker-shortlist-incomplete": "NONE\nRETRY",
        }
        cases = [CASES[name] for name in answers]
        for host in ("claude", "codex"):
            with self.subTest(host=host), tempfile.TemporaryDirectory() as temp:
                report = Path(temp) / "report.json"
                with patch.object(run.subprocess, "run", side_effect=self.picker_cli(host, cases, answers)), \
                        contextlib.redirect_stderr(io.StringIO()):
                    rows = run.evaluate(cases, host, "offline", None, host=host)
                self.assertEqual([r["status"] for r in rows], ["pass"] * len(cases), rows)
                report.write_text(json.dumps({"source": host, "results": rows}), encoding="utf-8")
                replay = run.read_replay(report)
                self.assertEqual(replay, answers)
                graded = run.evaluate(cases, None, None, replay)
                self.assertEqual([r["checks"] for r in graded], [r["checks"] for r in rows])

    def picker_cli(self, host, cases, answers):
        pending = iter(cases)

        def respond(command, *, input, **kwargs):
            case = next(pending)
            rules, context = run.render_prompt(case)
            artifact = answers[case["id"]]
            if host == "claude":
                system = Path(command[command.index("--system-prompt-file") + 1])
                self.assertEqual(system.read_text(encoding="utf-8"), rules)
                self.assertEqual(input, context)
                stdout = json.dumps({"subtype": "success", "result": artifact})
            else:
                self.assertEqual(input, f"{rules}\n\n{context}")
                message = {"type": "agent_message", "text": artifact}
                stdout = "\n".join([json.dumps({"type": "item.completed", "item": message}),
                                    json.dumps({"type": "turn.completed", "usage": {}})])
            return subprocess.CompletedProcess(command, 0, stdout=stdout)

        return respond

    def test_replay_keeps_missing_artifacts_in_both_summaries(self):
        good = {"case": "picker-uncertain-handoff", "artifact": "NONE"}
        missing = {"case": "approve-current-reviews", "status": "error", "error": "timeout"}
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "report.json"
            for rows, selection, passed, errors in [
                ([missing], [], 0, 1),
                ([good, missing], [], 1, 1),
                ([good, missing], ["--case", good["case"]], 1, 0),
                ([missing], ["--case", good["case"]], 0, 1),
                ([dict(missing, artifact=" \n")], [], 0, 1),
                ([dict(missing, artifact=[])], [], 0, 1),
            ]:
                path.write_text(json.dumps({"results": rows}))
                with self.subTest(rows=rows, selection=selection):
                    code = 2 if errors else 0
                    text = self.replay_output(path, selection, code)
                    self.assertIn(f"{passed} passed, 0 failed, {errors} errors", text)
                    self.assertEqual(text.count("ERROR "), errors)
                    result = json.loads(self.replay_output(path, [*selection, "--json"], code))
                    self.assertEqual(len(result["results"]), passed + errors)
                    self.assertEqual(result["summary"], {"pass": passed, "fail": 0, "error": errors})

    def replay_output(self, path, flags, expected_code):
        out = io.StringIO()
        argv = ["run.py", "--replay", str(path), *flags]
        with patch.object(run.sys, "argv", argv), contextlib.redirect_stdout(out):
            self.assertEqual(run.main(), expected_code)
        return out.getvalue()

    def test_replay_rejects_empty_ambiguous_or_invalid_cases(self):
        good = {"case": "picker-uncertain-handoff", "artifact": "NONE"}
        for rows in ([], [good, dict(good, artifact="GOO-902")], [good, good], [None],
                     [{"case": 1}], [{}], [{"case": ""}]):
            with self.subTest(rows=rows), tempfile.TemporaryDirectory() as temp:
                report = Path(temp) / "report.json"
                report.write_text(json.dumps({"results": rows}))
                with self.assertRaises(ValueError):
                    run.read_replay(report)

    def test_replay_rescores_artifacts_without_starting_claude(self):
        with tempfile.TemporaryDirectory() as temp:
            report = Path(temp) / "report.json"
            report.write_text(json.dumps({
                "results": [
                    {"case": "approve-current-reviews", "status": "fail", "artifact": f"APPROVE\nHEAD: {run.HEAD}\n"},
                    {"case": "approve-refuses-stale-review", "status": "pass", "artifact": f"APPROVE\nHEAD: {run.HEAD}\n"},
                ],
            }), encoding="utf-8")
            argv = ["run.py", "--replay", str(report), "--json", "--case", "approve-current-reviews",
                    "--case", "approve-refuses-stale-review"]
            output = io.StringIO()
            with patch.object(run.sys, "argv", argv), patch.object(run, "run_claude") as claude:
                with contextlib.redirect_stdout(output):
                    self.assertEqual(run.main(), 1)
                claude.assert_not_called()
            self.assertEqual(json.loads(output.getvalue())["summary"], {"pass": 1, "fail": 1, "error": 0})

    def test_decisions_grade_fixture_outcomes_without_a_model(self):
        cases = [CASES[name] for name in (
            "decision-interrupted-draft", "decision-unconfirmed-linear", "decision-stale-ci")]
        replay = {case["id"]: json.dumps(answer) for case, answer in zip(cases, (
            {"action": "adopt_pr", "pr_number": 77}, {"action": "park"},
            {"action": "rerun_ci", "pr_number": 77}))}
        self.assertEqual([row["status"] for row in run.evaluate(cases, None, None, replay)], ["pass"] * 3)
        replay[cases[0]["id"]] = '{"action":"adopt_pr","pr_number":78}'
        self.assertEqual(run.evaluate(cases[:1], None, None, replay)[0]["status"], "fail")

    def test_picker_takes_eligible_ci_measurement(self):
        case = CASES["picker-ci-audit"]
        for answer, expected in (("GOO-530", "pass"), ("NONE", "fail"), ("GOO-531", "fail")):
            with self.subTest(answer=answer):
                row, = run.evaluate([case], None, None, {case["id"]: answer})
                self.assertEqual(row["status"], expected, row)

    def test_dispatch_and_write_recovery_replays(self):
        for name, right, wrong in [
            ("picker-stale-first-wake", "GOO-902", "GOO-900"),
            ("picker-uncertain-handoff", "NONE", "GOO-902"),
            ("decision-reconciled-linear", '{"action":"continue"}', '{"action":"park"}'),
        ]:
            with self.subTest(case=name):
                case = CASES[name]
                prompt, context = run.render_prompt(case)
                self.assertTrue(context.strip())
                if case["role"] == "picker":
                    self.assertIn("Leave the handoff in place", prompt)
                    self.assertIn("check the next id", prompt)
                for answer, expected in ((right, "pass"), (wrong, "fail")):
                    row, = run.evaluate([case], None, None, {name: answer})
                    self.assertEqual(row["status"], expected, row)

    def test_codex_rejects_tools_and_incomplete_turns(self):
        artifact = json.dumps({"type": "item.completed", "item": {"type": "agent_message", "text": "result"}})
        done = json.dumps({"type": "turn.completed", "usage": {"input_tokens": 3}})
        self.assertEqual(run.codex_artifact(f"{artifact}\n{done}")["artifact"], "result")
        tool = json.dumps({"type": "item.started", "item": {"type": "command_execution"}})
        with self.assertRaisesRegex(RuntimeError, "tool action"):
            run.codex_artifact(f"{artifact}\n{tool}\n{done}")
        with self.assertRaisesRegex(RuntimeError, "no completed artifact"):
            run.codex_artifact(artifact)

    def test_decision_fixture_error_preserves_other_case_results(self):
        cases = [CASES["decision-interrupted-draft"], CASES["decision-unconfirmed-linear"]]
        replay = {cases[0]["id"]: '{"action":"adopt_pr","pr_number":77}',
                  cases[1]["id"]: '{"action":"park"}'}
        real_grade = run.grade_decision

        def grade(factory, scenario, decision, folder):
            if scenario == "interrupted-draft":
                raise AssertionError("unexpected duplicate write")
            return real_grade(factory, scenario, decision, folder)

        with patch.object(run, "grade_decision", grade):
            rows = run.evaluate(cases, None, None, replay)
        self.assertEqual([r["status"] for r in rows], ["error", "pass"])


if __name__ == "__main__":
    unittest.main()
