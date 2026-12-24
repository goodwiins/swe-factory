"""Synthetic checks for the offline evidence comparison. No model, job or real report is used."""
import contextlib
import hashlib
import io
import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import improve
import run


# Replay grading never renders the input, so these cases need no fixture file.
CATALOG = [{"id": name, "role": "picker", "input": "unused.md", "expect": {"issue": "SYN-1"}}
           for name in ("pick-a", "pick-b", "pick-c")]
GOOD = "SYN-1\nPRIVATE-ARTIFACT-TEXT"
BAD = "NONE\nPRIVATE-ARTIFACT-TEXT"
PRIVATE = ("PRIVATE-ARTIFACT-TEXT", "private check name", "PRIVATE-ERROR", "private-model", "private-case",
           "PRIVATE-VALUE")


def evidence(case, host, salt="current"):
    return hashlib.sha256(f"{salt}:{host}:{case['id']}".encode()).hexdigest()


def old(name, host):
    return evidence({"id": name}, host, "old")


def baseline(host, **rows):
    """Rows map a case to (passed, evidence salt)."""
    return {"version": 1, "host": host, "cases": {
        name.replace("_", "-"): {"evidence_id": evidence({"id": name.replace("_", "-")}, host, salt), "passed": passed}
        for name, (passed, salt) in rows.items()}}


def report(host, **artifacts):
    """The recorded verdicts are wrong on purpose. Only the artifact may decide a grade."""
    return {"source": host, "summary": {"pass": 9, "fail": 0, "error": 0}, "results": [
        {"case": name.replace("_", "-"), "role": "picker", "host": host, "mode": "artifact",
         "origin": "PRIVATE-VALUE", "requested_model": "private-model", "artifact": artifact,
         "evidence_id": evidence({"id": name.replace("_", "-")}, host),
         "checks": {"private check name": True}, "status": "pass"}
        for name, artifact in artifacts.items()]}


class ImproveTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="improve-test-")
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name)
        self.baselines = self.folder / "baselines"
        self.baselines.mkdir()
        self.save_baseline(baseline("claude"))
        self.save_baseline(baseline("codex"))
        for target in (patch.object(improve, "load_cases", return_value=CATALOG),
                       patch.object(run, "evidence_id", evidence)):
            target.start()
            self.addCleanup(target.stop)

    def save_baseline(self, data, host=None):
        text = data if isinstance(data, str) else json.dumps(data)
        (self.baselines / f"{host or data['host']}.json").write_text(text, encoding="utf-8")

    def save_report(self, data, name="report.json"):
        path = self.folder / name
        path.write_text(data if isinstance(data, str) else json.dumps(data), encoding="utf-8")
        return str(path)

    def invoke(self, *args):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            try:
                status = improve.main(["--baseline-dir", str(self.baselines), *args])
            except SystemExit as exc:
                status = exc.code
        for secret in PRIVATE:
            self.assertNotIn(secret, out.getvalue() + err.getvalue())
        return status, out.getvalue(), err.getvalue()

    def git(self, *args):
        env = dict(os.environ, GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1")
        for key in list(env):  # a caller's GIT_DIR would redirect the temporary repository
            if key.startswith("GIT_") and not key.startswith("GIT_CONFIG_"):
                del env[key]
        identity = ["-c", "user.name=Synthetic", "-c", "user.email=synthetic@example.invalid",
                    "-c", "commit.gpgsign=false"]
        return subprocess.run(["git", "-C", str(self.repo), *identity, *args], check=True, capture_output=True,
                              text=True, env=env).stdout.strip()

    def base(self, **files):
        """Commit these hosts' baselines in a temporary repository and return the commit ID.

        A value may be baseline data, raw text or bytes. A host left out has no file."""
        if not hasattr(self, "repo"):
            self.repo = self.folder / "repo"
            self.repo.mkdir()
            self.git("init", "--quiet")
            target = patch.object(improve, "ROOT", self.repo)
            target.start()
            self.addCleanup(target.stop)
        folder = self.repo / "evals/baselines"
        folder.mkdir(parents=True, exist_ok=True)
        for host in improve.HOSTS:
            path = folder / f"{host}.json"
            data = files.get(host)
            if data is None:
                if path.exists():
                    path.unlink()
            elif isinstance(data, bytes):
                path.write_bytes(data)
            else:
                path.write_text(data if isinstance(data, str) else json.dumps(data), encoding="utf-8")
        self.git("add", "--all")
        self.git("commit", "--quiet", "--allow-empty", "-m", "synthetic base")
        return self.git("rev-parse", "HEAD")

    def check(self, *args):
        status, out, _ = self.invoke("--json", *args)
        return status, json.loads(out)["hosts"]

    def assert_rejected(self, *args):
        status, out, err = self.invoke(*args)
        self.assertEqual((status, out), (2, ""))
        self.assertTrue(err.strip())

    def test_empty_baselines_are_advisory_until_strict(self):
        status, hosts = self.check()
        self.assertEqual(status, 0)
        for host in ("claude", "codex"):
            self.assertEqual(hosts[host]["unmeasured"], ["pick-a", "pick-b", "pick-c"])
            self.assertEqual(hosts[host]["failed"], [])
            self.assertEqual(hosts[host]["next"],
                             f"python3 evals/run.py --host {host} --case pick-a --json")
        self.assertEqual(self.check("--strict")[0], 1)
        self.assertEqual(self.check("--check")[0], 0)

    def test_report_is_rescored_and_new_failure_blocks(self):
        status, hosts = self.check("--report", self.save_report(report("claude", pick_a=GOOD, pick_b=BAD)))
        self.assertEqual(status, 1)
        claude = hosts["claude"]
        self.assertEqual(claude["newly_measured"], ["pick-a", "pick-b"])
        self.assertEqual(claude["failed"], ["pick-b"])
        self.assertEqual(claude["passed"], 1)
        self.assertEqual(claude["unmeasured"], ["pick-c"])
        self.assertEqual(claude["next"], "python3 evals/run.py --host claude --case pick-b --json")
        self.assertEqual(hosts["codex"]["newly_measured"], [])

    def test_regression_is_not_cancelled_by_a_fix(self):
        self.save_baseline(baseline("codex", pick_a=(True, "current"), pick_b=(False, "current")))
        status, hosts = self.check("--report", self.save_report(report("codex", pick_a=BAD, pick_b=GOOD)))
        self.assertEqual(status, 1)
        self.assertEqual((hosts["codex"]["regressed"], hosts["codex"]["fixed"]), (["pick-a"], ["pick-b"]))
        self.assertEqual(hosts["codex"]["failed"], ["pick-a"])
        self.assertEqual(hosts["claude"]["regressed"], [])

    def test_unreported_cases_keep_their_baseline_state(self):
        self.save_baseline(baseline("claude", pick_a=(True, "current"), pick_b=(False, "current")))
        status, hosts = self.check("--report", self.save_report(report("claude", pick_c=GOOD)))
        self.assertEqual(status, 1)
        claude = hosts["claude"]
        self.assertEqual((claude["still_failing"], claude["failed"]), (["pick-b"], ["pick-b"]))
        self.assertEqual((claude["passed"], claude["newly_measured"]), (2, ["pick-c"]))
        self.assertEqual(claude["next"], "python3 evals/run.py --host claude --case pick-b --json")

    def test_clean_evidence_passes_strict(self):
        for host in ("claude", "codex"):
            self.save_baseline(baseline(host, **{case["id"]: (True, "current") for case in CATALOG}))
        status, hosts = self.check("--strict")
        self.assertEqual(status, 0)
        self.assertEqual((hosts["claude"]["passed"], hosts["claude"]["next"]), (3, None))

    def test_changed_evidence_is_stale_until_measured_again(self):
        rows = {"pick_a": (True, "old"), "pick_b": (False, "old"), "pick_c": (True, "old")}
        self.save_baseline(baseline("claude", **rows))
        status, hosts = self.check()
        self.assertEqual(status, 1)
        self.assertEqual(hosts["claude"]["stale"], ["pick-a", "pick-b", "pick-c"])
        self.assertEqual((hosts["claude"]["passed"], hosts["claude"]["failed"]), (0, ["pick-b"]))
        self.assertEqual(self.check("--strict")[0], 1)

        status, hosts = self.check("--report", self.save_report(report("claude", pick_a=BAD, pick_b=GOOD)))
        self.assertEqual(status, 1)
        claude = hosts["claude"]
        self.assertEqual((claude["regressed"], claude["fixed"], claude["stale"]), (["pick-a"], ["pick-b"], ["pick-c"]))

    def test_stale_passes_take_priority_over_expanding_coverage(self):
        self.save_baseline(baseline("codex", pick_b=(True, "old")))
        status, hosts = self.check()
        self.assertEqual(status, 0)
        self.assertEqual(hosts["codex"]["next"], "python3 evals/run.py --host codex --case pick-b --json")
        self.assertEqual(self.check("--strict")[0], 1)

    def test_disjoint_reports_merge_and_overlap_is_rejected(self):
        first = self.save_report(report("claude", pick_a=GOOD), "one.json")
        second = self.save_report(report("claude", pick_b=GOOD), "two.json")
        other = self.save_report(report("codex", pick_a=GOOD), "three.json")
        status, hosts = self.check("--report", first, "--report", second, "--report", other)
        self.assertEqual(status, 0)
        self.assertEqual(hosts["claude"]["newly_measured"], ["pick-a", "pick-b"])
        self.assertEqual(hosts["codex"]["newly_measured"], ["pick-a"])
        self.assert_rejected("--report", first, "--report", first)

    def test_incomplete_or_untrusted_reports_stop_the_check(self):
        def changed(**fields):
            data = report("claude", pick_a=GOOD)
            data["results"][0].update(fields)
            return data

        doubled = report("claude", pick_a=GOOD)
        doubled["results"] *= 2
        missing = report("claude", pick_a=GOOD)
        del missing["results"][0]["evidence_id"]
        text = json.dumps(report("claude", pick_a=GOOD))
        bad = {
            "replay source": dict(report("claude", pick_a=GOOD), source="replay"),
            "unknown source": dict(report("claude", pick_a=GOOD), source="private-model"),
            "other host row": changed(host="codex"),
            "replay row": changed(host=None),
            "blank artifact": changed(artifact=" \n"),
            "no artifact": changed(artifact=None),
            "error text": changed(error="PRIVATE-ERROR"),
            "error status": changed(status="error"),
            "unknown status": changed(status="skipped"),
            "old evidence": changed(evidence_id=old("pick-a", "claude")),
            "other host evidence": changed(evidence_id=evidence({"id": "pick-a"}, "codex")),
            "unknown case": changed(case="private-case"),
            "unhashable case": changed(case=["private-case"]),
            "duplicate case": doubled,
            "missing evidence": missing,
            "no rows": dict(report("claude"), results=[]),
            "not an object": ["private-case"],
            "duplicate key": text[:-1] + ', "source": "claude"}',
            "not JSON": "PRIVATE-VALUE",
        }
        for name, data in bad.items():
            with self.subTest(name):
                path = self.save_report(data)
                self.assert_rejected("--report", path)
                self.assert_rejected("--record", path)
        self.assert_rejected("--report", str(self.folder / "absent.json"))

    def test_ungradable_artifact_is_never_a_fix(self):
        self.save_baseline(baseline("claude", pick_a=(False, "current")))
        path = self.save_report(report("claude", pick_a=GOOD))
        broken = [{"case": "pick-a", "status": "error", "error": "PRIVATE-ERROR"}]
        with patch.object(run, "evaluate", return_value=broken):
            self.assert_rejected("--report", path)
            self.assert_rejected("--record", path)

    def test_grader_exception_is_incomplete_and_never_prints_the_artifact(self):
        path = self.save_report(report("claude", pick_a=GOOD))
        with patch.object(run, "evaluate", side_effect=KeyError("PRIVATE-ARTIFACT-TEXT")):
            self.assert_rejected("--report", path)
            self.assert_rejected("--record", path)

    def test_malformed_baselines_stop_the_check(self):
        def changed(**fields):
            data = baseline("claude", pick_a=(True, "current"))
            data["cases"]["pick-a"].update(fields)
            return data

        text = json.dumps(baseline("claude", pick_a=(True, "current")))
        bad = {
            "extra row key": changed(artifact="PRIVATE-ARTIFACT-TEXT"),
            "extra key": dict(baseline("claude"), note="PRIVATE-VALUE"),
            "other host": baseline("codex"),
            "old version": dict(baseline("claude"), version=0),
            "boolean version": dict(baseline("claude"), version=True),
            "unknown case": dict(baseline("claude"), cases={"private-case": {"evidence_id": "a" * 64, "passed": True}}),
            "short evidence": changed(evidence_id="abc"),
            "uppercase evidence": changed(evidence_id="A" * 64),
            "numeric verdict": changed(passed=1),
            "list of cases": dict(baseline("claude"), cases=[]),
            "duplicate key": text[:-1] + ', "host": "claude"}',
            "empty file": "",
        }
        for name, data in bad.items():
            with self.subTest(name):
                self.save_baseline(data, "claude")
                self.assert_rejected()
                self.assert_rejected("--record", self.save_report(report("claude", pick_b=GOOD)))
        (self.baselines / "claude.json").unlink()
        self.assert_rejected()

    def test_current_evidence_must_be_a_digest(self):
        with patch.object(run, "evidence_id", return_value="PRIVATE-VALUE"):
            self.assert_rejected()

    def test_human_output_is_compact_and_names_only_catalog_cases(self):
        self.save_baseline(baseline("claude", pick_a=(True, "current"), pick_c=(True, "old")))
        status, out, _ = self.invoke("--report", self.save_report(report("claude", pick_a=BAD)))
        self.assertEqual(status, 1)
        self.assertIn("regressed: pick-a", out)
        self.assertIn("stale (advisory): pick-c", out)
        self.assertIn("unmeasured (advisory): pick-b", out)
        self.assertIn("python3 evals/run.py --host claude --case pick-a --json", out)
        self.assertLess(len(out.splitlines()), 12)
        _, out, _ = self.invoke("--strict")
        self.assertIn("stale: pick-c", out)
        self.assertNotIn("advisory", out)

    def test_record_prints_one_host_baseline_without_writing(self):
        self.save_baseline(baseline("claude", pick_a=(True, "old"), pick_c=(False, "old")))
        before = {path.name: path.read_bytes() for path in self.baselines.iterdir()}
        status, out, _ = self.invoke("--record", self.save_report(report("claude", pick_a=BAD, pick_b=GOOD)))
        self.assertEqual(status, 0)
        self.assertEqual(json.loads(out), {"version": 1, "host": "claude", "cases": {
            "pick-a": {"evidence_id": evidence({"id": "pick-a"}, "claude"), "passed": False},
            "pick-b": {"evidence_id": evidence({"id": "pick-b"}, "claude"), "passed": True},
            "pick-c": {"evidence_id": old("pick-c", "claude"), "passed": False},
        }})
        self.assertEqual({path.name: path.read_bytes() for path in self.baselines.iterdir()}, before)

        self.save_baseline(out, "claude")
        status, hosts = self.check()
        self.assertEqual(status, 1)
        self.assertEqual((hosts["claude"]["still_failing"], hosts["claude"]["stale"]), (["pick-a"], ["pick-c"]))

    def test_record_excludes_check_options(self):
        path = self.save_report(report("claude", pick_a=GOOD))
        for extra in (["--check"], ["--strict"], ["--report", path], ["--json"], ["--against", self.base()]):
            with self.subTest(extra):
                self.assert_rejected("--record", path, *extra)

    def test_against_keeps_the_comparison_when_every_base_row_remains(self):
        rows = {"pick_a": (True, "current"), "pick_b": (False, "current")}
        rev = self.base(claude=baseline("claude", **rows), codex=baseline("codex", **rows))
        # Changed fingerprints and an added row are not a removal.
        self.save_baseline(baseline("claude", pick_a=(True, "old"), pick_b=(False, "old"), pick_c=(True, "current")))
        self.save_baseline(baseline("codex", pick_a=(True, "old"), pick_b=(True, "current")))
        status, hosts = self.check("--check", "--against", rev)
        self.assertEqual(status, 1)
        self.assertEqual((hosts["claude"]["stale"], hosts["claude"]["failed"]), (["pick-a", "pick-b"], ["pick-b"]))
        self.assertEqual((hosts["codex"]["stale"], hosts["codex"]["failed"]), (["pick-a"], []))
        self.assertEqual(hosts, self.check()[1])

        self.save_baseline(baseline("claude", pick_a=(True, "old"), pick_b=(True, "current")))
        self.assertEqual(self.check("--against", rev)[0], 0)
        self.assertEqual(self.check("--against", rev, "--strict")[0], 1)
        self.assertEqual(self.invoke("--against", rev)[0], 0)

    def test_against_rejects_a_row_removed_from_one_host(self):
        rows = {"pick_a": (True, "current"), "pick_b": (False, "current")}
        rev = self.base(claude=baseline("claude", **rows), codex=baseline("codex", **rows))
        self.save_baseline(baseline("claude", **rows))
        for kept in ({"pick_a": (True, "current")}, {"pick_b": (False, "current")}, {}):
            with self.subTest(kept=sorted(kept)):
                self.save_baseline(baseline("codex", **kept))
                self.assertIn(self.invoke()[0], (0, 1))
                self.assert_rejected("--against", rev)
                self.assert_rejected("--against", rev, "--json", "--strict")

    def test_against_rejects_a_row_removed_from_both_hosts_and_the_catalog(self):
        rev = self.base(**{host: baseline(host, pick_a=(True, "current"), pick_c=(False, "current"))
                           for host in improve.HOSTS})
        for host in improve.HOSTS:
            self.save_baseline(baseline(host, pick_a=(True, "current")))
        with patch.object(improve, "load_cases", return_value=CATALOG[:2]):
            self.assertEqual(self.invoke()[0], 0)
            self.assert_rejected("--against", rev)

    def test_against_rejects_a_renamed_row(self):
        rev = self.base(**{host: baseline(host, pick_a=(True, "current")) for host in improve.HOSTS})
        for host in improve.HOSTS:
            self.save_baseline(baseline(host, pick_b=(True, "current")))
        self.assertEqual(self.invoke()[0], 0)
        self.assert_rejected("--against", rev)

    def test_against_permits_a_base_that_predates_both_baselines(self):
        rev = self.base()
        self.save_baseline(baseline("claude", pick_a=(True, "current")))
        status, hosts = self.check("--against", rev)
        self.assertEqual((status, hosts["claude"]["passed"]), (0, 1))
        self.assertEqual(hosts, self.check()[1])

    def test_against_requires_a_full_commit_id_in_this_checkout(self):
        rev = self.base()
        tree = self.git("rev-parse", "HEAD^{tree}")
        self.git("tag", "PRIVATE-VALUE")
        bad = {"absent commit": "0" * 40, "other absent commit": "f" * 40, "short": rev[:12], "name": "HEAD",
               "tag": "PRIVATE-VALUE", "uppercase": rev.upper(), "tree": tree, "padded": rev + "\n",
               "expression": rev[:38] + "~1", "empty": ""}
        for name, value in bad.items():
            with self.subTest(name):
                self.assert_rejected("--against", value)

    def test_against_rejects_incomplete_or_malformed_base_evidence(self):
        good = baseline("codex", pick_a=(True, "current"))
        extra = baseline("claude", pick_a=(True, "current"))
        extra["cases"]["pick-a"]["artifact"] = "PRIVATE-ARTIFACT-TEXT"
        text = json.dumps(baseline("claude"))
        bad = {
            "only codex": None,
            "not JSON": "PRIVATE-VALUE",
            "empty file": "",
            "not UTF-8": b"\xff\xfe",
            "not an object": ["private-case"],
            "other host": baseline("codex"),
            "old version": dict(baseline("claude"), version=0),
            "extra key": dict(baseline("claude"), note="PRIVATE-VALUE"),
            "extra row key": extra,
            "list of cases": dict(baseline("claude"), cases=[]),
            "duplicate key": text[:-1] + ', "host": "claude"}',
        }
        for name, data in bad.items():
            with self.subTest(name):
                self.assert_rejected("--against", self.base(claude=data, codex=good))
        self.assert_rejected("--against", self.base(claude=baseline("claude")))

    def test_against_reads_a_base_row_for_a_case_outside_the_catalog(self):
        gone = {"version": 1, "host": "claude", "cases": {"private-case": {"evidence_id": "a" * 64, "passed": True}}}
        rev = self.base(claude=gone, codex=baseline("codex"))
        self.assertEqual(self.invoke()[0], 0)
        self.assert_rejected("--against", rev)

    def test_git_hook_environment_cannot_redirect_base_lookup(self):
        rev = self.base(**{host: baseline(host) for host in improve.HOSTS})
        with patch.dict(os.environ, GIT_DIR=str(self.folder / "foreign.git"), GIT_WORK_TREE=str(self.folder)):
            self.assertEqual(self.invoke("--against", rev)[0], 0)

    def test_against_fails_closed_when_git_cannot_answer(self):
        rev = self.base(**{host: baseline(host) for host in improve.HOSTS})
        self.assertEqual(self.invoke("--against", rev)[0], 0)
        failed = subprocess.CompletedProcess([], 128, b"", b"PRIVATE-ERROR")
        for name, outcome in {"missing": OSError("PRIVATE-ERROR"), "failed": failed,
                              "slow": subprocess.TimeoutExpired("PRIVATE-VALUE", 1)}.items():
            with self.subTest(name), patch.object(improve.subprocess, "run", side_effect=[outcome]):
                self.assert_rejected("--against", rev)
        real = subprocess.run
        for failing in ("ls-tree", "blob"):
            def run(command, failing=failing, **options):
                return failed if failing in command else real(command, **options)
            with self.subTest(failing), patch.object(improve.subprocess, "run", side_effect=run):
                self.assert_rejected("--against", rev)


class CheckedInBaselineTest(unittest.TestCase):
    def test_invalid_catalog_is_rejected_before_rendering(self):
        for cases in [[], CATALOG * 2, [dict(CATALOG[0], id="two words")],
                      [dict(CATALOG[0], input="../not-a-fixture.md")]]:
            with self.subTest(cases=cases), patch.object(Path, "read_text", return_value=json.dumps(cases)):
                with self.assertRaises(improve.EvidenceError):
                    improve.load_cases()

    def test_reviewed_baselines_preserve_seed_coverage(self):
        cases = improve.load_cases()
        for host in improve.HOSTS:
            rows = improve.load_baseline(improve.BASELINES, host, {case["id"] for case in cases})
            self.assertLessEqual({"picker-shortlist", "picker-shortlist-incomplete",
                                  "decision-interrupted-draft", "decision-unconfirmed-linear"}, rows.keys())


if __name__ == "__main__":
    unittest.main()
