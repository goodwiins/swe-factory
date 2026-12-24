#!/usr/bin/env bash
# Install the pinned gitleaks into the given folder. The commit tests run the
# real gitleaks, which fails closed when it is missing.
set -euo pipefail
folder=${1:?usage: install-gitleaks.sh FOLDER}
version=8.30.1
case "$(uname -s)-$(uname -m)" in
    Linux-x86_64) build=linux_x64 sum=551f6fc83ea457d62a0d98237cbad105af8d557003051f41f3e7ca7b3f2470eb ;;
    Linux-aarch64) build=linux_arm64 sum=e4a487ee7ccd7d3a7f7ec08657610aa3606637dab924210b3aee62570fb4b080 ;;
    Darwin-arm64) build=darwin_arm64 sum=b40ab0ae55c505963e365f271a8d3846efbc170aa17f2607f13df610a9aeb6a5 ;;
    *) echo "No pinned gitleaks for $(uname -s) $(uname -m)." >&2; exit 1 ;;
esac
scratch=$(mktemp -d)
trap 'rm -rf -- "$scratch"' EXIT
tarball="gitleaks_${version}_${build}.tar.gz"
curl -fsSL --retry 3 -o "$scratch/$tarball" \
    "https://github.com/gitleaks/gitleaks/releases/download/v${version}/$tarball"
echo "$sum  $scratch/$tarball" | shasum -a 256 -c -
mkdir -p "$folder"
tar -xzf "$scratch/$tarball" -C "$folder" gitleaks
"$folder/gitleaks" version
