"""The isolated runtime runner must leave a caller's Git checkout untouched."""
import os
import shutil
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[2]


def test_runner_initializes_its_own_repository(tmp_path):
    caller = tmp_path / "caller"
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update(HOME=str(tmp_path), TMPDIR=str(tmp_path), FACTORY_LIVE="0")
    subprocess.run(["git", "init", "-q", caller], env=env, check=True)
    gitdir = caller / ".git"
    export = tmp_path / "export"
    export.mkdir()
    before = (gitdir / "config").read_bytes()
    # Stop at the test launcher and report which repository the tests would see.
    launcher = tmp_path / "caller-python"
    launcher.write_text('#!/bin/sh\n'
                        'if [ "$1" = -I ]; then exec "$STAGE_PYTHON" "$@"; fi\n'
                        'if git config --get-regexp "^factory[.]caller"; then exit 1; fi\n'
                        'git -C "$HOME/development/RAG_system" rev-parse --absolute-git-dir --git-path index\n')
    launcher.chmod(0o755)
    env.update(STAGE_PYTHON=sys.executable, GIT_DIR=str(gitdir),
               GIT_CONFIG_COUNT="1", GIT_CONFIG_KEY_0="factory.caller", GIT_CONFIG_VALUE_0="host",
               GIT_CONFIG_PARAMETERS="'factory.callerExtra'='host'",
               GIT_WORK_TREE=str(export), GIT_INDEX_FILE=str(tmp_path / "other-index"))
    result = subprocess.run([ROOT / "run-tests.sh", "--pytest-python", launcher], cwd=tmp_path, env=env,
                            text=True, capture_output=True, check=True)
    assert (gitdir / "config").read_bytes() == before
    repo, index = result.stdout.splitlines()[-2:]
    assert repo.endswith("/factorytester/development/RAG_system/.git")
    assert index in (".git/index", repo + "/index")


@pytest.mark.skipif(not shutil.which("uv"), reason="runtime launcher needs uv")
def test_concurrent_runners_own_their_child_pytest(tmp_path):
    """A shared uv run overlay can disappear before the next child starts."""
    env = dict(os.environ, TMPDIR=str(tmp_path), FACTORY_LIVE="0", UV_OFFLINE="1", UV_PYTHON=sys.executable)
    # Packaging-only jobs do not always have the runtime wheels cached.
    requirements = ROOT / ".circleci/test-requirements.txt"
    ready = subprocess.run(["uv", "run", "--no-project", "--with-requirements", requirements,
                            "python", "-I", "-c", "import pytest"], cwd=tmp_path, env=env, capture_output=True)
    if ready.returncode:
        pytest.skip("pinned runtime dependencies unavailable offline")
    probe = tmp_path / "child_probe.py"
    probe.write_text('''
import os, subprocess, sys
from pathlib import Path
import pytest

def test_children():
    prefix = Path(sys.prefix).resolve()
    assert prefix.parent == Path.home().resolve().parent
    assert Path(pytest.__file__).resolve().is_relative_to(prefix)
    env = {key: os.environ[key] for key in ("HOME", "PATH")}
    for python in (sys.executable, "python", "python3"):
        out = subprocess.check_output([python, "-I", "-c", "import pytest; print(pytest.__file__)"],
                                      env=env, text=True)
        assert Path(out.strip()).samefile(pytest.__file__)
''')

    def run():
        result = subprocess.run([ROOT / "run-tests.sh", probe], cwd=tmp_path, env=env,
                                capture_output=True, text=True, timeout=90)
        assert result.returncode == 0, result.stdout + result.stderr
        return result.stdout.splitlines()[0]

    with ThreadPoolExecutor(max_workers=2) as pool:
        runs = [pool.submit(run) for _ in range(2)]
        assert runs[0].result() != runs[1].result()
