"""Resolve only release conflicts during an untouched merge of origin/main."""
import argparse
import json
import runpy
import subprocess
import sys
import tempfile
from pathlib import Path

MANIFESTS = (".claude-plugin/plugin.json", ".codex-plugin/plugin.json")
LOCK = "payload.lock.json"
RELEASE = (*MANIFESTS, LOCK)


def git(*args):
    return subprocess.check_output(["git", *args], text=True)


def check_merge():
    main = git("rev-parse", "--verify", "refs/remotes/origin/main").strip()
    if git("rev-parse", "--show-prefix").strip() or git("rev-parse", "--verify", "MERGE_HEAD").strip() != main:
        sys.exit("Run at the checkout root during a merge of the current origin/main.")
    if git("rev-parse", "--is-shallow-repository").strip() != "false":
        sys.exit("Full lock history required.")
    tree = git("rev-parse", "--verify", "AUTO_MERGE^{tree}").strip()
    conflicts = set(git("diff", "--name-only", "-z", "--diff-filter=U").split("\0")) - {""}
    if not conflicts or conflicts.difference(RELEASE):
        sys.exit("Expected conflicts only in the two plugin manifests or payload.lock.json.")
    staged = set(git("diff", "--cached", "--name-only", "-z", tree).split("\0")) - {""}
    # Adding a file with its markers still in it can match AUTO_MERGE exactly.
    if (staged != conflicts or git("ls-files", "--resolve-undo") or git("diff", "--name-only", tree)
            or git("ls-files", "--others", "--exclude-standard")):
        sys.exit("Unexpected local edits. Start from a clean checkout and leave the merge untouched.")
    for name in RELEASE:
        path = Path(name)
        if path.is_symlink() or not path.is_file() or path.stat().st_nlink != 1:
            sys.exit(f"Expected a regular, unlinked file at {name}.")
    return tree, git("rev-parse", "HEAD").strip(), main


def prepare(root, version, parents):
    build = runpy.run_path(str(root / "scripts/build-plugin"))
    sync = build["sync_module"]()
    history, retired, manifests = {}, set(), {}
    for parent in parents:
        old = json.loads(git("show", f"{parent}:{LOCK}"))
        if set(old) != {"version", "files", "history", "retired", "set_aside"}:
            sys.exit(f"Unexpected lock format at {parent}.")
        try:
            sync.validate_lock(old)
            if sync.version_key(version) <= sync.version_key(old["version"]):
                sys.exit(f"Choose a version newer than {old['version']}.")
        except sync.Refused as exc:
            sys.exit(str(exc))
        for path, hashes in old["history"].items():
            history.setdefault(path, set()).update(hashes)
        retired.update(old["retired"])
        for name in MANIFESTS:
            text = git("show", f"{parent}:{name}")
            field = f'"version": "{old["version"]}"'
            if (text.count('"version"') != 1 or field not in text
                    or json.loads(text)["version"] != old["version"]):
                sys.exit(f"Unexpected version field in {parent}:{name}.")
            updated = text.replace(field, f'"version": "{version}"')
            if manifests.setdefault(name, updated) != updated:
                sys.exit(f"{name} differs beyond its version. Resolve it by hand.")

    # A branch may have several committed locks with one placeholder version.
    # MERGE_HEAD is not in HEAD's log until after the merge commit.
    for rev in git("log", "--format=%H", *parents, "--", LOCK).split():
        for entry in json.loads(git("show", f"{rev}:{LOCK}"))["files"]:
            history.setdefault(entry["dst"], set()).add(entry["sha256"])
    seed = {"version": version, "history": {p: sorted(h) for p, h in history.items()},
            "retired": sorted(retired)}
    (root / LOCK).write_text(json.dumps(seed))
    for name, text in manifests.items():
        (root / name).write_text(text)
    (root / LOCK).write_text(build["render"](build["build_lock"]()))
    subprocess.run([sys.executable, "-I", "scripts/build-plugin", "--check"], cwd=root, check=True)


def resolve(version):
    tree, head, main = check_merge()
    # Build and validate in isolation before changing the merge or its index.
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp)
        git("clone", "-q", "--shared", "--no-checkout", ".", root)
        git("-C", root, "read-tree", "--reset", "-u", tree)
        prepare(root, version, (head, main))
        if check_merge() != (tree, head, main):
            sys.exit("The merge changed while rebuilding.")
        for name in RELEASE:
            Path(name).write_bytes((root / name).read_bytes())
        git("add", "--", *RELEASE)
    print(f"Staged the two manifests and lock for {version}. Review git diff --cached before committing.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("version", help="explicit release version newer than both parents")
    try:
        resolve(parser.parse_args().version)
    except (subprocess.CalledProcessError, OSError, KeyError, ValueError) as exc:
        sys.exit(str(exc))
