"""Require a shipped plugin change to advance the version of the target release."""

import json
import runpy
import subprocess
import sys
from pathlib import Path

MANIFEST = ".claude-plugin/plugin.json"
SHIPPED = (
    "payload.lock.json", "hooks/", "scripts/", "skills/", ".claude-plugin/",
    "codex/", ".codex-plugin/", ".agents/plugins/",
)


def git(*args):
    return subprocess.check_output(["git", *args])


def main(base):
    # Compare changes introduced by this branch, even when main has advanced.
    changed = git("diff", "--name-only", f"{base}...HEAD", "--", *SHIPPED)
    if not changed:
        print("No shipped plugin files changed.")
        return 0

    # Use the same version ordering as the installed plugin.
    build = runpy.run_path(str(Path(__file__).resolve().parents[1] / "scripts/build-plugin"))
    sync = build["sync_module"]()
    old = json.loads(git("show", f"{base}:{MANIFEST}"))["version"]
    new = json.loads(git("show", f"HEAD:{MANIFEST}"))["version"]
    if sync.version_key(new) <= sync.version_key(old):
        print(f"Shipped plugin changes require a version newer than {old}. Found {new}.", file=sys.stderr)
        return 1
    print(f"Plugin version advanced from {old} to {new}.")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1]))
