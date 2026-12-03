#!/usr/bin/env python3
"""Export the live SWE factory into this repo, or check the repo for drift.

    /usr/bin/python3 export.py           copy live files into the repo
    /usr/bin/python3 export.py --check   exit 1 when the repo differs from live

MANIFEST.tsv lists every file. Columns: source, repo_path, action, reason.
`source` is a live path that starts with `~/`. The actions:

    copy     byte-for-byte copy (code, tests, fixtures, schemas)
    redact   copy of a code file with the REDACT rules below applied: each
             rule rewrites one known piece of personal data (a real session
             id, a scratch path, the home path) into an equivalent that is
             synthetic or read from the environment. A rule that no longer
             matches fails the export (fix the row: back to `copy`).
    scrub    text copy; the home folder becomes `~`, a session scratch
             folder becomes `<scratch>` (docs, agents and skills only)
    hooks    the factory hook entries and the statusLine of a Claude Code
             settings.json; the home folder becomes `$HOME`
    exclude  never exported; the row records why (state, job data, backups)

Before anything is written, every exported file is checked for the home
path, a session scratch path and a real Claude Code session id or link. A
hit stops the export (exit 2) and names the file and line, never the value.

File modes follow the live file. A repo file under factory/, docs/, agents/,
skills/ or settings/ that the manifest no longer lists moves to
.export-trash/<timestamp>/ (ignored by git). Nothing is deleted.

After the plugin cutover (CUTOVER.md) the repo is the source and the
plugin installs the live files: once ~/.claude/factory/.plugin-sync.json
exists, a plain export would copy live files back over the repo, so it
refuses. --check still runs (it reports where live and repo differ).

Python 3.9 standard library only. The script only reads the live folders.
"""
import argparse
import csv
import fnmatch
import json
import os
import re
import shutil
import stat
import sys
import time
from pathlib import Path

REPO = Path(__file__).resolve().parent
# The mirror of ~/.claude lives under payload/; the repo root holds the
# Claude Code plugin (.claude-plugin/, hooks/, skills/, scripts/).
PAYLOAD = REPO / "payload"
HOME = Path.home()
MANIFEST = REPO / "MANIFEST.tsv"
TRASH = REPO / ".export-trash"
MANAGED = ("factory", "docs", "agents", "skills", "settings")
ACTIONS = ("copy", "redact", "scrub", "hooks", "exclude")
# Live roots a source may come from. Anything else (for example ~/.config,
# which holds the Linear key) is refused.
SOURCE_ROOTS = (HOME / ".claude", HOME / "claude-shared")
# Live folders whose files must each have a manifest row (copy or exclude).
SCAN_DIRS = ("~/.claude/factory/bin", "~/.claude/factory/lib", "~/.claude/factory/tests")
SCAN_FLAT = ("~/.claude/factory", )            # top-level files only
SCAN_GLOBS = ("~/.claude/agents/factory-*.md", )
IGNORED_PARTS = {"__pycache__", ".pytest_cache", ".DS_Store"}
FACTORY_BIN = "/.claude/factory/bin/"
SCRATCH = re.compile(
    r"/private/tmp/claude-\d+/-Users-[^/\s]+/"
    r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}(?:/scratchpad)?")
UUID = r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"

# Session ids the tests use on purpose. Any other session_01... id is real.
FAKE_SESSION_ID = "session_01ABCDEFGHIJKLMNOPQRSTUV"
SYNTHETIC_SESSIONS = {FAKE_SESSION_ID, "session_01ZYXWVUTSRQPONMLKJIHGFE"}
SESSION_ID = re.compile(r"\bsession_01[0-9A-Za-z]{18,}\b")


def _fake_session(m):
    return m.group(0) if m.group(0) in SYNTHETIC_SESSIONS else FAKE_SESSION_ID


# Rules for `redact` rows, by repo path. Each is (name, pattern, replacement).
# Patterns are built from the running HOME and generic shapes, so this file
# holds no personal data itself. Every rule must match at least once.
_LIVE_TMP = re.compile(
    r'^(?P<ind>[ \t]*)"/private/tmp/claude-\d+/-Users-[^"\n]*/"\n'
    r'[ \t]*"' + UUID + r'/scratchpad/(?P<leaf>tmp-verify-s\d)"\)\)', re.M)


def _live_tmp(m):
    ind = m.group("ind")
    return (f'{ind}os.path.join(os.environ.get("TMPDIR", "/tmp"),\n'
            f'{ind}             "factory-{m.group("leaf")}")))')


REDACT = {
    "factory/tests/test_factory.py": [
        ("real session id", SESSION_ID, _fake_session),
    ],
    "factory/tests/test_verify_s4.py": [
        ("home path in FRONTEND_SRC",
         re.compile(r'^FRONTEND_SRC = Path\("%s/development/RAG_system"\)$'
                    % re.escape(str(HOME)), re.M),
         lambda m: 'FRONTEND_SRC = Path(os.environ.get("FACTORY_FRONTEND_SRC", '
                   'os.path.expanduser("~/development/RAG_system")))'),
    ],
}

# What no exported file may contain (checked after copy, redact and scrub).
PRIVATE = (
    ("home path", re.compile(re.escape(str(HOME)) + r"(?![A-Za-z0-9._-])")),
    ("account name", re.compile(r"(?<![A-Za-z0-9])%s(?![A-Za-z0-9])" % re.escape(HOME.name), re.I)),
    ("session scratch path", re.compile(r"/private/tmp/claude-\d+/-Users-")),
    ("session uuid scratch", re.compile(UUID + r"/scratchpad")),
)


class ManifestError(Exception):
    pass


def live(path: str) -> Path:
    if not path.startswith("~/"):
        raise ManifestError(f"source must start with ~/: {path}")
    if ".." in Path(path[2:]).parts:
        raise ManifestError(f"source may not contain '..': {path}")
    return HOME / path[2:]


def under_roots(p: Path) -> bool:
    """True when p, with symlinks resolved, lies in ~/.claude or ~/claude-shared."""
    rp = p.resolve()
    for r in SOURCE_ROOTS:
        rr = r.resolve()
        if rp == rr or rr in rp.parents:
            return True
    return False


def private_hits(data: bytes):
    """(rule, line) pairs for personal data in an exported file."""
    text = data.decode("utf-8", errors="replace")
    hits = []
    for name, rx in PRIVATE:
        for m in rx.finditer(text):
            hits.append((name, text.count("\n", 0, m.start()) + 1))
    for m in SESSION_ID.finditer(text):
        if m.group(0) not in SYNTHETIC_SESSIONS:
            hits.append(("real session id", text.count("\n", 0, m.start()) + 1))
    return hits


def read_manifest():
    rows = []
    with MANIFEST.open(newline="") as f:
        for n, row in enumerate(csv.DictReader(f, delimiter="\t"), start=2):
            src, dst, action = row["source"], row["repo_path"], row["action"]
            if action not in ACTIONS:
                raise ManifestError(f"line {n}: unknown action {action!r}")
            if action != "exclude":
                p = Path(dst)
                if p.is_absolute() or ".." in p.parts or p.parts[0] not in MANAGED:
                    raise ManifestError(f"line {n}: repo_path must be under {MANAGED}: {dst}")
                if not under_roots(live(src)):
                    raise ManifestError(f"line {n}: source outside ~/.claude and ~/claude-shared: {src}")
            if (action == "redact") != (dst in REDACT):
                raise ManifestError(f"line {n}: a redact row needs REDACT rules and only it may have them: {dst}")
            rows.append({"line": n, "source": src, "repo_path": dst, "action": action})
    dsts = [r["repo_path"] for r in rows if r["action"] != "exclude"]
    dup = {d for d in dsts if dsts.count(d) > 1}
    if dup:
        raise ManifestError(f"repo_path listed twice: {sorted(dup)}")
    missing = set(REDACT) - {r["repo_path"] for r in rows if r["action"] == "redact"}
    if missing:
        raise ManifestError(f"REDACT rules with no redact row: {sorted(missing)}")
    return rows


def redact(path: str, text: str) -> str:
    for name, rx, repl in REDACT[path]:
        text, n = rx.subn(repl, text)
        if not n:
            raise ManifestError(f"{path}: redact rule {name!r} no longer matches; "
                                "if the live file is fixed, make the row `copy`")
    return text


def scrub(text: str) -> str:
    text = SCRATCH.sub("<scratch>", text)
    text = text.replace(str(HOME), "~")
    return re.sub(r"-Users-%s-" % re.escape(HOME.name), "-Users-<name>-", text)


def factory_hooks(settings: Path) -> str:
    """The factory's entries of a settings.json: hook groups whose command runs
    a file in ~/.claude/factory/bin, and a statusLine that does. Other keys
    (env, permissions, other hooks) are never read into the output."""
    s = json.loads(settings.read_text())
    out = {"hooks": {}}
    for event, groups in (s.get("hooks") or {}).items():
        keep = []
        for group in groups:
            hooks = [hook for hook in group.get("hooks", [])
                     if FACTORY_BIN in (hook.get("command") or "")]
            if hooks:
                keep.append(dict(group, hooks=hooks))
        if keep:
            out["hooks"][event] = keep
    line = s.get("statusLine")
    if isinstance(line, dict) and FACTORY_BIN in (line.get("command") or ""):
        out["statusLine"] = line
    text = json.dumps(out, indent=2, ensure_ascii=False) + "\n"
    return text.replace(str(HOME) + "/", "$HOME/")


def render(row):
    """(bytes, mode) the repo file should have."""
    src = live(row["source"])
    if row["action"] == "hooks":
        return factory_hooks(src).encode(), 0o644
    data = src.read_bytes()
    mode = stat.S_IMODE(src.stat().st_mode)
    if row["action"] == "scrub":
        data = scrub(data.decode("utf-8")).encode("utf-8")
    elif row["action"] == "redact":
        data = redact(row["repo_path"], data.decode("utf-8")).encode("utf-8")
    return data, mode


def repo_files():
    for root in MANAGED:
        base = PAYLOAD / root
        if not base.is_dir():
            continue
        for dirpath, dirnames, filenames in os.walk(base):
            dirnames[:] = [d for d in dirnames if d not in IGNORED_PARTS]
            for name in filenames:
                if name in IGNORED_PARTS:
                    continue
                yield str((Path(dirpath) / name).relative_to(PAYLOAD))


def excluded(path: str, patterns) -> bool:
    for p in patterns:
        if p.endswith("/"):
            if "*" in p:
                # ~/.claude/factory/**/__pycache__/ : any folder of that name
                if p.rstrip("/").rsplit("/", 1)[-1] in Path(path).parts:
                    return True
            elif path.startswith(p):
                return True
        elif fnmatch.fnmatch(path, p):
            return True
    return False


def unlisted_live(rows):
    """Live factory files that no manifest row names: new files to copy or
    exclude. Bytecode and pytest caches are ignored."""
    listed = {r["source"] for r in rows}
    patterns = [r["source"] for r in rows if r["action"] == "exclude"]
    found = []

    def check(p: Path):
        tp = "~/" + str(p.relative_to(HOME))
        if tp not in listed and not excluded(tp, patterns) and not IGNORED_PARTS & set(p.parts):
            found.append(tp)

    for d in SCAN_DIRS:
        for dirpath, dirnames, filenames in os.walk(live(d)):
            dirnames[:] = sorted(x for x in dirnames if x not in IGNORED_PARTS)
            rel = "~/" + str(Path(dirpath).relative_to(HOME)) + "/"
            if excluded(rel, patterns):
                dirnames[:] = []
                continue
            for name in sorted(filenames):
                check(Path(dirpath) / name)
    for d in SCAN_FLAT:
        for p in sorted(live(d).iterdir()):
            if p.is_file():
                check(p)
    for g in SCAN_GLOBS:
        folder, pattern = g.rsplit("/", 1)
        for p in sorted(live(folder).glob(pattern)):
            check(p)
    return found


def write(path: Path, data: bytes, mode: int):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".export-tmp")
    tmp.write_bytes(data)
    os.chmod(tmp, mode)
    os.replace(tmp, path)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--check", action="store_true",
                    help="change nothing; exit 1 when the repo differs from live")
    args = ap.parse_args(argv)
    if not args.check and live("~/.claude/factory/.plugin-sync.json").exists():
        print("export: the swe-factory plugin manages the live files on this Mac "
              "(~/.claude/factory/.plugin-sync.json exists), so the repo is the source: "
              "change the repo, not the live copy. --check still works.", file=sys.stderr)
        return 2
    try:
        rows = read_manifest()
    except (ManifestError, KeyError) as e:
        print(f"export: bad manifest: {e}", file=sys.stderr)
        return 2

    wanted = [r for r in rows if r["action"] != "exclude"]
    expected = {r["repo_path"] for r in wanted}
    changed, unchanged, missing_src, mode_only = [], [], [], []
    rendered, leaks = [], []
    for r in wanted:
        if not live(r["source"]).is_file():
            missing_src.append(r["source"])
            continue
        try:
            data, mode = render(r)
        except (ManifestError, UnicodeDecodeError) as e:
            print(f"export: {e}", file=sys.stderr)
            return 2
        leaks += [f"{r['repo_path']}:{line}: {name}" for name, line in private_hits(data)]
        rendered.append((r, data, mode))
    if leaks:
        print("export: personal data in exported files (nothing written):\n  "
              + "\n  ".join(leaks) + "\nadd a redact rule or fix the live file",
              file=sys.stderr)
        return 2
    for r, data, mode in rendered:
        dst = PAYLOAD / r["repo_path"]
        if dst.is_file() and dst.read_bytes() == data:
            if stat.S_IMODE(dst.stat().st_mode) == mode:
                unchanged.append(r["repo_path"])
                continue
            mode_only.append(r["repo_path"])
        else:
            changed.append(r["repo_path"])
        if not args.check:
            write(dst, data, mode)
    extra = sorted(p for p in repo_files() if p not in expected)
    unlisted = unlisted_live(rows)

    moved = None
    if extra and not args.check:
        moved = TRASH / time.strftime("%Y%m%d-%H%M%S")
        for p in extra:
            to = moved / p
            to.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(PAYLOAD / p), str(to))

    verb = "differ" if args.check else "written"
    print(f"manifest: {len(wanted)} files to export, "
          f"{sum(r['action'] == 'exclude' for r in rows)} exclude rows")
    print(f"unchanged: {len(unchanged)}")
    print(f"{verb}: {len(changed)}" + "".join(f"\n  {p}" for p in changed))
    print(f"mode {verb}: {len(mode_only)}" + "".join(f"\n  {p}" for p in mode_only))
    if args.check:
        print(f"in repo, not in manifest: {len(extra)}" + "".join(f"\n  {p}" for p in extra))
    else:
        print(f"moved to {moved.relative_to(REPO) if moved else '.export-trash/'}: {len(extra)}"
              + "".join(f"\n  {p}" for p in extra))
    print(f"live source missing: {len(missing_src)}" + "".join(f"\n  {p}" for p in missing_src))
    print(f"live files with no manifest row: {len(unlisted)}" + "".join(f"\n  {p}" for p in unlisted))

    if args.check:
        drift = changed or mode_only or extra or missing_src or unlisted
        print("check: " + ("DRIFT" if drift else "in sync"))
        return 1 if drift else 0
    return 1 if missing_src else 0


if __name__ == "__main__":
    sys.exit(main())
