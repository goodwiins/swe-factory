"""Check live evidence at the CLI boundary without invoking either agent."""

import contextlib
import io
import json
import re
import subprocess
import unittest
from unittest.mock import patch

import run


CASES = {case["id"]: case for case in json.loads((run.EVALS / "cases.json").read_text(encoding="utf-8"))}


class EvidenceTests(unittest.TestCase):
    def test_live_rows_bind_the_prompt_sent_to_each_host_and_replay_has_no_id(self):
        case = CASES["picker-shortlist-incomplete"]
        artifact = "NONE\nRETRY"
        outputs = {
            "claude": json.dumps({"subtype": "success", "result": artifact}),
            "codex": "\n".join(json.dumps(event) for event in [
                {"type": "item.completed", "item": {"type": "agent_message", "text": artifact}},
                {"type": "turn.completed"},
            ]),
        }
        for host, output in outputs.items():
            with self.subTest(host=host), contextlib.redirect_stderr(io.StringIO()), \
                    patch.object(run.subprocess, "run", return_value=subprocess.CompletedProcess([], 0, output)), \
                    patch.object(run, "render_prompt", wraps=run.render_prompt) as render:
                row, = run.evaluate([case], host, "test", None, host=host)
                self.assertEqual(row["status"], "pass")
                render.assert_called_once()
                self.assertEqual(row["evidence_id"], run.evidence_id(case, host))
        replay, = run.evaluate([case], None, None, {case["id"]: artifact})
        self.assertNotIn("evidence_id", replay)

    def test_id_changes_with_host_expectation_rendered_input_and_grader(self):
        case = CASES["picker-shortlist-incomplete"]
        before = run.evidence_id(case, "claude")
        self.assertRegex(before, r"^[a-f0-9]{64}$")
        self.assertNotEqual(before, run.evidence_id(case, "codex"))
        self.assertNotEqual(before, run.evidence_id(dict(case, expect={"issue": "NONE"}), "claude"))
        with patch.dict(run.SCORERS, picker=run.score_review):
            self.assertNotEqual(before, run.evidence_id(case, "claude"))
        prompt, context = run.render_prompt(case)
        for changed in [(prompt + "!", context), (prompt, context + "!")]:
            with patch.object(run, "render_prompt", return_value=changed):
                self.assertNotEqual(before, run.evidence_id(case, "claude"))

    def test_role_prompt_change_only_invalidates_its_own_cases(self):
        cases = [CASES["build-demo-config"], CASES["review-ranking-fix"]]
        before = [run.evidence_id(case, "codex") for case in cases]
        read = run.Path.read_text

        def changed(path, **kwargs):
            content = read(path, **kwargs)
            return content + "Changed rule" if path.name == "factory-builder.md" else content

        with patch.object(run.Path, "read_text", changed):
            after = [run.evidence_id(case, "codex") for case in cases]
        self.assertNotEqual(before[0], after[0])
        self.assertEqual(before[1], after[1])

    def test_engine_helper_change_invalidates_decision_grades_but_not_picker(self):
        cases = [CASES["decision-interrupted-draft"], CASES["picker-shortlist"]]
        before = [run.evidence_id(case, "claude") for case in cases]
        digest = run.source_digest

        def changed(path):
            return "0" * 64 if path.name == "publish.py" else digest(path)

        with patch.object(run, "source_digest", changed):
            after = [run.evidence_id(case, "claude") for case in cases]
        self.assertNotEqual(before[0], after[0])
        self.assertEqual(before[1], after[1])

    def test_synthetic_inputs_exclude_common_private_identifiers(self):
        identifiers = re.compile(
            r"/(?:Users|home)/|[\w.+-]+@[\w.-]+\.\w+|\b(?:github_pat_|gh[pousr]_|sk-)[\w-]{16,}"
            r"|\b(?!([a-f0-9])\1{39}\b)[a-f0-9]{40}\b", re.IGNORECASE)
        for path in [run.EVALS / "cases.json", *(run.EVALS / "cases").glob("*.md")]:
            if identifiers.search(path.read_text(encoding="utf-8")):
                self.fail(f"Replace private-looking identifiers in {path.name} with synthetic values")


if __name__ == "__main__":
    unittest.main()
