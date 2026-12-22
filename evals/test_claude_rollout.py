"""Synthetic records only. Capture no prompts, credentials or real identifiers."""
import json
from pathlib import Path
import tempfile
import unittest

from claude_rollout import analyze, distribution, stamp


def at(sec):
    return f"2026-01-02T00:00:{sec:02d}Z"


def call(n, cmd, result, *, error=False, start=None, done=True, background=False):
    key = f"tool-{n}"
    if not cmd.startswith("sleep"):
        cmd = "~/.claude/factory/bin/factory" + ("" if cmd.startswith("-related") else " ") + cmd
    req = dict(type="tool_use", id=key, name="Bash", input=dict(command=cmd, run_in_background=background))
    res = dict(type="tool_result", tool_use_id=key, content=result, is_error=error)
    rows = [("assistant", req, n if start is None else start)]
    if done:
        rows.append(("user", res, n + 1))
    return "".join(json.dumps(dict(type=role, timestamp=at(t), message=dict(content=[body]))) + "\n"
                   for role, body, t in rows)


CLAIM = call(2, "claim Private.2", 'factory: taking the lease handed over on Private.2\n'
             '{"id":"Private.2","lease":"mine"}')
CREATE = 'pr-create Private.2 --title "Private subject"'
PR = "PR #12 https://github.com/Private/example/pull/12"
FRESH = "RELATED: GREEN\nLINT: CLEAN 1 python, 0 frontend file(s)\nReport: Private\nHow: ran the checks"
CHECK = "-related-tests --check Private.2"


class RolloutTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.worker = self.root / "Private" / "worker.jsonl"
        self.worker.parent.mkdir()
        self.child = self.worker.with_suffix("") / "subagents" / "agent-1.jsonl"
        self.child.parent.mkdir(parents=True)

    def report(self):
        output = analyze(self.root, stamp({"timestamp": at(2)}), stamp({"timestamp": at(50)}), "0.2.172")
        self.assertNotIn("Private", json.dumps(output))
        return output

    def test_direct_receipts_and_elapsed(self):
        poll = call(6, "waiting", "Private")
        self.worker.write_text(CLAIM + poll + poll + call(9, "waiting", "Private")
                               + call(11, "slot", '{"mode":"on","go":false}', error=True)
                               + call(13, CREATE, PR) + call(16, "waiting", "Private"))
        self.child.write_text(call(3, "sleep 35", "") + call(6, "sleep 3", "")
                              + call(7, "sleep 60", "", background=True) + call(16, "sleep 50", ""))
        report = self.report()
        self.assertEqual(report["claim_to_new_draft_receipt_ms"], dict(n=1, median=11000, p95=11000))
        self.assertEqual(report["counts"]["duplicate_requests"], 1)
        self.assertEqual(report["counts"]["slot_no_go"], 1)
        self.assertEqual(report["repeated_inventory_commands_per_pair"]["median"], 1)
        self.assertEqual(report["inventory_response_bytes_per_pair"]["median"], 38)
        self.assertEqual(report["child_waits_per_pair_with_child_files"]["median"], 1)
        self.assertEqual(report["model_and_service_time"], "unobserved")

    def test_adoption_failed_duplicate_and_mismatched_pairs(self):
        for payload in (CLAIM + call(7, CREATE, PR + " (recorded)"),
                        CLAIM + call(7, CREATE, PR + " (already open; recorded)"),
                        CLAIM + call(7, CREATE, PR, error=True), CLAIM + call(7, CREATE, PR + "3"),
                        CLAIM + call(7, CREATE + " | cat", PR), CLAIM + call(7, CREATE, PR, done=False),
                        CLAIM + call(7, CREATE, PR, start=2), CLAIM + call(7, CREATE, PR) + call(12, CREATE, PR),
                        CLAIM + call(4, "claim Private.2", '{"id":"Private.2","lease":"mine"}') + call(7, CREATE, PR),
                        call(0, "waiting", "") + CLAIM + call(7, CREATE, PR), CLAIM + call(49, CREATE, PR),
                        call(3, "claim Private.2", '{"id":"wrong","lease":"mine"}') + call(7, CREATE, PR),
                        CLAIM + call(7, CREATE.replace("Private.2", "other"), PR)):
            self.worker.write_text(payload)
            self.assertEqual(self.report()["claim_to_new_draft_receipt_ms"], dict(n=0, median=None, p95=None))

    def test_a_matching_job_name_under_another_profile_is_not_a_pair(self):
        claim = call(2, "--repo first claim Private.2", '{"id":"Private.2","lease":"mine"}')
        self.worker.write_text(claim + call(7, "--repo second " + CREATE, PR))
        self.assertEqual(self.report()["claim_to_new_draft_receipt_ms"]["n"], 0)
        self.worker.write_text(claim + call(7, "--repo first " + CREATE, PR))
        self.assertEqual(self.report()["claim_to_new_draft_receipt_ms"]["n"], 1)

    def test_linked_records_and_missing_endpoints(self):
        self.worker.write_text(CLAIM)
        self.worker.with_name("second.jsonl").write_text(call(10, CREATE.replace("Private.2", "other"), PR))
        self.worker.with_name("linked.jsonl").symlink_to(self.worker)
        counters = self.report()["counts"]
        self.assertEqual(counters["successful_claims"], 1)
        self.assertEqual(counters["jobs_without_claim"], 1)
        self.assertEqual(counters["jobs_without_draft_receipt"], 1)

    def test_invalid_window_or_version(self):
        t = stamp({"timestamp": at(10)})
        for start, end, version in ((t, t, "mixed"), (None, t, "mixed"),
                                    (stamp({"timestamp": at(0)}), t, "Private")):
            with self.assertRaises(ValueError):
                analyze(self.root, start, end, version)

    def test_separate_workers_and_incomplete_claims(self):
        self.worker.write_text(CLAIM + call(22, "claim other", "", done=False))
        self.worker.with_name("second.jsonl").write_text(call(18, CREATE, PR))
        report = self.report()
        self.assertEqual(report["counts"]["unmatched_request_claim"], 1)
        self.assertEqual(report["counts"]["ambiguous_or_reordered_jobs"], 1)
        self.assertEqual(report["claim_to_new_draft_receipt_ms"]["n"], 0)

    def test_standalone_child_results_without_a_worker(self):
        self.child.write_text(
            call(3, CHECK, FRESH + "; waited 1s for a running hook")
            + call(6, CHECK, FRESH.replace("GREEN", "SKIPPED no changes"))
            + call(8, CHECK, FRESH.replace("ran the checks", "reused the earlier run's report"))
            + call(10, CHECK, FRESH, error=True)
            + call(12, CHECK, "Private")
            + call(14, CHECK, FRESH, background=True)
            + call(16, CHECK + " | cat", FRESH)
            + call(18, CHECK.replace("--check", "--check-staged"), FRESH)
            + call(19, CHECK, FRESH.replace("LINT: CLEAN", "LINT: FINDINGS"))
            + call(20, CHECK, FRESH, done=False)
            + call(22, "sleep 60", "")
            + CLAIM + call(25, CREATE, PR))
        report = self.report()
        counts = report["counts"]
        self.assertEqual(counts["child_check_results"], 6)
        self.assertEqual(counts["other_check_results"], 2)
        for name in ("skipped_check_results", "reused_check_results", "invalid_or_failed_check",
                     "unmatched_request_check"):
            self.assertEqual(counts[name], 1)
        self.assertEqual(report["fresh_green_standalone_wall_ms"], dict(n=1, median=1000, p95=1000))
        self.assertEqual(report["reported_standalone_lock_wait_seconds"]["median"], 1)
        self.assertEqual(report["claim_to_new_draft_receipt_ms"]["n"], 0)
        self.assertEqual(report["child_waits_per_pair_with_child_files"]["n"], 0)

    def test_child_check_window_is_independent_of_the_claim_interval(self):
        echoed = call(6, CHECK, FRESH)
        self.worker.write_text(CLAIM + echoed + call(13, CREATE, PR))
        self.child.write_text(echoed + call(8, "sleep 30", "")
                              + call(15, "sleep 30", "", start=11) + call(17, CHECK, FRESH)
                              + call(19, "sleep 30", "") + call(49, CHECK, FRESH))
        self.child.with_name("agent-two.jsonl").write_text(call(0, "waiting", "") + call(26, CHECK, FRESH))
        self.child.with_name("agent-link.jsonl").symlink_to(self.child)
        report = self.report()
        self.assertEqual(report["fresh_green_standalone_wall_ms"]["n"], 2)
        self.assertEqual(report["counts"]["parent_check_results"], 1)
        self.assertEqual(report["counts"]["duplicate_requests"], 1)
        self.assertEqual(report["counts"]["pre_window_session_check"], 1)
        self.assertEqual(report["counts"]["unmatched_request_check"], 1)
        self.assertEqual(report["child_waits_per_pair_with_child_files"]["median"], 1)

    def test_child_coverage_and_lock_wait(self):
        self.worker.write_text(CLAIM + call(10, CHECK, FRESH + "; waited 2s for a running hook", start=4)
                               + call(13, CHECK, FRESH.replace("ran the checks", "reused the earlier run"))
                               + call(18, CREATE, PR))
        self.child.symlink_to(self.worker)
        report = self.report()
        self.assertEqual(report["fresh_green_standalone_wall_ms"], dict(n=1, median=7000, p95=7000))
        self.assertEqual(report["reported_standalone_lock_wait_seconds"]["median"], 2)
        self.assertEqual(report["backend_lane_and_test_time"], "unobserved")
        self.assertEqual(report["child_waits_per_pair_with_child_files"]["n"], 0)
        self.assertEqual(distribution(range(1, 21)), dict(n=20, median=10.5, p95=19))
