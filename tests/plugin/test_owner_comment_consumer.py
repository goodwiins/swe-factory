"""Exercise the owner comment comparison in the disposable runtime."""
import os
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[2]


def test_owner_comment_comparison(tmp_path):
    subprocess.run([ROOT / "run-tests.sh", "--pytest-python", sys.executable,
                    ROOT / "tests/owner_comment_consumer.py"], cwd=tmp_path, check=True, umask=0o002,
                   env={"HOME": str(tmp_path), "TMPDIR": str(tmp_path), "PATH": os.environ["PATH"]})
