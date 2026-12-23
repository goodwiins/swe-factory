#!/usr/bin/env bash
# Start the factory UI in the foreground on 127.0.0.1:9417. Ctrl-C stops it.
#
# By default the server runs under sandbox-exec with a profile that denies
# every file write under ~/.claude and ~/.config, for the server and the four
# helper commands it may run. --no-sandbox skips the sandbox. --reload
# restarts the server whenever a .py file under factory_ui/ or a static file
# changes (checked every second); an open page then reloads itself. Other
# arguments (--port N) go to the server.
set -euo pipefail

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
sandbox=1
reload=0
args=()
for arg in "$@"; do
  case "$arg" in
    --no-sandbox) sandbox=0 ;;
    --reload) reload=1 ;;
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
  cmd=(/usr/bin/sandbox-exec -p "$profile" "${cmd[@]}")
fi

# The server never reads stdin: give it /dev/null, not this terminal, so
# nothing it starts can read what the owner types (the runner already gives
# each helper and gh stdin=DEVNULL).
if [ "$reload" = 0 ]; then
  exec "${cmd[@]}" </dev/null
fi

# --reload: run the server as a child and start it again after a change.
# The watch runs here, outside the sandbox; its marker file lives in TMPDIR.
marker="$(mktemp "${TMPDIR:-/tmp}/factory-ui-reload.XXXXXX")"
child=""
stop_child() {
  if [ -n "$child" ]; then
    kill -TERM "$child" 2>/dev/null || true
    wait "$child" 2>/dev/null || true
    child=""
  fi
}
finish() {
  stop_child
  rm -f "$marker"
  exit 0
}
trap finish INT TERM HUP
# Any other way out (an error under set -e) still removes the marker.
trap 'rm -f "$marker"' EXIT
changed() {
  [ -n "$(find factory_ui static -type f \( -name '*.py' -o -name '*.js' \
    -o -name '*.css' -o -name '*.html' \) -newer "$marker" -print -quit 2>/dev/null)" ]
}
starts=0
retries=0
while true; do
  touch "$marker"
  "${cmd[@]}" </dev/null &
  child=$!
  starts=$((starts + 1))
  while kill -0 "$child" 2>/dev/null; do
    sleep 1 &
    wait $! || true
    if changed; then
      echo "run.sh: code changed; restarting the server" >&2
      stop_child
      retries=0
      break
    fi
  done
  if [ -n "$child" ]; then
    # The server ended by itself. On the first start (a refused or busy
    # port) that is the answer. After a restart the port can stay busy for
    # up to 30 s (macOS keeps the closed connections in TIME_WAIT and the
    # server does not set SO_REUSEADDR), so try again every second for a
    # minute, then wait for the next change.
    code=0
    wait "$child" || code=$?
    child=""
    if [ "$starts" = 1 ]; then
      rm -f "$marker"
      exit "$code"
    fi
    retries=$((retries + 1))
    if [ "$retries" -le 60 ]; then
      if [ "$retries" = 1 ]; then
        echo "run.sh: the server stopped (exit $code); retrying every second" >&2
      fi
      sleep 1 &
      wait $! || true
      continue
    fi
    echo "run.sh: the server keeps stopping (exit $code); waiting for the next change" >&2
    retries=0
    until changed; do
      sleep 1 &
      wait $! || true
    done
  fi
done
