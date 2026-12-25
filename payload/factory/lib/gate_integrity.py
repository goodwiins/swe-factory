#!/usr/bin/env python3
"""Gate integrity (GOO-880): the factory's gate files checked against the
plugin's own lock when a hook runs, and who wrote a gate record.

One macOS user runs the orchestrating session, its subagents and the helper,
so every file under ~/.claude can be written by the agents the gates police.
This module raises the bar and makes tampering visible. It does not make
tampering impossible: see "Limits".

1. Gate files. GATES are the helper (bin/factory, where `F push` and
   `F evidence` live, and its parts in bin/helper/), the hook gates and
   this module. When the plugin's gh-guard runs a Bash call that may run
   the helper or a gate script, guard() checks each gate, as installed
   under ~/.claude/factory and as shipped in the plugin, against
   payload.lock.json in the plugin folder that holds this file. The
   plugin's copy must hold the lock's sha256. The
   installed copy must hold it too, or a hash the lock's history lists (an
   older release that stays installed while a job runs), or one a newer
   release beside this one in the plugin cache ships, with that release's
   own copy in place (this session started before the upgrade). On a
   mismatch gh-guard refuses the call (fail closed). Outside a plugin (the
   test suite, a hand install) there is no lock, so nothing is checked.

2. One call. The check runs before the command, so the command could swap
   a gate and then run it. gh-guard refuses a Bash call that runs the helper
   or a gate script and does anything else than change folder, read, print
   and filter (bash_reason), and a call that names a gate's folder, this
   module, or the plugin's folder anywhere but in a plain read.

3. Writers. The PostToolUse hook (`gate_integrity.py record`) notes, for a
   Write, Edit or MultiEdit of a gate record in a job folder (decision.md,
   round-N/review-<lens>.md, pr-review.md), the file's sha256 after the
   write, the agent type, agent id and session id Claude Code put in the hook
   input, signed with an HMAC key. The helper notes its own records (bind) and
   reads a record's writer back (binding): it counts only while the signature
   holds and the bytes the helper judged have the noted sha256. A file
   written any other way (Bash, a copy, an edit after the write) has no writer.

Keys. gate-private/key is 32 random bytes, mode 0600, made by the first hook
or helper that needs it. gh-guard refuses a Bash call that reads it or the
verify record key (verify-private/.record-key) by name. The helper's run
sandboxes (verify runs, the builder's checked commands) read nothing under
the home but their own folders, so a run there cannot read either; an
agent's own Bash call is not sandboxed (see Limits).

Limits. A same-user process can still read the key by a name built at run
time (or with the Read tool, which no hook sees), or replace it, and sign
what it likes; it can run this module's record entry with a made-up hook
input through a path built at run time; it can edit the plugin's lock
together with a gate, or plant a whole newer release beside it in the
plugin cache; and code it runs from a file or a path built at run time is
not seen by the text rules of (2). What it cannot do is pass a gate by
writing a record or editing a gate file alone. Claude Code's sandbox, with
gate-private/ under sandbox.filesystem.denyRead, takes the key out of Bash's
reach (the owner's choice).

Python 3.9 standard library only.
"""
from __future__ import annotations

import hashlib
import hmac
import io
import json
import os
import re
import signal
import stat
import sys
import threading
import time
from pathlib import Path

# GOO-882: the helper's parts, which bin/factory runs as its own code.
HELPER_PARTS = tuple("factory/bin/helper/" + n + ".py" for n in (
    "readonly", "ci", "verify", "store", "lease", "jobs", "parallel", "reviews", "sandbox", "repro",
    "publish", "chat", "choice"))
# Relative to ~/.claude, and to payload/ in the plugin.
GATES = ("factory/bin/factory", "factory/bin/gh-guard", "factory/bin/linear-guard",
         "factory/bin/factory-edit-check", "factory/bin/factory-related-tests",
         "factory/bin/factory-owner-chat", "factory/lib/gate_integrity.py", *HELPER_PARTS)
# The hooks load the plugin's own copy of this module; the installed one is
# only the helper's. It is new in this release: while an upgrade waits for a
# running job, it is not installed yet. Present, it must match. So are the
# helper's parts (GOO-882): the helper installed before them needs none.
# GOO-895: a part may be missing only while the installed helper is one that
# does not load it (helper_parts_loaded).
INSTALLED_MAY_BE_MISSING = ("factory/lib/gate_integrity.py", *HELPER_PARTS)
# GOO-895: what every helper that loads its parts holds (bin/factory's
# load_parts, from the release that split it into parts on).
PARTS_LOADER = b"\ndef load_parts("
# GOO-895: and the tuple of the parts it loads, as bin/factory names them.
PARTS_NAMED = re.compile(rb"^HELPER_PARTS = \(([^)]*)\)", re.M)
# A gate or lock larger than this is not hashed (the check must stay fast:
# the hook's timeout lets the call run). The helper is about 1 MB.
MAX_BYTES = 8 << 20
# The sibling releases looked at in the plugin cache, at most.
MAX_SIBLINGS = 32
# guard() decides within this, under its own timer, which it clears before
# the guard's main() runs. main() keeps its own limits after it
# (LOOKUP_BUDGET, 7 s of gh lookups; LOOKUP_SECONDS, 3 s; 5 s git timeouts);
# the hook's timeout is 20 s (GOO-1049). PR #58 review: gh-guard runs guard() in its
# checking child with its time_left(), so the timer is at most what is left
# of gh-guard's one deadline, which also kills the child at its end.
DEADLINE = 1.0
SHA = re.compile(r"[0-9a-f]{64}")
# A Bash call that may run the helper or a gate script: a script in the
# factory's bin folder by path (factory-up and factory-job-session run the
# helper too), the `F` the skills call it, or `factory` as a word
# (gh-guard's HELPER_REMOTE). Before such a call, the gate files are checked.
GATE_CALL = re.compile(
    r"factory/bin/[\w.-]"
    r"|(?:^|[\s;&|(`'\"])\$?\{?F\}?(?=[\s;&|)`'\"]|$)"
    r"|(?:^|[\s;&|(`'\"/])factory(?=[\s;&|)`'\"]|$)")
# Where the gates live: the installed folders, the plugin's folder (by its
# cache path or its variable), and this module by name.
GATE_PLACE = re.compile(
    r"\.claude/factory/(?:bin|lib)(?![\w.-])"
    r"|\.claude/plugins/\S*?/payload/factory/(?:bin|lib)(?![\w.-])"
    r"|PLUGIN_ROOT"
    r"|(?:\bimport|\bfrom|__import__\(|import_module\()\s*['\"]?gate_integrity\b")
# ~/.claude or ~/.claude/factory as a cd target: then `bin/...`, `lib/...`
# and `factory/bin/...` name the gates' folders.
NEAR = re.compile(r"\.claude(?:/factory)?/*$")
NEAR_WORD = re.compile(r"^(?:\./)*(?:factory/)?(?:bin|lib)(?:/|$)")
# The two HMAC keys, read by name: the key file itself, a glob in its
# folder, or the folder as a path (cd there, then `cat key`, or a copy of
# it), or a `..` below it. Matched after quotes and backslashes are dropped.
# A word such as `gate-private` in a grep pattern or a commit message is not
# a read.
KEY_READ = re.compile(
    r"gate-private/+(?:key(?![\w.-])|[^/\s;&|<>()]*[*?\[])"
    r"|/gate-private/*(?=$|[\s;&|<>()])|gate-private/[^\s;&|<>()]*\.\."
    r"|verify-private/+(?:\.record-key(?![\w.-])|\.?[^/\s;&|<>()]*[*?\[])"
    r"|/verify-private/*(?=$|[\s;&|<>()])")
FILE_TOOLS = ("Write", "Edit", "MultiEdit", "NotebookEdit")

JOB_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,120}")
RECORD = re.compile(r"decision\.md|pr-review\.md|round-[0-9]{1,3}/review-[a-z]{2,20}\.md")
# A factory role in a hook's agent_type: the agent installed under
# ~/.claude/agents, or the same agent as this plugin ships it.
ROLE = re.compile(r"(?:swe-factory:)?(factory-[a-z][a-z-]{0,40})")
KEY_BYTES = 32
PRIVATE = "gate-private"


def factory_dir(factory: Path | None = None) -> Path:
    """~/.claude/factory, or the folder the caller names (the helper passes
    its own, which the tests move)."""
    return factory or Path.home() / ".claude" / "factory"


def plugin_root() -> Path | None:
    """The plugin folder this file ships in (<root>/payload/factory/lib/), or
    None for an installed copy (~/.claude/factory/lib/) or a test copy."""
    root = Path(__file__).resolve().parents[3]
    if (root / "payload.lock.json").exists() or (root / ".claude-plugin").is_dir():
        return root
    return None


def file_state(p: Path) -> str:
    """The sha256 of a regular file with one link, or why there is none:
    `missing`, `not a regular file`, `unreadable`, `too large`. A link is
    never followed."""
    try:
        fd = os.open(p, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        return "missing"
    except OSError:
        return "not a regular file"
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_nlink != 1:
            return "not a regular file"
        if st.st_size > MAX_BYTES:
            return "too large"
        h, left = hashlib.sha256(), MAX_BYTES + 1
        while left > 0:
            chunk = os.read(fd, min(1 << 20, left))
            if not chunk:
                break
            h.update(chunk)
            left -= len(chunk)
        return h.hexdigest() if left > 0 else "too large"
    except OSError:
        return "unreadable"
    finally:
        os.close(fd)


def _seen(state: str) -> str:
    return f"sha256 {state[:12]}" if SHA.fullmatch(state) else state


def _lock(root: Path) -> dict:
    """A plugin folder's payload.lock.json: {"version", "files": {dst: entry},
    "history": {dst: [sha]}}. Raises when it cannot be read."""
    p = root / "payload.lock.json"
    if p.stat().st_size > MAX_BYTES:
        raise ValueError("too large")
    lock = json.loads(p.read_bytes())
    files = {e["dst"]: e for e in lock["files"]}
    history = lock.get("history") or {}
    if not isinstance(history, dict):
        raise TypeError("history")
    return {"version": lock.get("version"), "files": files, "history": history}


def _version(v) -> tuple | None:
    try:
        return tuple(int(x) for x in str(v).split("."))
    except ValueError:
        return None


def gate_problems(home: Path | None = None, root: Path | None = None) -> list[str]:
    """Each gate file that is not what the plugin's lock lists, as a short
    phrase; [] when all are, or when there is no plugin (no lock to read)."""
    root = root or plugin_root()
    if root is None:
        return []
    try:
        return _problems(home or Path.home(), root)
    except Exception as e:  # a check that fails is a problem (fail closed)
        return [f"the check itself failed ({type(e).__name__})"]


def _problems(home: Path, root: Path) -> list[str]:
    try:
        lock = _lock(root)
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as e:
        return [f"the plugin's payload.lock.json cannot be read ({type(e).__name__})"]
    files, history = lock["files"], lock["history"]
    out = []
    # A home with no installed helper and no sync state has nothing installed
    # to protect (a new Mac before its first factory-sync); its plugin copies
    # are still checked. The folder alone does not count: a guard's own log
    # makes it.
    fac = home / ".claude" / "factory"
    installed = os.path.lexists(fac / "bin" / "factory") or os.path.lexists(fac / ".plugin-sync.json")
    newer, loaded = None, None
    for gate in GATES:
        dst = ".claude/" + gate
        e = files.get(dst)
        want = e.get("sha256") if isinstance(e, dict) else None
        if not isinstance(want, str) or not SHA.fullmatch(want):
            out.append(f"{gate} is not in the plugin's lock")
            continue
        src = e.get("src")
        mine = file_state(root / src) if isinstance(src, str) and ".." not in src else "missing"
        if mine != want:
            out.append(f"the plugin's {src} ({_seen(mine)}, not the lock's {want[:12]})")
        if not installed:
            continue
        shipped = {want, *(h for h in history.get(dst) or () if isinstance(h, str))}
        got = file_state(home / dst)
        if got == "missing" and gate in INSTALLED_MAY_BE_MISSING:
            if gate not in HELPER_PARTS:
                continue
            if loaded is None:
                loaded = helper_parts_loaded(home / ".claude" / "factory" / "bin" / "factory")
            if gate not in loaded:
                continue
            out.append(f"~/{dst} (missing, and the installed helper loads it)")
            continue
        if got in shipped:
            continue
        if newer is None:
            newer = _newer_releases(root, lock["version"])
        if SHA.fullmatch(got) and any(_ships(r, dst, got) for r in newer):
            continue
        out.append(f"~/{dst} ({_seen(got)}, which no release of the plugin shipped)")
    return out


def helper_parts_loaded(p: Path) -> tuple[str, ...]:
    """GOO-895: the parts (as in HELPER_PARTS) the installed helper at p
    loads: the ones its HELPER_PARTS names. One from before the split loads
    none, and one from an older release does not load a part new in this
    one, so those may be missing while an upgrade waits for a running job.
    A helper that cannot be read, or loads parts but names none that can be
    read, counts as one that loads them all (fail closed); the gate check
    reports a helper no release shipped on its own."""
    try:
        fd = os.open(p, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError:
        return HELPER_PARTS
    try:
        data = os.read(fd, MAX_BYTES + 1)
    except OSError:
        return HELPER_PARTS
    finally:
        os.close(fd)
    if len(data) > MAX_BYTES:
        return HELPER_PARTS
    if PARTS_LOADER not in data:
        return ()
    m = PARTS_NAMED.search(data)
    names = re.findall(rb'"([a-z_]+)"', m.group(1)) if m else []
    if not names:
        return HELPER_PARTS
    return tuple("factory/bin/helper/" + n.decode() + ".py" for n in names)


def _newer_releases(root: Path, version) -> list[tuple[Path, dict]]:
    """The releases newer than this one beside it in the plugin cache
    (<cache>/<plugin>/<version>/): a session that started before an upgrade
    runs this release's guards while the next one is installed."""
    mine = _version(version)
    if mine is None:
        return []
    out = []
    try:
        entries = sorted(root.parent.iterdir())[:MAX_SIBLINGS]
    except OSError:
        return []
    for d in entries:
        if d == root or d.is_symlink() or not d.is_dir():
            continue
        try:
            lock = _lock(d)
        except Exception:
            continue
        v = _version(lock["version"])
        if v is not None and v > mine:
            out.append((d, lock))
    return out


def _ships(release: tuple[Path, dict], dst: str, got: str) -> bool:
    """Does this newer release ship `got` at dst (its own file, or its
    history), with its own copy of that gate in place?"""
    d, lock = release
    e = lock["files"].get(dst)
    want = e.get("sha256") if isinstance(e, dict) else None
    src = e.get("src") if isinstance(e, dict) else None
    if not isinstance(want, str) or not isinstance(src, str) or ".." in src:
        return False
    hist = {h for h in lock["history"].get(dst) or () if isinstance(h, str)}
    return (got == want or got in hist) and file_state(d / src) == want


def gate_refusal(problems: list[str]) -> str:
    return ("Blocked a factory call (GOO-880): these gate files differ from the plugin's lock, "
            f"so no gate can be trusted until they match: {'; '.join(problems[:6])}"
            + (f" and {len(problems) - 6} more" if len(problems) > 6 else "")
            + ". The next successful session sync restores the installed runtime. If the problem "
            "persists, run factory-sync --status in the owner's terminal.")


# ------------------------------------------------------------ shell words --
# A small reader of Bash's grammar, for the one-call rules: words with quotes
# removed, redirections, heredoc bodies, and the commands inside $( ),
# backticks and <( ) >( ) as segments of their own. It fails (Unparsed) on
# what it does not follow; the rules then refuse a call that runs or names a
# gate.


class Unparsed(ValueError):
    pass


class Seg:
    """One simple command: its words, its redirections (op, target), and the
    bodies of its heredocs (quoted delimiter?, text)."""
    __slots__ = ("words", "redirs", "bodies")

    def __init__(self) -> None:
        self.words: list[str] = []
        self.redirs: list[tuple[str, str]] = []
        self.bodies: list[tuple[bool, str]] = []


SUB = "\x00"  # a substitution's output inside a word
REDIR_OPS = ("<<<", "<<-", "&>>", "<<", ">>", ">|", ">&", "<&", "<>", "&>", "<", ">")
MAX_DEPTH = 12


class _Scan:
    def __init__(self, s: str, depth: int = 0) -> None:
        if depth > MAX_DEPTH:
            raise Unparsed("nested too deep")
        self.s, self.i, self.depth = s, 0, depth
        self.out: list[Seg] = []

    def nested(self, text: str) -> None:
        sc = _Scan(text, self.depth + 1)
        sc.run(None)
        self.out.extend(sc.out)

    def sub(self) -> None:
        """A $( ), <( ), >( ) or ( ) body, from self.i to its `)`."""
        self.depth += 1
        if self.depth > MAX_DEPTH:
            raise Unparsed("nested too deep")
        self.run(")")
        self.depth -= 1

    def backquote(self) -> None:
        s, j = self.s, self.i + 1
        body = []
        while j < len(s) and s[j] != "`":
            if s[j] == "\\" and j + 1 < len(s):
                body.append(s[j + 1] if s[j + 1] in "`$\\" else s[j:j + 2])
                j += 2
                continue
            body.append(s[j])
            j += 1
        if j >= len(s):
            raise Unparsed("open backquote")
        self.i = j + 1
        self.nested("".join(body))

    def dq_subs(self, text: str) -> None:
        """The substitutions an unquoted heredoc body runs."""
        sc = _Scan(text, self.depth + 1)
        while sc.i < len(text):
            c = text[sc.i]
            if c == "\\":
                sc.i += 2
            elif text.startswith("$(", sc.i):
                sc.i += 2
                sc.sub()
            elif c == "`":
                sc.backquote()
            else:
                sc.i += 1
        self.out.extend(sc.out)

    def run(self, stop: str | None) -> None:
        s, n = self.s, len(self.s)
        seg = Seg()
        self.out.append(seg)
        word: list[str] | None = None
        quoted = False
        redir: str | None = None
        pending: list[tuple[str, bool, bool, Seg]] = []

        def add(text: str, q: bool = False) -> None:
            nonlocal word, quoted
            if word is None:
                word = []
            word.append(text)
            quoted = quoted or q

        def end_word() -> None:
            nonlocal word, quoted, redir
            if word is None:
                return
            w = "".join(word)
            if redir is None:
                seg.words.append(w)
            elif redir in ("<<", "<<-"):
                pending.append((w, quoted, redir == "<<-", seg))
            else:
                seg.redirs.append((redir, w))
            word, quoted, redir = None, False, None

        def new_seg() -> None:
            nonlocal seg
            end_word()
            if redir is not None:
                raise Unparsed("a redirection without a target")
            seg = Seg()
            self.out.append(seg)

        def bodies() -> None:
            for delim, q, strip, owner in pending:
                lines = []
                while self.i < n:
                    j = s.find("\n", self.i)
                    line = s[self.i:] if j < 0 else s[self.i:j]
                    self.i = n if j < 0 else j + 1
                    if (line.lstrip("\t") if strip else line) == delim:
                        break
                    lines.append(line)
                text = "\n".join(lines)
                owner.bodies.append((q, text))
                if not q:
                    self.dq_subs(text)
            pending.clear()

        while self.i < n:
            c = s[self.i]
            if c == "\\":
                nxt = s[self.i + 1:self.i + 2]
                self.i += 2
                if nxt != "\n":
                    add(nxt, True)
            elif c == "'":
                j = s.find("'", self.i + 1)
                if j < 0:
                    raise Unparsed("open quote")
                add(s[self.i + 1:j], True)
                self.i = j + 1
            elif s.startswith("$'", self.i):
                j = self.i + 2
                while j < n and s[j] != "'":
                    j += 2 if s[j] == "\\" else 1
                if j >= n:
                    raise Unparsed("open quote")
                add(s[self.i + 2:j], True)
                self.i = j + 1
            elif c == '"':
                self.i += 1
                add("", True)
                while True:
                    if self.i >= n:
                        raise Unparsed("open quote")
                    d = s[self.i]
                    if d == '"':
                        self.i += 1
                        break
                    if d == "\\" and s[self.i + 1:self.i + 2] in ('"', "\\", "$", "`", "\n"):
                        add(s[self.i + 1])
                        self.i += 2
                    elif s.startswith("$(", self.i):
                        self.i += 2
                        self.sub()
                        add(SUB)
                    elif d == "`":
                        self.backquote()
                        add(SUB)
                    else:
                        add(d)
                        self.i += 1
            elif s.startswith("$(", self.i):
                self.i += 2
                self.sub()
                add(SUB)
            elif c == "`":
                self.backquote()
                add(SUB)
            elif c in "<>" and s[self.i + 1:self.i + 2] == "(":
                if c == ">":
                    seg.redirs.append((">(", SUB))
                self.i += 2
                self.sub()
                add(SUB)
            elif c in "<>" or s.startswith("&>", self.i):
                if word is not None and not quoted and "".join(word).isdigit():
                    word = None  # an fd number: 2>file
                else:
                    end_word()
                if redir is not None:
                    raise Unparsed("two redirections in a row")
                op = next(o for o in REDIR_OPS if s.startswith(o, self.i))
                self.i += len(op)
                redir = op
            elif c in ";&|":
                new_seg()
                self.i += 2 if s[self.i:self.i + 2] in ("&&", "||", ";;", "|&", ";&") else 1
            elif c == "(":
                end_word()
                if seg.words or seg.redirs:
                    raise Unparsed("( inside a command")
                self.i += 1
                self.sub()
                new_seg()
            elif c == ")":
                if stop != ")":
                    raise Unparsed("unbalanced )")
                new_seg()
                self.i += 1
                return
            elif c == "\n":
                end_word()
                if redir is not None:
                    raise Unparsed("a redirection without a target")
                self.i += 1
                bodies()
                new_seg()
            elif c in " \t":
                end_word()
                self.i += 1
            elif c == "#" and word is None:
                j = s.find("\n", self.i)
                self.i = n if j < 0 else j
            else:
                add(c)
                self.i += 1
        if stop is not None:
            raise Unparsed("open substitution")
        end_word()
        if redir is not None:
            raise Unparsed("a redirection without a target")
        bodies()


def segments(command: str, depth: int = 0) -> list[Seg]:
    """Every simple command in a Bash call, nested ones included: those in
    substitutions, and the bodies of `sh -c` and `eval`."""
    sc = _Scan(command, depth)
    sc.run(None)
    out = []
    for g in sc.out:
        if not (g.words or g.redirs or g.bodies):
            continue
        out.append(g)
        k, _ = command_at(g.words)
        base = os.path.basename(g.words[k]) if k < len(g.words) else ""
        if base in SHELLS:
            for j in range(k + 1, len(g.words) - 1):
                if re.fullmatch(r"-[a-zA-Z]*c[a-zA-Z]*", g.words[j]):
                    out.extend(segments(g.words[j + 1], depth + 1))
                    break
                if not g.words[j].startswith("-"):
                    break
        elif base == "eval":
            out.extend(segments(" ".join(g.words[k + 1:]), depth + 1))
        elif base == "env":  # env -S '<command line>' (command_at stops at env)
            for j in range(k + 1, len(g.words)):
                a = g.words[j]
                if ENV_SPLIT.match(a):
                    rest = a.split("=", 1)[1] if a.startswith("--") and "=" in a else a[a.index("S") + 1:] \
                        if not a.startswith("--") else ""
                    body = rest or (g.words[j + 1] if j + 1 < len(g.words) else "")
                    out.extend(segments(" ".join([body, *g.words[j + 2 - bool(rest):]]), depth + 1))
                    break
    return out


ASSIGN = re.compile(r"[A-Za-z_][A-Za-z0-9_]*\+?=")
KEYWORDS = {"if", "then", "else", "elif", "fi", "do", "done", "while", "until", "!", "{", "}",
            "time"}
DATA_HEADS = {"for", "case", "select", "in", "esac"}  # the rest of the segment is data
# The options of a wrapper that take the next word as their value.
WRAPPER_VALUES = {"env": {"-u", "--unset", "-C", "--chdir", "-P"},
                  "timeout": {"-s", "--signal", "-k", "--kill-after"},
                  "gtimeout": {"-s", "--signal", "-k", "--kill-after"},
                  "xargs": {"-I", "-J", "-L", "-n", "-P", "-R", "-S", "-s", "-d", "-E", "-a"},
                  "nice": {"-n"}, "caffeinate": {"-t", "-w"}, "stdbuf": {"-i", "-o", "-e"},
                  "sudo": {"-u", "-g", "-C", "-D", "-h", "-p", "-r", "-t", "-U"}}
# env options whose value is a command line of its own.
ENV_SPLIT = re.compile(r"-[a-zA-Z0-9]*S|--split-string(?:=|$)")
# The variables a helper call may set besides F (FACTORY_BUDGET_LIMITS and
# FACTORY_HOST: the owner's pacing knobs in `factory --help`).
HELPER_VARS = re.compile(r"(?:F|FACTORY_BUDGET_LIMITS|FACTORY_HOST)=")
WRAPPERS = {"env", "command", "builtin", "nohup", "time", "nice", "exec", "sudo", "caffeinate",
            "timeout", "gtimeout", "xargs", "stdbuf", "arch"}
# Commands that only read, print or filter (no writes or programs run with
# the options they are given here: sort -o, rg --pre and tee are not).
READERS = {"cat", "head", "tail", "grep", "egrep", "fgrep", "rg", "jq", "wc", "ls", "stat",
           "file", "cmp", "diff", "shasum", "sha256sum", "md5", "md5sum", "od", "hexdump",
           "strings", "readlink", "realpath", "basename", "dirname", "less", "more", "test",
           "[", "[[", "cd", "pushd", "popd", "pwd", "echo", "printf", "true", "false", "sort",
           "cut", "tr", "nl", "column", "tac", "seq", "date", "sleep", "which", "type", ":",
           "wait", "exit", "uniq", "fold", "paste", "expand", "comm", "join"}
GIT_READS = {"status", "log", "show", "diff", "rev-parse", "ls-files", "describe", "merge-base",
             "branch", "remote", "cat-file", "rev-list", "shortlog"}
GH_READS = {"view", "list", "checks", "diff", "status"}
EXECUTORS = re.compile(r"(?:python|pypy)[0-9.]*|node|nodejs|deno|bun|perl|ruby|php|lua|"
                       r"osascript|swift|tclsh|R|Rscript|julia|sh|bash|zsh|dash|ksh|fish|csh|"
                       r"tcsh|awk|gawk|nawk|mawk|sqlite3|eval|source|\.")
PYTHON = re.compile(r"python[0-9.]*")
GATE_NAMES = {"factory", "factory-related-tests", "factory-edit-check", "factory-owner-chat"}
BIN_SCRIPT = re.compile(r"(?:\.claude/factory|\.claude/plugins/\S*?/payload/factory)/bin/[\w.-]+$")
CLAUDE_RESUME = {"--resume", "-r", "--continue", "-c", "--session-id", "--fork-session"}
SHELLS = {"sh", "bash", "zsh", "dash", "ksh"}
GIT_VALUE_OPTS = {"-C", "--git-dir", "--work-tree", "--namespace"}


def command_at(words: list[str]) -> tuple[int, list[str]]:
    """(index of the command word, the NAME=value words before it, env's
    included). The index is len(words) when there is none (only
    assignments, or a for/case head), and env's own when it runs a command
    line it holds (env -S)."""
    k, assigns = 0, []
    while k < len(words):
        w = words[k]
        if w in DATA_HEADS:
            return len(words), assigns
        if w in KEYWORDS:
            k += 1
        elif ASSIGN.match(w):
            assigns.append(w)
            k += 1
        elif os.path.basename(w) in WRAPPERS:
            base, at = os.path.basename(w), k
            values = WRAPPER_VALUES.get(base, set())
            k += 1
            while k < len(words):
                a = words[k]
                if base == "env" and ENV_SPLIT.match(a):
                    return at, assigns
                if a == "--":
                    k += 1
                    break
                if a in values:
                    k += 2
                elif a.startswith("-") or re.fullmatch(r"[0-9.]+[smhd]?", a):
                    k += 1
                elif base == "env" and ASSIGN.match(a):
                    assigns.append(a)
                    k += 1
                else:
                    break
        else:
            return k, assigns
    return k, assigns


def runs_gate(words: list[str], k: int) -> bool:
    """Does the command at k run the helper, a gate script, or another script
    from the factory's bin folder (which may run the helper)?"""
    if k >= len(words):
        return False
    w = words[k]
    if w in ("F", "$F", "${F}"):
        return True
    if PYTHON.fullmatch(os.path.basename(w)) or os.path.basename(w) in SHELLS:
        rest = [a for a in words[k + 1:] if not a.startswith("-")]
        if not rest:
            return False
        w = rest[0]
    return os.path.basename(w) in GATE_NAMES or bool(BIN_SCRIPT.search(w))


def _reader(words: list[str], k: int) -> bool:
    base = os.path.basename(words[k])
    if base not in READERS:
        return False
    args = words[k + 1:]
    if base == "sort" and any(re.match(r"-[a-zA-Z]*o|--(?:output|compress-program)", a)
                              for a in args):
        return False  # sort -o writes; --compress-program runs a program
    if base == "rg" and any(a.startswith("--pre") and not a.startswith("--pre-glob") for a in args):
        return False  # rg --pre runs a program on each file
    if base == "uniq" and len([a for a in args if not a.startswith("-")]) > 1:
        return False  # uniq in out writes out
    return True


def _holds_line(words: list[str], k: int) -> bool:
    """env -S '<command line>': segments() reads that line as segments of
    their own, which the rules judge; env itself only runs it."""
    return k < len(words) and os.path.basename(words[k]) == "env"


def _sets_f(words: list[str], k: int) -> bool:
    """`export F=<path>`, `export F` or `unset F`: the same as `F=<path>`."""
    return (k < len(words) and os.path.basename(words[k]) in ("export", "unset")
            and all(re.fullmatch(r"F(?:=.*)?", a, re.S) for a in words[k + 1:]))


def _beside_gate(words: list[str], k: int) -> bool:
    """May this command run in the same call as the helper? Readers, the
    helper itself, F=..., and git and gh reads."""
    if k >= len(words):
        return True
    if runs_gate(words, k) or _reader(words, k) or _holds_line(words, k):
        return True
    base, args = os.path.basename(words[k]), words[k + 1:]
    if base in ("export", "unset"):
        return _sets_f(words, k)
    if base == "set":
        return all(re.fullmatch(r"[+-][a-zA-Z]+|pipefail|errexit|nounset|xtrace", a) for a in args)
    if base == "git":
        sub, skip = "", False
        for a in args:
            if skip:
                skip = False
            elif a in GIT_VALUE_OPTS:
                skip = True
            elif not a.startswith("-"):
                sub = a
                break
        return (sub in GIT_READS and not any(a.startswith(("-c", "--output", "--ext-diff",
                                                           "--config", "--exec-path", "-o"))
                                                 for a in args))
    if base == "gh":
        plain = [a for a in args if not a.startswith("-")]
        if any(a.startswith(("-O", "--output", "-D", "--dir", "--input")) for a in args):
            return False
        return bool(plain) and (plain[0] == "api" or (
            len(plain) >= 2 and plain[0] in ("pr", "issue", "run", "repo") and plain[1] in GH_READS))
    return False


def _writes(op: str, target: str) -> bool:
    if op in ("<", "<<", "<<-", "<<<"):
        return False
    if op in (">&", "<&") and re.fullmatch(r"[0-9]+-?|-", target):
        return False  # 2>&1
    return target not in ("/dev/null", "/dev/stdout", "/dev/stderr", "/dev/tty")


def _loose(text: str) -> str:
    """Quotes and backslashes dropped: `gate-"priv"ate/k\\ey`."""
    return re.sub(r"[\"'\\]", "", text)


def _mentions(text: str) -> bool:
    return bool(GATE_PLACE.search(text))


def bash_reason(command: str) -> str | None:
    """Why gh-guard refuses this Bash call before its own checks, or None."""
    if KEY_READ.search(_loose(command)):
        return ("Blocked a command that reads a factory key (gate-private/key or the verify "
                "record key, GOO-880): only the hooks and the helper read them.")
    # The gate rules need the lock: outside a plugin (the payload's tests, a
    # hand install) nothing else checks the gate files either.
    gates = plugin_root() is not None
    call = bool(GATE_CALL.search(command))
    named = gates and (call or _mentions(command))
    if named or "claude" in command:
        try:
            segs = segments(command)
        except (Unparsed, RecursionError, StopIteration) as e:
            if named or re.search(r"\bclaude\b.*--(?:agent|resume|continue|session-id)",
                                  command, re.S):
                return (f"Blocked a command the guard cannot read ({e}) that runs or names a "
                        "factory gate (GOO-880): write it in plain Bash, one command per call.")
            segs = []
        why = one_call_reason(segs, gates)
        if why:
            return why
    if call and gates:
        probs = gate_problems()
        if probs:
            return gate_refusal(probs)
    return None


ONE_CALL_HINT = ("Run the factory helper in a Bash call of its own (cd, readers such as cat, "
                 "grep, jq, head and tail, and git or gh reads may join it); write files with "
                 "the Write tool or in an earlier call.")


def one_call_reason(segs: list[Seg], gates: bool = True) -> str | None:
    """The one-call rules (GOO-880): no nested Claude session as a factory
    role or in a job's session; and with `gates`, a call that runs the
    helper or a gate does nothing else that could write, and a call that
    names a gate's folder does so only in a plain read."""
    gate = False
    for g in segs:
        k, _ = command_at(g.words)
        if k < len(g.words) and os.path.basename(g.words[k]) == "claude":
            args = g.words[k + 1:]
            agent = any(a.startswith(("--agent", "--agents")) for a in args)
            resume = any(a.split("=", 1)[0] in CLAUDE_RESUME
                         or (re.fullmatch(r"-[A-Za-z]{2,}", a) and set(a[1:]) & {"r", "c"})
                         for a in args)
            if (agent and any("factory-" in a for a in args)) or resume:
                return ("Blocked a nested Claude session started from Bash as a factory role or "
                        "in an existing session (--agent factory-*, --agents, --resume, "
                        "--continue, --session-id; GOO-880): roles run as subagents only.")
        gate = gate or runs_gate(g.words, k)
    if not gates:
        return None
    near = gated = False
    for g in segs:
        k, assigns = command_at(g.words)
        run = runs_gate(g.words, k)
        words = g.words[k + 1:] if run else [] if _holds_line(g.words, k) else g.words
        base = os.path.basename(g.words[k]) if k < len(g.words) else ""
        if base in ("git", "gh"):  # a message, title or body with blanks is text
            words = [w for w in words if not re.search(r"\s", w)]
        named = (any(_mentions(w) for w in words) or any(_mentions(t) for _, t in g.redirs)
                 or (near and any(NEAR_WORD.match(w) for w in g.words[k + 1:])))
        if EXECUTORS.fullmatch(base) and any(_mentions(b) for _, b in g.bodies):
            named = True
        reads = (k >= len(g.words) or run or _reader(g.words, k) or _sets_f(g.words, k)
                 or _holds_line(g.words, k))
        writes = [t for op, t in g.redirs if _writes(op, t)]
        others = [a for a in assigns if not HELPER_VARS.match(a)]
        if (named or gated) and (not reads or writes or others):
            return ("Blocked a Bash call that names a factory gate's folder (~/.claude/factory/bin "
                    "or lib, the plugin's folder, or gate_integrity) other than in a plain read "
                    "(GOO-880): read it with cat, grep or head, and never write there.")
        if base in ("cd", "pushd") and len(g.words) > k + 1:
            dest = g.words[k + 1]
            gated = gated or _mentions(dest)
            near = bool(NEAR.search(dest))
        if gate:
            if writes or others or not _beside_gate(g.words, k):
                what = (f"writes {writes[0].replace(SUB, '$(...)')}" if writes
                        else f"sets {others[0].split('=')[0]}" if others
                        else f"runs {g.words[k]}")
                return (f"Blocked a Bash call that runs the factory helper or a gate script and "
                        f"also {what} (GOO-880): a call that runs a gate may not change files, "
                        f"since it could swap the gate after the check. {ONE_CALL_HINT}")
    return None


def guard(run, name: str = "gh-guard", time_left=None) -> int:
    """The entry of gh-guard: refuse the call when it reads a key, breaks a
    one-call rule, or may run a gate while the gate files differ from the
    lock; else hand the same input to the guard's own main(). An error or
    the deadline refuses a call that runs or names a gate, and hands the
    rest to main(). time_left: the seconds left of the caller's deadline;
    the timer is the smaller of it and DEADLINE."""
    raw = sys.stdin.read()
    why, old = None, None
    try:
        try:
            old = _arm(DEADLINE if time_left is None else min(DEADLINE, time_left()))
            why = _decide(raw)
        finally:
            _disarm(old)
    except (Exception, _Late) as e:
        _disarm(old)
        why = _error_reason(raw, e)
    sys.stdin = io.StringIO(raw)
    if why:
        print(json.dumps({"hookSpecificOutput": {
            "hookEventName": "PreToolUse",
            "permissionDecision": "deny",
            "permissionDecisionReason": why,
        }}))
        return 0
    return run()


def _decide(raw: str) -> str | None:
    try:
        data = json.loads(raw)
    except ValueError:
        return None  # unreadable input: the guard's own rules decide
    if not isinstance(data, dict) or data.get("tool_name") in FILE_TOOLS:
        return None
    ti = data.get("tool_input")
    cmd = ti.get("command") if isinstance(ti, dict) else None
    return bash_reason(cmd) if isinstance(cmd, str) else None


def _error_reason(raw: str, e: BaseException) -> str | None:
    try:
        risky = (GATE_CALL.search(raw) or _mentions(raw)
                 or KEY_READ.search(_loose(raw)))
    except BaseException:
        risky = True
    if not risky:
        return None
    late = isinstance(e, _Late)
    return (f"Blocked a call that runs or names a factory gate: the gate check "
            f"{'did not finish in time' if late else 'hit an internal error'} "
            f"({type(e).__name__}; GOO-880). Run the helper in a short call of its own.")


class _Late(BaseException):
    """Raised by the alarm at DEADLINE: no `except Exception` swallows it."""


class Watch:
    """GOO-1221: a second way to raise SIGALRM at the deadline. macOS 27.2.1
    can let a timer expire and never deliver its signal. A thread waits as
    long and signals the thread that armed it. gh-guard, linear-guard and
    lib/gate_integrity.py hold the same class: each must run on its own."""

    def __init__(self, seconds: float) -> None:
        self.live, self.over, self.sending = True, threading.Event(), threading.Lock()
        self.seconds = seconds

    def start(self) -> None:
        """Apart from __init__: the signal may come before this returns, and
        _WATCH must hold this object by then."""
        try:
            threading.Thread(target=self._wait, args=(threading.get_ident(), self.seconds), daemon=True).start()
        except RuntimeError:  # no thread to be had: the timer alone
            pass

    def _wait(self, armed_by: int, seconds: float) -> None:
        if not self.over.wait(seconds):
            with self.sending:
                if self.live:
                    signal.pthread_kill(armed_by, signal.SIGALRM)

    def spend(self) -> bool:
        """True for the first caller only: the timer and the thread may both
        fire, and a late signal must not raise again."""
        live, self.live = self.live, False
        return live

    def stop(self) -> None:
        """After this no signal of the thread is on its way."""
        self.live = False
        self.over.set()
        with self.sending:
            pass


_WATCH: list = [None]  # the armed deadline's Watch


def _alarm(signum, frame):
    if _WATCH[0] is None or _WATCH[0].spend():
        raise _Late(f"no verdict after {DEADLINE} s")


def _arm(seconds: float = DEADLINE):
    try:
        old = signal.signal(signal.SIGALRM, _alarm)
    except (ValueError, AttributeError, OSError):
        return None
    _WATCH[0] = Watch(max(seconds, 0.001))
    try:
        _WATCH[0].start()
        signal.setitimer(signal.ITIMER_REAL, max(seconds, 0.001))
    except BaseException:  # the deadline came already: the caller has no `old`
        _disarm(old)
        raise
    return old


def _disarm(old) -> None:
    if old is None:
        return
    _WATCH[0].stop()
    try:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, old)
    except (ValueError, OSError):
        pass


# ---------------------------------------------------------------- writers --


def gate_key(factory: Path | None = None, create: bool = False) -> bytes | None:
    """The signing key, or None when it is absent (and not to be made), not
    a regular file of this user's, readable by others, or not 32 bytes."""
    folder = factory_dir(factory) / PRIVATE
    path = folder / "key"
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        if not create:
            return None
        try:
            folder.mkdir(mode=0o700, parents=True, exist_ok=True)
            # Made aside and linked in: two writers at once agree on one key.
            tmp = folder / f".key.{os.getpid()}.{os.urandom(4).hex()}.tmp"
            wfd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
            with os.fdopen(wfd, "wb") as fh:
                fh.write(os.urandom(KEY_BYTES))
            try:
                os.link(tmp, path)
            except FileExistsError:
                pass
            finally:
                os.unlink(tmp)
            fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        except OSError:
            return None
    except OSError:
        return None
    with os.fdopen(fd, "rb") as fh:
        st = os.fstat(fh.fileno())
        if (not stat.S_ISREG(st.st_mode) or st.st_uid != os.getuid()
                or st.st_mode & 0o077):
            return None
        key = fh.read(KEY_BYTES + 1)
    return key if len(key) == KEY_BYTES else None


def _mac(key: bytes, body: dict) -> str:
    text = json.dumps(body, sort_keys=True, separators=(",", ":"))
    return hmac.new(key, text.encode(), hashlib.sha256).hexdigest()


def binding_path(job: str, rel: str, factory: Path | None = None) -> Path:
    return factory_dir(factory) / PRIVATE / job / (rel.replace("/", "--") + ".json")


def record_path(job: str, rel: str, factory: Path | None = None) -> Path:
    return factory_dir(factory) / "jobs" / job / rel


def bind(job: str, rel: str, writer: str, factory: Path | None = None, *,
         expected_sha: str | None = None, **meta) -> bool:
    """Note, signed, that `writer` wrote the record's current content. False
    when the record or the key cannot be read, or the note not written."""
    if not JOB_ID.fullmatch(job or "") or not RECORD.fullmatch(rel or ""):
        return False
    sha = file_state(record_path(job, rel, factory))
    if expected_sha is not None and sha != expected_sha:
        return False
    key = gate_key(factory, create=True)
    if not SHA.fullmatch(sha) or key is None:
        return False
    body = {"v": 1, "job": job, "path": rel, "sha256": sha, "writer": writer,
            "at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            **{k: str(v)[:100] for k, v in meta.items() if v}}
    body["mac"] = _mac(key, body)
    out = binding_path(job, rel, factory)
    try:
        out.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        tmp = out.with_name(f".{out.name}.{os.getpid()}.{os.urandom(4).hex()}.tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, "w") as fh:
            fh.write(json.dumps(body, sort_keys=True) + "\n")
        os.replace(tmp, out)
    except OSError:
        return False
    return True


def binding(job: str, rel: str, factory: Path | None = None,
            sha: str | None = None) -> tuple[dict | None, str]:
    """(the signed note on the record's content, "") or (None, why the record
    has no writer). `sha` is the sha256 of the bytes the caller judged; the
    file is hashed again only without it. Never raises."""
    try:
        return _binding(job, rel, factory, sha)
    except Exception as e:
        return None, f"the writer note cannot be read ({type(e).__name__})"


def _binding(job: str, rel: str, factory: Path | None, sha: str | None) -> tuple[dict | None, str]:
    if not JOB_ID.fullmatch(job or "") or not RECORD.fullmatch(rel or ""):
        return None, "not a gate record"
    key = gate_key(factory)
    if key is None:
        return None, f"no usable signing key ({PRIVATE}/key)"
    try:
        fd = os.open(binding_path(job, rel, factory), os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as fh:
            body = json.loads(fh.read(64 * 1024))
    except FileNotFoundError:
        return None, "no writer was noted (written outside Write, Edit and MultiEdit?)"
    except (OSError, ValueError, RecursionError):
        return None, "the writer note cannot be read"
    # A note is flat: bind() writes no list or object values. A nested one is
    # read as unreadable on every Python, whether or not its json parser hits
    # the recursion limit first (3.12's does not at 5000 levels).
    if not isinstance(body, dict) or any(isinstance(v, (dict, list)) for v in body.values()):
        return None, "the writer note cannot be read"
    mac = body.pop("mac", None)
    if (not isinstance(mac, str) or not SHA.fullmatch(mac)
            or not hmac.compare_digest(mac.encode(), _mac(key, body).encode())):
        return None, "the writer note's signature does not match (changed outside the hook)"
    if body.get("job") != job or body.get("path") != rel:
        return None, "the writer note is for another record"
    now = sha if sha is not None else file_state(record_path(job, rel, factory))
    if now != body.get("sha256"):
        return None, "the file changed after its noted write"
    return body, ""


def role(agent_type) -> str:
    """The writer a hook input names: a factory role (factory-approver...)
    for a subagent of this plugin, `session` for the main session (no
    agent_type), else `other:<agent_type>`."""
    if not agent_type:
        return "session"
    m = ROLE.fullmatch(str(agent_type))
    return m.group(1) if m else f"other:{str(agent_type)[:60]}"


def record_rel(path: str, factory: Path | None = None) -> tuple[str, str] | None:
    """(job, record) when `path` names a gate record in a job folder, its
    folder resolved (the record itself is never followed)."""
    p = Path(path)
    if not p.is_absolute():
        return None
    try:
        rel = Path(os.path.realpath(p.parent), p.name).relative_to(
            os.path.realpath(factory_dir(factory) / "jobs"))
    except (OSError, ValueError):
        return None
    if len(rel.parts) < 2 or not JOB_ID.fullmatch(rel.parts[0]):
        return None
    name = "/".join(rel.parts[1:])
    return (rel.parts[0], name) if RECORD.fullmatch(name) else None


def record(data: dict, factory: Path | None = None) -> bool:
    """The PostToolUse hook: note who wrote a gate record. Never blocks."""
    if data.get("tool_name") not in ("Write", "Edit", "MultiEdit"):
        return False
    ti = data.get("tool_input")
    path = ti.get("file_path") if isinstance(ti, dict) else None
    hit = record_rel(path, factory) if isinstance(path, str) else None
    if not hit:
        return False
    return bind(*hit, role(data.get("agent_type")), factory, agent_id=data.get("agent_id"),
                session=data.get("session_id"), tool=data.get("tool_name"))


def main(argv: list[str]) -> int:
    if argv[:1] == ["record"]:
        try:
            record(json.loads(sys.stdin.read()))
        except Exception:  # a note that fails leaves the record without a writer
            pass
        return 0
    if argv[:1] == ["check"]:
        probs = gate_problems()
        for p in probs:
            print(p)
        return 1 if probs else 0
    print("usage: gate_integrity.py record | check", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
