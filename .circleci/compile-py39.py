"""GOO-1040: compile every tracked Python file with Python 3.9.

The helper, the guards and the hooks run under the Macs' /usr/bin/python3,
which is 3.9, while the payload suite runs on 3.12. Syntax that needs 3.10
or later (a match statement, parenthesized context managers, `except*`)
passes that suite and then fails on the Mac. CircleCI's packaging-python39
job runs this file on 3.9 so such syntax fails CI instead.

A Python file is a tracked `*.py` file, or a tracked file whose first line is
a shebang naming python. With paths as arguments, only those files are
compiled (the tests use this). Exit 1 lists every file that does not compile.
"""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path


def python_files(root: Path) -> list[Path]:
    names = subprocess.run(["git", "-C", str(root), "ls-files", "-z"], check=True,
                           capture_output=True).stdout.decode().split("\0")
    out = []
    for name in filter(None, names):
        path = root / name
        if not path.is_file() or path.is_symlink():
            continue
        if name.endswith(".py"):
            out.append(path)
            continue
        with path.open("rb") as fh:
            first = fh.readline(200)
        if first.startswith(b"#!") and b"python" in first:
            out.append(path)
    return out


def main(argv: list[str]) -> int:
    if sys.version_info[:2] != (3, 9):
        print(f"compile-py39: needs Python 3.9, not {sys.version.split()[0]}", file=sys.stderr)
        return 2
    root = Path(__file__).resolve().parent.parent
    files = [Path(a) for a in argv] if argv else python_files(root)
    bad = []
    for path in files:
        try:
            compile(path.read_bytes(), str(path), "exec", dont_inherit=True)
        except (SyntaxError, ValueError) as e:
            bad.append(f"{path}:{getattr(e, 'lineno', '?')}: {e}")
    for line in bad:
        print(line, file=sys.stderr)
    print(f"compile-py39: {len(files)} file(s), {len(bad)} failed on Python "
          f"{sys.version.split()[0]}")
    return 1 if bad or not files else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
