"""Record which checkout and base a CI job tests."""

import argparse
import json
import subprocess
from pathlib import Path

MACOS_PREFIXES = (
    ".agents/plugins/", ".circleci/", ".travis/", ".claude/", ".claude-plugin/", ".codex/",
    ".codex-plugin/", "codex/", "hooks/", "payload/", "scripts/", "skills/", "tests/plugin/",
)
MACOS_FILES = {
    ".github/workflows/plugin.yml", ".travis.yml", "payload.lock.json", "pyproject.toml", "run-tests.sh",
    "ui/run.sh", "ui/tests/test_run_sh.py", "uv.lock",
}


def git(*args):
    return subprocess.check_output(["git", *args], text=True).strip()


def checkout_evidence(repository, base_ref, base, workflow_id):
    head = git("rev-parse", "HEAD")
    base_sha = git("rev-parse", "--verify", f"{base}^{{commit}}")
    ancestor = subprocess.run(["git", "merge-base", "--is-ancestor", base_sha, head])
    if ancestor.returncode == 1:
        raise ValueError(f"Checkout {head} does not contain {base_ref} at {base_sha}. Update the branch and rerun CI.")
    ancestor.check_returncode()
    changed = git("diff", "--name-only", "--no-renames", "-z", base_sha, head, "--").split("\0")
    return {
        "schema": 1,
        "repository": repository,
        "head_sha": head,
        "tree_sha": git("rev-parse", f"{head}^{{tree}}"),
        "base_ref": base_ref,
        "base_sha": base_sha,
        "workflow_id": workflow_id,
        "macos_required": any(path in MACOS_FILES or path.startswith(MACOS_PREFIXES) for path in changed),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repository", required=True)
    parser.add_argument("--base-ref", default="main")
    parser.add_argument("--base", required=True)
    parser.add_argument("--workflow-id", required=True)
    parser.add_argument("--branch")
    parser.add_argument("--job-number")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    try:
        evidence = checkout_evidence(args.repository, args.base_ref, args.base, args.workflow_id)
    except (ValueError, subprocess.CalledProcessError) as error:
        parser.exit(1, f"{error}\n")
    if args.branch:
        evidence["branch"] = args.branch
    if args.job_number:
        evidence["job_number"] = args.job_number
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(evidence, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
