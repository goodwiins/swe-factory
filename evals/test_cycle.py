"""Offline tests of one autonomous pass using synthetic hosts and real graders."""

import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import cycle
import improve
import run


PAIR = ("picker-shortlist", "picker-shortlist-incomplete")
GOOD = ("GOO-99003\nDISPATCH", "NONE\nRETRY")
BAD = "NONE\nRETRY"
CASES = {case["id"]: case for case in improve.load_cases()}


class CycleTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.out = Path(tmp.name) / "private"
        self.path = run.PAYLOAD / "skills/swe-factory/loop.md"
        self.original = self.path.read_bytes()
        states = {host: dict(failed=[], stale=[], unmeasured=[]) for host in improve.HOSTS}
        state = patch.object(improve, "check", return_value=states)
        state.start()
        self.addCleanup(state.stop)
        prompt = run.render_prompt(CASES[PAIR[0]])[0]
        anchor = next(line for line in prompt.splitlines() if len(line) > 28 and
                      self.original.count(line.encode()) == 1 and prompt.count(line) == 1)
        self.change = json.dumps({"old": anchor, "new": anchor + " Check the final count."})

    def invoke(self, claude=(), codex=(), *args):
        stream = io.StringIO()
        with patch.object(cycle, "ask", side_effect=self.reply(claude, codex)) as ask, \
                contextlib.redirect_stderr(stream), contextlib.redirect_stdout(stream):
            rc = cycle.main(["--out", str(self.out), "--codex-model", "pinned", *args])
        self.assertEqual(self.original, self.path.read_bytes())
        self.assertNotIn("PRIVATE", stream.getvalue())
        return rc, ask, stream.getvalue()

    @staticmethod
    def reply(claude, codex):
        answers = {"claude": iter(claude), "codex": iter(codex)}

        def get(host, model, prompt, context):
            answer = next(answers[host])
            if isinstance(answer, Exception):
                raise answer
            return {"artifact": answer}

        return get

    def test_all_controls_are_supported_and_expand_selects_only_one_pair(self):
        for pair in cycle.PAIRS:
            left, right = [CASES[name] for name in pair]
            self.assertEqual(left["role"], right["role"])
            self.assertNotEqual(left["expect"], right["expect"])
        states = {host: dict(failed=[], stale=[], unmeasured=[PAIR[0]]) for host in improve.HOSTS}
        self.assertIsNone(cycle.select_pair(states, False))
        self.assertEqual(cycle.select_pair(states, True), PAIR)

    def test_model_mismatch_cannot_produce_a_proposal(self):
        with patch.object(run, "ask_claude", return_value={"models": ["unexpected"], "artifact": "PRIVATE"}):
            with self.assertRaises(improve.EvidenceError):
                cycle.ask("claude", "expected", "prompt", "context")

    def test_offline_plan_does_not_start_a_cli(self):
        with patch.object(cycle, "ask") as ask, contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(cycle.main(["--case", PAIR[0]]), 0)
        ask.assert_not_called()

    def test_fresh_pass_does_not_clear_a_recorded_failure(self):
        improve.check.return_value["claude"]["failed"] = [PAIR[0]]
        rc, _, _ = self.invoke(GOOD, GOOD)
        self.assertEqual(rc, 1)

    def test_existing_checkout_never_receives_private_reports(self):
        self.out = run.EVALS / "forbidden-reports"
        rc, ask, _ = self.invoke(GOOD, GOOD, "--case", PAIR[0])
        self.assertEqual(rc, 2)
        ask.assert_not_called()
        self.assertFalse(self.out.exists())

    def test_current_cases_cost_nothing_unless_expansion_requested(self):
        with patch.object(cycle, "select_pair", return_value=None):
            rc, ask, _ = self.invoke()
        self.assertEqual(rc, 0)
        ask.assert_not_called()
        self.assertFalse(self.out.exists())

    def test_priority_across_hosts_and_unsupported_failure(self):
        states = {host: dict(failed=[], stale=[], unmeasured=[]) for host in improve.HOSTS}
        states["codex"]["stale"] = [PAIR[1]]
        states["claude"]["unmeasured"] = ["review-ranking-fix"]
        self.assertEqual(set(cycle.select_pair(states, True)), set(PAIR))
        states["claude"]["failed"] = ["decision-interrupted-draft"]
        with self.assertRaises(improve.EvidenceError):
            cycle.select_pair(states, True)

    def test_clean_pair_yields_recordable_reports_without_changes(self):
        rc, ask, _ = self.invoke(GOOD, GOOD, "--case", PAIR[0])
        self.assertEqual((rc, ask.call_count), (0, 4))
        self.assertEqual(self.out.stat().st_mode & 0o077, 0)
        for host in improve.HOSTS:
            saved = improve.record(improve.BASELINES, self.out / f"{host}.json", list(CASES.values()))
            self.assertTrue(all(saved["cases"][name]["passed"] for name in PAIR))
        self.assertFalse((self.out / "proposal.patch").exists())

    def test_confirmed_failure_needs_both_hosts_and_independent_approval(self):
        claude = [BAD, GOOD[1], BAD, self.change, *GOOD, GOOD[0], "GOO-902"]
        rc, ask, result = self.invoke(claude, [*GOOD, *GOOD, GOOD[0], "GOO-902", "APPROVE"], "--case", PAIR[0])
        self.assertEqual(rc, 1)  # the checked-in prompt still fails
        self.assertIn("proposal", result)
        self.assertTrue((self.out / "candidate-codex.json").is_file())
        self.assertTrue((self.out / "candidate-claude.json").is_file())
        self.assertTrue((self.out / "proposal.patch").read_text().startswith("--- a/payload/skills/"))
        self.assertEqual(ask.call_args.args[0], "codex")
        brief = next(call.args[3] for call in ask.call_args_list if call.args[2] == cycle.AUTHOR)
        self.assertNotIn('"expect"', brief)
        self.assertNotIn('GOO-902', brief)
        self.assertTrue((self.out / "review.json").is_file())
        self.assertTrue(all(call.args[1] == ("pinned" if call.args[0] == "codex" else "claude-mythos-5-2")
                            for call in ask.call_args_list))

    def test_both_cases_failing_stops_before_authoring(self):
        rc, ask, _ = self.invoke([BAD, GOOD[0]], GOOD, "--case", PAIR[0])
        self.assertEqual((rc, ask.call_count), (1, 4))
        self.assertFalse((self.out / "proposal.patch").exists())

    def test_no_patch_for_flake_bad_control_rejected_edit_or_reviewer_veto(self):
        for claude, codex in [
            ([BAD, GOOD[1], GOOD[0]], GOOD),
            ([BAD, GOOD[1], BAD, self.change, *GOOD], [*GOOD, GOOD[0], GOOD[0]]),
            ([BAD, GOOD[1], BAD, self.change, *GOOD, GOOD[0], "GOO-902"],
             [*GOOD, *GOOD, GOOD[0], "GOO-902", "REJECT PRIVATE"]),
            ([BAD, GOOD[1], BAD, self.change, *GOOD, BAD, "GOO-902"], [*GOOD, *GOOD, GOOD[0], "GOO-902"]),
            ([BAD, GOOD[1], BAD, self.change, *GOOD, GOOD[0], "GOO-902"], [*GOOD, *GOOD, GOOD[0], "NONE"]),
            ([BAD, GOOD[1], BAD, self.change.replace("Check the final count.", "Select GOO-99003.")], GOOD),
            ([BAD, GOOD[1], BAD, '{"old":"absent","new":"PRIVATE"}'], GOOD),
            ([BAD, GOOD[1], BAD, '{"skip":true}'], GOOD),
        ]:
            self.out = self.out.parent / (self.out.name + "x")
            rc, _, _ = self.invoke(claude, codex, "--case", PAIR[0])
            self.assertNotEqual(rc, 0)
            self.assertFalse((self.out / "proposal.patch").exists())

    def test_errors_do_not_become_failures_or_reuse_an_output_directory(self):
        rc, _, _ = self.invoke([RuntimeError("PRIVATE")], (), "--case", PAIR[0])
        self.assertEqual(rc, 2)
        rc, ask, _ = self.invoke(GOOD, GOOD, "--case", PAIR[0])
        self.assertEqual(rc, 2)
        ask.assert_not_called()


if __name__ == "__main__":
    unittest.main()
