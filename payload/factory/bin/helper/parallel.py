# The helper's parallel jobs (GOO-882): the parallel constants, mode and
# log (`F parallel`), the file sets (files), the real set, admission advice
# and shadow wiring (wake, slot, lenses, diffbase), the `F stats` block, and
# the parallel half of `F doctor`.
#
# A part of bin/factory, not a module: the helper runs this file in its own
# namespace when it loads its parts (HELPER_PARTS), as if the text stood
# there. Every name here is a name of the helper (F.<name>), and the code
# here calls any other part's names directly. Run the helper, not this file.
from __future__ import annotations

import datetime as dt
import hashlib
import json
import math
import os
import re
import shutil
import stat
import subprocess
import sys
import time
import unicodedata
from pathlib import Path


# -------------------------------------------------------------- parallel --
# Parallel jobs v1 (PARALLEL-SPEC.md section 8.1). The mode file is per Mac;
# absent, unreadable or malformed means off, and in mode off nothing below
# opens a file but the mode file itself: the locks are no-ops and git runs as
# it always did. Tests point every path below at a scratch folder.
PAR_VERSION    = 1                               # printed by `F doctor`; both Macs must show the same
PAR_MODE_FILE  = FACTORY / "parallel.mode"       # "off" | "shadow" | "on <slots> <YYYY-MM-DD>"; absent = off. Per Mac.
PAR_LOG        = FACTORY / "parallel-log.jsonl"  # one line per decision: slot, claim, drift, late, wait, wake, invariant
PAR_LOCK       = FACTORY / "parallel.lock"       # modes shadow and on
PAR_GIT_LOCK   = FACTORY / "git.lock"            # modes shadow and on
PAR_LOCK_WAIT  = 120                             # seconds; then exit 5 (stage 0 S2: a detached worktree add takes 1.4-1.9 s)
PAR_GIT_TIMEOUT = 60                             # seconds for fetch, ls-remote and push, modes shadow and on; then exit 5 (S2: fetch max 0.45 s)
PAR_GH_FILES_CAP = 100                           # gh pr view --json files lists at most this many: a list this long may be cut
PAR_GH_TIMEOUT = 20                              # seconds for the GitHub reads of a holder (PR files, PR state); then a failed read
# Step 5 review 3, minor 2: all the holder reads of one command share this
# budget, and after the first read that gets no answer GitHub counts as
# down for the rest of the command (unmerged, set unknown: the safe side),
# so a lock is never held for N x PAR_GH_TIMEOUT.
PAR_GH_BUDGET = 40
PAR_CLOCK = time.monotonic                       # the budget's clock (tests replace it)
PAR_SLOTS_DEFAULT, PAR_SLOTS_MAX = 2, 4
PAR_GLOBAL_MAX, PAR_MAX_WAITING = 2, 4
PAR_MAX_PATHS, PAR_PREFIX_MIN_DEPTH = 40, 3
PAR_MIN_FREE_GB = {1: 10, 2: 20}
PAR_LIMITS_EXTRA = {"five_hour": 50, "seven_day": 70}
PAR_STALE_HOLDER_H = 6                           # the only timer: a job homed on another Mac
PAR_IGNORE = ("frontend/next-env.d.ts",)
# GOO-878: a folder entry is walked on disk for the files a name-only class
# names (`(^|/)package\.json$`); past this many entries it may hold any.
PAR_FOLDER_SCAN_MAX = 5000
PAR_FOLDER_SKIP = (".git", "node_modules")       # never walked
PAR_MIGRATIONS = ("alembic", "supabase-migrations")
PAR_SINGLE_WRITER = {
    "alembic": r"^backend/alembic/(versions/|env\.py$|script\.py\.mako$)|^backend/alembic\.ini$",
    "supabase-migrations": r"^supabase/migrations/",
    "node-deps": r"(^|/)package\.json$|^pnpm-lock\.yaml$|^pnpm-workspace\.yaml$|^\.npmrc$",
    "py-deps": r"^backend/requirements[^/]*\.txt$|^pyproject\.toml$|^tests/integration/requirements\.txt$",
    "api-contract": r"^backend/openapi\.json$|^frontend/src/types/generated/",
    "ratchets": r"^frontend/quality-baseline\.json$|^backend/\.bandit-baseline\.json$|^backend/\.coveragerc$"
                r"|^backend/scripts/check_coverage_ratchet\.py$",
    "visual-snapshots": r"^frontend/e2e/visual/__snapshots__/",
}
PAR_WIDE = {
    "ci": r"^\.github/workflows/[^/]+\.ya?ml$|^\.github/actions/|^\.github/dependabot\.yml$|^\.github/CODEOWNERS$"
          r"|^scripts/ci/|^frontend/\.github/workflows/",
    "test-infra": r"(^|/)conftest\.py$|(^|/)pytest\.ini$|^frontend/vitest\.(config|workspace)\.mts$"
                  r"|^frontend/src/test/setup\.ts$|^docs/engineering/feature-map\.yaml$|^tests/e2e/qa/feature-map\.mjs$",
    "entrypoints": r"^backend/src/core/config\.py$|^backend/src/main\.py$|^frontend/next\.config\.js$"
                   r"|(^|/)tsconfig[^/]*\.json$|^frontend/eslint\.config\.mjs$|(^|/)Makefile$",
    "deploy": r"^deployment/|^infrastructure/|^(backend/docker|frontend)/Dockerfile[^/]*$"
              r"|^(config/docker-compose/)?docker-compose[^/]*\.ya?ml$",
}
# Build step 4 (plan 2.2, 2.5, step 4): the document guard, the log row cap,
# and the pair truth of `F stats` (spec 10.2).
PAR_DOC_MAX = 14 * 1024          # bytes of a job document; past it the claim is exclusive and drops its lists
PAR_LOG_ROW_MAX = 4000           # bytes per parallel-log.jsonl row, one write() each
PAR_OVERLAPS_MAX = 20            # rows kept under `overlaps`, newest
PAR_STATS_PAIRS = 200            # pairs measured by `F stats`; the rest are counted as skipped
PAR_STATS_GIT_TIMEOUT = 30       # seconds per git call of the pair truth; then the pair is skipped
# Build step 5 (plan step 5, spec 5.3, D9): the second job's usage rule. D9
# as decided from the S3 sample (0 of 18 readings, and 0 of 96 samples over
# 8 h, had a five_hour window; 97 % were fresh): a fresh own reading, and
# each window of PAR_LIMITS_EXTRA that the reading has is under its limit.
# True restores spec 5.3 as first written: both windows must be there.
PAR_USAGE_BOTH = False
PAR_RETRY_S = 1800               # F slot's retry for every reason but usage
# Design review D-c R1 (fix round 1 of build step 5): `F parallel on` is
# refused until mode on is wired whole. Build step 6 wires it and sets this
# True; an install of build step 5 alone (stage R1) keeps False.
PAR_ON_READY = True
PAR_MEM_TIMEOUT = 5              # seconds for the memory reads of a slot sample (D-c)


def par_mode() -> tuple[str, int, str | None]:
    """This Mac's parallel mode (PARALLEL-SPEC.md 8.1): ("off", 1, None),
    ("shadow", 1, None) or ("on", slots, "YYYY-MM-DD") with slots 0 to
    PAR_SLOTS_MAX. An absent, unreadable or malformed file is off. While
    PAR_ON_READY is False (D-c R1, fix round 2 of build step 5), a valid
    `on` line (written by hand, or left by a later build after a rollback)
    reads as shadow: this build wires shadow only."""
    try:
        words = PAR_MODE_FILE.read_text().split()
    except (OSError, ValueError):
        return ("off", 1, None)
    if words in (["off"], ["shadow"]):
        return (words[0], 1, None)
    if (len(words) == 3 and words[0] == "on" and re.fullmatch(r"[0-9]", words[1])
            and int(words[1]) <= PAR_SLOTS_MAX and valid_date(words[2])):
        if not PAR_ON_READY:
            return ("shadow", 1, None)
        return ("on", int(words[1]), words[2])
    return ("off", 1, None)


def free_gb() -> float | None:
    """Free disk in GB on the volume of the factory folder (spec 5.2), as
    the verifier reads it; None when it cannot be read."""
    try:
        free = shutil.disk_usage(str(FACTORY if FACTORY.exists() else HOME)).free
    except OSError:
        return None
    return round(free / 1e9, 1)


# An absolute or home path inside a log value: the log holds repo-relative
# paths only (plan 2.5). `a/b` is kept, and so are Next.js route segments
# (`app/(auth)/x`, `app/[id]/x`); ` /x/y`, `(~/x)` and `-Users-x-` go.
# Step 4 fix round (m3): a `/` after `+`, `}`, `$` or `@` (`lib/c++/x.h`,
# `src/{id}/x.ts`, `@/store`) and a `~` inside a path (`docs/~$x.docx`)
# start no absolute path; `=` and `,` still do (`--root=/tmp/x`).
PAR_ABS_PATH = re.compile(r"(?<![\w.~)\]}+$@-])/[^\s'\"(),;]*|(?<![\w.~)\]}+$@/-])~[^\s'\"(),;]*")
# Step 4 fix round (m2): a home path in a repo-relative path. A git path
# never starts with `/`, so HOME_PATH, made for free text, would take a
# route folder `app/home/x/` or a package `api/Users/` for a home; this
# one is anchored at the path's start, and keeps the dash-encoded form.
REPO_HOME_PATH = re.compile(r"^(?:Users/[A-Za-z0-9._-]+|home/[A-Za-z0-9._-]+/)|-Users-[A-Za-z0-9._]+-")


def _par_scrub(x, key=None):
    """x with every absolute or home path replaced, for the log and for the
    warnings `F commit` prints. The items of a `paths` list are
    repo-relative paths: each is kept whole, or withheld whole as `<home>`
    (REPO_HOME_PATH), or `<path>` when it is absolute after all."""
    if isinstance(x, str):
        if key == "paths":
            return "<path>" if x.startswith(("/", "~")) else "<home>" if REPO_HOME_PATH.search(x) else x
        return PAR_ABS_PATH.sub("<path>", HOME_PATH.sub("<home>", x))
    if isinstance(x, list):
        return [_par_scrub(v, key) for v in x]
    if isinstance(x, dict):
        return {k: _par_scrub(v, k) for k, v in x.items()}
    return x


def par_log(kind: str, **row) -> None:
    """Append one row to parallel-log.jsonl (plan 2.5), modes shadow and on:
    `{"at", "host", "mode", "kind", "job", "sid", ...}`, sid being the first
    8 hex of the sha1 of the session id. One write() of at most
    PAR_LOG_ROW_MAX bytes on an O_APPEND descriptor, so two processes never
    interleave; a row too long has its lists cut to 5 items (`"cut": true`),
    then only its first six keys. Absolute and home paths are replaced
    (a `paths` list holds repo-relative paths: each is kept or withheld
    whole, _par_scrub). Mode off writes nothing. Never raises.

    The rows that `F stats` reads (par_stats), by kind:
      claim  {"problems": int}                 F files, step 5
      would  {"gate": "files"|"commit", "on", "strength", "why"}
             F files: one per hard relation and one per soft `file` relation
             (open_pr_overlaps counts those), and the as-if row against the
             job that ran just before
      slot   {"second": bool, "free_gb", "usage": {"fresh", "five_hour", "seven_day"}, "running": [ids]}
      drift  {"paths", "n"}                    F commit: new drift paths, n = all drift
      late   {"on", "why", "paths", "head"}    F commit: a late overlap, one per holder;
                                               `head` counts them per commit
      wait   {"on", "why"}; wake {}            step 6: a wake on every way out of
                                               waiting (an open wait counts up to now)
      invariant, refuse-migration, record-error {"why", "text"},
      lock-busy {"lock", "where": "exit-5"|"gc"|"verify-add"|"files-shadow" or absent}"""
    try:
        mode = par_mode()[0]
        if mode == "off":
            return
        log_row(PAR_LOG, mode, kind, row)
    except Exception:
        pass


PAR_USAGE = "usage: parallel [off | shadow | on [--slots N]]"


def par_status() -> dict:
    mode, slots, since = par_mode()
    return {"mode": mode, "slots": slots if mode == "on" else None, "since": since,
            "host": host(), "version": PAR_VERSION}


def cmd_parallel(argv: list[str]) -> None:
    """Print this Mac's parallel mode, or (the owner, at their own terminal)
    set it (PARALLEL-SPEC.md 8.2): off, shadow, or on with 0 to
    PAR_SLOTS_MAX slots (default 2). `on` stores today's date; on a Mac
    that is on already only the slots change and the date stays (plan Q3).
    Usage errors exit 2 before the owner check. No Linear call and no lock
    on any path: the mode file is per Mac and its loss means off. `on` is
    refused (exit 2, `not in this build`) while PAR_ON_READY is False
    (design review D-c R1: until build step 6 wires mode on whole)."""
    if not argv:
        print(json.dumps(par_status()))
        return
    mode, rest = argv[0], argv[1:]
    slots = PAR_SLOTS_DEFAULT
    if mode not in ("off", "shadow", "on") or (mode != "on" and rest):
        die(PAR_USAGE)
    if rest:
        if len(rest) != 2 or rest[0] != "--slots" or not re.fullmatch(r"[0-9]+", rest[1]):
            die(PAR_USAGE)
        slots = int(rest[1])
        if slots > PAR_SLOTS_MAX:
            die(f"{PAR_USAGE}\n--slots takes 0 to {PAR_SLOTS_MAX}, got {rest[1]}")
    if not is_owner():
        die("only the owner sets the parallel mode, from their own terminal", 1)
    if mode == "on" and not PAR_ON_READY:
        die("parallel mode on is not in this build: it comes with build step 6 (this build wires "
            "shadow only); set shadow until then", 2)
    if mode == "on":
        cur, _, since = par_mode()
        text = f"on {slots} {since if cur == 'on' else dt.date.today().isoformat()}"
    else:
        text = mode
    PAR_MODE_FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp = PAR_MODE_FILE.with_name(f"{PAR_MODE_FILE.name}.{os.getpid()}.tmp")
    tmp.write_text(text + "\n")
    tmp.replace(PAR_MODE_FILE)
    print(json.dumps(par_status()))


# ---------------------------------------------- parallel: the file sets --
# Build step 3 (PARALLEL-SPEC.md 3.1, 3.2, 4.1-4.3; PARALLEL-PLAN.md 2.1-2.4):
# the `## Files` section of spec.md, its static checks, the resource classes
# of a set of paths and the relation between two claims. Nothing here takes a
# lock or writes. files_exist, claim_of and unmerged read git and GitHub (read
# only; claim_of and unmerged once per command, through `cache`); the rest is
# pure. Paths keep the spec's case and are compared lower-cased: the Mac's
# file system does not tell `A.py` from `a.py`.

FILES_ENTRY = re.compile(r"(?m)^[-*][ \t]+`([^`\n]+)`(.*)$")
# A list item at the line start (`-`, `*`, `+`, `1.`, `1)`): under `## Files`
# each one must be a FILES_ENTRY, or a file meant for the claim is lost.
FILES_ITEM = re.compile(r"(?m)^(?:[-*+]|\d+[.)])(?=[ \t`]|$).*$")
FILES_WILD = re.compile(r"[*?\[]")
FILES_MAX_LEN = 200
# The generated API contract: either file brings the other (spec 3.2 step 5, P8).
PAR_CONTRACT = ("backend/openapi.json", "frontend/src/types/generated/api.d.ts")
# GOO-900: the root files of the node-deps class; any package.json brings them.
PAR_NODE_FILES = ("pnpm-lock.yaml", "pnpm-workspace.yaml", ".npmrc")


def _files_body(text: str) -> str | None:
    # CRLF read as LF, as the Verification reader does: the same entries
    # and the same spec_sha (the step 6 build guard hashes this text).
    # Step 3 fix round, item 13: section() strips the body, which removed
    # the indent of the first line only; here only blank lines go from the
    # start, so an indented line is prose on the first line as on any
    # other. A body whose first line has no indent is the same as before.
    text = text.replace("\r\n", "\n")
    m = re.search(r"(?ms)^##[ \t]+Files[ \t]*\n(.*?)(?=^##[ \t]|\Z)", text)
    return re.sub(r"\A(?:[ \t]*\n)+", "", m.group(1)).rstrip() if m else None


def files_parse(text: str) -> tuple[list[str], str | None]:
    """The entries of spec.md's `## Files` section (``- `<path>` <free
    text>``; every other line is prose), and spec_sha: the sha1 of the
    section body with trailing white space stripped per line. No section:
    ([], None)."""
    body = _files_body(text)
    if body is None:
        return [], None
    norm = "\n".join(line.rstrip() for line in body.splitlines())
    return ([m.group(1) for m in FILES_ENTRY.finditer(body)],
            hashlib.sha1(norm.encode()).hexdigest())


# A second path in an entry's free text (files_pathlike): no white space or
# parentheses, not a URL, and a file extension of this list or a file name
# without one (FILES_BARE). `settings.debug` and `make x` are not.
FILES_PATHLIKE = re.compile(
    r"^(?!\w+://)[^\s()]*\.(?:py|pyi|ts|tsx|js|jsx|mjs|cjs|json|md|mdx|ya?ml|toml|txt"
    r"|sql|sh|css|scss|html|cfg|ini|lock|env)$", re.I)
FILES_BARE = re.compile(r"(?:^|/)(?:Dockerfile(?:\.[\w-]+)?|Makefile|CODEOWNERS|\.npmrc|\.gitignore"
                        r"|\.dockerignore)$", re.I)
# Step 3 fix round, item 4: never a path: a template (`{id}`), or a token
# with `:`, `=`, `<` or `>` once a line suffix is dropped. Step 4 fix round
# (spec 3.2 step 3): a token that starts with `/` or `@` (a route, an
# absolute path, an import alias) is a path only with a FILES_PATHLIKE
# extension: `/api/v1/threads` and `@/store` are not, `@/ui/button.tsx` is.
FILES_NOT_PATH = re.compile(r"[{}:=<>]")


def files_pathlike(token: str, listed: set, trees=None) -> bool:
    """Is a backticked token of an entry line's free text a second path?
    A home path (REPO_HOME_PATH, or `/Users/<x>` and `/home/<x>/` at
    its start) is; a path the section lists anyway is not (nothing is
    lost; `listed` also holds each entry's file name, so `threads.py:263`
    on its own entry's line is that file); nor a token of FILES_NOT_PATH;
    a token that starts with `/` or `@` is one with a FILES_PATHLIKE
    extension only; then a file extension of FILES_PATHLIKE or a
    FILES_BARE name; then, for a token with a `/`, a trailing `/` (a
    folder entry) or a first segment that `trees` (a callable, the folders
    on the base) names. So `application/json`, `and/or` and `policy/v1`
    stay free text."""
    # A line or anchor suffix (`x.py:188`, `x.py:188:5`, `x.py#L3`) still
    # names the file.
    t = re.sub(r"(?:(?::\d+(?:-\d+)?)+|#L\d+(?:-L?\d+)?)$", "", token.strip())
    while t.startswith("./"):
        t = t[2:]
    if not t:
        return False
    # Second Step 4 review, n3: a home path is the anchored REPO_HOME_PATH
    # (spec 3.2), or an absolute home path at the token's start; a repo
    # folder `backend/app/api/Users/` or `app/home/x/` is not one.
    if REPO_HOME_PATH.search(t) or HOME_PATH.match(t):
        return True
    if re.search(r"\s|\w+://|[()]", t) or t.lower() in listed or t.lower().rstrip("/") in listed:
        return False
    if FILES_NOT_PATH.search(t):
        return False
    if t.startswith(("/", "@")):
        return bool(FILES_PATHLIKE.match(t))
    if FILES_PATHLIKE.match(t) or FILES_BARE.search(t):
        return True
    if "/" not in t:
        return False
    return t.endswith("/") or (trees is not None and t.split("/", 1)[0] in trees([t.split("/", 1)[0]]))


def files_crowded(text: str, trees=None) -> list[str]:
    """One problem per entry line whose free text holds a second path in
    backticks (files_pathlike): only the first is read, so the claim would
    be smaller than the job. Named by the entry's number only (it may be a
    home path). `trees(names)` gives the names that are folders on the
    base; without it a token is judged by its form alone."""
    body = _files_body(text)
    if body is None:
        return []
    found = list(FILES_ENTRY.finditer(body))
    listed = set()
    for m in found:
        e = m.group(1).strip()
        while e.startswith("./"):
            e = e[2:]
        listed |= {e.lower(), e.lower().rstrip("/"), e.lower().rstrip("/").rsplit("/", 1)[-1]}
    return [f"entry {i}: one path per line (a second path in backticks on the same line is not read)"
            for i, m in enumerate(found, 1)
            if any(files_pathlike(t, listed, trees) for t in re.findall(r"`([^`\n]+)`", m.group(2)))]


def _base_trees(names: list[str], base_sha: str) -> set[str]:
    """The names that are folders at base_sha (one `git cat-file
    --batch-check`, read only, once per name per command); empty when git
    fails, as files_exist then reports it."""
    out: set[str] = set()
    ask = [x for x in dict.fromkeys(names) if x and "\n" not in x]
    if not ask:
        return out
    try:
        res = subprocess.run(["git", "cat-file", "--batch-check"], cwd=CTX.REPO,
                             input="".join(f"{base_sha}:{x}\n" for x in ask), capture_output=True,
                             text=True, errors="replace", timeout=PAR_GIT_TIMEOUT)
    except (OSError, subprocess.TimeoutExpired):
        return out
    lines = res.stdout.splitlines()
    if res.returncode == 0 and len(lines) == len(ask):
        out = {x for x, o in zip(ask, lines) if (o.split() + ["", ""])[1] == "tree"}
    return out


def files_normalize(entries: list[str]) -> tuple[list[str], list[str]]:
    """Spec 3.2 step 2. The usable paths (a leading `./` stripped, duplicates
    by lower-cased path and PAR_IGNORE dropped) and one problem per refused
    entry: an absolute or home path (REPO_HOME_PATH: anchored, so a repo
    folder `app/home/` is no home), a backslash or a drive letter, a
    control character, a byte that is not UTF-8 (read as U+FFFD), an
    invisible format character (Unicode Cf, such as U+200B or U+202E),
    white space, more than 200 characters, a wildcard, `..`, an empty or
    `.` segment, or `:`, `#` or `,` in the file name (a line number, an
    anchor or a list). A refused absolute or home path, a backslash or
    drive path, a control character, a bad byte and a format character are
    named by their number only, so they reach no output."""
    paths, problems, seen = [], [], set()
    for i, raw in enumerate(entries, 1):
        p, why, shown = raw, None, f"`{raw}`"
        # Review 3 minor: the home test reads the entry with its leading
        # `./` stripped, so `./Users/<x>/` is refused as `Users/<x>/` is.
        q = p
        while q.startswith("./"):
            q = q[2:]
        if REPO_HOME_PATH.search(q) or p.startswith(("/", "~")) or q.startswith(("/", "~")):
            why, shown = "an absolute or home path; list paths relative to the repo root", f"entry {i}"
        elif "\\" in p or re.match(r"[A-Za-z]:", p):
            why, shown = ("a backslash or a drive letter; list paths relative to the repo root, "
                          "with `/`"), f"entry {i}"
        elif not p.strip():
            why, shown = "an empty entry", f"entry {i}"
        elif re.search(r"[\x00-\x1f\x7f-\x9f]", p):
            why, shown = "a control character in the path", f"entry {i}"
        elif "\ufffd" in p:
            why, shown = "a byte that is not UTF-8 in the path", f"entry {i}"
        elif any(unicodedata.category(c) == "Cf" for c in p):
            why, shown = "an invisible format character in the path (Unicode Cf)", f"entry {i}"
        elif re.search(r"\s", p):
            why = "white space in the path"
        elif len(p) > FILES_MAX_LEN:
            why, shown = f"longer than {FILES_MAX_LEN} characters", f"`{p[:60]}...`"
        elif FILES_WILD.search(p):
            why = "a wildcard (*, ? or [): list the files, or a folder for new files only"
        else:
            while p.startswith("./"):
                p = p[2:]
            segs = p[:-1].split("/") if p.endswith("/") else p.split("/")
            if ".." in segs:
                why = "`..` in the path"
            elif not p or "" in segs or "." in segs:
                why = "an empty or `.` path segment"
            elif re.search(r"[:#,]", segs[-1]):
                why = ("`:`, `#` or `,` in the file name (a line number, an anchor or a list): "
                       "one path per line, the path alone")
        if why and not shown.startswith("entry ") and HOME_PATH.search("/" + raw):
            # Second Step 4 review, n4: an entry refused for `..` or an empty
            # segment that leaves the repo into a home path is named by its
            # number only, as a home path is.
            shown = f"entry {i}"
        if why:
            problems.append(f"{shown}: {why}")
            continue
        low = p.lower()
        if low in PAR_IGNORE or low in seen:
            continue
        seen.add(low)
        paths.append(p)
    return paths, problems


def files_exist(paths: list[str], base_sha: str) -> tuple[list[str], list[str], str | None]:
    """Spec 3.2 step 3, with appendix 6: an entry passes when it exists at
    base_sha, or when its first two segments do (a two-segment entry: its
    first segment; a repo-root entry has no parent test). A folder entry
    uses the same rule, and the parent that passes must be a folder there.
    One `git cat-file --batch-check`, read only.

    Returns (paths, problems, error). The paths follow the base's object
    type: an entry that names a folder there without the trailing `/` is the
    folder entry `x/` (so it is exclusive when broad, gets the folder's
    classes and covers its files), and a folder entry that names a file is
    that file; duplicates that this makes are dropped. `error` is git itself
    failing (no repo, an error, a timeout, a base not on this Mac): the
    paths could not be checked, which is not a problem of the spec."""
    if not paths:
        return [], [], None
    rows = []
    for p in paths:
        segs = p.rstrip("/").split("/")
        k = min(2, len(segs) - 1)
        rows.append((p, "/".join(segs), "/".join(segs[:k]) if k else None))
    names = sorted({x for _, s, pre in rows for x in (s, pre) if x})
    lines = [base_sha] + [f"{base_sha}:{x}" for x in names]
    try:
        res = subprocess.run(["git", "cat-file", "--batch-check"], cwd=CTX.REPO, input="\n".join(lines) + "\n",
                             capture_output=True, text=True, errors="replace", timeout=PAR_GIT_TIMEOUT)
    except OSError as e:
        return paths, [], f"the paths could not be checked (git: {e.strerror})"
    except subprocess.TimeoutExpired:
        return paths, [], f"the paths could not be checked (git cat-file: no answer in {PAR_GIT_TIMEOUT} s)"
    out = res.stdout.splitlines()
    if res.returncode != 0 or len(out) != len(lines):
        return paths, [], f"the paths could not be checked (git cat-file: {res.stderr.strip()[-160:]})"
    if out[0].endswith(" missing"):
        return paths, [], f"base_sha {base_sha[:12]} is not in this repo: the paths could not be checked"
    # `<sha> <type> <size>`, or `<name> missing`
    kind = {x: (o.split() + ["", ""])[1] for x, o in zip(names, out[1:]) if not o.endswith(" missing")}
    fixed, probs = [], []
    for p, s, pre in rows:
        if s in kind:
            if kind[s] == "tree" and not p.endswith("/"):
                p = s + "/"
            elif kind[s] != "tree" and p.endswith("/"):
                p = s
        elif pre is not None and kind.get(pre) != "tree":
            # Step 3 fix round, item 6: the parent must be a folder there,
            # so `README.md/x.py` is unknown.
            probs.append(f"`{p}`: unknown path (neither it nor `{pre}/` exists on the base "
                         f"{base_sha[:12]})")
        fixed.append(p)
    return _dedupe(fixed), probs, None


def files_exclusive(paths: list[str]) -> bool:
    """Spec 3.2 step 4: a folder entry with fewer than PAR_PREFIX_MIN_DEPTH
    segments, or more than PAR_MAX_PATHS entries. The job then runs alone."""
    return len(paths) > PAR_MAX_PATHS or any(
        p.endswith("/") and len(p.rstrip("/").split("/")) < PAR_PREFIX_MIN_DEPTH for p in paths)


def covers(a: str, b: str) -> bool:
    """Path a holds path b: the same lower-cased path, or a is a folder entry
    (ending in `/`) that b lies under."""
    la, lb = a.lower(), b.lower()
    return la == lb or (la.endswith("/") and lb.startswith(la))


def files_expand(paths: list[str], wt: Path | str | None = None, maybe: bool = True,
                 base: str | None = None) -> list[str]:
    """Spec 3.2 step 5, the implied files: any `package.json` brings the
    root files of node-deps (PAR_NODE_FILES: `pnpm-lock.yaml`, and since
    GOO-900 `pnpm-workspace.yaml` and `.npmrc`); the two files of the API
    contract bring each other. A file that an entry already covers is not
    added. GOO-890: a folder entry that holds a `package.json` on disk (the
    job's worktree `wt`, else REPO), or may hold one (new or unreadable),
    brings them too. GOO-900: with `maybe` False, a new folder
    (_folder_new, at commit `base`) brings nothing; a folder that is there
    but could not be read whole still does."""
    implied: list[str] = []

    def held(x: str) -> bool:
        return any(covers(p, x) for p in paths + implied)

    def has_package(p: str) -> bool:
        if not p.endswith("/"):
            return p.lower().rsplit("/", 1)[-1] == "package.json"
        inside = _folder_files(p, wt)
        if inside is None:
            return maybe or not _folder_new(p, wt, base)
        return any(q.rsplit("/", 1)[-1] == "package.json" for q in inside)
    if any(has_package(p) for p in paths):
        implied += [x for x in PAR_NODE_FILES if not held(x)]
    a, b = PAR_CONTRACT
    if any(covers(p, a) for p in paths) and not held(b):
        implied.append(b)
    if any(covers(p, b) for p in paths) and not held(a):
        implied.append(a)
    return implied


def _par_probes(p: str) -> list[str]:
    """What a path is matched as: itself, lower-cased; a folder entry also
    as `<entry>x`, a file under it (plan 2.4). Empty for PAR_IGNORE."""
    low = p.lower()
    if low in PAR_IGNORE:
        return []
    return [low, low + "x"] if low.endswith("/") else [low]


_CLASS_PREFIXES: dict[str, list[str]] = {}


def _class_alts(pat: str) -> list[str]:
    """The top-level alternatives of a class pattern, as written."""
    alts, depth, start, i = [], 0, 0, 0
    while i < len(pat):
        c = pat[i]
        if c == "\\":
            i += 1
        elif c == "[":
            i = pat.find("]", i + 2) if pat.find("]", i + 2) > 0 else len(pat)
        elif c in "()":
            depth += 1 if c == "(" else -1
        elif c == "|" and depth == 0:
            alts.append(pat[start:i])
            start = i + 1
        i += 1
    alts.append(pat[start:])
    return alts


def _class_prefixes(pat: str) -> list[str]:
    """The literal start, lower-cased, of each `^`-anchored alternative of a
    class pattern: `^backend/src/core/config\\.py$` gives that file and
    `^frontend/src/types/generated/` that folder. An alternative that starts
    with no literal (`(^|/)package\\.json$`, `^(a|b)/x`) gives none."""
    if pat in _CLASS_PREFIXES:
        return _CLASS_PREFIXES[pat]
    out = []
    for a in _class_alts(pat):
        lit, j = "", 1
        while a.startswith("^") and j < len(a):
            if a[j] == "\\" and a[j + 1:j + 2] in (".", "/", "-", "_"):
                lit, j = lit + a[j + 1], j + 2
            elif a[j].isalnum() or a[j] in "/-_":
                lit, j = lit + a[j], j + 1
            else:
                break
        if a[j:j + 1] in ("?", "*", "{"):
            lit = lit[:-1]          # the last character is optional
        if lit:
            out.append(lit.lower())
    _CLASS_PREFIXES[pat] = out
    return out


def _name_only(pat: str) -> list[str]:
    """GOO-878: the alternatives of a class pattern that name a file by its
    name alone, in any folder: `(^|/)package\\.json$`, `(^|/)Makefile$`."""
    return [a for a in _class_alts(pat) if a.startswith("(^|/)")]


_FOLDER_FILES: dict = {}


def _folder_files(p: str, wt: Path | str | None = None) -> list[str] | None:
    """GOO-878: the files under folder entry `p` that a name-only class
    names (repo paths, lower-cased), as they are on disk: in the job's
    worktree `wt`, else in REPO, whichever has the folder first. None when
    neither has it (a new folder), it is a symlink, a part of it cannot be
    read, or it holds more than PAR_FOLDER_SCAN_MAX entries: then it may
    hold each such file.
    PAR_FOLDER_SKIP folders are not walked. Once per folder per command."""
    roots = [str(r) for r in (wt, CTX.REPO) if r]
    key = (p.lower(), tuple(roots))
    if key in _FOLDER_FILES:
        return _FOLDER_FILES[key]
    if p.startswith(("/", "~")) or ".." in p.split("/"):
        return None             # never a path outside the repo
    alts = [a for pat in (*PAR_SINGLE_WRITER.values(), *PAR_WIDE.values()) for a in _name_only(pat)]
    found: list[str] | None = None
    for root in roots:
        top = os.path.join(root, p.rstrip("/"))
        if not os.path.isdir(top):
            continue
        if os.path.islink(top):
            break
        found, n, errs = [], 0, []
        for dirpath, dirnames, filenames in os.walk(top, onerror=errs.append):
            dirnames[:] = [x for x in dirnames if x not in PAR_FOLDER_SKIP]
            n += len(dirnames) + len(filenames)
            if n > PAR_FOLDER_SCAN_MAX:
                break
            rel = os.path.relpath(dirpath, root).replace(os.sep, "/")
            found += [q for q in (f"{rel}/{fn}".lower() for fn in filenames)
                      if any(re.search(a, q, re.I) for a in alts)]
        if errs or n > PAR_FOLDER_SCAN_MAX:
            found = None        # not all of it could be read
        break
    _FOLDER_FILES[key] = found
    return found


def _folder_new(p: str, wt: Path | str | None = None, base: str | None = None) -> bool:
    """GOO-900: folder entry `p` is new: nothing by its name in the job's
    worktree `wt` or in REPO, and no folder by its name at commit `base`
    (when given). A path outside the repo is never new."""
    if p.startswith(("/", "~")) or ".." in p.split("/"):
        return False
    name = p.rstrip("/")
    if any(os.path.lexists(os.path.join(str(r), name)) for r in (wt, CTX.REPO) if r):
        return False
    return not base or name not in _base_trees([name], base)


def _in_class(p: str, pat: str, wt: Path | str | None = None) -> bool:
    # Ignoring case: the path is lower-cased (spec 8.1), but three patterns
    # of the spec's tables name `Makefile`, `CODEOWNERS` and `Dockerfile`.
    if any(re.search(pat, q, re.I) for q in _par_probes(p)):
        return True
    # A folder entry holds new files at any depth: it is in a class whose
    # literal start lies under it (`frontend/src/types/` holds
    # `frontend/src/types/generated/`), which `<entry>x` alone misses.
    low = p.lower()
    if not low.endswith("/") or low in PAR_IGNORE:
        return False
    if any(pre.startswith(low) for pre in _class_prefixes(pat)):
        return True
    # GOO-878: and in a name-only class (`package.json`, `conftest.py`,
    # `Makefile`, ...) when such a file is inside it on disk (the job's
    # worktree `wt`, else REPO); a folder on neither may hold each of them.
    names = _name_only(pat)
    if not names:
        return False
    held = _folder_files(p, wt)
    return held is None or any(re.search(a, q, re.I) for a in names for q in held)


def _is_ui(p: str) -> bool:
    return CTX.UI_PATH is not None and any(CTX.UI_PATH.search(q) and not UI_EXCLUDE.search(q)
                                       for q in _par_probes(p))


def par_classes(paths: list[str], wt: Path | str | None = None) -> dict:
    """The classes of spec 4.2 (PAR_SINGLE_WRITER, PAR_WIDE, in table order)
    and the UI flag (UI_PATH without UI_EXCLUDE, as `ui_changed`), also for
    folder entries (checked on disk in the job's worktree `wt`, else REPO)."""
    return {"single": [c for c, pat in PAR_SINGLE_WRITER.items() if any(_in_class(p, pat, wt) for p in paths)],
            "wide": [c for c, pat in PAR_WIDE.items() if any(_in_class(p, pat, wt) for p in paths)],
            "ui": any(_is_ui(p) for p in paths)}


def _str_list(x) -> list[str]:
    return [p for p in x if isinstance(p, str)] if isinstance(x, list) else []


def _dedupe(paths: list[str]) -> list[str]:
    out, seen = [], set()
    for p in paths:
        if p.lower() not in seen and p.lower() not in PAR_IGNORE:
            seen.add(p.lower())
            out.append(p)
    return out


def files_check(d: dict) -> dict:
    """Steps 1 to 6 of spec 3.2 on the job's spec.md: the claim it would
    make and its problems. Reads spec.md and git; writes nothing."""
    spec = JOBS / d["id"] / "spec.md"
    problems: list[str] = []
    try:
        # Step 3 fix round, item 1: a byte that is not UTF-8 is U+FFFD
        # (an unknown path in an entry), never exit 6.
        text = spec.read_text(encoding="utf-8", errors="replace")
    except OSError:
        text = None
        problems.append("spec.md missing")
    entries, sha = files_parse(text or "")
    if text is not None and sha is None:
        problems.append("spec.md needs a '## Files' section: every file the job changes, one "
                        "per line, as - `path`")
    elif text is not None and not entries:
        problems.append("## Files has no entry: list each file as - `path`")
    # Named by number only, as entries are (the text may hold a home path).
    items = [m.group(0) for m in FILES_ITEM.finditer(_files_body(text or "") or "")]
    problems += [f"## Files list item {i} is not an entry: write each file as - `path`, and "
                 "prose without a list marker" for i, line in enumerate(items, 1)
                 if not FILES_ENTRY.match(line)]
    base = d.get("base_sha") or CTX.BASE
    memo: dict = {}

    def trees(names: list[str]) -> set[str]:
        ask = [x for x in names if x not in memo]
        if ask:
            got = _base_trees(ask, base)
            memo.update({x: x in got for x in ask})
        return {x for x in names if memo.get(x)}
    problems += files_crowded(text or "", trees)
    paths, probs = files_normalize(entries)
    problems += probs
    paths, probs, error = files_exist(paths, base)
    problems += probs
    exclusive = files_exclusive(paths)
    implied = files_expand(paths, d.get("worktree"))
    res = {"id": d["id"], "spec_sha": sha, "predicted": paths[:PAR_MAX_PATHS], "implied": implied,
           **par_classes(paths + implied, d.get("worktree")), "exclusive": exclusive, "problems": problems}
    if error:
        res["check_error"] = error
    return res


def cmd_files(job: str) -> None:
    """`F files <job>` (spec 3.2). Mode off: `{"mode": "off"}` and exit 0
    before any file or Linear read. Modes shadow and on: steps 1 to 6,
    printed; in mode on a problem exits 2. Mode shadow (build step 5): step
    7 writes the claim with claimed_at under parallel.lock whatever the
    relations say (not for a spec with a problem or a git error), and logs
    them (files_claim_shadow); the job's lease must
    be this session's (appendix 3: exit 3 when another session holds it, a
    free lease is taken as today); the exit is 0 except that 3 and the
    store's 4 and 5 (a busy lock exits 0 and skips the claim). Mode on,
    step 7 (parking): build step 6.
    A problem of the spec exits 2 in mode on (the spec writer runs again);
    git itself failing (`check_error`) exits 5, run again, as a busy lock
    does."""
    mode = par_mode()[0]
    if mode == "off":
        print(json.dumps({"mode": "off"}))
        return
    d = load(job)
    if mode == "on":
        _files_on(d)
        return
    if mode == "shadow":
        take_lease(d)          # appendix 3: exit 3 before any read when another session drives it
    res = files_check(d)
    if mode == "shadow":
        res = {**res, **files_claim_shadow(job, res)}
    print(json.dumps({"mode": mode, **res}))
    if mode == "on" and res["problems"]:
        sys.exit(2)
    if mode == "on" and res.get("check_error"):
        sys.exit(5)


def files_current(d: dict) -> bool:
    """The job holds a claim on its spec as it is now: files.claimed_at,
    and files.spec_sha equal to the hash of spec.md's `## Files` section
    (appendix 8: a parked job keeps files without claimed_at)."""
    f = d.get("files") if isinstance(d.get("files"), dict) else {}
    if not f.get("claimed_at") or not f.get("spec_sha"):
        return False
    try:
        text = (JOBS / d["id"] / "spec.md").read_text(encoding="utf-8", errors="replace")
    except OSError:
        return False
    return files_parse(text)[1] == f.get("spec_sha")


# Fix round m56 (Step 6 review 1, minors 2 and 3): the phases that mode on
# lets a job enter only with a current claim, by F set or by F reopen.
CLAIM_PHASES = ("build", "review", "approve", "pushed")


def claim_problem(d: dict, before, after, owner: bool | None = None) -> str | None:
    """Mode on (spec 3.2, 4.4): the claim gate on every way into the build,
    review, approve and pushed phases (F set and F reopen). None when the
    move may go on: another mode, no move into those phases, or a current
    claim. A move out of `spec` passes only with a current claim, for every
    caller, the owner included. From any other phase two more pass: the
    owner, whatever the job's round, and a job created before the mode-on
    date that has built (round 1 or more; spec 10.3: such a job needs no
    claim). The owner is trusted (close-out round): the owner may reopen a
    parked job past the spec without a claim, also one parked from `spec`
    at round 0. Final minors round: a job parked from `spec` at round 0 by
    `F set` reads as not built, so a session's reopen of it needs a current
    claim. A job that has built and is moved back to `spec` by hand keeps
    its round, so for an old job the date pass still covers its park and
    reopen, as spec 10.3 allows. `owner` (GOO-907): True or False decides
    without asking (F set and F reopen compare both answers, and ask
    is_owner() themselves); None asks is_owner() here, only when it
    decides."""
    if after not in CLAIM_PHASES or after == before:
        return None
    mode, _, since = par_mode()
    if mode != "on" or files_current(d):
        return None
    if before != "spec":
        created = str(d.get("created") or "")[:10]
        rnd = str(d.get("round") or 0)
        built = rnd.isascii() and rnd.isdigit() and int(rnd) >= 1
        if (built and valid_date(created) and created < str(since)) or (
                is_owner(d) if owner is None else owner):
            return None
    jid, ph = d["id"], d.get("phase")
    why = f"job {jid} has no current claim: run F files {jid}"
    # F files claims in the spec stage only: outside it, name the way back.
    if ph in ACTIVE and ph != "spec":
        return f"{why} in the spec stage (F set {jid} phase=spec first)"
    if ph in PARKED and d.get("pr"):
        return (f"{why} in the spec stage, which a job with a PR does not go back to: only the "
                "owner reopens it, from their own terminal")
    if ph in PARKED:
        return f"{why} in the spec stage (F reopen {jid} --to spec first)"
    return why


def _wait_comment(d: dict, h: dict, r: dict) -> str:
    """The Linear comment of a park (spec 4.6)."""
    where = f"#{h['pr']}" if h.get("pr") else (h.get("phase") or "?")
    what = ", ".join(r["paths"][:5]) or r["kind"]
    return (f"Factory: job {d['id']} waits for {h.get('linear') or h['id']} ({where}): both change {what}. "
            f"To unblock: {unblock_action(h if h.get('phase') else None, d['id'])}.")


def _files_on(d: dict) -> None:
    """F files in mode on (build step 6; spec 3.2 step 7, 4.6, appendix 3,
    plan Q2). The lease must be this session's (exit 3 otherwise, before
    any read). Outside phase spec: a current claim is kept ({"claim":
    "kept"}, exit 0), else exit 2; it never parks there. In spec: steps 1
    to 6 (a problem exits 2, a git error 5), then under parallel.lock the
    job again, one all_jobs() and the relations of 4.3. No hard one: the
    claim with claimed_at and the soft overlaps in one save, a `claim` row,
    exit 0. A hard one: the park of plan 2.3 in one save, a `wait` row, the
    waiting line to comment, exit 1."""
    job = d["id"]
    take_lease(d)          # must be mine: exit 3 on a free, stale or other lease
    if d.get("phase") != "spec":
        if files_current(d):
            print(json.dumps({"claim": "kept"}))
            return
        die(f"job is {d.get('phase')}: F files runs in the spec stage", 2)
    res = files_check(d)
    if res["problems"]:
        print(json.dumps({"mode": "on", **res}))
        sys.exit(2)
    if res.get("check_error"):
        print(json.dumps({"mode": "on", **res}))
        sys.exit(5)
    with par_lock():
        d = load(job)
        take_lease(d)
        if d.get("phase") != "spec":
            die(f"job is {d.get('phase')}: F files runs in the spec stage", 2)
        jobs = all_jobs(store=True)
        cache: dict = {}
        listed = _dedupe(res["predicted"] + res["implied"])
        mine = {**_claim(listed, "claim", wt=d.get("worktree")), "exclusive": res["exclusive"] is True, "id": job,
                "overlap_ok": d.get("overlap_ok")}
        old = d.get("files") if isinstance(d.get("files"), dict) else {}
        f = {k: old[k] for k in ("actual", "actual_head", "drift", "actual_classes") if k in old}
        f.update(spec_sha=res["spec_sha"], predicted=res["predicted"], implied=res["implied"],
                 single=mine["single"], wide=mine["wide"], ui=mine["ui"], exclusive=mine["exclusive"])
        rows = d.get("overlaps") if isinstance(d.get("overlaps"), list) else []
        while True:
            rels = relations(mine, jobs, "claim", cache)
            hard = [r for r in rels if r["strength"] == "hard"]
            add = [{"job": r["job"], "kind": r["kind"], "paths": r["paths"][:5], "strength": r["strength"],
                    "at": now()} for r in rels if r["strength"] in ("soft", "unknown")]
            # The 14 KB guard on the document as it would be saved, before
            # the claim is decided: a claim it makes exclusive is related
            # again as exclusive, never written after a check it would fail.
            trial = dict(d, files=dict(f, claimed_at=now()))
            if add:
                trial["overlaps"] = (rows + add)[-PAR_OVERLAPS_MAX:]
            if hard or mine["exclusive"] or not par_fit(trial):
                break
            mine["exclusive"] = True
            f = {k: v for k, v in trial["files"].items() if k != "claimed_at"}
        if not hard:
            f["claimed_at"] = now()
            if add:
                d["overlaps"] = (rows + add)[-PAR_OVERLAPS_MAX:]
            d["files"] = f
            par_fit(d)
            store_claim(d)     # GOO-883: the compare-and-swap, before Linear
            save(d)
            par_log("claim", job=job, problems=0, n=len(res["predicted"]), written=True)
            print(json.dumps({"mode": "on", **res, "claimed_at": f["claimed_at"], "relations": rels}))
            return
        by = {j["id"]: j for j in jobs}
        d["files"] = f
        d["phase"], d["lease"] = "blocked", None
        d["waits_on"] = [{"job": r["job"], "kind": r["kind"], "paths": r["paths"][:5]} for r in hard]
        d["waiting_since"] = now()
        par_fit(d)
        save(d)
        store_unclaim(d)       # GOO-883: a parked job holds no spec claim
    r = hard[0]
    par_log("wait", job=job, on=r["job"], why=r["kind"], paths=r["paths"][:5])
    print(json.dumps({"mode": "on", **res, "relations": rels,
                      "wait": {"on": [x["job"] for x in hard], "why": [x["kind"] for x in hard]},
                      "comment": _wait_comment(d, by.get(r["job"], {"id": r["job"]}), r)}))
    sys.exit(1)


def unblock_action(h: dict | None, waiter: str = "<waiter>", *, processing: bool | None = None) -> str:
    """What would free a waiting job from holder `h` (wait/wake polish,
    2026-12-01): one line for F wake's refusal, the park comment, F waiting
    and the UI. The holder keeps its claim in every case below (see
    docs/WAIT-WAKE.md: an escalated holder keeps a migration lock); the
    owner's own way round is overlap_ok on the waiter."""
    if not isinstance(h, dict):
        return "the holder is gone: F wake will pass"
    tag, ph = h.get("linear") or h.get("id"), h.get("phase")
    if listed_question(h):
        if h.get("hold"):
            return f"{tag} is on hold"
        if resolving(h):
            return f"finish F resolve {h['id']} in the owner's terminal"
        if processing is None:
            processing = bool(answer_processing(h))
        if processing:
            if h.get("home") not in (None, host()):
                return f"check the status of {tag} on the home Mac"
            if not waits_on_owner(h) or question_refresh(h):
                return f"check the recovery step for {tag} in F waiting"
            return f"let Factory finish processing the answer for {tag}"
        how = f"answer {tag}'s question (F waiting)"
    elif ph == "pr-open":
        how = f"merge or close {tag}'s PR #{h.get('pr')}" if h.get("pr") else f"merge or close {tag}'s PR"
    elif is_waiting(h):
        how = f"{tag} waits too: free what it waits on first"
    elif ph in ACTIVE:
        how = f"let {tag} reach a PR and merge it"
    elif ph in PARKED:
        how = f"reopen, merge or abandon {tag} ({ph})"
    else:
        return f"{tag} is {ph}: F wake will pass"
    return f"{how}; or the owner runs F set {waiter} overlap_ok={h.get('id')}"


def wake_blockers(d: dict, jobs: list[dict], cache: dict | None = None) -> list[dict]:
    """The hard relations that would park `d` again at F files (as
    slot_answer checks before it lists a wake): its stored spec list
    against every holder, at the claim gate. [] when the job has no spec
    list (F files then decides). Each row has the holder's phase and the
    unblock action."""
    mine = _spec_list(d)
    f = d.get("files") if isinstance(d.get("files"), dict) else {}
    try:
        text = (JOBS / d["id"] / "spec.md").read_text(encoding="utf-8", errors="replace")
    except OSError:
        text = None
    if text is not None and f.get("spec_sha") and files_parse(text)[1] != f.get("spec_sha"):
        # spec.md's Files changed since the park: judge the revised list,
        # not the stale stored one.
        res = files_check(d)
        paths = _dedupe(_str_list(res.get("predicted")) + _str_list(res.get("implied")))
        c = par_classes(paths, d.get("worktree"))
        mine = {"paths": paths, "single": c["single"], "wide": c["wide"], "ui": c["ui"],
                "exclusive": res.get("exclusive") is True}
    if mine is None:
        return []
    mine = {**mine, "id": d["id"], "overlap_ok": d.get("overlap_ok")}
    by = {j.get("id"): j for j in jobs}
    out = []
    for r in relations(mine, jobs, "claim", cache):
        if r["strength"] == "hard":
            h = by.get(r["job"])
            out.append({**r, "phase": (h or {}).get("phase"), "linear": (h or {}).get("linear"),
                        "unblock": unblock_action(h, d["id"])})
    return out


def wake_respec(d: dict, old_base: str | None, new_base: str | None, wt: Path) -> tuple[bool, str]:
    """After a wake: must the spec writer run again? No when spec.md's
    `## Files` section still hashes to the parked files.spec_sha and the
    base move (old_base..new_base) touches none of the job's listed or
    implied paths. Any doubt (no sha, no spec, a git error) says yes.
    GOO-900: the node-deps files that only a new folder entry implies (it
    may hold a package.json) are not such paths."""
    f = d.get("files") if isinstance(d.get("files"), dict) else {}
    try:
        text = (JOBS / d["id"] / "spec.md").read_text(encoding="utf-8", errors="replace")
    except OSError:
        return True, "no spec.md"
    if not f.get("spec_sha") or files_parse(text)[1] != f.get("spec_sha"):
        return True, "spec Files changed since the park"
    if old_base and new_base and old_base != new_base:
        res = _git_run(["diff", "--name-only", "--no-renames", "-z", old_base, new_base], wt, errors="replace")
        if res.returncode != 0:
            return True, "git diff of the base move failed"
        moved = [p for p in res.stdout.split("\0") if p]
        # The full list from spec.md (same Files text as at the park): the
        # stored predicted list is cut at PAR_MAX_PATHS and may be dropped.
        paths = files_normalize(files_parse(text)[0])[0]
        # GOO-900: an entry that names a folder of the base without the `/`
        # is that folder `x/`, as at the park (files_exist, on the whole list).
        paths, _, error = files_exist(paths, old_base)
        if error:
            return True, error
        # GOO-900: else a lockfile bump on the base (dependabot) re-specs
        # every parked job with a new folder. A node-deps file counts when
        # the job lists it, or a package.json that is there (or a folder too
        # big or unreadable to rule one out) implies it.
        stored = [x for x in _str_list(f.get("implied")) if x.lower() not in PAR_NODE_FILES]
        listed = _dedupe(paths + files_expand(paths, wt, maybe=False, base=old_base) + stored)
        hit = [p for p in moved if any(covers(a, p) or covers(p, a) for a in listed)]
        if hit:
            return True, f"base moved under the spec: {', '.join(hit[:3])}"
    return False, ""


WAKE_USAGE = "usage: wake <job>"


def _wake_check(d: dict) -> None:
    if not is_waiting(d) or d.get("hold") or not _here(d):
        die(f"job {d['id']} is {d.get('phase')}, not waiting", 1)
    why = codex_writers_problem(d)
    if why:  # GOO-906: F claim would refuse it
        die(why, 1)


def cmd_wake(job: str) -> None:
    """`F wake <job>` (spec 4.6 steps 1 to 6, build step 6): send a waiting
    job back to the spec and give the caller its lease. The fetch runs
    before any lock (exit 5 on a failure). Mode off: no lock, and today's
    one-job rule; shadow: parallel.lock and the one-job rule; on:
    parallel.lock and admit steps 1 and 2. No room: exit 3, nothing
    changed. A second session that woke the same job meanwhile: exit 1.
    The fast-forward to origin/develop only when the branch has no commit
    of its own and the worktree is clean (else a `wake-no-ff` row). One
    save: phase spec, round 0, waits_on, waiting_since, verify_pin and
    verify_reproducible removed, the lease, the port repair.
    Mode on, before admit: a holder that still relates hard to the job's
    parked spec list (wake_blockers) refuses the wake, exit 7 (its own
    code: exit 4 is Linear unreachable), nothing changed. The answer has
    `respec`: false when spec.md's Files section
    is unchanged and the base move touched none of its paths (wake_respec),
    so the caller goes straight to F decisions and F files."""
    mode, slots, _ = par_mode()
    d = load(job)
    _wake_check(d)
    git_net_timed("fetch", "origin", CTX.BASE_BRANCH, "--quiet")
    import contextlib
    with (par_lock() if mode != "off" else contextlib.nullcontext()):
        if mode != "off":
            d = load(job)
            _wake_check(d)
        jobs = all_jobs(store=mode == "on")
        if mode == "on":
            # Wait/wake polish: never wake into the same park. A holder that
            # still relates hard (escalated, active, an unmerged PR) keeps
            # the job waiting: exit 7, nothing changed, and what frees it.
            still = wake_blockers(d, jobs, {})
            if still:
                par_log("wake-refused", job=job, on=still[0]["job"], why=still[0]["kind"])
                print(json.dumps({"id": job, "woke": False, "blocked_by": still}))
                die(f"job {job} still waits on {still[0]['job']} ({still[0]['kind']}): {still[0]['unblock']}", 7)
            ok, why = admit(d, jobs, False, slots, session_id(), steps=2)
        else:
            # GOO-899: a job skipped for its repo folder (folder_skip) does
            # not occupy this Mac: F slot proposes this wake past it.
            busy = [j for j in jobs if j.get("phase") in ACTIVE and _here(j) and j["id"] != job
                    and not folder_skip(j)]
            ok, why = not busy, (f"{busy[0]['id']} is active on this Mac" if busy else "")
        if not ok:
            die(f"no room to drive {job} now: {why}", 3)
        # The lease before the worktree is touched: with the lease store on,
        # a refused take (exit 3 or 5) changes nothing here either.
        check_saved_answers(d)
        take_lease(d, acquire=True)
        timing_event("eligible", d, admitted_from=d.get("lease_generation", 0))
        ensure_worktree(d)
        wt = job_worktree(d)
        ahead = git("rev-list", "--count", f"{CTX.BASE}..HEAD", cwd=wt, check=False)
        dirty = git("status", "--porcelain", cwd=wt, check=False)
        ff = ahead == "0" and not dirty
        old_base = d.get("base_sha")
        if ff:
            git("merge", "--ff-only", "--quiet", CTX.BASE, cwd=wt)
            # Fix round m56 (Step 6 review 1, minor 1; spec 3.3, 4.6 step
            # 5): base_sha moves only with the fast-forward. A branch with
            # its own commit keeps its develop base, or its change would
            # leave base...HEAD.
            d["base_sha"] = git("rev-parse", "HEAD", cwd=wt)
        else:
            par_log("wake-no-ff", job=job, ahead=int(ahead) if ahead.isdigit() else None, dirty=bool(dirty))
        respec, respec_why = wake_respec(d, old_base, d.get("base_sha"), wt)
        d["phase"], d["round"] = "spec", 0
        for k in ("waits_on", "waiting_since", "verify_pin", "verify_reproducible"):
            d.pop(k, None)
        if any(o.get("port") == d.get("port") and o.get("phase") in ACTIVE and o["id"] != job for o in jobs):
            d["port"] = allocate_port(job)
        save(d)
    par_log("wake", job=job, ff=ff, respec=respec)
    print(json.dumps({"id": job, "phase": "spec", "base_sha": d["base_sha"], "ff": ff,
                      "lease": "mine" if session_id() else "free", "respec": respec,
                      **({"respec_why": respec_why} if respec_why else {})}))


def is_waiting(d: dict) -> bool:
    """Parked as waiting (plan 2.3): blocked with a non-empty waits_on list.
    Older `blocked` jobs have no waits_on and keep today's behaviour."""
    w = d.get("waits_on")
    return d.get("phase") == "blocked" and isinstance(w, list) and bool(w)


def _num(x) -> float:
    return float(x) if isinstance(x, (int, float)) and not isinstance(x, bool) else 0.0


def is_running(d: dict, t: float | None = None) -> bool:
    """An active job that a session drives (plan step 5). Homed here: its
    lease has a holder and has not lapsed (lease_expiry). Homed on another
    Mac: its lease is live or lapsed for under PAR_STALE_HOLDER_H, or the
    job was written (updated_at) within that time. A job the lease store
    shows held by another session (store_overlay) runs, whatever its phase."""
    if d.get("store_running"):
        return True
    if d.get("phase") not in ACTIVE:
        return False
    t = time.time() if t is None else t
    lease = d.get("lease") if isinstance(d.get("lease"), dict) else {}
    try:
        end = lease_expiry(d) if lease.get("session") else 0.0
    except (TypeError, ValueError):
        end = 0.0
    if d.get("home") in (None, host()):
        return bool(lease.get("session")) and t < end
    return t < max(end, _num(d.get("updated_at"))) + PAR_STALE_HOLDER_H * 3600


def job_state(d: dict, t: float | None = None) -> str:
    """The holder states of spec 4.3: running; queued-here or queued-away
    (active, not running; by its home); waiting; parked-commits (parked and
    not waiting: what it holds is its real set, which claim_of finds, empty
    for a job with no commit); none (done, or no known phase)."""
    ph = d.get("phase")
    if ph in ACTIVE:
        if is_running(d, t):
            return "running"
        return "queued-here" if d.get("home") in (None, host()) else "queued-away"
    if is_waiting(d):
        return "waiting"
    return "parked-commits" if ph in PARKED else "none"


def _claim(paths: list[str], source: str, stored: dict | None = None,
           wt: Path | str | None = None) -> dict:
    """A claim: its paths, classes, UI flag and exclusive flag. A held claim
    (`stored`, the job's files object) keeps the classes it recorded, which
    stay when the 14 KB guard dropped its lists. `wt`: the job's worktree,
    where its folder entries are looked into (par_classes)."""
    cls = par_classes(paths, wt)
    f = stored or {}
    single = set(cls["single"]) | set(_str_list(f.get("single")))
    wide = set(cls["wide"]) | set(_str_list(f.get("wide")))
    return {"paths": paths, "single": [c for c in PAR_SINGLE_WRITER if c in single],
            "wide": [c for c in PAR_WIDE if c in wide], "ui": cls["ui"] or f.get("ui") is True,
            "exclusive": f.get("exclusive") is True, "source": source}


def _git_ok(args: list[str]) -> str | None:
    """stdout of a read-only git call in REPO, or None when it failed."""
    try:
        res = _git_run(args, CTX.REPO, errors="replace")
    except OSError:
        return None
    return res.stdout if res.returncode == 0 else None


def develop_base(tip: str, cwd: Path, branch: str | None = None, base_sha: str | None = None,
                 recorded: str | None = None) -> tuple[str | None, str | None]:
    """The commit a branch at `tip` changes against develop (spec 3.3), with
    no fetch: (base, None), or (merge-base, why) when the base cannot be
    known, or (None, why) when git fails.

    Step 4 fix round (M1): the merge-base with this Mac's origin/develop,
    unless the branch holds a merge of a newer develop commit, made on
    another Mac or by GitHub's Update branch, that this Mac never fetched
    (reopen and the worktree setup fetch only the job branch). Then the
    newest such commit is the base, else develop's files between the two
    would count as the job's. Such a commit is a non-first parent of a merge
    in merge-base..tip that origin/develop is an ancestor of and that is not
    origin/develop itself: develop only moves forward. A merged commit that
    does not descend from origin/develop changes nothing here.

    Fix round 1: a merged parent that holds a commit of the job is the job's
    own branch, not develop: a merge of origin/<branch> made by hand
    (`git pull --no-rebase`) after the branch diverged. The job's commits
    are the first-parent line of merge-base..tip and, when `branch` is
    given and this Mac has refs/remotes/origin/<branch>, of
    merge-base..origin/<branch> (a branch pushed before its first commit).
    Such a parent is skipped; a develop merge inside it is still found.
    Two candidate commits not in one line: `why`.

    Fix round 2 (review 2): `base_sha`, the job's recorded base, is a
    develop commit (F new and F diffbase write it after a develop fetch).
    When origin/develop is its ancestor (and it is not origin/develop
    itself) and it is an ancestor of the tip, it stands in for
    origin/develop: an adopted job that another Mac made from a newer
    develop holds no merge to read. `recorded`, the head the job's last
    F commit stored (files.actual_head), is the job's: its first-parent
    line counts as the job's commits too, so a merge with develop as its
    first parent keeps the job's files (the merge-base, the safe side).
    A value that is not a commit of this repo is ignored."""
    def run(*args: str):
        try:
            return _git_run(list(args), cwd, errors="replace")
        except OSError:
            return None

    def ancestor(a: str, b: str) -> bool:
        r = run("merge-base", "--is-ancestor", a, b)
        return r is not None and r.returncode == 0
    def commit_of(v) -> str | None:
        if not isinstance(v, str) or not re.fullmatch(r"[0-9a-f]{7,64}", v):
            return None
        rr = run("rev-parse", "--verify", "--quiet", f"{v}^{{commit}}")
        return rr.stdout.strip() if rr is not None and rr.returncode == 0 else None
    r = run("merge-base", CTX.BASE, tip)
    if r is None or r.returncode != 0:
        return None, "git merge-base failed"
    mb = r.stdout.strip()
    dev = run("rev-parse", "--verify", "--quiet", f"{CTX.BASE}^{{commit}}")
    if dev is None or dev.returncode != 0:
        return mb, "git rev-list failed"
    dev_sha, newer = dev.stdout.strip(), []
    low = mb
    floor = commit_of(base_sha)
    if floor and floor != dev_sha and ancestor(dev_sha, floor) and ancestor(floor, tip):
        dev_sha = low = floor
    r = run("rev-list", "--merges", "--parents", f"{low}..{tip}")
    if r is None or r.returncode != 0:
        return mb, "git rev-list failed"
    merges = r.stdout.splitlines()
    if not merges:
        return low, None
    own: set = set()
    tips = [tip]
    if branch:
        rr = run("rev-parse", "--verify", "--quiet", f"refs/remotes/origin/{branch}^{{commit}}")
        if rr is not None and rr.returncode == 0:
            tips.append(rr.stdout.strip())
    for t in tips:
        r = run("rev-list", "--first-parent", f"{low}..{t}")
        if r is None or r.returncode != 0:
            return mb, "git rev-list failed"
        own.update(r.stdout.split())
    rec = commit_of(recorded)
    if rec:
        r = run("rev-list", "--first-parent", f"{low}..{rec}")
        if r is not None and r.returncode == 0:
            own.update(r.stdout.split())
    for line in merges:
        for p in line.split()[2:]:
            if p == dev_sha or p in newer or p in own or not ancestor(dev_sha, p):
                continue
            r = run("rev-list", f"{dev_sha}..{p}")
            if r is None or r.returncode != 0:
                return mb, "git rev-list failed"
            if not own.intersection(r.stdout.split()):
                newer.append(p)
    if not newer:
        return low, None
    top = [p for p in newer if all(q == p or ancestor(q, p) for q in newer)]
    if not top:
        return mb, ("the branch merged newer develop commits that are not in one line; "
                    "the base is not known before a fetch")
    r = run("merge-base", top[0], tip)
    return (r.stdout.strip(), None) if r is not None and r.returncode == 0 else (mb, "git merge-base failed")


def _branch_set(d: dict, cache: dict) -> list[str] | None:
    """Appendix 7 source 2: what the job's local branch changes against
    develop (develop_base: a develop merge from another Mac included;
    renames on both paths), minus PAR_IGNORE. None when this Mac does not
    hold the branch. An unknown base keeps the merge-base with
    origin/develop: develop's files then count too, the safe side. The
    job's base_sha and files.actual_head go to develop_base (fix round 2)."""
    br = d.get("branch")
    if not isinstance(br, str) or not br or cache.get("local_only"):
        return None
    key = ("branch", br)
    if key not in cache:
        val = None
        tip = _git_ok(["rev-parse", "--verify", "--quiet", f"refs/heads/{br}^{{commit}}"])
        f = d.get("files") if isinstance(d.get("files"), dict) else {}
        mb = develop_base(tip.strip(), CTX.REPO, br, d.get("base_sha"), f.get("actual_head"))[0] if tip else None
        out = _git_ok(["diff", "--name-only", "--no-renames", "-z", mb, tip.strip()]) if mb else None
        if out is not None:
            val = _dedupe([p for p in out.split("\0") if p])
        cache[key] = val
    return cache[key]


def _gh_read(*args: str, cache: dict | None = None) -> subprocess.CompletedProcess | None:
    """A GitHub read for a holder: PAR_GH_TIMEOUT, and None when gh is
    missing or does not answer in time (a failed read: appendix 1, 7).
    With the command's `cache`: one PAR_GH_BUDGET for all its reads, and no
    read at all once one failed (`gh_down`): no answer, or (fix round m56)
    an answer with a non-zero exit. Every later read is None, the safe
    side: unmerged, and an unknown set."""
    if cache is None:
        try:
            return gh(*args, timeout=PAR_GH_TIMEOUT)
        except (OSError, subprocess.TimeoutExpired):
            return None
    left = PAR_GH_BUDGET - _num(cache.get("gh_spent"))
    if cache.get("gh_down") or left <= 0:
        cache["gh_down"] = True
        return None
    t0 = PAR_CLOCK()
    try:
        res = gh(*args, timeout=min(PAR_GH_TIMEOUT, left))
    except (OSError, subprocess.TimeoutExpired):
        res = None
    cache["gh_spent"] = _num(cache.get("gh_spent")) + max(0.0, PAR_CLOCK() - t0)
    if res is None or res.returncode != 0:
        cache["gh_down"] = True
    return res


def _pr_files(d: dict, cache: dict) -> list[str] | str | None:
    """Appendix 7 source 3: the PR's file list (`gh pr view --json files`,
    once per command). None without a PR; "unknown" on a failed read, and
    on a list of PAR_GH_FILES_CAP or more files: gh lists at most that
    many, so such a list may be cut (Step 3 fix round, item 5)."""
    n = d.get("pr")
    if not n:
        return None
    if cache.get("local_only"):
        return "unknown"
    key = ("pr_files", CTX.REPO_NAME, str(n))   # PR numbers repeat across repos
    if key not in cache:
        res = _gh_read("pr", "view", str(n), "--repo", CTX.GH_REPO, "--json", "files", cache=cache)
        try:
            got = json.loads(res.stdout)["files"] if res is not None and res.returncode == 0 else None
            cache[key] = (_dedupe([f["path"] for f in got if isinstance(f.get("path"), str)])
                          if isinstance(got, list) and len(got) < PAR_GH_FILES_CAP else "unknown")
        except (ValueError, KeyError, TypeError, AttributeError):
            cache[key] = "unknown"
    return cache[key]


def _held_classes(f: dict, phase) -> dict:
    """The stored classes that a cut real set holds. A parked job holds its
    real set with the classes of those files (spec 4.1): `actual_classes`,
    which F commit stores on every commit (Step 4 fix round: also for a set
    of exactly PAR_MAX_PATHS paths, which claim_of reads as cut). An active
    job, and a record from before that key, hold the stored union, which
    also has the classes of the spec's list (the safe side)."""
    ac = f.get("actual_classes")
    if phase in PARKED and isinstance(ac, dict):
        return {"single": ac.get("single"), "wide": ac.get("wide"), "ui": ac.get("ui"),
                "exclusive": f.get("exclusive")}
    return f


@in_job_repo
def claim_of(d: dict, cache: dict | None = None) -> dict | str | None:
    """What a job holds (spec 4.1, appendix 7): a claim dict, None (nothing)
    or "unknown" (rule U).

    - done, waiting, or active in `spec` without a held claim: nothing;
    - active with a held claim (`files.claimed_at`): the listed entries, the
      implied files and the real set so far;
    - otherwise (active past `spec` with no claim, or parked): its real set,
      from `files.actual`, else the local branch, else the PR's files; a
      parked job whose branch here has no commit of its own holds nothing;
      no source is unknown.

    `cache` is per command: {"local_only": True} reads only the documents
    (no git, no GitHub), which `F doctor` uses in mode off."""
    cache = {} if cache is None else cache
    ph = d.get("phase")
    f = d.get("files") if isinstance(d.get("files"), dict) else {}
    if ph not in ACTIVE + PARKED or is_waiting(d):
        return None
    if ph in ACTIVE and f.get("claimed_at"):
        return _claim(_dedupe(_str_list(f.get("predicted")) + _str_list(f.get("implied"))
                              + _str_list(f.get("actual"))), "claim", stored=f, wt=d.get("worktree"))
    if ph == "spec":
        return None
    if isinstance(f.get("actual"), list):
        actual = _dedupe(_str_list(f["actual"]))
        # Fix round 1: F commit cut a real set over PAR_MAX_PATHS (or with
        # a home-like path) and made the claim exclusive; the stored
        # classes cover the paths it cut, so they are read here too (for a
        # parked holder exclusive relates to nothing: spec 4.3).
        cut = f.get("exclusive") is True or len(actual) >= PAR_MAX_PATHS
        return _claim(actual, "actual", stored=_held_classes(f, ph) if cut else None)
    if f.get("exclusive") is True and f.get("actual_head"):
        return _claim([], "actual", stored=_held_classes(f, ph))   # the 14 KB guard dropped the lists
    br = _branch_set(d, cache)
    if br:
        return _claim(br, "branch")
    if br is not None and ph in PARKED and not d.get("pr"):
        return None
    pf = _pr_files(d, cache)
    if isinstance(pf, list):
        return _claim(pf, "pr")
    return "unknown"


@in_job_repo
def unmerged(d: dict, cache: dict | None = None) -> bool:
    """Appendix 1: may this job still merge? The Linear phase, and for a
    parked job with a PR the PR's state on GitHub (`gh pr view --json
    state`, once per command): merged or closed is not unmerged, and a
    failed read is unmerged. {"local_only": True}: the Linear phase only."""
    cache = {} if cache is None else cache
    ph = d.get("phase")
    if ph in DONE:
        return False
    if ph not in PARKED or not d.get("pr") or cache.get("local_only"):
        return True
    key = ("pr_state", CTX.REPO_NAME, str(d["pr"]))   # PR numbers repeat across repos
    if key not in cache:
        res = _gh_read("pr", "view", str(d["pr"]), "--repo", CTX.GH_REPO, "--json", "state", cache=cache)
        try:
            cache[key] = (json.loads(res.stdout).get("state")
                          if res is not None and res.returncode == 0 else None)
        except (ValueError, AttributeError):
            cache[key] = None
    if cache[key] == "CLOSED" and ci_refresh_pending(d):
        return True   # closed by F ci-refresh for a moment (D-d fix 4)
    return cache[key] not in ("MERGED", "CLOSED")


def claim_overlaps(mine: dict, theirs: dict, same_mac: bool) -> list[tuple[str, list[str]]]:
    """Every overlap of spec 4.2 between two claims, strongest kind first:
    a migration class, the same file (or a folder entry over it), another
    single-writer class, a wide class, two UI jobs (on the same Mac only),
    exclusive. Each with the paths of `mine` it concerns."""
    mp, tp = _str_list(mine.get("paths")), _str_list(theirs.get("paths"))
    ms, ts = set(mine.get("single") or []), set(theirs.get("single") or [])
    mw, tw = set(mine.get("wide") or []), set(theirs.get("wide") or [])
    out = [(c, [p for p in mp if _in_class(p, PAR_SINGLE_WRITER[c])]) for c in PAR_MIGRATIONS
           if c in ms & ts]
    same = [a for a in mp if any(covers(a, b) or covers(b, a) for b in tp)]
    if same:
        out.append(("file", same))
    out += [(c, [p for p in mp if _in_class(p, pat)]) for c, pat in PAR_SINGLE_WRITER.items()
            if c not in PAR_MIGRATIONS and c in ms & ts]
    out += [(c, [p for p in mp if _in_class(p, pat)]) for c, pat in PAR_WIDE.items() if c in mw & tw]
    if same_mac and mine.get("ui") is True and theirs.get("ui") is True:
        out.append(("ui", [p for p in mp if _is_ui(p)]))
    if mine.get("exclusive") is True or theirs.get("exclusive") is True:
        out.append(("exclusive", []))
    return out


def _strength(state: str, kind: str) -> str | None:
    """One cell of spec 4.3 at the claim gate."""
    if state in ("running", "queued-here"):
        return "hard"
    if kind in PAR_MIGRATIONS:
        return "hard"                 # queued away or parked: hard at the claim
    if state == "queued-away":
        return "soft"                 # its 6 h are over: is_running covers them
    if state == "parked-commits" and (kind == "file" or kind in PAR_SINGLE_WRITER):
        return "soft"
    return None                       # parked: a wide class, UI or exclusive


def relation(mine: dict, holder: dict, holder_claim, gate: str, t: float | None = None,
             state: str | None = None) -> dict | None:
    """The relation of the checking job's claim `mine` to one holder (spec
    4.3), or None. `gate` is "claim" (F files: the full table) or "admit"
    (a lease acquisition: running holders only). `holder_claim` is
    claim_of(holder): None holds nothing, "unknown" is soft (logged).
    Returns {"job", "strength": hard|soft|unknown, "kind", "paths"} with at
    most 5 paths. A holder id in mine["overlap_ok"] (the owner's) makes a
    hard relation soft. The caller drops a holder that unmerged() says is
    merged or closed. `state` is job_state(holder, t) when the caller has
    it (relations() does: it runs once per holder).

    Rule U ends for a holder homed on another Mac PAR_STALE_HOLDER_H after
    its lease lapsed or its last write (spec 4.1): a queued-away holder
    with an unknown set holds nothing (Step 3 fix round, item 7)."""
    if gate not in ("claim", "admit"):
        raise ValueError(f"gate {gate!r}")
    st = job_state(holder, t) if state is None else state
    if st in ("waiting", "none") or holder_claim is None or (gate == "admit" and st != "running"):
        return None
    hid = holder.get("id")
    if holder_claim == "unknown":
        if st == "queued-away":
            return None
        return {"job": hid, "strength": "unknown", "kind": "unknown", "paths": []}
    rows = [(k, p, _strength(st, k))
            for k, p in claim_overlaps(mine, holder_claim, holder.get("home") in (None, host()))]
    rows = [r for r in rows if r[2]]
    if not rows:
        return None
    kind, paths, strength = next((r for r in rows if r[2] == "hard"), rows[0])
    if strength == "hard" and hid in _str_list(mine.get("overlap_ok")):
        strength = "soft"
    return {"job": hid, "strength": strength, "kind": kind, "paths": paths[:5]}


def relations(mine: dict, jobs: list[dict], gate: str, cache: dict | None = None,
              t: float | None = None) -> list[dict]:
    """relation() against every other job in `jobs`, strongest first: hard,
    then unknown, then soft. A holder that unmerged() says merged or closed
    (its PR on GitHub) holds nothing. claim_of (git, GitHub) runs only for
    a holder that can relate at the gate: not waiting or done, and at
    `admit` running."""
    cache = {} if cache is None else cache
    out = []
    # Jobs of another repo share no files with this one (repo profiles).
    mine_repo = next((job_repo(j) for j in jobs if j.get("id") == mine.get("id")), CTX.REPO_NAME)
    for h in jobs:
        if h.get("id") == mine.get("id") or job_repo(h) != mine_repo:
            continue
        st = job_state(h, t)
        if st in ("waiting", "none") or (gate == "admit" and st != "running"):
            continue
        r = relation(mine, h, claim_of(h, cache), gate, t, state=st)
        if r and not unmerged(h, cache):
            continue
        if r:
            out.append(r)
    order = {"hard": 0, "unknown": 1, "soft": 2}
    return sorted(out, key=lambda r: order[r["strength"]])


# ---------------------------------------------- parallel: the real set --
# Build step 4 (spec 3.3, 4.5): modes shadow and on, `F commit` records what
# the branch really changes, after the commit, best effort.

def real_set(wt: Path, job: dict | None = None) -> tuple[list[str], str]:
    """Spec 3.3: what the job branch in `wt` changes against develop, and
    its head. The base is taken fresh (no fetch), never base_sha: after a
    merge of develop the old base would count all of develop's files. It
    is develop_base: the merge-base with origin/develop, or the newest
    develop commit that the branch merged and this Mac never fetched. A
    base that cannot be known exits: the record is skipped and logged.
    Fix round 2: with the job document, its base_sha (an adopted job made
    from a newer develop) and files.actual_head (the job's last recorded
    head) go to develop_base.
    `--no-renames` counts a rename on both paths; PAR_IGNORE is left out,
    and so are duplicates by lower-cased path."""
    head_sha = git("rev-parse", "HEAD", cwd=wt)
    br = _git_run(["symbolic-ref", "--short", "-q", "HEAD"], wt, errors="replace")
    d = job if isinstance(job, dict) else {}
    f = d.get("files") if isinstance(d.get("files"), dict) else {}
    mb, why = develop_base(head_sha, wt, br.stdout.strip() if br.returncode == 0 else None,
                           d.get("base_sha"), f.get("actual_head"))
    if why or not mb:
        die(f"the real set has no base: {why}")
    res = _git_run(["diff", "--name-only", "--no-renames", "-z", mb, "HEAD"], wt, errors="replace")
    if res.returncode != 0:
        die(f"git diff failed: {res.stderr.strip()[-200:]}")
    return _dedupe([p for p in res.stdout.split("\0") if p]), head_sha


def par_fit(d: dict) -> bool:
    """The 14 KB guard (plan 2.2): when the job document would pass
    PAR_DOC_MAX, its claim becomes exclusive and drops its four lists; the
    rest (spec_sha, claimed_at, the classes) is kept. True when it did."""
    f = d.get("files")
    if not isinstance(f, dict):
        return False
    doc = {k: v for k, v in d.items() if k not in LOCAL_FIELDS}
    if len(json.dumps(doc, default=str).encode()) <= PAR_DOC_MAX:
        return False
    f["exclusive"] = True
    for k in ("predicted", "implied", "actual", "drift"):
        f.pop(k, None)
    return True


def par_record_commit(d: dict, wt: Path) -> dict:
    """After a commit, modes shadow and on (spec 3.3, 4.5): set files.actual,
    actual_head and drift (real files the spec's list does not cover), grow
    the claim (it holds actual), recompute the classes, record late overlaps
    under `overlaps`, save once, then log `drift` and `late` rows.

    - No claim (no `predicted` list, e.g. a job from before shadow): actual
      and actual_head only; no drift, so no drift or late row.
    - A claim that was exclusive before this commit covers everything: no
      drift, and the stored drift stays.
    - A real set over PAR_MAX_PATHS, or with a path that looks like a home
      path (REPO_HOME_PATH; withheld from the shared document), makes the
      claim exclusive. Step 4 fix round (m1): the drift and the late
      overlaps of that commit are recorded first, against the claim as it
      stood before it.
    - A late overlap: a new drift path that another running or queued job
      holds (its file, or a class or the UI flag the claim did not have
      before this commit: the stored classes and UI flag with those of the
      spec's list, Step 4 fix round M2); one row per holder, not repeated
      at the next commit. Its log row carries the head (spec 10.2 counts
      commits).
    - `actual_classes`, the classes of the whole real set, on every commit
      (claim_of reads a set of PAR_MAX_PATHS stored paths as cut).
    Raises (or exits) on a failure: the caller keeps exit 0. Returns what
    mode on prints after the stat (n, outside, late)."""
    paths, head_sha = real_set(wt, d)
    f = dict(d["files"]) if isinstance(d.get("files"), dict) else {}
    kept = [p for p in paths if not REPO_HOME_PATH.search(p)]
    dropped = f.get("exclusive") is True and "predicted" not in f and "spec_sha" in f
    claimed = isinstance(f.get("predicted"), list) or dropped
    was_exclusive = f.get("exclusive") is True
    listed = _dedupe(_str_list(f.get("predicted")) + _str_list(f.get("implied")))
    if len(kept) < len(paths) or len(kept) > PAR_MAX_PATHS:
        f["exclusive"] = True
    lc = par_classes(listed, wt)
    # Second Step 4 review, N1: the claim before this commit is the list
    # plus the real set it recorded last (`before`, so a class that drift
    # gave it once is not a new late overlap again, M2). The stored classes
    # join only when that set is not all there: the 14 KB guard dropped the
    # lists, or the stored real set was cut (exclusive, or PAR_MAX_PATHS
    # paths). The classes stored now are those of the list and the real set
    # as it is now, so a drift file that a later commit removed takes its
    # class out of the claim (no phantom migration class held for good);
    # only a dropped claim keeps the stored ones (claim_of reads them).
    prev_actual = _str_list(f.get("actual"))
    prev_cut = dropped or was_exclusive or len(prev_actual) >= PAR_MAX_PATHS
    pc = par_classes(listed + prev_actual, wt)
    held = {"single": set(_str_list(f.get("single"))) if prev_cut else set(),
            "wide": set(_str_list(f.get("wide"))) if prev_cut else set(),
            "ui": f.get("ui") is True if prev_cut else False}
    before = {"single": [c for c in PAR_SINGLE_WRITER if c in set(pc["single"]) | held["single"]],
              "wide": [c for c in PAR_WIDE if c in set(pc["wide"]) | held["wide"]],
              "ui": pc["ui"] or held["ui"]}
    cls = par_classes(listed + kept, wt)
    # Step 3 fix round (Step 4 minor): what a parked holder of a cut set
    # holds is its real set's own classes (claim_of, _held_classes).
    own = par_classes(kept)
    f["actual_classes"] = {"single": own["single"], "wide": own["wide"], "ui": own["ui"]}
    keep = {"single": held["single"], "wide": held["wide"], "ui": held["ui"]} if dropped else \
        {"single": set(), "wide": set(), "ui": False}
    f.update(actual=kept[:PAR_MAX_PATHS], actual_head=head_sha,
             single=[c for c in PAR_SINGLE_WRITER if c in set(cls["single"]) | keep["single"]],
             wide=[c for c in PAR_WIDE if c in set(cls["wide"]) | keep["wide"]],
             ui=cls["ui"] or keep["ui"])
    new: list[str] = []
    drift: list[str] = []
    if claimed and not was_exclusive:
        old = {p.lower() for p in _str_list(f.get("drift"))}
        drift = [p for p in kept if not any(covers(c, p) for c in listed)]
        new = [p for p in drift if p.lower() not in old]
        f["drift"] = drift[:PAR_MAX_PATHS]
    elif claimed:
        f.setdefault("drift", [])
    late: list[dict] = []
    holders = all_jobs() if new else None
    if new:
        mine = _claim(new, "drift")
        cache: dict = {}
        rows = d.get("overlaps") if isinstance(d.get("overlaps"), list) else []
        for h in holders:
            if h.get("id") == d["id"] or job_state(h) not in ("running", "queued-here", "queued-away"):
                continue
            hc = claim_of(h, cache)
            if not isinstance(hc, dict):
                continue
            ovs = [(k, p) for k, p in claim_overlaps(mine, hc, h.get("home") in (None, host()))
                   if k == "file" or (k == "ui" and not before["ui"])
                   or (k not in ("ui", "exclusive") and k not in before["single"] + before["wide"])]
            if not ovs:
                continue
            kind, ps = ovs[0]
            row = {"job": h["id"], "kind": kind, "paths": ps[:5], "strength": "late", "at": now()}
            if any(isinstance(r, dict) and all(r.get(k) == row[k] for k in ("job", "kind", "paths", "strength"))
                   for r in rows):
                continue
            late.append(row)
        if late:
            d["overlaps"] = (rows + late)[-PAR_OVERLAPS_MAX:]
    # Build step 5, mode shadow: what mode on's migration refusal (spec 4.5,
    # appendix 8) would have said of this commit: a new migration path whose
    # class the spec's list does not hold, beside another unmerged holder of
    # that class that overlap_ok does not release.
    refuse: list[dict] = []
    if new and par_mode()[0] == "shadow":
        refuse = [{k: r[k] for k in ("on", "why", "paths")}
                  for r in migration_conflicts(d, new, holders if holders is not None else [], lc)]
    d["files"] = f
    par_fit(d)
    save(d)
    if new:
        par_log("drift", job=d["id"], paths=new, n=len(drift))
    for r in late:
        par_log("late", job=d["id"], on=r["job"], why=r["kind"], paths=r["paths"], head=head_sha)
        if par_mode()[0] == "shadow":
            par_log("would", job=d["id"], gate="commit", on=r["job"], strength="late", why=r["kind"],
                    paths=r["paths"], head=head_sha)
    for r in refuse:
        par_log("would", job=d["id"], gate="commit", strength="hard", refuse="migration", head=head_sha, **r)
    by = {h["id"]: h for h in holders or []}
    return {"n": len(paths), "outside": len(drift) if claimed and not was_exclusive else None,
            "late": [{**r, "phase": (by.get(r["job"]) or {}).get("phase")} for r in late]}


def migration_conflicts(d: dict, paths: list[str], jobs: list[dict], lc: dict | None = None) -> list[dict]:
    """Spec 4.5 and appendix 8: per migration class, the paths of `paths` in
    that class when the claim's list (predicted plus implied) does not hold
    the class, beside the first other unmerged holder of the class that
    overlap_ok does not release. [{"on", "why", "paths", "holder"}]."""
    if lc is None:
        f = d.get("files") if isinstance(d.get("files"), dict) else {}
        lc = par_classes(_dedupe(_str_list(f.get("predicted")) + _str_list(f.get("implied"))))
    out: list[dict] = []
    cache: dict = {}
    for c in PAR_MIGRATIONS:
        ps = [p for p in paths if _in_class(p, PAR_SINGLE_WRITER[c])]
        if not ps or c in lc["single"]:
            continue
        for h in jobs:
            if h.get("id") == d["id"] or h.get("id") in _str_list(d.get("overlap_ok")):
                continue
            hc = claim_of(h, cache)
            if isinstance(hc, dict) and c in hc["single"] and unmerged(h, cache):
                out.append({"on": h["id"], "why": c, "paths": ps[:5], "holder": h})
                break
    return out


def commit_migration_refusal(d: dict, paths: list[str]) -> list[str]:
    """F commit in mode on (spec 4.5): the refusal lines for an unlisted
    migration beside an unmerged one. Reads the job list only when a
    migration path is present; logs one `refuse-migration` row each."""
    if not any(_in_class(p, PAR_SINGLE_WRITER[c]) for p in paths for c in PAR_MIGRATIONS):
        return []
    bad = []
    for r in migration_conflicts(d, paths, all_jobs()):
        h = r["holder"]
        where = f"#{h['pr']}" if h.get("pr") else (h.get("phase") or "?")
        for p in r["paths"]:
            bad.append(f"{p} adds a migration that the spec's Files did not list, while {h['id']} ({where}) "
                       "holds an unmerged one. Remove it, or write STATUS: BLOCKED. After that job is merged: "
                       "merge origin/develop and set down_revision to its head.")
        par_log("refuse-migration", job=d["id"], on=h["id"], why=r["why"], paths=r["paths"])
    return bad


def par_after_commit(d: dict, wt: Path) -> None:
    """The one call both successful exits of `F commit` make (a commit, and
    `already committed` after a re-spec). Mode off: nothing. Otherwise
    par_record_commit, best effort: a failure prints one warning to stderr,
    logs `record-error` and leaves the exit code 0; the next `F commit`
    computes the set fresh from git.

    Fix round 1: what the record prints to stderr is held back while it
    runs. On a failure the inner die() text (`run the command again`,
    `refusing ...`) is not printed, since the commit is made and a second
    F commit would answer `nothing to commit` (spec 3.3); it goes,
    scrubbed, into the record-error row as `text`. On success it is
    printed as before."""
    if par_mode()[0] == "off":
        return
    import contextlib
    import io
    buf = io.StringIO()
    try:
        with contextlib.redirect_stderr(buf):
            got = par_record_commit(d, wt)
    except (SystemExit, Exception) as e:
        why = (f"exit {e.code}" if isinstance(e, SystemExit)
               else _par_scrub(f"{type(e).__name__}: {e}")[:200])
        print(f"factory: the real file set was not recorded ({why}); the next F commit records it",
              file=sys.stderr)
        par_log("record-error", job=d.get("id"), why=why,
                text=_par_scrub(" ".join(buf.getvalue().split()))[-200:])
        _commit_sample(d)
        return
    if buf.getvalue():
        sys.stderr.write(buf.getvalue())
    if par_mode()[0] == "on" and isinstance(got, dict):
        # Spec 4.5: two lines after the stat, for the reader of the log.
        out = f"FILES: {got['n']} changed"
        if got.get("outside") is not None:
            out += f", {got['outside']} outside the spec's Files"
        print(out)
        for r in got.get("late") or []:
            print(f"OVERLAP: {r['job']} ({r.get('phase') or '?'}) also holds {', '.join(r['paths']) or r['kind']}")
    _commit_sample(d)


def _commit_sample(d: dict) -> None:
    """Build step 5, mode shadow: one `slot` sample per commit. Its stderr
    is dropped and it never raises: F commit's output is unchanged."""
    if par_mode()[0] != "shadow":
        return
    import contextlib
    import io
    try:
        with contextlib.redirect_stderr(io.StringIO()):
            par_sample("commit", job=d.get("id"))
    except (SystemExit, Exception):
        pass


# --------------------------------------- parallel: advice and shadow wiring --
# Build step 5 (plan step 5; spec 5.1-5.3, 5.7, 8.2, 9.2; appendix 2, 3).
# Everything here is advice or a log row: it gates nothing. Mode off reads
# only this Mac's caches and writes nothing.

def usage_session_id() -> str:
    """Keep a nested Codex thread from using its parent Claude session's quota sample."""
    if any(k in os.environ for k in CODEX_ENV):
        return session_id() or ""
    return os.environ.get("CLAUDE_CODE_SESSION_ID") or ""


def par_usage(sid: str | None = None) -> dict:
    """The second job's usage rule (spec 5.3, D9, Q5), from this session's
    own status-line reading, read here and not through budget_state():
    {"fresh", "five_hour", "seven_day", "ok", "why", "wake_at", "limits"}.
    The limit per window is the lower of PAR_LIMITS_EXTRA and the first-job
    limit in force (FACTORY_BUDGET_LIMITS never loosens it, Q5). A window
    counts when the reading has its percentage and a reset in the future.
    No reading, an old one (over USAGE_MAX_AGE), an unreadable one, or one
    with no window (or, with PAR_USAGE_BOTH, a missing window) is no."""
    t = now()
    sid = usage_session_id() if sid is None else sid
    caps, extra = budget_limits()
    limits = {w: min(PAR_LIMITS_EXTRA[w], caps.get(w, PAR_LIMITS_EXTRA[w])) for w in PAR_LIMITS_EXTRA}
    # budget_limits' own `limits` (the first-job caps) never replaces the
    # second-job limits; its limits_source and limits_error are kept.
    out = {**{k: v for k, v in extra.items() if k != "limits"}, "fresh": False, "five_hour": None,
           "seven_day": None, "ok": False, "why": "", "wake_at": None, "limits": limits}

    def no(why: str) -> dict:
        out["why"] = why
        return out
    f = FACTORY / USAGE_DIR / f"{sid}.json" if re.fullmatch(r"[A-Za-z0-9_-]+", sid) else None
    if f is None or not f.is_file():
        return no("no usage reading from this session. For a second job, use a Claude Code CLI session "
                  "with its own fresh reading or wait for the running job to finish")
    try:
        data = json.loads(f.read_text())
        seen = int(data.get("seen_at") or 0)
        rl = data.get("rate_limits") or {}
        wins = {}
        for w in PAR_LIMITS_EXTRA:
            x = rl.get(w) or {}
            pct = x.get("used_percentage")
            wins[w] = (None if pct is None else float(pct), int(x.get("resets_at") or 0))
    except (ValueError, OSError, AttributeError, TypeError):
        return no("the usage reading is unreadable")
    out["fresh"] = t - seen <= USAGE_MAX_AGE
    present = {w: v for w, v in wins.items() if v[0] is not None and v[1] > t}
    for w, (pct, _) in present.items():
        out[w] = pct
    if not out["fresh"]:
        return no(f"the usage reading is {t - seen} s old (over {USAGE_MAX_AGE} s)")
    # Fix round 1: a window over its limit with no resets_at is over too;
    # with no time to wake at, F slot asks again after PAR_RETRY_S.
    unreset = [(w, pct) for w, (pct, reset) in wins.items() if pct is not None and not reset
               and pct >= limits[w]]
    if unreset:
        later = [reset for w, (pct, reset) in present.items() if pct >= limits[w]]
        out["wake_at"] = max([t + PAR_RETRY_S] + later)
        return no("; ".join(f"{w} {pct:.0f}% >= {limits[w]}% (second job; no resets_at)" for w, pct in unreset))
    if not present:
        return no("the usage reading has no window with a future reset")
    if PAR_USAGE_BOTH and len(present) < len(PAR_LIMITS_EXTRA):
        return no("the usage reading lacks " + ", ".join(w for w in PAR_LIMITS_EXTRA if w not in present))
    over = [(w, pct, reset) for w, (pct, reset) in present.items() if pct >= limits[w]]
    if over:
        out["wake_at"] = max(r for _, _, r in over)
        return no("; ".join(f"{w} {pct:.0f}% >= {limits[w]}% (second job)" for w, pct, _ in over))
    out["ok"], out["why"] = True, "under the second-job limits"
    return out


def par_mem() -> dict:
    """Free memory and swap for the slot sample (design review D-c: S5
    failed on RAM): `memory_pressure -Q` and `sysctl vm.swapusage`, each
    with PAR_MEM_TIMEOUT; a value that cannot be read is None."""
    out = {"free_pct": None, "swap_used_mb": None, "swap_total_mb": None}
    for argv, pat, keys in ((["memory_pressure", "-Q"], r"free percentage:\s*(\d+)%", ("free_pct",)),
                            (["sysctl", "-n", "vm.swapusage"], r"total = ([\d.]+)M\s+used = ([\d.]+)M",
                             ("swap_total_mb", "swap_used_mb"))):
        try:
            res = subprocess.run(argv, capture_output=True, text=True, errors="replace",
                                 timeout=PAR_MEM_TIMEOUT)
        except (OSError, subprocess.TimeoutExpired):
            continue
        m = re.search(pat, res.stdout or "") if res.returncode == 0 else None
        if m:
            for k, v in zip(keys, m.groups()):
                out[k] = round(float(v))
    return out


def _here(d: dict) -> bool:
    return d.get("home") in (None, host())


def running_here(jobs: list[dict], t: float | None = None) -> list[dict]:
    """The jobs homed on this Mac that a session drives now (is_running)."""
    return [d for d in jobs if _here(d) and is_running(d, t)]


def running_all(jobs: list[dict], t: float | None = None) -> list[dict]:
    """The jobs that run now on any Mac (is_running: a job homed elsewhere
    counts while its lease is live or lapsed for under PAR_STALE_HOLDER_H)."""
    return [d for d in jobs if is_running(d, t)]


def admit(d: dict | None, jobs: list[dict], new: bool, slots: int, sid: str | None = None,
          t: float | None = None, cache: dict | None = None, steps: int = 3) -> tuple[bool, str]:
    """Spec 5.1 steps 1 to 3 (with 5.2, 5.3, Q6 and Q7): may a session drive
    `d` (None: a new job) now? (ok, why). Pure but for the disk, the usage
    reading and claim_of's reads; it writes nothing. In build step 5 it
    gives advice and log rows only. `steps` 2 leaves out the overlap step
    (F slot's `resume`)."""
    t = time.time() if t is None else t
    cache = {} if cache is None else cache
    me = d.get("id") if d else None
    others = [j for j in jobs if j.get("id") != me]
    here = running_here(others, t)
    cap = max(slots, 1)
    if len(here) >= cap:
        return False, (f"slot: {len(here)} job(s) run on this Mac ({', '.join(j['id'] for j in here)}); "
                       f"the cap is {cap}")
    gb = free_gb()
    if new:
        if slots <= 0:
            return False, "slot: this Mac starts no new job (--slots 0)"
        if gb is None or gb < PAR_MIN_FREE_GB[1]:
            return False, f"disk: {gb} GB free; a new job needs {PAR_MIN_FREE_GB[1]} GB"
    if here:
        total = len(running_all(others, t)) + 1
        # An explicit larger capacity on this Mac includes jobs on the other
        # Mac. The default and shadow measurements keep their original cap.
        global_cap = max(PAR_GLOBAL_MAX, slots)
        if total > global_cap:
            return False, f"global: {total} jobs would run on all Macs; the cap is {global_cap}"
        for j in others + ([d] if d else []):
            if j.get("phase") in ACTIVE and claim_of(j, cache) == "unknown":
                return False, f"rule U: {j['id']} has an unknown file set"
        if gb is None or gb < PAR_MIN_FREE_GB[2]:
            which = "a second" if len(here) == 1 else "an additional"
            return False, f"disk: {gb} GB free; {which} job needs {PAR_MIN_FREE_GB[2]} GB"
        u = par_usage(sid)
        if not u["ok"]:
            return False, f"usage: {u['why']}"
        if new:
            waiting = [j for j in others if is_waiting(j) and _here(j)]
            # Keep the two-slot backlog bound and allow one more parked
            # spec per extra slot. Waiting jobs still retain their blockers.
            wait_cap = PAR_MAX_WAITING + max(0, slots - PAR_SLOTS_DEFAULT)
            if len(waiting) >= wait_cap:
                return False, f"waiting: {len(waiting)} jobs wait on this Mac; the cap is {wait_cap}"
    if new:
        # Q7: the dispatcher drives a queued job homed here before anything new.
        for q in others:
            if (q.get("phase") in ACTIVE and _here(q) and not is_running(q, t) and not q.get("hold")
                    and not loop_skip(q) and not codex_writers_problem(q)  # F active skips these
                    and admit(q, jobs, False, slots, sid, t, cache)[0]):
                return False, f"drive {q['id']} first: /swe-factory resume {q['id']}"
    if d is not None and steps >= 3:
        c = claim_of(d, cache)
        if isinstance(c, dict):
            mine = {**c, "id": me, "overlap_ok": d.get("overlap_ok")}
            hard = [r for r in relations(mine, jobs, "admit", cache, t) if r["strength"] == "hard"]
            if hard:
                r = hard[0]
                return False, f"overlap: {r['kind']} with {r['job']} ({', '.join(r['paths']) or r['kind']})"
    return True, "room"


def _spec_list(d: dict) -> dict | None:
    """A job's spec list for the invariant check (spec 9.2): predicted and
    implied with their classes, the UI flag and exclusive; drift left out.
    None when the job has no spec list."""
    f = d.get("files") if isinstance(d.get("files"), dict) else {}
    if not isinstance(f.get("predicted"), list) and f.get("exclusive") is not True:
        return None
    paths = _dedupe(_str_list(f.get("predicted")) + _str_list(f.get("implied")))
    c = par_classes(paths, d.get("worktree"))
    return {"paths": paths, "single": c["single"], "wide": c["wide"], "ui": c["ui"],
            "exclusive": f.get("exclusive") is True}


def invariant(jobs: list[dict], t: float | None = None) -> list[dict]:
    """Spec 9.2: every two jobs that run now whose spec lists overlap
    (claim_overlaps), unless the owner released the pair (overlap_ok on
    either job). [{"jobs": [a, b], "why", "paths"}]; no state."""
    run = sorted(running_all(jobs, t), key=lambda d: d["id"])
    out = []
    for i, a in enumerate(run):
        for b in run[i + 1:]:
            ca, cb = _spec_list(a), _spec_list(b)
            if ca is None or cb is None:
                continue
            if a["id"] in _str_list(b.get("overlap_ok")) or b["id"] in _str_list(a.get("overlap_ok")):
                continue
            ovs = claim_overlaps(ca, cb, a.get("home") == b.get("home"))
            if ovs:
                out.append({"jobs": [a["id"], b["id"]], "why": ovs[0][0], "paths": ovs[0][1][:5]})
    return out


def _off_wake(jobs: list[dict]) -> list[str]:
    """Mode off (spec 8.2 step 1, goal 3 row g): the oldest waiting job
    homed here and not on hold, when no active job is homed here."""
    # GOO-899: a job whose repo folder is not on this Mac is never driven
    # here (folder_skip), so it holds back no wake.
    if any(d.get("phase") in ACTIVE and _here(d) and not folder_skip(d) for d in jobs):
        return []
    w = sorted((d for d in jobs if is_waiting(d) and _here(d) and not d.get("hold")
                and autonomous_ok(job_repo(d))  # GOO-879: the loop never wakes them
                and not folder_skip(d) and not codex_writers_problem(d)),
               key=lambda d: (_num(d.get("waiting_since")), d["id"]))
    return [w[0]["id"]] if w else []


def _folder_skips(jobs: list[dict]) -> list[dict]:
    """Explain missing local folders and jobs this session cannot wake."""
    out = []
    for d in jobs:
        if ((is_waiting(d) or d.get("phase") in ACTIVE) and _here(d) and not d.get("hold")
                and autonomous_ok(job_repo(d))):
            why = folder_skip(d)
            if not why and is_waiting(d):
                why = codex_writers_problem(d)
            if why:
                out.append({"id": d["id"], "why": why})
    return out


def slot_answer(jobs: list[dict], slots: int, sid: str | None = None, t: float | None = None) -> dict:
    """Spec 8.2 steps 4 to 7 for `slots` slots: the wake list, `new`,
    `resume`, the invariant. No lock, no lease, no write."""
    t = time.time() if t is None else t
    cache: dict = {}
    here = running_here(jobs, t)
    waiting = sorted((d for d in jobs if is_waiting(d) and _here(d)),
                     key=lambda d: (_num(d.get("waiting_since")), d["id"]))
    wake = []
    for w in waiting:
        if w.get("hold") or not autonomous_ok(job_repo(w)):  # GOO-879: never woken by the loop
            continue
        if folder_skip(w) or codex_writers_problem(w):  # F wake would refuse this session
            continue
        mine = _spec_list(w)
        if mine is not None:
            mine = {**mine, "id": w["id"], "overlap_ok": w.get("overlap_ok")}
            if any(r["strength"] == "hard" for r in relations(mine, jobs, "claim", cache, t)):
                continue
        if admit(w, jobs, False, slots, sid, t, cache, steps=2)[0]:
            wake.append(w["id"])
    new, why = admit(None, jobs, True, slots, sid, t, cache)
    resume, why_r = admit(None, jobs, False, slots, sid, t, cache, steps=2)
    inv = invariant(jobs, t)
    if inv and here and new:
        new, why = False, f"invariant: {inv[0]['jobs'][0]} and {inv[0]['jobs'][1]} overlap ({inv[0]['why']})"
    u = par_usage(sid)
    go = bool(wake) or new or resume
    reason = "" if new else why
    retry = PAR_RETRY_S
    if not go and why.startswith("usage:") and u.get("wake_at"):
        retry = int(min(3600, max(60, u["wake_at"] - t)))
    warnings = [u["limits_error"]] if u.get("limits_error") else []
    return {"go": go, "new": new, "resume": resume, "why": reason or ("" if resume else why_r),
            "running": [d["id"] for d in here],
            "waiting": [{"id": d["id"], "on": [w.get("job") for w in d.get("waits_on") or []
                                               if isinstance(w, dict)], "since": d.get("waiting_since")}
                        for d in waiting],
            "wake": wake, "skipped": _folder_skips(jobs), "free_gb": free_gb(),
            "usage": {k: u.get(k) for k in ("fresh", "five_hour", "seven_day", "ok", "why", "limits")},
            "warnings": warnings, "retry_s": retry if not go else None,
            "wake_at": u.get("wake_at") if not go else None, "_invariant": inv, "_usage": u}


def par_sample(where: str, job: str | None = None, jobs: list[dict] | None = None,
               answer: dict | None = None, k: int = 1) -> None:
    """One `slot` row (plan 2.5, the log contract): `second`, `free_gb`,
    `usage`, `running`, plus memory (D-c) and the budget knob (cross-cutting
    8). Shadow measures as if the mode were on with PAR_SLOTS_DEFAULT slots.
    Never raises."""
    try:
        mode, slots, _ = par_mode()
        if mode == "off":
            return
        if answer is None:
            capacity = slots if mode == "on" else PAR_SLOTS_DEFAULT
            answer = slot_answer(jobs if jobs is not None else all_jobs(), capacity)
        u = answer["_usage"]
        usage = {"fresh": u["fresh"], "five_hour": u["five_hour"], "seven_day": u["seven_day"],
                 "ok": u["ok"], "limits": u["limits"], **({"limits_source": u["limits_source"]}
                                                         if u.get("limits_source") else {})}
        par_log("slot", job=job, where=where, slot=k,
                second=len(answer["running"]) == 1 and (answer["new"] or answer["resume"]),
                free_gb=answer["free_gb"], usage=usage, running=answer["running"], mem=par_mem(),
                would={x: answer[x] for x in ("go", "new", "resume", "why", "wake")})
    except Exception:
        pass


def _slot_shadow_measure(k: int) -> None:
    """F slot's measurement in shadow: one all_jobs(), the would-be answer
    for PAR_SLOTS_DEFAULT slots, an `invariant` row per overlapping pair and a
    `slot` row. Any failure (Linear down, a helper bug) is one `error` row,
    and its stderr is dropped: it never changes the output or the exit."""
    import contextlib
    import io
    try:
        with contextlib.redirect_stderr(io.StringIO()):
            ans = slot_answer(all_jobs(), PAR_SLOTS_DEFAULT)
            for v in ans["_invariant"]:
                par_log("invariant", job=v["jobs"][0], on=v["jobs"][1], why=v["why"], paths=v["paths"])
            par_sample("slot", answer=ans, k=k)
    except (Exception, SystemExit) as e:
        par_log("error", where="slot", why=f"{type(e).__name__}: {e}"[:200])


SLOT_USAGE = "usage: slot [--slot K] [--with-pending]"


def _slot_k(argv: list[str], usage: str) -> int:
    """K of `--slot K` (1 to 9); 1 without the flag; exit 2 otherwise."""
    if not argv:
        return 1
    if len(argv) != 2 or argv[0] != "--slot" or not re.fullmatch(r"[1-9]", argv[1]):
        die(usage)
    return int(argv[1])


def cmd_slot(argv: list[str]) -> None:
    """`F slot [--slot K]` (spec 8.2): may this session wake, start or
    resume a job now? Read-only advice: no lease, no lock in any mode.
    Mode off: this Mac's caches only, no Linear call, no log row. Shadow:
    the answer of mode off, and the would-be answer of mode on (with
    PAR_SLOTS_DEFAULT slots) logged as a `slot` row, with an `invariant` row
    per overlapping pair. On: steps 3 to 7. Exit 0 go, 1 no-go, 2 usage."""
    with_pending = argv[-1:] == ["--with-pending"]
    k = _slot_k(argv[:-1] if with_pending else argv, SLOT_USAGE)
    mode, slots, _ = par_mode()
    if mode in ("off", "shadow"):
        if k >= 2:
            out = {"mode": mode, "go": False, "why": "parallel is off", "retry_s": PAR_RETRY_S}
        else:
            out = {"mode": mode, "go": True, "new": True, "resume": True}
        # The printed answer comes from this Mac's caches in both modes, so
        # shadow exits as off does (fix round 1: a Linear failure in the
        # measurement is logged, never an exit).
        cached = cached_jobs() if k == 1 else []
        wake = _off_wake(cached) if k == 1 else []
        if wake:
            out["wake"] = wake
        skipped = _folder_skips(cached)
        if skipped:
            out["skipped"] = skipped
        if mode == "shadow":
            _slot_shadow_measure(k)
        print(json.dumps(out))
        if not out["go"]:
            sys.exit(1)
        return
    if k > max(slots, 1):
        print(json.dumps({"mode": mode, "slots": slots, "go": False, "why": "no such slot",
                          "retry_s": PAR_RETRY_S}))
        sys.exit(1)
    jobs = all_jobs()
    ans = slot_answer(jobs, slots)
    wakeable = set(ans["wake"])
    for d in jobs:
        if d["id"] in wakeable:
            timing_event("eligible", d, admitted_from=d.get("lease_generation", 0))
    for v in ans["_invariant"]:
        par_log("invariant", job=v["jobs"][0], on=v["jobs"][1], why=v["why"], paths=v["paths"])
    par_sample("slot", answer=ans, k=k)
    out = {"mode": mode, "slots": slots, **{x: ans[x] for x in (
        "go", "new", "resume", "why", "running", "waiting", "wake", "free_gb", "usage", "warnings",
        "retry_s", "wake_at")}, **({"skipped": ans["skipped"]} if ans["skipped"] else {})}
    # A3 immediately follows only on this path. A wake can change the
    # inventory, and the off/shadow answer comes from an offline cache.
    if with_pending and ans["go"] and not ans["wake"]:
        out["pending"] = chat_pending_rows(jobs)
    print(json.dumps(out))
    if not out["go"]:
        sys.exit(1)


def _prev_job(d: dict, jobs: list[dict]) -> dict | None:
    """The job that ran just before on this Mac (plan step 5): the newest
    other job homed here, by updated_at, that has a files object."""
    c = [j for j in jobs if j.get("id") != d["id"] and _here(j) and isinstance(j.get("files"), dict)
         and j["files"]]
    return max(c, key=lambda j: (_num(j.get("updated_at")), j["id"])) if c else None


def files_claim_shadow(job: str, res: dict) -> dict:
    """F files step 7 in mode shadow (plan step 5): under parallel.lock,
    reload the job (its lease must still be this session's), one all_jobs(),
    the relations of 4.3; write the claim with claimed_at whatever they
    say, and log `claim`, a `would` row per hard relation and per soft
    `file` relation, and one against the job that ran just before as if it
    still ran. Returns the relations and the as-if relation.

    Fix round 1 (review par5-1; owner point): a spec with a problem (no
    `## Files` section among them) or a git error is not claimed: nothing
    is written, so claim_of keeps reading the job by its real set (rule U
    when it has none), as mode on, which parks such a spec, would. The
    relations and the as-if relation are measurement only: a failure in
    them is one `error` row, never an exit.

    Fix round 2 (review par5-2, minor 5): mode off never exits in F files,
    so shadow must not exit 5 on a busy parallel.lock either. The lock is
    tried for PAR_LOCK_WAIT; when it stays busy the claim is skipped (exit
    0): the lease is saved as by any helper call, and the rows are the
    lock's `lock-busy` (where files-shadow) and a `claim` row with
    lock_busy."""
    claim = not res["problems"] and not res.get("check_error")
    took = _PAR_LOCK.acquire(where="files-shadow")
    if took is False:
        d = load(job)
        take_lease(d)
        save(d)            # the lease, as by any helper call
        par_log("claim", job=job, problems=len(res["problems"]), n=len(res["predicted"]), as_if=None,
                written=False, lock_busy=True)
        return {"claimed_at": None, "relations": [], "as_if": None, "lock_busy": True}
    try:
        jobs, rels, prev, asif, claimed_at = _files_claim_locked(job, res, claim)
    finally:
        _PAR_LOCK.release(took)
    par_log("claim", job=job, problems=len(res["problems"]), n=len(res["predicted"]),
            as_if=prev["id"] if prev else None, written=claim)
    for r in rels:
        if r["strength"] == "hard" or (r["strength"] == "soft" and r["kind"] == "file"):
            par_log("would", job=job, gate="files", on=r["job"], strength=r["strength"], why=r["kind"],
                    paths=r["paths"])
    if asif:
        par_log("would", job=job, gate="files", on=asif["job"], strength=asif["strength"], why=asif["kind"],
                paths=asif["paths"], as_if=True)
    par_sample("files", job=job, jobs=jobs)
    return {"claimed_at": claimed_at, "relations": rels, "as_if": asif}


def _files_claim_locked(job: str, res: dict, claim: bool) -> tuple:
    """files_claim_shadow under parallel.lock: reload the job, take its
    lease, one all_jobs(), the relations and the as-if relation, and the
    claim when `claim`. (jobs, relations, prev, as-if, claimed_at)."""
    d = load(job)
    take_lease(d)
    jobs = all_jobs(store=True)
    cache: dict = {}
    listed = _dedupe(res["predicted"] + res["implied"])
    mine = {**_claim(listed, "claim", wt=d.get("worktree")), "exclusive": res["exclusive"] is True, "id": job,
            "overlap_ok": d.get("overlap_ok")}
    rels, prev, asif = [], None, None
    try:
        rels = relations(mine, jobs, "claim", cache)
        prev = _prev_job(d, jobs)
        if prev is not None:
            pf = prev["files"]
            held = _claim(_dedupe(_str_list(pf.get("predicted")) + _str_list(pf.get("implied"))
                                  + _str_list(pf.get("actual"))), "claim", stored=pf, wt=prev.get("worktree"))
            asif = relation(mine, prev, held, "claim", state="running")
    except Exception as e:
        par_log("error", job=job, where="files", why=f"{type(e).__name__}: {e}"[:200])
    claimed_at = None
    if claim:
        old = d.get("files") if isinstance(d.get("files"), dict) else {}
        f = {k: old[k] for k in ("actual", "actual_head", "drift", "actual_classes") if k in old}
        claimed_at = now()
        f.update(spec_sha=res["spec_sha"], predicted=res["predicted"], implied=res["implied"],
                 single=mine["single"], wide=mine["wide"], ui=mine["ui"], exclusive=mine["exclusive"],
                 claimed_at=claimed_at)
        d["files"] = f
        par_fit(d)
        store_claim(d, shadow=True)   # GOO-883: before Linear, best effort
    save(d)                # the lease, taken as by any helper call
    return jobs, rels, prev, asif, claimed_at


LIST_ITEM = re.compile(r"(?m)^\s*(?:\d+[.)]|[-*+])\s+")


def no_decisions(body: str) -> bool:
    """`None`, `None.` or `N/A`, optionally followed by a remark (`None. Every
    choice follows an existing pattern.`), with no list item and no question.
    `None of the options...` is a question, not an empty section."""
    text = re.sub(r"[*_`]", "", body).strip()
    if LIST_ITEM.search(text) or "?" in text:
        return False
    return bool(re.match(r"(?i)(?:none|n/?a)(?:\s*$|\s*[.!,;:(\u2013\u2014-])", text))


# A policy rule id (policy.md), not an AWS S3 bucket or a P2 severity label.
RULE_ID = re.compile(r"(?<![\w/.-])(?<!AWS )(?<!Amazon )([PS][1-7])(?![\w/-]|\.\w|://)"
                     r"(?!\s*(?:buckets?|objects?|storage|api|client|urls?|uris?|paths?|keys?|"
                     r"prefix(?:es)?|presign\w*|endpoints?)\b)", re.I)


# Two rule ids joined into a range or a pair: S1-S3, S1–S3, S1/S2, P2 to P4.
RULE_JOIN = re.compile(r"(?i)(?<![\w/.-])([PS])([1-7])\s*(/|-|\u2013|\u2014|\bto\b)\s*([PS])([1-7])(?![\w-])(?!/(?![PS][1-7]))")


def expand_rule_joins(text: str) -> str:
    """Rewrite joined ids as a plain list RULE_ID reads: `S1-S3` becomes
    `S1, S2, S3`, `S1/P4` becomes `S1, P4`. Applied until nothing is joined,
    so `S1/S2/S3` is read whole."""
    def one(m: re.Match) -> str:
        a, i, sep, b, j = m.group(1).upper(), int(m.group(2)), m.group(3), m.group(4).upper(), int(m.group(5))
        if a == b and sep != "/" and i < j:
            return ", ".join(f"{a}{k}" for k in range(i, j + 1))
        return f"{a}{i}, {b}{j}"
    for _ in range(8):
        new = RULE_JOIN.sub(one, text)
        if new == text:
            break
        text = new
    return text


def cited_rules(text: str) -> list[str]:
    return sorted({m.group(1).upper() for m in RULE_ID.finditer(expand_rule_joins(text))
                   if m.group(1).upper() in {f"P{i}" for i in range(1, 8)} | {"S1", "S2", "S3"}})


def decision_kind(rules: list[str]) -> str:
    """SENSITIVE when a spec-stage question cites S1-S3: the human does that
    work, and the loop never resumes it. Otherwise POLICY."""
    return "SENSITIVE" if any(r.startswith("S") for r in rules) else "POLICY"


def decision_head(lines: list[str]) -> str | None:
    """The `HEAD: <40-hex sha>` line the approver writes in decision.md's
    first six lines: the head its decision covers."""
    for line in lines[:6]:
        m = re.fullmatch(r"HEAD:\s*([0-9a-fA-F]{40})", line.strip())
        if m:
            return m.group(1).lower()
    return None


def archive_decision(folder: Path, k: int) -> Path | None:
    """Move decision.md aside as decision-<k>.md (the next free k), so a later
    round never inherits an older verdict."""
    old = folder / "decision.md"
    if not old.exists():
        return
    while (folder / f"decision-{k}.md").exists():
        k += 1
    return old.replace(folder / f"decision-{k}.md")


def ui_changed(files: list[str]) -> list[str]:
    """Rendered frontend source among the changed files (none for a repo
    whose profile has no `ui_path`: it gets no UI or UX lens)."""
    if CTX.UI_PATH is None:
        return []
    return [f for f in files if CTX.UI_PATH.search(f) and not UI_EXCLUDE.search(f)]


def lens_problems(lenses: list[str], files: list[str], rnd: str,
                  need_verify: bool = False, need_xmodel: bool = False) -> list[str]:
    """Lenses every round must run: code and security always, UI and UX when
    the change touches rendered frontend source (the rule `lenses` uses), and
    verify when need_verify (verify_needed). Authorized repairs need xmodel."""
    need = (ALWAYS_LENSES + (UI_LENSES if ui_changed(files) else [])
            + ([VERIFY_LENS] if need_verify else []))
    missing = [x for x in need if x not in lenses]
    problems = [f"round {rnd} lacks the required lens(es) {', '.join(missing)}"] if missing else []
    if need_xmodel and "xmodel" not in lenses:
        problems.append("authorized repair needs a fresh cross-model review")
    return problems


def changed_files(d: dict, *, include_rename_sources: bool = False) -> list[str]:
    # -z always (GOO-868): without it git C-quotes a non-ASCII name
    # ("frontend/app/\303\251.tsx"), which then misses UI_PATH.
    opts = ["--no-renames", "-z"] if include_rename_sources else ["-z"]
    out = git("diff", "--name-only", *opts, f"{d['base_sha']}...{d['branch']}", cwd=job_worktree(d))
    return [f for f in out.split("\0") if f]


def xmodel_available(job: dict) -> str | None:
    """Select the other reviewer family, including after a different host resumes the job."""
    reviewer = "claude" if job.get("builder_runtime") == "codex" else "codex"
    if XMODEL_OFF.exists() or shutil.which(reviewer) is None:
        return None
    return reviewer


def codex_failure(text: str) -> str:
    """The line that explains a failed codex run, not its warning noise."""
    lines = [l.strip() for l in text.splitlines() if l.strip()]
    for line in reversed(lines):
        if line.startswith("ERROR:"):
            m = re.search(r'"message":"([^"]+)"', line)
            return m.group(1) if m else line
    return " | ".join(lines[-2:])


def lens_report(d: dict) -> dict:
    files = changed_files(d)
    ui = ui_changed(files)
    xm = xmodel_available(d)
    lenses = ALWAYS_LENSES + (["xmodel"] if xm else []) + (UI_LENSES if ui else [])
    need = verify_needed(d, files)
    if need:
        lenses.append(VERIFY_LENS)
    pin = d.get("verify_pin") or {}
    return {"lenses": lenses, "ui_files": ui, "changed": len(files), "xmodel": xm,
            "verify": {"mode": verify_mode()[0], "kind": pin.get("kind"),
                       "reproducible": pin.get("reproducible"),
                       "proof": pin.get("proof"), "need": need}}


def cmd_lenses(job: str) -> None:
    print(json.dumps(lens_report(load(job))))


def job_worktree(d: dict) -> Path:
    """The job's worktree folder on this Mac. A missing one is a refusal
    (exit 1), never a traceback: git must not run in a folder that is gone."""
    wt = d.get("worktree")
    if not wt or not Path(wt).is_dir():
        die(f"job {d['id']}: worktree missing on this Mac: F reopen / F adopt "
            f"(home {d.get('home') or '?'})", 1)
    return Path(wt)


def head(d: dict) -> str:
    return git("rev-parse", d["branch"], cwd=job_worktree(d))


def cmd_diffbase(job: str, option: str = "") -> None:
    """Print the commit the job's change starts from: the merge-base of a
    freshly fetched origin/develop and the job head. After develop is merged
    into the PR branch, the original base_sha would show develop's commits as
    part of the change. Records it as base_sha when it moved, so `lenses`,
    `verdicts` (the reviews' BASE line), xreview and the push gate agree.
    Exit 5: the fetch failed; run again later."""
    d = load(job)
    if option == "--with-head":
        check_saved_answers(d)
    wt = job_worktree(d)
    git("fetch", "-q", "origin", d["base"].split("/", 1)[-1], cwd=wt, net=True)
    # Resolve both refs once for the combined response. Never store the
    # pinned object name in place of the branch shared with other commands.
    base = git("rev-parse", "--verify", d["base"], cwd=wt) if option else d["base"]
    tip = head(d) if option else d["branch"]
    mb = git("merge-base", base, tip, cwd=wt)
    if option:
        result = {"base_sha": mb, "head": tip}
        if option == "--review":
            result.update(lens_report(dict(d, branch=tip, base_sha=mb)))

        def check_refs():
            if head(d) != tip or git("rev-parse", "--verify", d["base"], cwd=wt) != base:
                die("review head or base moved during diffbase; run again", 5)

        check_refs()
    if mb != d.get("base_sha"):
        if d.get("phase") in ACTIVE:
            take_lease(d)
        d["base_sha"] = mb
        save(d)
        if option:
            check_refs()
    print(json.dumps(result) if option else mb)


# --------------------------------------------- parallel: `F stats` block --
# Spec 10.2 (shadow) and 10.3 (two slots): the metrics that the log and the
# job documents hold. Not measured here (no log row or document field holds
# them): related-tests timeouts, the verifier's numbers alone against
# beside, throughput, hours paused for the budget, passes idled by waits,
# duplicate picks, and exit 5 split by beside and alone (most lock-busy
# rows carry no job; hygiene.lock_busy counts them all).
PAR_NOT_MEASURED = ("related-tests timeouts", "verifier numbers alone against beside", "throughput",
                    "hours paused for the budget", "passes idled by waits", "duplicate picks",
                    "exit 5 beside against alone")


def par_log_rows() -> tuple[list[dict], int]:
    """The rows of parallel-log.jsonl, and the number of lines that are not
    a JSON object with a string `kind` and a `job` that is a string or
    absent or null."""
    try:
        text = PAR_LOG.read_text(errors="replace")
    except OSError:
        return [], 0
    return parse_log_rows(text)


def parse_log_rows(text: str) -> tuple[list[dict], int]:
    rows, bad = [], 0
    for line in text.splitlines():
        if not line.strip():
            continue
        try:
            r = json.loads(line)
        except ValueError:
            bad += 1
            continue
        if isinstance(r, dict) and isinstance(r.get("kind"), str) and (
                r.get("job") is None or isinstance(r.get("job"), str)):
            rows.append(r)
        else:
            bad += 1
    return rows, bad


def timing_rows() -> tuple[list[dict], int]:
    path = FACTORY / "attempt-metrics.jsonl"
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, encoding="utf-8", errors="replace") as stream:
            info = os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
                return [], 0
            return parse_log_rows(stream.read())
    except OSError:
        return [], 0


def timing_stats() -> dict:
    rows, bad = timing_rows()
    # Scope every comparison to the repository and the same local clock.
    groups: dict[tuple[str, str], dict[str, dict]] = {}
    duplicates = 0
    for row in rows:
        kind = row["kind"]
        ids = ["event_id", "job", "host"]
        if kind in {"eligible", "claimed"}:
            ids.append("admission")
        if kind != "eligible":
            ids.append("attempt")
        if kind in {"build-completed", "ci-completed"}:
            ids.append("revision")
        when = row.get("at")
        repo = row.get("repo")
        if (kind not in TIMING_EVENTS or not isinstance(repo, str) or not PROFILE_NAME.fullmatch(repo)
                or type(when) not in (int, float) or not 0 < when < 1e12
                or not all(isinstance(row.get(k), str) and TIMING_ID.fullmatch(row[k]) for k in ids)):
            bad += 1
            continue
        events = groups.setdefault((repo, row["host"]), {})
        previous = events.get(row["event_id"])
        if previous:
            duplicates += 1
        if not previous or when < previous["at"]:
            events[row["event_id"]] = row

    def intervals(first: dict, last: dict) -> dict:
        elapsed = [last[key] - first[key] for key in first.keys() & last.keys() if last[key] >= first[key]]
        summary = {"complete": len(elapsed), "incomplete": len(first.keys() | last.keys()) - len(elapsed)}
        values = sorted(elapsed)
        if values:
            for name, fraction in (("p50_seconds", 0.5), ("p90_seconds", 0.9)):
                summary[name] = round(values[math.ceil(fraction * len(values)) - 1], 2)
        return summary

    reports = []
    for (repo, clock), events in sorted(groups.items()):
        by_kind: dict[str, list[dict]] = {kind: [] for kind in TIMING_EVENTS}
        for row in sorted(events.values(), key=lambda r: r["at"]):
            by_kind[row["kind"]].append(row)
        eligible = {r["admission"]: r["at"] for r in by_kind["eligible"]}
        claims = by_kind["claimed"]
        admitted = {r["admission"]: r["at"] for r in claims}
        attempts = {r["attempt"]: r["at"] for r in claims}
        built: dict[str, float] = {}
        revisions = {}
        for row in by_kind["build-completed"]:
            built.setdefault(row["attempt"], row["at"])
            revisions[(row["attempt"], row["revision"])] = row["at"]
        ci = {(r["attempt"], r["revision"]): r["at"] for r in by_kind["ci-completed"]}
        jobs = {r["job"] for r in claims}
        escalated = {r["job"] for r in by_kind["owner-escalated"]}
        reports.append({"repository": repo, "clock": clock, "claimed_jobs": len(jobs),
                        "attempts": len(attempts), "retries": len(attempts) - len(jobs),
                        "escalations": len(by_kind["owner-escalated"]),
                        "ci_unattributed": len(ci.keys() - revisions.keys()),
                        "owner_intervention_rate": _rate(len(jobs & escalated), len(jobs)),
                        "eligible_to_claim": intervals(eligible, admitted),
                        "claimed_to_build": intervals(attempts, built),
                        "build_to_ci_observed": intervals(revisions, ci)})
    return {"duplicates": duplicates, "bad": bad, "groups": reports}


def _rate(k: int, n: int) -> float | None:
    return round(k / n, 3) if n else None


def _par_log_metrics(rows: list[dict], by_id: dict | None = None) -> dict:
    """The log part of spec 10.2 and 10.3, over `rows`. `by_id` (the job
    documents) closes a wait whose job no longer waits but has no wake row
    (second Step 4 review, n2: a wake in mode off writes no row)."""
    by: dict[str, list[dict]] = {}
    for r in sorted(rows, key=lambda r: _num(r.get("at"))):
        by.setdefault(r["kind"], []).append(r)
    first: dict = {}
    for r in by.get("claim", []):
        first.setdefault(r.get("job"), r)
    claimed = set(first)
    clean = sum(1 for r in first.values() if r.get("problems") == 0)
    files_would = [r for r in by.get("would", []) if r.get("gate") == "files"]
    hard = {r.get("job") for r in files_would if r.get("strength") == "hard"}
    slots = by.get("slot", [])
    fresh = [r for r in slots if isinstance(r.get("usage"), dict) and r["usage"].get("fresh") is True
             and all(isinstance(r["usage"].get(w), (int, float)) for w in PAR_LIMITS_EXTRA)]
    gbs = [(_num(r.get("at")), _num(r.get("free_gb"))) for r in slots if isinstance(r.get("free_gb"), (int, float))
           and not isinstance(r.get("free_gb"), bool)]
    week = [g for at, g in gbs if at >= time.time() - 7 * 86400]
    per_job: dict = {}
    for r in slots:
        u = r.get("usage") if isinstance(r.get("usage"), dict) else {}
        for w in PAR_LIMITS_EXTRA:
            if isinstance(u.get(w), (int, float)) and r.get("job"):
                per_job.setdefault((r["job"], w), []).append(u[w])
    usage = {w: spread([v[-1] - v[0] for (j, ww), v in per_job.items() if ww == w and len(v) > 1])
             for w in PAR_LIMITS_EXTRA}
    waits: dict = {}
    for r in by.get("wait", []) + by.get("wake", []):
        waits.setdefault(r.get("job"), []).append(r)
    # Step 4 fix round (M4, spec 10.3 "wait time per job"): the hours of
    # every wait of a job are summed, migration waits apart, and a wait
    # with no wake yet counts up to now (step 6 writes a wake on every way
    # out of waiting).
    hours, mig, still = [], [], 0
    t_now = time.time()
    for evs in waits.values():
        evs.sort(key=lambda r: _num(r.get("at")))
        open_at, sums = None, [0.0, 0.0]
        for r in evs:
            if r["kind"] == "wait" and open_at is None:
                open_at = r
            elif r["kind"] == "wake" and open_at is not None:
                sums[open_at.get("why") in PAR_MIGRATIONS] += (_num(r.get("at")) - _num(open_at.get("at"))) / 3600
                open_at = None
        doc = (by_id or {}).get(open_at.get("job")) if open_at is not None else None
        if open_at is not None and isinstance(doc, dict) and not is_waiting(doc):
            # The job no longer waits and its wake row is missing: the wait
            # ended by its last write at the latest.
            end = min(t_now, max(_num(open_at.get("at")), _num(doc.get("updated_at"))))
            sums[open_at.get("why") in PAR_MIGRATIONS] += (end - _num(open_at.get("at"))) / 3600
        elif open_at is not None:
            still += 1
            sums[open_at.get("why") in PAR_MIGRATIONS] += max(0.0, t_now - _num(open_at.get("at"))) / 3600
        kinds_seen = {r.get("why") in PAR_MIGRATIONS for r in evs if r["kind"] == "wait"}
        if False in kinds_seen:
            hours.append(round(sums[0], 2))
        if True in kinds_seen:
            mig.append(round(sums[1], 2))
    nwait: dict = {}
    for r in by.get("wait", []):
        nwait[r.get("job")] = nwait.get(r.get("job"), 0) + 1
    late: dict = {}
    for r in by.get("late", []):
        late[r.get("job")] = late.get(r.get("job"), 0) + 1
    # Step 4 fix round (m4, spec 10.2): late overlaps per commit; one commit
    # gives one row per holder, all with its head (older rows: their time).
    late_commits = {(r.get("job"), r.get("head") if isinstance(r.get("head"), str) else _num(r.get("at")))
                    for r in by.get("late", [])}
    busy = [r.get("where") if isinstance(r.get("where"), str) else "other" for r in by.get("lock-busy", [])]
    beside = sorted({j for r in slots if isinstance(r.get("running"), list) and len(r["running"]) > 1
                     for j in r["running"] if isinstance(j, str)})
    return {
        "claims": {"jobs": len(claimed), "clean_first": clean, "rate": _rate(clean, len(claimed))},
        "would_wait": {"jobs": len(hard & claimed), "of": len(claimed), "rate": _rate(len(hard & claimed),
                                                                                       len(claimed))},
        "slot": {"samples": len(slots), "second": sum(1 for r in slots if r.get("second") is True),
                 "yield": _rate(sum(1 for r in slots if r.get("second") is True), len(slots)),
                 "fresh": len(fresh), "fresh_rate": _rate(len(fresh), len(slots)),
                 "min_free_gb_7d": min(week) if week else None,
                 # Step 4 fix round (m7): the lowest over all the rows read (in
                 # since_on: stage 2, spec 10.3).
                 "min_free_gb": min(g for _, g in gbs) if gbs else None},
        "usage_per_job": usage,
        "late": {"rows": len(by.get("late", [])), "commits": len(late_commits), "jobs": len(late),
                 "max_per_job": max(late.values(), default=0)},
        "waits": {"jobs": len(nwait), "of": len(claimed), "share": _rate(len(set(nwait) & claimed), len(claimed)),
                  "repeated": sorted(j for j, n in nwait.items() if n > 3 and isinstance(j, str)),
                  "hours": spread(hours), "migration_hours": spread(mig), "open": still},
        "invariant": len(by.get("invariant", [])),
        "hygiene": {"record_errors": len(by.get("record-error", [])), "lock_busy": len(by.get("lock-busy", [])),
                    "refuse_migration": len(by.get("refuse-migration", [])),
                    # Fix round 1: exit 5 apart from gc's and the verifier's give-ups.
                    "lock_busy_where": {w: busy.count(w) for w in sorted(set(busy))}},
        "beside": beside,
        "_seen": {r.get("job"): _num(r.get("at")) for r in sorted(rows, key=lambda r: _num(r.get("at")))
                  if isinstance(r.get("job"), str)},
        "_soft_file": sorted({r.get("job") for r in files_would if r.get("strength") == "soft"
                              and r.get("why") == "file" and isinstance(r.get("job"), str)}),
    }


def _conflict_reworks(d: dict, t0: float | None = None) -> int:
    """Reopens whose note starts `Merge conflict with develop` (review loop),
    read from the job folder on this Mac; with `t0`, only those made at or
    after it (a reopen's `at` is local ISO time)."""
    n = 0
    for r in d.get("reopens") or []:
        note = r.get("note") if isinstance(r, dict) else None
        if not isinstance(note, str) or "/" in note:
            continue
        if t0 is not None:
            try:
                if dt.datetime.fromisoformat(str(r.get("at"))).timestamp() < t0:
                    continue
            except (ValueError, TypeError, OverflowError, OSError):
                continue
        try:
            if (JOBS / d["id"] / note).read_text(errors="replace").lstrip().startswith(
                    "Merge conflict with develop"):
                n += 1
        except OSError:
            pass
    return n


def _stats_git(*args: str, env: dict | None = None) -> subprocess.CompletedProcess | None:
    """One read-only git call of the pair truth in REPO, with
    PAR_STATS_GIT_TIMEOUT; None when it could not run."""
    try:
        return subprocess.run(["git", *args], cwd=CTX.REPO, capture_output=True, text=True, errors="replace",
                              timeout=PAR_STATS_GIT_TIMEOUT, env=env)
    except (OSError, subprocess.TimeoutExpired):
        return None


def par_pairs(jobs: list[dict]) -> dict:
    """Spec 10.2, the ground truth: every two unfinished jobs whose branches
    are on this Mac, measured against the current origin/develop tip. Both
    heads must merge cleanly into develop on their own, else the pair is
    skipped. Then A's merged tree is committed on develop (M) and merged
    with B, in both orders; a conflict in either order is a conflict of the
    pair, counted once. A pair is allowed when the two spec lists have no
    overlap as two running jobs (claim_overlaps); a missed conflict is an
    allowed pair that conflicts. At most PAR_STATS_PAIRS pairs: those of
    two jobs with a spec list first, newest first."""
    out = {"jobs": 0, "pairs": 0, "measured": 0, "conflicts": 0, "allowed": 0, "missed": 0,
           "missed_pairs": [], "skipped": {"develop": 0, "error": 0, "cap": 0}}
    dev = _stats_git("rev-parse", "--verify", "--quiet", f"{CTX.BASE}^{{commit}}")
    if dev is None or dev.returncode != 0:
        out["error"] = f"{CTX.BASE} is not on this Mac"
        return out
    dev_sha = dev.stdout.strip()
    heads = {}
    for d in jobs:
        br = d.get("branch")
        if d.get("phase") in DONE or not isinstance(br, str) or not br:
            continue
        r = _stats_git("rev-parse", "--verify", "--quiet", f"refs/heads/{br}^{{commit}}")
        if r is not None and r.returncode == 0:
            heads[d["id"]] = (r.stdout.strip(), d)
    # Step 4 fix round (M3): the cap is spent on the pairs of two jobs with
    # a spec list first (only they can be allowed), newest first (ids
    # start with the date), then on the rest, newest first.
    ids = sorted(heads, reverse=True)
    out["jobs"] = len(ids)

    def judged(j: str) -> bool:
        f = heads[j][1].get("files")
        return isinstance(f, dict) and isinstance(f.get("predicted"), list)
    order = [(a, b) for i, a in enumerate(ids) for b in ids[i + 1:]]
    order = ([(a, b) for a, b in order if judged(a) and judged(b)]
             + [(a, b) for a, b in order if not (judged(a) and judged(b))])
    alone: dict = {}

    def merged(a: str, b: str):
        """(tree or None, conflict) of merging b into a; None on an error."""
        r = _stats_git("merge-tree", "--write-tree", a, b)
        if r is None or r.returncode not in (0, 1):
            return None
        return (r.stdout.split("\n", 1)[0].strip() if r.returncode == 0 else None, r.returncode == 1)

    # Fixed names and dates: the same tree on the same develop tip is the
    # same commit object in every run, so repeated runs add no object.
    env = {**os.environ, "GIT_AUTHOR_NAME": "factory", "GIT_AUTHOR_EMAIL": "factory@localhost",
           "GIT_COMMITTER_NAME": "factory", "GIT_COMMITTER_EMAIL": "factory@localhost",
           "GIT_AUTHOR_DATE": "@0 +0000", "GIT_COMMITTER_DATE": "@0 +0000"}
    commits: dict = {}

    def commit(j: str):
        """M for job j, once per run: its merged tree committed on develop."""
        if j not in commits:
            m = _stats_git("commit-tree", alone[j][0], "-p", dev_sha, "-m", "factory stats: pair truth",
                           env=env)
            commits[j] = m.stdout.strip() if m is not None and m.returncode == 0 else None
        return commits[j]
    for n, (b, a) in enumerate(order):
        out["pairs"] += 1
        if n >= PAR_STATS_PAIRS:
            out["skipped"]["cap"] += 1
            continue
        for j in (a, b):
            if j not in alone:
                alone[j] = merged(dev_sha, heads[j][0])
        if alone[a] is None or alone[b] is None:
            out["skipped"]["error"] += 1
            continue
        if alone[a][1] or alone[b][1]:
            out["skipped"]["develop"] += 1
            continue
        conflict, error = False, False
        for x, y in ((a, b), (b, a)):
            m = commit(x)
            r = merged(m, heads[y][0]) if m else None
            if r is None:
                error = True
                break
            conflict = conflict or r[1]
        if error:
            out["skipped"]["error"] += 1
            continue
        out["measured"] += 1
        fa, fb = (heads[j][1].get("files") if isinstance(heads[j][1].get("files"), dict) else {} for j in (a, b))
        allowed = None
        if isinstance(fa.get("predicted"), list) and isinstance(fb.get("predicted"), list):
            # GOO-890: each job's folder entries are read in its own worktree,
            # and the classes its claim recorded count too, as claim_of does.
            ca, cb = (_claim(_dedupe(_str_list(f["predicted"]) + _str_list(f.get("implied"))), "spec",
                             stored=f, wt=heads[j][1].get("worktree"))
                      for f, j in ((fa, a), (fb, b)))
            for c, f in ((ca, fa), (cb, fb)):
                c["exclusive"] = files_exclusive(_str_list(f["predicted"]))
            allowed = not claim_overlaps(ca, cb, True)
        out["conflicts"] += conflict
        out["allowed"] += allowed is True
        if allowed and conflict:
            out["missed"] += 1
            out["missed_pairs"].append([a, b])
    return out


def _xmodel_skips(d: dict) -> int:
    """A job's cross-model skipped rounds, those a re-spec archived under
    pre_respec.<k> included (as cmd_stats counts them)."""
    return len(d.get("xmodel_skipped") or {}) + sum(
        len((a or {}).get("xmodel_skipped") or {}) for a in (d.get("pre_respec") or {}).values()
        if isinstance(a, dict))


def _beside_alone(logm: dict, by_id: dict) -> dict:
    """Spec 10.3: DEFECTs and cross-model skips of the jobs that ran beside
    another against the same number of jobs alone (Step 4 fix round, M5):
    each group is the newest `jobs` of its pool (by their last log row),
    `jobs` the smaller pool's size; `pool` is each pool's size. The ids
    are listed newest first."""
    seen = logm["_seen"]
    beside = [j for j in logm["beside"] if j in by_id]
    alone = [j for j in seen if j not in set(logm["beside"]) and j in by_id]
    n = min(len(beside), len(alone))

    def newest(ids: list[str]) -> list[str]:
        return sorted(ids, key=lambda j: (-seen.get(j, 0.0), j))[:n]
    out: dict = {}
    for g, pool in (("beside", beside), ("alone", alone)):
        ds = [by_id[j] for j in newest(pool)]
        out[g] = {"jobs": n, "pool": len(pool), "defect": sum(1 for d in ds if escalation_kind(d) == "DEFECT"),
                  "xmodel_skipped": sum(_xmodel_skips(d) for d in ds)}
        out[f"{g}_ids"] = [d["id"] for d in ds]
    return out


# Spec 10.2: recall and over-claim read the final real set, of a job whose
# PR opened or that is merged or closed (Step 4 fix round, m6).
PAR_FINAL = ("pr-open", "merged", "closed")


def par_stats(jobs: list[dict]) -> dict:
    """The `parallel` block of `F stats` (plan step 4), modes shadow and on:
    the log metrics over every row, and in mode on also over the rows since
    the `on` date (`since_on`, Q3: mode on and at or after the date, with
    the conflict reworks and beside against alone of that window, Step 4
    fix round M5); the document metrics (recall, over-claim, drift, late
    overlaps, conflict reworks, beside against alone); the pair truth."""
    mode, slots, since = par_mode()
    rows, bad = par_log_rows()
    kinds: dict = {}
    for r in rows:
        kinds[r["kind"]] = kinds.get(r["kind"], 0) + 1
    out: dict = {"mode": mode, "slots": slots if mode == "on" else None, "since": since,
                 "version": PAR_VERSION, "log": {"rows": len(rows), "bad": bad, "kinds": dict(sorted(kinds.items()))}}
    by_id = {d["id"]: d for d in jobs}
    logm = _par_log_metrics(rows, by_id)
    soft_file = logm.pop("_soft_file")
    ba = _beside_alone(logm, by_id)
    logm.pop("_seen")
    out.update(logm)
    if mode == "on" and since:
        try:
            t0 = dt.datetime.strptime(since, "%Y-%m-%d").timestamp()
        except ValueError:
            t0 = 0.0
        # n2: a wake row of any mode closes a wait of the window (a wake
        # logged after a back-out to shadow).
        on = _par_log_metrics([r for r in rows if (r.get("mode") == "on" or r.get("kind") == "wake")
                               and _num(r.get("at")) >= t0], by_id)
        on.pop("_soft_file")
        window = [j for j in dict.fromkeys(list(on["_seen"]) + on["beside"]) if j in by_id]
        on["beside_against_alone"] = _beside_alone(on, by_id)
        on.pop("_seen")
        on["conflict_reworks"] = {"reworks": sum(_conflict_reworks(by_id[j], t0) for j in window),
                                  "prs": sum(1 for j in window if by_id[j].get("pr"))}
        out["since_on"] = on
    recall, over, drift_jobs, drift_paths, late_docs = [], [], 0, 0, 0
    for d in jobs:
        f = d.get("files") if isinstance(d.get("files"), dict) else {}
        pred, actual = _str_list(f.get("predicted")), _str_list(f.get("actual"))
        listed = pred + _str_list(f.get("implied"))
        if isinstance(f.get("predicted"), list) and actual and d.get("phase") in PAR_FINAL:
            recall.append(100 * sum(1 for p in actual if any(covers(c, p) for c in listed)) / len(actual))
            if pred:
                over.append(100 * sum(1 for c in pred if not any(covers(c, p) for p in actual)) / len(pred))
        if _str_list(f.get("drift")):
            drift_jobs += 1
            drift_paths += len(_str_list(f.get("drift")))
        late_docs += sum(1 for r in d.get("overlaps") or [] if isinstance(r, dict) and r.get("strength") == "late")
    out["recall_pct"] = {**spread(recall), "under_60": sum(1 for x in recall if x < 60)}
    out["over_claim_pct"] = spread(over)
    out["drift"] = {"jobs": drift_jobs, "paths": drift_paths}
    out["late"]["in_documents"] = late_docs
    out["open_pr_overlaps"] = {"jobs": len(soft_file), "conflict_reworks": sum(
        1 for j in soft_file if j in by_id and _conflict_reworks(by_id[j]))}
    out["conflict_reworks"] = {"reworks": sum(_conflict_reworks(d) for d in jobs),
                               "prs": sum(1 for d in jobs if d.get("pr"))}
    out["beside_against_alone"] = ba
    # Merge stage-final: the pair truth commits merge trees into .git
    # (merge-tree --write-tree, commit-tree), so --read-only skips it.
    # Pairs of the current repo only (`F --repo NAME stats`; default NOUS).
    out["pairs"] = par_pairs([j for j in jobs if job_repo(j) == CTX.REPO_NAME]) if not READ_ONLY else {
        "skipped": "read-only: the pair truth writes git objects (merge-tree, commit-tree)"}
    if mode == "on":
        out["invariant_now"] = invariant(jobs)   # spec 9.2: at every F stats in mode on
    out["not_measured"] = list(PAR_NOT_MEASURED)
    return out


def spread(vals: list) -> dict:
    """n, median and p90 (nearest rank) of the numbers in `vals`."""
    xs = sorted(float(x) for x in vals if isinstance(x, (int, float)) and not isinstance(x, bool))
    if not xs:
        return {"n": 0, "median": None, "p90": None}

    def rank(q: float) -> float:
        return xs[max(0, math.ceil(q * len(xs)) - 1)]
    mid = len(xs) // 2
    med = xs[mid] if len(xs) % 2 else (xs[mid - 1] + xs[mid]) / 2
    return {"n": len(xs), "median": round(med, 1), "p90": round(rank(0.9), 1)}


def verify_block(entries: list[tuple[dict, str, dict]]) -> dict:
    """The counts of section 6.7 for one set of verify entries (gate or
    shadow): `(job, round, entry)` triples."""
    b: dict = {"results": 0, "skipped": {}, "plan_disputed": 0, "verdict": {}, "why": {}, "mode": {},
               "agent_inconclusive": {"n": 0, "of": 0, "rate": None, "why": {}},
               "overclaim": {"PASS": 0, "CHANGES": 0}, "revised_after_head": 0, "flagged": 0,
               "bydesign": {"results": 0, "attempted": 0, "reproduced": 0},
               "mutants": {"pass_results": 0, "with_mutants": 0, "none_killed": 0, "killed": 0,
                           "run": 0, "per_pass": []},
               "fix_only": {"run": 0, "fails": 0},
               "agreement": {"verify PASS, others PASS": 0, "verify PASS, others not": 0,
                             "verify not, others PASS": 0, "verify not, others not": 0,
                             "others unknown": 0},
               "read_these": [], "secs": {}, "agent_secs": {}, "tokens": {}}
    secs, agent_secs, tokens = [], [], []
    for d, rnd, e in entries:
        if e.get("plan_disputed"):
            b["plan_disputed"] += 1
        if not e.get("verdict"):
            if e.get("skipped"):
                why = str(e["skipped"]).split(":")[0]
                b["skipped"][why] = b["skipped"].get(why, 0) + 1
            continue
        b["results"] += 1
        v, why, mode = e["verdict"], str(e.get("why") or "-"), str(e.get("mode") or "-")
        b["verdict"][v] = b["verdict"].get(v, 0) + 1
        b["why"][why] = b["why"].get(why, 0) + 1
        b["mode"][mode] = b["mode"].get(mode, 0) + 1
        if mode == "agent":
            ai = b["agent_inconclusive"]
            ai["of"] += 1
            if v == "INCONCLUSIVE":
                ai["n"] += 1
                ai["why"][why] = ai["why"].get(why, 0) + 1
        if e.get("overclaim") in ("PASS", "CHANGES"):
            b["overclaim"][e["overclaim"]] += 1
        if e.get("revised"):
            b["revised_after_head"] += 1
        if VERIFY_DIFF_FLAG in (e.get("flags") or []):
            b["flagged"] += 1
            b["read_these"].append(f"{d['id']} round {rnd}: verify PASS, flag {VERIFY_DIFF_FLAG}")
        if mode == "by-design" or e.get("bydesign_reproduced"):
            b["bydesign"]["results"] += 1
            if int(e.get("runs") or 0) > 0:
                b["bydesign"]["attempted"] += 1
            if e.get("bydesign_reproduced"):
                b["bydesign"]["reproduced"] += 1
        ctl = e.get("controls") if isinstance(e.get("controls"), dict) else {}
        if str(ctl.get("fix_only") or "").startswith(("passes", "fails")):
            b["fix_only"]["run"] += 1
            b["fix_only"]["fails"] += str(ctl["fix_only"]).startswith("fails")
        if v == "PASS":
            m = b["mutants"]
            m["pass_results"] += 1
            k, n = int(ctl.get("killed") or 0), int(ctl.get("total") or 0)
            m["killed"] += k
            m["run"] += n
            if n:
                m["with_mutants"] += 1
                m["none_killed"] += k == 0
                m["per_pass"].append(f"{k}/{n}")
        if int(e.get("runs") or 0) > 0:
            secs.append(e.get("secs"))
            agent_secs.append(e.get("agent_secs"))
            tokens.append(e.get("tokens"))
        # 8.2: per round, verify PASS or not against every other lens PASS.
        others = {k: x for k, x in ((d.get("verdicts") or {}).get(rnd) or {}).items()
                  if k != VERIFY_LENS and isinstance(x, dict)}
        if not others:
            b["agreement"]["others unknown"] += 1
        else:
            o = all(x.get("verdict") == "PASS" for x in others.values())
            cell = f"verify {'PASS' if v == 'PASS' else 'not'}, others {'PASS' if o else 'not'}"
            b["agreement"][cell] += 1
            if o and v != "PASS":
                b["read_these"].append(f"{d['id']} round {rnd}: verify {v} ({why})")
    ai = b["agent_inconclusive"]
    ai["rate"] = round(ai["n"] / ai["of"], 3) if ai["of"] else None
    b["secs"], b["agent_secs"], b["tokens"] = spread(secs), spread(agent_secs), spread(tokens)
    return b


def verify_stats(jobs: list[dict]) -> dict:
    """The `verify` block of `F stats` (sections 6.7 and 8.2), from the
    shared state of every job, so both Macs answer the same, plus this
    Mac's backtest rows (8.1)."""
    gate, shadow = [], []
    kinds: dict = {}
    review: dict = {}
    plan_probs: dict = {"jobs": 0, "problems": {}}   # shadow: Verification sections gate would refuse
    for d in jobs:
        pin = d.get("verify_pin")
        kind = pin.get("kind") if isinstance(pin, dict) else None
        kinds[kind or "no plan"] = kinds.get(kind or "no plan", 0) + 1
        if d.get("verify_review") in VERIFY_REVIEWS:
            review[d["verify_review"]] = review.get(d["verify_review"], 0) + 1
        # A re-spec's archived rounds (pre_respec.<k>) still count, each
        # judged with its own verdicts.
        views = [d] + [dict(d, **{f: a.get(f) or {} for f in RESPEC_ARCHIVED})
                       for a in (d.get("pre_respec") or {}).values() if isinstance(a, dict)]
        for v in views:
            for field, out in (("verify_runs", gate), ("verify_shadow", shadow)):
                for rnd, e in sorted((v.get(field) or {}).items()):
                    if isinstance(e, dict) and str(rnd).isdigit():
                        out.append((v, str(rnd), e))
        plan = (d.get("verify_shadow") or {}).get("plan")
        if isinstance(plan, dict) and plan.get("problems"):
            plan_probs["jobs"] += 1
            for p in plan["problems"]:
                k = str(p).split(":")[0][:80]
                plan_probs["problems"][k] = plan_probs["problems"].get(k, 0) + 1
    planned = sum(n for k, n in kinds.items() if k != "no plan")
    share = {k: round(n / planned, 3) for k, n in kinds.items() if k != "no plan"} if planned else {}
    # Spec 1.4.1: `flagged_on_expected_pass` counts a right PASS with the
    # diff-finding flag (a false alarm: a human waiver in gate mode), apart
    # from `match`, which counts clean matches only.
    bt: dict = {"rows": 0, "verdict": {}, "expected": 0, "match": 0, "flagged": 0,
                "flagged_on_expected_pass": 0, "no_match": 0, "owner_read": 0}
    if VERIFY_BACKTEST.exists():
        for line in VERIFY_BACKTEST.read_text(errors="replace").splitlines():
            try:
                r = json.loads(line)
            except ValueError:
                continue
            if not isinstance(r, dict):
                continue
            bt["rows"] += 1
            v = str(r.get("verdict") or "-")
            bt["verdict"][v] = bt["verdict"].get(v, 0) + 1
            if r.get("expect"):
                bt["expected"] += 1
                m = r.get("match")
                bt["flagged" if m == "flagged" else "flagged_on_expected_pass" if m == "flagged-pass"
                   else "match" if m is True else "no_match"] += 1
            if r.get("owner_verdict"):
                bt["owner_read"] += 1
    mode, since = verify_mode()
    return {"mode": mode, "since": since, "gate": verify_block(gate), "shadow": verify_block(shadow),
            "kinds": kinds, "kind_share": share, "owner_review": review, "backtests": bt,
            "plan_problems": plan_probs}


def par_doctor(jobs: list[dict] | None) -> dict:
    """The parallel half of `F doctor` (PARALLEL-SPEC.md 8.3, 4.3, 6): this
    Mac's mode, slots, date and PAR_VERSION (both Macs must show the same),
    free disk, the waiting jobs (blocked with waits_on, oldest first) and
    the unmerged jobs that hold a migration class, with a warning when two
    hold the same one. `jobs` is the list doctor read already (None: Linear
    was unreachable); no Linear call of its own, in every mode.

    A holder is what claim_of() says a job holds (a held claim, or its real
    set) and unmerged() says may still merge. Modes shadow and on read the
    local branches and GitHub for that (once per job), and warn about jobs
    whose set is unknown (appendix 7); mode off reads only the documents."""
    mode, slots, since = par_mode()
    warnings = []
    try:
        raw = PAR_MODE_FILE.read_text().split()
    except FileNotFoundError:
        raw = ["off"]
    except (OSError, ValueError):
        raw = None
    if mode == "off" and raw != ["off"]:
        warnings.append("parallel.mode is not off, shadow or on <slots> <YYYY-MM-DD>: read as off")
    if mode == "shadow" and raw and raw[0] == "on":
        warnings.append("parallel.mode says on: this build reads it as shadow (mode on comes with build step 6)")
    out = {"mode": mode, "slots": slots if mode == "on" else None, "since": since,
           "version": PAR_VERSION, "free_gb": free_gb(), "waiting": None,
           "migration_holders": None, "warnings": warnings}
    if jobs is None:
        warnings.append("Linear unreachable: waiting jobs and migration holders not read")
        return out
    t, waiting, holders, unknown = time.time(), [], [], []
    cache = {"local_only": mode == "off"}
    for d in jobs:
        if is_waiting(d):
            ids = []
            for w in d["waits_on"]:
                j = w.get("job") if isinstance(w, dict) else None
                if isinstance(j, str) and j not in ids:
                    ids.append(j)
            ws = d.get("waiting_since")
            ws = float(ws) if isinstance(ws, (int, float)) and not isinstance(ws, bool) else None
            waiting.append({"id": d.get("id"), "home": d.get("home"), "holder": ", ".join(ids),
                            "hours": round((t - ws) / 3600, 1) if ws is not None else None,
                            "_since": ws})
            continue                        # a waiting job holds nothing (spec 4.6)
        if d.get("phase") in DONE:
            continue
        c = claim_of(d, cache)
        if c == "unknown":
            unknown.append(str(d.get("id")))
            continue
        classes = [x for x in PAR_MIGRATIONS if isinstance(c, dict) and x in c["single"]]
        if classes and unmerged(d, cache):
            holders.append({"id": d.get("id"), "phase": d.get("phase"), "classes": classes})
    # Oldest first on the raw time (hours are rounded); no time goes last.
    waiting.sort(key=lambda w: (w["_since"] is None, w["_since"] or 0, str(w["id"])))
    for w in waiting:
        del w["_since"]
    holders.sort(key=lambda h: str(h["id"]))
    for c in PAR_MIGRATIONS:
        ids = [str(h["id"]) for h in holders if c in h["classes"]]
        if len(ids) > 1:
            who = " and ".join(ids) if len(ids) == 2 else ", ".join(ids[:-1]) + " and " + ids[-1]
            warnings.append(f"{who} {'both' if len(ids) == 2 else 'all'} hold a migration ({c}): "
                            "only one unmerged job should")
    if unknown and mode != "off":
        warnings.append(f"file set unknown (rule U) for {', '.join(sorted(unknown))}: no claim, no "
                        "files.actual, no branch with commits here and no PR file list")
    out["waiting"], out["migration_holders"] = waiting, holders
    return out
