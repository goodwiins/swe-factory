#!/usr/bin/env bash
set -euo pipefail
export PATH="$HOME/.local/bin:$PATH"

# Keep the system Python at /usr/bin/python3 for tests of installed helpers.
uv python install 3.9 3.12
for version in 3.9 3.12; do
    py=(uv run --no-project --managed-python --python "$version"
        --with-requirements .circleci/test-requirements.txt python)
    "${py[@]}" -V
    if [[ "$version" == 3.9 ]]; then
        "${py[@]}" -I .circleci/compile-py39.py
    fi
    "${py[@]}" -I scripts/build-plugin --check
    "${py[@]}" -m pytest tests/plugin -q -rs
done

uv run --no-project --managed-python --python 3.12 python -m unittest discover -s evals -p 'test_*.py'
node --version
uv run --no-project --managed-python --python 3.12 --with-requirements .circleci/test-requirements.txt \
    python -m pytest ui/tests -q -rs

# Pin the tool used by commit tests. The seven verifier files below require macOS.
version=8.30.1
case "$(uname -m)" in
    x86_64) arch=x64 sum=551f6fc83ea457d62a0d98237cbad105af8d557003051f41f3e7ca7b3f2470eb ;;
    aarch64) arch=arm64 sum=e4a487ee7ccd7d3a7f7ec08657610aa3606637dab924210b3aee62570fb4b080 ;;
    *) echo "No pinned gitleaks for $(uname -m)." >&2; exit 1 ;;
esac
export UV_PYTHON=3.12 UV_MANAGED_PYTHON=1
export TMPDIR
TMPDIR=$(mktemp -d /var/tmp/factory-tests.XXXXXX)
trap 'rm -rf -- "$TMPDIR"' EXIT
tarball="gitleaks_${version}_linux_${arch}.tar.gz"
curl -fsSL --retry 3 -o "$TMPDIR/$tarball" \
    "https://github.com/gitleaks/gitleaks/releases/download/v${version}/$tarball"
echo "$sum  $TMPDIR/$tarball" | sha256sum -c -
tar -xzf "$TMPDIR/$tarball" -C "$HOME/.local/bin" gitleaks
gitleaks version
uv run --no-project --with pillow python -I -c 'from PIL import Image'

# The packaging pass already cached the pinned pytest. Run all Linux files
# in one invocation so we don't need a timing service or a split manifest.
export UV_OFFLINE=1 FACTORY_LIVE=0
FACTORY_UVX=$(command -v uvx)
export FACTORY_UVX
./run-tests.sh -rs --durations=10 \
    --ignore=test_verify_min.py --ignore=test_verify_r31.py \
    --ignore=test_verify_s2.py --ignore=test_verify_s3.py \
    --ignore=test_verify_s4.py --ignore=test_verify_s5.py \
    --ignore=test_verify_vfix.py
