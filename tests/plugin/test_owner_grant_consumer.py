"""Exercise the synthetic resolve and reply comparisons in Factory's disposable runtime."""
import os
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[2]


def test_shadow_mode_consumer(tmp_path):
    subprocess.run([ROOT / "run-tests.sh", "--pytest-python", sys.executable,
                    ROOT / "tests/owner_mode_consumer.py"],
                   cwd=tmp_path, check=True,
                   env={"HOME": str(tmp_path), "TMPDIR": str(tmp_path), "PATH": os.environ["PATH"]})


def test_shadow_resolve_consumer(tmp_path):
    subprocess.run([ROOT / "run-tests.sh", "--pytest-python", sys.executable,
                    ROOT / "tests/owner_grant_consumer.py", ROOT / "tests/owner_shared_state.py",
                    ROOT / "tests/owner_reply_comparison.py"],
                   cwd=tmp_path, check=True,
                   umask=0o002,  # Reproduce group-writable CI defaults in the child only.
                   env={"HOME": str(tmp_path), "TMPDIR": str(tmp_path), "PATH": os.environ["PATH"]})
