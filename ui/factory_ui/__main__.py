"""Start the server: `python3 -m factory_ui [--port N]`. Ctrl-C stops it."""

from __future__ import annotations

import argparse
import signal
import sys
from pathlib import Path

from . import config, runner, server
from .readers import constants


def main(argv: list[str] | None = None, root: Path | None = None) -> None:
    parser = argparse.ArgumentParser(
        prog="factory_ui", description="Read-only web UI for the SWE factory."
    )
    parser.add_argument("--port", type=int, default=config.DEFAULT_PORT)
    args = parser.parse_args(argv)
    root = root or config.FACTORY_ROOT
    # The port rules are the helper's (GOO-886): without them only the
    # default port may be used.
    res = runner.run("constants", root)
    rules = constants.from_result(res)
    if any(rules[k] is None for k in constants.PORT_KEYS):
        print(
            f"factory-ui: no port rules from F --read-only constants "
            f"({constants.failure(res)}); only port {config.DEFAULT_PORT} may be used",
            file=sys.stderr,
        )
    why = config.port_refusal(args.port, rules)
    if why:
        print(f"factory-ui: port {args.port} refused: {why}", file=sys.stderr)
        sys.exit(2)
    try:
        srv = server.make_server(root, args.port)
    except OSError as e:
        print(
            f"factory-ui: cannot listen on {config.HOST}:{args.port}: {e.strerror}",
            file=sys.stderr,
        )
        sys.exit(1)
    # GOO-828: SIGTERM and SIGHUP stop the server as Ctrl-C does, so the
    # finally below runs and stops the helper runs still going (each in its
    # own process group, out of reach of the signal).
    signals = (signal.SIGTERM, signal.SIGHUP, signal.SIGINT)
    previous = {sig: signal.getsignal(sig) for sig in signals}
    for sig in signals:
        signal.signal(sig, _interrupt)
    print(f"factory-ui: listening on {config.HOST}:{args.port}", file=sys.stderr)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        # A second interrupt must not strand a helper during its grace period.
        for sig in signals:
            signal.signal(sig, signal.SIG_IGN)
        try:
            runner.stop_all()
        finally:
            srv.server_close()
            for sig, handler in previous.items():
                signal.signal(sig, handler)


def _interrupt(signum: int, frame: object) -> None:
    raise KeyboardInterrupt


if __name__ == "__main__":
    main()
