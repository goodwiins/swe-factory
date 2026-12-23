#!/usr/bin/env bash
# Run in the disposable Travis checkout before installing test dependencies.
set -euo pipefail
[[ -z "${TRAVIS_TAG:-}" ]] || exit 1
[[ "$TRAVIS_BRANCH" == main || ( "$TRAVIS_BRANCH" == "codex/ci-rehearsal-029f20b" && "$TRAVIS_EVENT_TYPE" == pull_request ) ]] || exit 1
base=$(git rev-parse HEAD^1)
case "$TRAVIS_EVENT_TYPE" in
    pull_request)
        # GitHub's test merge has the target first and the PR head second.
        # Test the actual source so the ancestry check can detect a stale PR.
        head=$(git rev-parse HEAD^2)
        if [[ "$head" != "$TRAVIS_PULL_REQUEST_SHA" ]]; then
            echo "Checkout does not match the requested PR head." >&2
            exit 1
        fi
        git checkout --detach "$head"
        branch=${TRAVIS_PULL_REQUEST_BRANCH:?}
        ;;
    push)
        [[ "$(git rev-parse HEAD)" == "$TRAVIS_COMMIT" ]] || exit 1
        branch=main
        ;;
    *) exit 1 ;;
esac

/usr/bin/python3 -I .circleci/checkout-evidence.py \
    --repository "$TRAVIS_REPO_SLUG" --base-ref "$TRAVIS_BRANCH" --base "$base" \
    --workflow-id "travis:${TRAVIS_BUILD_ID:?}" --branch "$branch" \
    --job-number "${TRAVIS_JOB_ID:?}" --output evidence/checkout-evidence.json
# Keep the checkout record in the build log for the macOS evidence check.
cat evidence/checkout-evidence.json
if [[ -f tools/release-base ]]; then
    git fetch --no-tags origin +refs/heads/release:refs/remotes/origin/release
    /usr/bin/python3 -I tools/release.py prepare
fi
/usr/bin/python3 -I .circleci/check-release-version.py "$base"
