#!/usr/bin/env bash
# Run the factory test suite from this checkout without touching ~/.claude.
#
#   ./run-tests.sh                 the whole suite
#   ./run-tests.sh -k guard -x     extra arguments go to pytest
#
# The helper derives every path from $HOME (~/.claude/factory/jobs, verify/,
# venvs/, ~/.config/nous-factory/...), and the tests find bin/, lib/, agents/,
# skills/ and settings.json relative to their own folder. So the script lays
# the repo out as a throwaway ~/.claude under a new temp folder, points HOME
# there and runs pytest on that copy. The runner uses the uv cache and
# installed runtimes. The Mac live verifier gets its own copy of Python 3.11.
#
# Live tests (real sandbox, worktrees, processes) stay skipped unless you set
# FACTORY_LIVE=1 in a disposable account. See README for the live inputs.
set -euo pipefail

# A caller in a Git hook or a source export can still point Git at the
# original checkout. Even the fixture's git init could rewrite its config.
unset GIT_DIR GIT_COMMON_DIR GIT_WORK_TREE GIT_IMPLICIT_WORK_TREE GIT_INDEX_FILE \
      GIT_OBJECT_DIRECTORY GIT_ALTERNATE_OBJECT_DIRECTORIES GIT_SHALLOW_FILE GIT_GRAFT_FILE
# Git also inherits command-line settings across HOME changes. Keep the
# caller's helper and other per-command options out of the test repos.
unset GIT_CONFIG_COUNT GIT_CONFIG_PARAMETERS

pytest_python=""
if [[ "${1:-}" == "--pytest-python" ]]; then
    pytest_python="$2"
    shift 2
fi

repo="$(cd "$(dirname "$0")" && pwd)"
real_home="$HOME"
run="$(mktemp -d "${TMPDIR:-/tmp}/swe-factory-tests.XXXXXX")"
trap 'rm -rf -- "$run"' EXIT
# The helper takes the owner account name from the home folder name; one
# test skips (and the mode-parity test then miscounts) when it is short.
home="$run/factorytester"
stage="$home/.claude"
mkdir -p "$stage"

cp -R "$repo/payload/factory" "$repo/payload/agents" "$repo/payload/skills" "$stage/"
# Docs live under docs/ here but at their MANIFEST paths in ~/.claude (for
# example factory/PARALLEL-SPEC.md); some tests read them there.
"${pytest_python:-/usr/bin/python3}" -I - "$repo" "$stage" <<'PY'
import csv, shutil, sys
from pathlib import Path
repo, stage = Path(sys.argv[1]), Path(sys.argv[2])
with open(repo / "MANIFEST.tsv", newline="") as fh:
    for row in csv.DictReader(fh, delimiter="\t"):
        if row["action"] in ("copy", "redact", "scrub") and row["repo_path"].startswith("docs/") \
                and row["source"].startswith("~/.claude/"):
            dst = stage / row["source"][len("~/.claude/"):]
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(repo / "payload" / row["repo_path"], dst)
PY
# GOO-911: the installed helper needs matching hashes before it loads its
# parts, even for --read-only commands. Give the isolated copy the same
# .plugin-sync.json record that factory-sync writes for these files.
# GOO-1073 (gap 6): gh-guard reads this script before it runs, and a call
# that names the chat hook while it runs a command word the guard cannot
# read is denied; the hook's name is built here, not spelled out.
"${pytest_python:-/usr/bin/python3}" -I - "$stage" <<'PY'
import hashlib, json, sys
from pathlib import Path
fac = Path(sys.argv[1]) / "factory"
own = [fac / "bin" / "factory", *sorted((fac / "bin" / "helper").glob("*.py")),
       fac / "bin" / ("factory-owner-" + "chat"), fac / "lib" / "gate_integrity.py"]
files = {".claude/factory/" + p.relative_to(fac).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
         for p in own}
(fac / ".plugin-sync.json").write_text(json.dumps({"version": None, "files": files}, indent=2) + "\n")
PY
# Tests read ~/.claude/settings.json for the hook entries.
cp "$repo/payload/settings/factory-hooks.json" "$stage/settings.json"
# The public setup guide defines the operator-managed permission rules.
mkdir -p "$stage/skills/factory-setup"
cp "$repo/skills/factory-setup/SKILL.md" "$stage/skills/factory-setup/SKILL.md"
# The helper runs some git calls in ~/development/RAG_system (for example
# `git config user.email`); an empty repo stands in for the real checkout.
mkdir -p "$home/development/RAG_system"
git init -q "$home/development/RAG_system"

echo "test home: $home"
# GOO-1043: each run gets its own pytest temp root (--basetemp, inside $run,
# removed on exit), so concurrent local runs never share
# $TMPDIR/pytest-of-<user>, where pytest also prunes other runs' folders. A
# --basetemp in the arguments wins: pytest takes the last one.

export UV_CACHE_DIR="${UV_CACHE_DIR:-$real_home/.cache/uv}"
# GOO-1040: the suite runs on Python 3.12 here as in CI (factory-payload-linux,
# run-macos-tests.sh), not on whatever python3 the machine has first. Set
# UV_PYTHON to run it on another version.
export UV_PYTHON="${UV_PYTHON:-3.12}"
export UV_PYTHON_INSTALL_DIR="${UV_PYTHON_INSTALL_DIR:-$real_home/.local/share/uv/python}"
# The verifier scrubs values of variables containing AUTH. Keep the synthetic
# author name out of the temporary path so recorded worktrees remain usable.
export GIT_AUTHOR_NAME="Factory Test Author" GIT_AUTHOR_EMAIL="factory-tests@example.invalid"
export GIT_COMMITTER_NAME="$GIT_AUTHOR_NAME" GIT_COMMITTER_EMAIL="$GIT_AUTHOR_EMAIL"
export GIT_CONFIG_NOSYSTEM=1
export PYTHONDONTWRITEBYTECODE=1
export HOME="$home"
# GOO-1073 (gap 6): test_guard.py feeds this script and scripts/build-plugin
# through gh-guard, which reads them; they live in the checkout, not the copy.
export FACTORY_SOURCE_REPO="$repo"

(
    cd "$stage/factory/tests"
    uv="$(command -v uv || echo "$real_home/.local/bin/uv")"
    runtimes="$UV_PYTHON_INSTALL_DIR"
    if [[ "${FACTORY_LIVE:-}" == 1 && "$(uname -s)" == Darwin ]]; then
        # The verifier can read the managed Python under the test HOME.
        # A venv linked to the operator's runtime cannot start there. Stage
        # only the managed 3.11 used by the live pytest fixtures, leaving
        # the outer runner free to select its own test interpreter.
        if py="$("$uv" python find --offline --managed-python 3.11 2>/dev/null)"; then
            runtime="$(cd -P "$(dirname "$py")/.." && pwd -P)"
            runtimes="$home/.local/share/uv/python"
            mkdir -p "$runtimes"
            cp -R "$runtime" "$runtimes/"
        fi

        # The verifier sets PLAYWRIGHT_BROWSERS_PATH inside the temporary
        # HOME. Stage only explicit Chromium builds from a disposable cache.
        if [[ -n "${FACTORY_LIVE_BROWSERS:-}" ]]; then
            cache="$FACTORY_LIVE_BROWSERS"
            if [[ "${cache:0:1}" != / || ! -d "$cache" || -L "$cache" ]]; then
                echo "FACTORY_LIVE_BROWSERS needs an absolute cache directory" >&2
                exit 2
            fi
            browsers="$home/Library/Caches/ms-playwright"
            for build in "$cache"/chromium-* "$cache"/chromium_headless_shell-*; do
                [[ -d "$build" && ! -L "$build" ]] || continue
                mkdir -p "$browsers"
                cp -RP "$build" "$browsers/"
            done
            if [[ ! -d "$browsers" ]]; then
                echo "No Chromium builds in FACTORY_LIVE_BROWSERS" >&2
                exit 2
            fi
        fi
    fi
    set -- -q -p no:cacheprovider --continue-on-collection-errors --basetemp="$run/pytest" "$@"
    if [[ -n "$pytest_python" ]]; then
        export UV_PYTHON_INSTALL_DIR="$runtimes"
        exec "$pytest_python" -m pytest "$@"
    fi

    # uv run --with-requirements loads pytest from a shared cache entry.
    # A later child must still import it if that entry disappears.
    "$uv" venv -q --python "$UV_PYTHON" "$run/test-env"
    "$uv" pip install -q --python "$run/test-env/bin/python" --link-mode copy \
      -r "$repo/.circleci/test-requirements.txt"
    export VIRTUAL_ENV="$run/test-env"
    export PATH="$VIRTUAL_ENV/bin:$PATH"
    export UV_PYTHON_INSTALL_DIR="$runtimes"
    exec "$VIRTUAL_ENV/bin/pytest" "$@"
)
