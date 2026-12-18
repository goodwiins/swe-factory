"""Run a real pytest pass and a real skipped shell case through the staged gate."""

import json
import sys

import pytest
import test_hooks as h

job, root, fake_tools = h.job, h.root, h.fake_tools


@pytest.mark.parametrize("script_changed", [True, False])
@pytest.mark.parametrize(
    "name,why,required",
    [
        ("test_shell_behavior", "requires RUN_CI_BASH", True),
        ("test_shell_behavior", "Bash 4.3 or newer required", True),
        ("test_cli", "Bash 4.3 or newer required", True),
        ("test_shell_behavior", "missing interpreter", True),
        ("test_redis", "optional Redis unavailable", False),
    ],
)
def test_shell_prerequisite(job, script_changed, name, why, required):
    w = job["wt"]
    h.set_round(job, 1)
    script = w / "run-ci.sh"
    script.write_text("echo original\n")
    h.git(w, "add", "run-ci.sh")
    # GOO-1111: run-ci.sh maps to no test, so a change to it runs the unit
    # lane (backend/tests). The fixture's other test files are stubs real
    # pytest cannot import; the shell test is the only test left.
    h.git(w, "rm", "-rq", "backend/tests")
    h.git(w, "commit", "-qm", "existing script")
    h.git(w, "update-ref", "refs/remotes/origin/develop", "HEAD")
    if script_changed:
        script.write_text("echo new\n")
    t = w / "backend/tests/unit/ci/test_cli.py"
    t.parent.mkdir(parents=True)
    t.write_text(
        "import pytest\n\ndef test_static():\n    assert True\n\n"
        f"def {name}():\n    pytest.skip(" + repr(why) + ")\n"
    )
    h.git(w, "add", "-A")
    # Only the staged gate's testing environment is synthetic. Use actual pytest in it.
    log = job["root"] / "realpytest.log"
    h.write_exe(
        job["venv_py"],
        "import sys,subprocess\n"
        "p=subprocess.run([" + repr(sys.executable) + ",*sys.argv[1:]],capture_output=True,text=True)\n"
        "with open(" + repr(str(log)) + ",'a') as f: f.write(p.stdout+p.stderr)\n"
        "print(p.stdout); print(p.stderr,file=sys.stderr); sys.exit(p.returncode)\n",
    )
    result = h.run_check("--check-staged", h.JOB, env=job["env"], cwd=w)
    assert log.exists(), result.stdout + result.stderr
    out = log.read_text()
    assert "1 passed, 1 skipped" in out, out[-500:]
    if script_changed:
        assert "no test maps to run-ci.sh: ran the unit lane (backend/tests)" in h.report(job)
    print(
        "AUDIT",
        json.dumps(
            {
                "kind": "pytest-skip",
                "changed_script": script_changed,
                "reason": why,
                "gate_exit": result.returncode,
                "headline": result.stdout.splitlines()[0],
                "skip_visible": why in out,
                "replay_inconclusive": "Shell replay inconclusive" in result.stdout,
            }
        ),
    )
    if required:
        assert result.returncode == 1 and "Shell regression skipped" in h.report(job), out
    else:
        assert result.returncode == 0, out
