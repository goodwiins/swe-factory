"""Check live evidence at the CLI boundary without invoking either agent."""

import contextlib
import importlib.util
import io
import json
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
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

    def isolated_runner(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        folder = root / "evals"
        folder.mkdir()
        for name in ("run.py", "decision_fixtures.py"):
            shutil.copyfile(run.EVALS / name, folder / name)
        shutil.copytree(run.PAYLOAD / "factory/bin", root / "payload/factory/bin")
        return folder / "run.py"

    @staticmethod
    def load_runner(path):
        spec = importlib.util.spec_from_file_location("synthetic_runner", path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module

    def test_live_call_keeps_the_loaded_grader_when_sources_change_in_flight(self):
        path = self.isolated_runner()
        original = self.load_runner(path)
        case = CASES["picker-shortlist-incomplete"]
        rendered = ("instructions", "fixture")
        expected = run.evidence_id(case, "claude", rendered)

        def edit_during_turn(*args):
            path.write_text(path.read_text().replace('issue == case["expect"]', 'issue != case["expect"]'))
            return {"artifact": "NONE\nRETRY"}

        with patch.object(original, "ask_claude", side_effect=edit_during_turn), \
                patch.object(original, "render_prompt", return_value=rendered):
            live = original.run_claude("claude", "test", case, None)
        self.assertEqual(live["evidence_id"], expected)
        self.assertNotEqual(self.load_runner(path).evidence_id(case, "claude", rendered), expected)

    def test_engine_and_dispatcher_changes_apply_to_the_next_loaded_runner(self):
        path = self.isolated_runner()
        original = self.load_runner(path)
        cases = [CASES["decision-interrupted-draft"], CASES["picker-shortlist"]]

        def ids(module):
            return [module.evidence_id(case, "claude", ("prompt", "fixture")) for case in cases]

        helper = path.parent.parent / "payload/factory/bin/helper/publish.py"
        helper.write_text(helper.read_text() + "\n# changed grading dependency\n")
        self.assertEqual(ids(original), ids(run))
        changed = self.load_runner(path)
        self.assertNotEqual(ids(changed)[0], ids(run)[0])
        self.assertEqual(ids(changed)[1], ids(run)[1])
        path.write_text(path.read_text().replace('all(row["checks"].values())', 'any(row["checks"].values())'))
        fresh = self.load_runner(path)
        for prior, current in zip(ids(changed), ids(fresh)):
            self.assertNotEqual(prior, current)

    def test_synthetic_inputs_exclude_common_private_identifiers(self):
        identifiers = re.compile(
            r"/(?:Users|home)/|[\w.+-]+@[\w.-]+\.\w+|\b(?:github_pat_|gh[pousr]_|sk-)[\w-]{16,}"
            r"|\b(?!([a-f0-9])\1{39}\b)[a-f0-9]{40}\b", re.IGNORECASE)
        for path in [run.EVALS / "cases.json", *(run.EVALS / "cases").glob("*.md")]:
            if identifiers.search(path.read_text(encoding="utf-8")):
                self.fail(f"Replace private-looking identifiers in {path.name} with synthetic values")


if __name__ == "__main__":
    unittest.main()
