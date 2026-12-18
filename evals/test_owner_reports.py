"""The improvement loop must fail closed without copying case artifacts."""
import io
import json
import subprocess
import tempfile
import unittest
import xml.etree.ElementTree as ET
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

import owner_loop as loop


def suite():
    root = ET.Element("testsuite")
    for name in loop.CASES:
        test = ET.SubElement(root, "testcase", name=name)
        if name.startswith("test_delivery["):
            props = ET.SubElement(test, "properties")
            for key, target in loop.TARGETS.items():
                ET.SubElement(props, "property", name=key, value=str(target))
    return root


def read(root):
    return loop.results(io.BytesIO(ET.tostring(root)))


class OwnerReportTests(unittest.TestCase):
    def test_fixing_two_does_not_hide_one_regression(self):
        past = suite()
        for case in past[-2:]:
            ET.SubElement(case, "failure")
        current = suite()
        ET.SubElement(current[0], "failure", message="private input")
        ET.SubElement(current[0], "system-out").text = "private input"
        report = loop.compare(read(current), read(past))
        self.assertEqual(len(report["fixed"]), 2)
        self.assertEqual(report["regressed"], [current[0].get("name")])
        self.assertIn(current[0].get("name"), report["next"]["replay"])
        self.assertNotIn("private input", json.dumps(report))

    def test_protected_gate_failure_comes_first(self):
        current = suite()
        for case in (current[0], current[-1]):
            ET.SubElement(case, "failure")
        report = loop.compare(read(current), {})
        self.assertIn("sensitive", report["next"]["case"])

    def test_missing_duplicate_skipped_or_unexpected_cases_are_not_success(self):
        for kind in ("missing", "duplicate", "skipped", "error", "unknown"):
            with self.subTest(kind=kind), self.assertRaises(ValueError):
                current = suite()
                if kind == "missing":
                    current.remove(current[0])
                elif kind == "duplicate":
                    current.append(current[0])
                elif kind == "unknown":
                    current[0].set("name", "private input")
                else:
                    ET.SubElement(current[0], kind)
                read(current)

    def test_passing_labels_do_not_override_failed_or_missing_measurements(self):
        for change in ("missing", "extra_prompts", "extra_writes", "confirmations"):
            with self.subTest(change=change), self.assertRaises(ValueError):
                current = suite()
                props = current.find(".//properties")
                if change == "missing":
                    props.clear()
                else:
                    props.find(f"property[@name='{change}']").set("value", "2")
                read(current)

    def test_baseline_must_be_intact_but_new_cases_can_be_added(self):
        past = read(suite())
        newest, _ = past.popitem()
        report = loop.compare(read(suite()), {})
        report["cases"] = past
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp) / "baseline.json"
            stream = io.StringIO()
            with redirect_stderr(stream), redirect_stdout(stream), patch.object(
                    loop, "replay", return_value=read(suite())) as replay:
                base.write_text(json.dumps(report))
                self.assertEqual(loop.main(["--baseline", str(base)]), 2)
                report["total"] = len(past)
                base.write_text('{"version":1,' + json.dumps(report)[1:])
                self.assertEqual(loop.main(["--baseline", str(base)]), 2)
                replay.assert_not_called()
                base.write_text(json.dumps(report))
                self.assertEqual(loop.main(["--baseline", str(base)]), 0)
            self.assertIn("1 new", stream.getvalue())
            self.assertEqual(loop.compare(read(suite()), past)["added"], [newest])

    def test_timeout_or_inconsistent_runner_status_is_incomplete(self):
        for error in (True, False):
            stream = io.StringIO()
            with patch.object(loop.subprocess, "run") as run, redirect_stderr(stream), patch.object(
                    loop, "results", return_value=read(suite())):
                if error:
                    run.side_effect = subprocess.TimeoutExpired("private input", 180)
                else:
                    run.return_value.returncode = 1
                self.assertEqual(loop.main([]), 2)
                self.assertEqual(run.call_args.kwargs["env"]["FACTORY_LIVE"], "0")
                self.assertEqual(run.call_args.kwargs["env"]["UV_OFFLINE"], "1")
                self.assertEqual(run.call_args.kwargs["timeout"], 180)
                self.assertNotIn("private input", stream.getvalue())

    def test_compare_against_previous_output_and_choose_exit_status(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp) / "base.json"
            stream = io.StringIO()
            with redirect_stdout(stream), patch.object(loop, "replay", return_value=read(suite())):
                self.assertEqual(loop.main(["--json"]), 0)
            base.write_text(stream.getvalue())
            failed = suite()
            ET.SubElement(failed[0], "failure")
            stream = io.StringIO()
            with redirect_stdout(stream), patch.object(loop, "replay", return_value=read(failed)):
                self.assertEqual(loop.main(["--baseline", str(base)]), 1)
            self.assertIn("REGRESSION", stream.getvalue())
            base.write_text('{"version":1,"cases":{"private input":{}}}')
            stream = io.StringIO()
            with redirect_stderr(stream), patch.object(loop, "replay") as replay:
                self.assertEqual(loop.main(["--baseline", str(base)]), 2)
                replay.assert_not_called()
            self.assertNotIn("private input", stream.getvalue())
