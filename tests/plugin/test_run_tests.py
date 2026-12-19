"""The isolated runtime runner must leave a caller's Git checkout untouched."""
import os
import subprocess
from pathlib import Path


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
    launcher = tmp_path / "uv"
    launcher.write_text('#!/bin/sh\n'
                        'if git config --get-regexp "^factory[.]caller"; then exit 1; fi\n'
                        'git -C "$HOME/development/RAG_system" rev-parse --absolute-git-dir --git-path index\n')
    launcher.chmod(0o755)
    env.update(PATH=str(tmp_path) + os.pathsep + env["PATH"], GIT_DIR=str(gitdir),
               GIT_CONFIG_COUNT="1", GIT_CONFIG_KEY_0="factory.caller", GIT_CONFIG_VALUE_0="host",
               GIT_CONFIG_PARAMETERS="'factory.callerExtra'='host'",
               GIT_WORK_TREE=str(export), GIT_INDEX_FILE=str(tmp_path / "other-index"))
    result = subprocess.run([ROOT / "run-tests.sh"], cwd=tmp_path, env=env,
                            text=True, capture_output=True, check=True)
    assert (gitdir / "config").read_bytes() == before
    repo, index = result.stdout.splitlines()[-2:]
    assert repo.endswith("/factorytester/development/RAG_system/.git")
    assert index in (".git/index", repo + "/index")
