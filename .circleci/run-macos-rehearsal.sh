#!/usr/bin/env bash
set -euo pipefail

if [[ $# != 3 || ( "$2" != focused && "$2" != full ) ]]; then
    echo "usage: bash .circleci/run-macos-tests.sh BASE_SHA focused|full RESULTS_DIR" >&2
    exit 2
fi
if [[ "$(uname -s)" != Darwin ]]; then
    echo "macOS runtime checks require a Mac." >&2
    exit 2
fi

base=$1
suite=$2
mkdir -p "$3"
results=$(cd "$3" && pwd)
cd "$(dirname "$0")/.."
if [[ -n "$(git status --porcelain)" || -e "$results/macos-result.json" ]]; then
    echo "Use a clean checkout and a fresh results directory." >&2
    exit 2
fi

git fetch --no-tags origin +refs/heads/codex/ci-rehearsal-029f20b:refs/remotes/origin/codex/ci-rehearsal-029f20b
head=$(git rev-parse HEAD)
main=$(git rev-parse origin/codex/ci-rehearsal-029f20b)
expected_base="$main"
if [[ "$head" == "$main" ]]; then
    expected_base=$(git rev-parse HEAD^)
fi
if [[ "$base" != "$expected_base" ]]; then
    echo "Pass the full current Linux base SHA ($expected_base) for this checkout." >&2
    exit 1
fi

python3 -I .circleci/checkout-evidence.py \
    --repository "${CIRCLE_PROJECT_USERNAME:-goodwiins}/${CIRCLE_PROJECT_REPONAME:-swe-factory}" \
    --base-ref "codex/ci-rehearsal-029f20b" --base "$base" --workflow-id "${CIRCLE_WORKFLOW_ID:-local}" \
    --output "$results/checkout-evidence.json"

if [[ "$suite" == focused ]]; then
    set -- test_factory.py test_delegated.py test_verify_min.py
else
    set --
fi

env -u CLAUDECODE UV_PYTHON=3.12 ./run-tests.sh "$@" \
    --junitxml="$results/runtime.xml"
uv run --no-project --python 3.12 --with-requirements .circleci/test-requirements.txt python -m pytest \
    ui/tests/test_run_sh.py -q -rs --junitxml="$results/dashboard-sandbox.xml"

if [[ "$(git rev-parse HEAD)" != "$head" || -n "$(git status --porcelain)" ]]; then
    echo "The checkout changed while the macOS suites were running." >&2
    exit 1
fi

python3 -I - "$results" "$suite" <<'PY'
import json
import sys
from pathlib import Path
from xml.etree import ElementTree

results = Path(sys.argv[1])
runtime = list(ElementTree.parse(results / "runtime.xml").iter("testcase"))
if not any(case.find("skipped") is None for case in runtime):
    sys.exit("The macOS runtime suite must run to produce merge evidence.")
report = ElementTree.parse(results / "dashboard-sandbox.xml")
sandbox_cases = [case for case in report.iter("testcase")
                 if case.get("name", "").startswith("test_sandbox_denies_")]
if not sandbox_cases or any(case.find("skipped") is not None for case in sandbox_cases):
    sys.exit("macOS sandbox tests must run to produce merge evidence.")
evidence = json.loads((results / "checkout-evidence.json").read_text(encoding="utf-8"))
evidence.update(suite=sys.argv[2], result="passed")
(results / "macos-result.json").write_text(json.dumps(evidence, indent=2) + "\n", encoding="utf-8")
PY

# Exercise the macOS-required path in the isolated CI rehearsal.
