#!/usr/bin/env bash
# Start the factory UI in the foreground on 127.0.0.1:9417. Ctrl-C stops it.
#
# By default the server runs under sandbox-exec with a profile that denies
# every file write under ~/.claude and ~/.config, for the server and the two
# helper commands it may run. --no-sandbox skips the sandbox. Other arguments
# (--port N) go to the server.
set -euo pipefail

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
sandbox=1
args=()
for arg in "$@"; do
  case "$arg" in
    --no-sandbox) sandbox=0 ;;
    *) args+=("$arg") ;;
  esac
done

cd "$here"
# -B: write no bytecode cache next to the package.
cmd=(python3 -B -m factory_ui ${args[@]+"${args[@]}"})

if [ "$sandbox" = 1 ]; then
  # sandbox-exec matches resolved paths, so deny each folder both as written
  # and resolved: a symlinked ~/.claude, or a HOME reached through a symlink,
  # would otherwise match no rule and let writes through.
  rules=""
  for dir in "$HOME/.claude" "$HOME/.config"; do
    rules="$rules (subpath \"$dir\")"
    if [ -L "$dir" ] && [ ! -e "$dir" ]; then
      echo "run.sh: $dir is a dangling symlink; refusing to start" >&2
      exit 1
    fi
    if [ -e "$dir" ]; then
      real="$(cd -P "$dir" && pwd)" || { echo "run.sh: cannot resolve $dir" >&2; exit 1; }
    else
      parent="$(cd -P "$HOME" && pwd)" || { echo "run.sh: cannot resolve \$HOME" >&2; exit 1; }
      real="$parent/${dir##*/}"
    fi
    rules="$rules (subpath \"$real\")"
  done
  profile="(version 1)(allow default)(deny file-write*$rules)"
  exec /usr/bin/sandbox-exec -p "$profile" "${cmd[@]}"
fi
exec "${cmd[@]}"
