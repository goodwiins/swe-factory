# The helper's owner answers (GOO-882): decision questions (ask-marker,
# waiting), and answers from Linear, PR comments and chat (chat-pending,
# answers).
#
# A part of bin/factory, not a module: the helper runs this file in its own
# namespace when it loads its parts (HELPER_PARTS), as if the text stood
# there. Every name here is a name of the helper (F.<name>), and the code
# here calls any other part's names directly. Run the helper, not this file.
from __future__ import annotations

import datetime as dt
import errno
import fcntl
import hashlib
import json
import os
import re
import stat
import sys
import time
from pathlib import Path


# ------------------------------------------------ owner answers from chat --
# GAPS G4, the owner's choice of 2026-11-26 ("chat hook, no tap"): the hook
# bin/factory-owner-chat records an owner answer typed in chat (`owner: <job
# or GOO-n> <answer>`) or picked in an AskUserQuestion whose question carries
# `[owner-answer <job or GOO-n>]`, one JSON line per answer in
# owner-chat/<id>.jsonl. `answers` accepts a record only when the session
# transcript it names, under ~/.claude/projects/<project>/<session>.jsonl,
# holds the matching entry the harness wrote (a user prompt with exactly that
# text, or the AskUserQuestion tool result naming that answer), posts each
# new one once as a Linear `Owner:` comment (so every Mac sees it) and marks
# it used in owner-chat/<id>.used. Weaker than a Linear comment by the owner:
# a session that forges both a record and a transcript entry is not stopped
# here (the guards deny the forms policy.md lists; any other deliberate write is
# the residual risk policy.md states).
CLAUDE_PROJECTS = HOME / ".claude" / "projects"
OWNER_CHAT_NAME = "owner-chat"
CHAT_HOOK_REV = 1  # matched by HOOK_REV in bin/factory-owner-chat
CHAT_SESSION_ID = re.compile(r"[A-Za-z0-9-]{1,128}")
CHAT_RETRY = "Retry from a fresh owner session or answer on the job's Linear issue."
ESCALATED_LABEL = "factory-escalated"
CHAT_ID = r"(?:\d{4}-\d{2}-\d{2}-[a-z0-9](?:[a-z0-9-]{0,100}[a-z0-9])?|goo-\d{1,7})"
CHAT_PROMPT = re.compile(r"[ \t]*owner[ \t]*:[ \t]*(" + CHAT_ID + r")(?![a-z0-9-])[ \t]*(.*)",
                         re.I)
# Fix round 4: the marker carries the hash of the question it asks about
# (`F ask-marker <job>`), so an ask answer to an older question is rejected.
CHAT_MARKER = re.compile(r"\[owner-answer[ \t]+(" + CHAT_ID + r")(?:[ \t]+q=([0-9a-f]{12}))?\]",
                         re.I)
CHAT_SCAN_MAX = 512 * 1024 * 1024  # bytes of transcript read per record
# Fix round 4 (design review D-e): the hook writes its record when the
# harness writes the entry; a record more than this far from its entry was
# not written for that entry.
CHAT_RECORD_WINDOW = 60.0
# The last line of every comment `answers` posts (fix round 4: `ref` names
# the record, so a rerun after a crash finds the comment by it even when
# Linear rewrote the body on save).
# GOO-889: the host part may hold `,`, `(` or `)` (a Mac's name as host()
# gives it); the stamp after it ends the match.
CHAT_TRAILER = re.compile(r"^\(from chat, .+?, [0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9:]{8}Z(?:, q=[0-9a-f]{12})?"
                          r"(?:, ref ([0-9a-f]{12}))?\)$")
# GOO-898: the same trailer anywhere in the body, its host part across lines
# (helpers before GOO-898 wrote host() as it was, line breaks included).
# Review of #73: only where a line starts with it, so a written answer that
# quotes a chat answer (`> (from chat, ...)`, or inline) stays written.
CHAT_TRAILER_ANY = re.compile(r"^[ \t]*" + CHAT_TRAILER.pattern[1:-1], re.S | re.M)
# GOO-821: the line `chat_post` puts above the trailer, naming the
# conversation the answer came from (chat_link). An audit aid for the owner on
# Linear, not evidence: it grants nothing, and `F answers` leaves it out of
# answers.md and of what it prints (sessions copy those into commits and PR
# bodies, which never carry a session link). Only that line: directly above
# the trailer, naming a Remote Control page or a `claude --resume`.
CHAT_LINK_LINE = re.compile(r"^[ \t]*Conversation:[^\n]*(?:claude\.ai/code/|--resume)[^\n]*\n+"
                            r"(?=[ \t]*\\*\(from chat, )", re.M)
# GOO-898: Markdown backslash escapes Linear may add on save (`\(`, `\)`,
# `\_`, `\*`, `\[`, ...): any run of backslashes before ASCII punctuation.
# Removed only to read the trailer, which only ever makes an answer chat-tier.
MD_ESCAPE = re.compile(r"\\+(?=[!-/:-@\[-`{-~])")


def owner_chat_dir() -> Path:
    return FACTORY / OWNER_CHAT_NAME


def chat_question(d: dict) -> str | None:
    """The job's question: decision.md's `## For the human` on this Mac."""
    dec = JOBS / d["id"] / "decision.md"
    try:
        text = dec.read_text() if dec.is_file() else ""
    except OSError:
        return None
    q = section(text, "For the human")
    return q or None


def chat_qhash(question: str | None) -> str | None:
    return hashlib.sha256(question.strip().encode()).hexdigest()[:12] if question else None


def chat_only(text: str) -> bool:
    """An answers.md whose every owner answer came from chat."""
    body = section(text, "The owner answered")
    heads = re.findall(r"(?m)^###[ \t]+(.*)$", body or "")
    return bool(heads) and all("(from chat)" in h for h in heads)


def cmd_ask_marker(job: str, *, question: bool = False) -> None:
    """The marker for an AskUserQuestion about the job's current question."""
    d = load(job)
    text = chat_question(d)
    h = chat_qhash(text)
    if not h:
        die(f"job {job} has no `## For the human` question in decision.md on this Mac")
    ident = job
    if question:
        if escalation_kind(d) == "SENSITIVE":
            die("A SENSITIVE decision needs the owner's terminal. Do not ask in chat.")
        if not waits_on_owner(d):
            die("This job is no longer waiting for an owner answer. Skip it.")
        # The collector accepts a Linear id only when it names a single job.
        # Keep the full id if that cannot be established.
        issue = d.get("linear")
        if isinstance(issue, str) and re.fullmatch(r"GOO-\d{1,7}", issue):
            try:
                if [s["id"] for s in STORE.list() if s.get("linear") == issue] == [job]:
                    if [s["id"] for s in cached_jobs() if s.get("linear") == issue] == [job]:
                        ident = issue
            except StoreError:
                pass
        print(text)
    print(f"[owner-answer {ident} q={h}]")


def chat_dialog_problem(asked: str) -> str | None:
    """Check the question before display. Local reads only. The collector
    independently verifies the answer, transcript and current decision."""
    markers = list(CHAT_MARKER.finditer(asked))
    if not markers:
        return None
    if len(markers) != 1 or not markers[0].group(2):
        return "Use one current marker with its question hash."
    marker = markers[0]
    job = chat_id(marker.group(1))
    if job.startswith("GOO-"):
        matches = [d["id"] for d in cached_jobs() if d.get("linear") == job]
        if len(matches) != 1:
            return "This issue does not identify one local job. Use the full job marker."
        job = matches[0]
    if not re.fullmatch(CHAT_ID, job) or job.startswith("GOO-"):
        return "Cannot identify the local decision."
    cached = read_local(job).get("cache") or {}
    if cached.get("kind") == "SENSITIVE" or escalation_kind({"id": job}) == "SENSITIVE":
        return "SENSITIVE decision. Omit this question and use the owner's terminal."
    if cached.get("phase") and not waits_on_owner({**cached, "id": job}):
        return "This job is no longer waiting for an answer. Omit it."
    question = chat_question({"id": job})
    if not question or marker.group(2).lower() != chat_qhash(question):
        return "This decision is missing or its question has changed."
    if chat_ask_text_problem(asked, question):
        return "Start with the decision's exact words. Put the issue number in the header."
    return None


def chat_id(text: str) -> str:
    """The canonical form of a record id: GOO-n upper case, a job id lower."""
    return text.upper() if text.lower().startswith("goo-") else text.lower()


def chat_prompt_parse(prompt) -> tuple[str, str] | None:
    """(id, answer text) of an `owner: <id> <answer>` prompt, else None.
    The first line holds the prefix and the id; the answer is the rest of
    it plus every later line. Same rule as bin/factory-owner-chat."""
    if not isinstance(prompt, str):
        return None
    first, nl, rest = prompt.partition("\n")
    m = CHAT_PROMPT.fullmatch(first.rstrip("\r"))
    if not m:
        return None
    text = (m.group(2) + (nl + rest if nl else "")).strip()
    return (chat_id(m.group(1)), text) if text else None


def chat_sha(rec: dict) -> str:
    """The sha256 the hook records: of the exact prompt, or of the exact
    question, a newline and the exact answer (then a newline and the notes,
    when there are notes)."""
    if rec.get("source") == "prompt":
        body = rec.get("prompt")
    else:
        notes = rec.get("notes")
        body = f"{rec.get('question')}\n{rec.get('answer')}" + (f"\n{notes}" if notes else "")
    return hashlib.sha256(str(body).encode()).hexdigest()


class ChatStoreError(OSError):
    """The owner-chat store breaks the hook's rules (fix round 5)."""


def _chat_dir_fd(create: bool = False) -> int | None:
    """Fix round 5 (review 4.3, minor): owner-chat/ held to the hook's
    rules. An fd of the folder, opened one component at a time from the
    folder above ~/.claude without following a link: ~/.claude,
    ~/.claude/factory and owner-chat are each a real folder, and owner-chat
    is mode 0700 and owned by this user. None when owner-chat does not exist
    (and create is False). ChatStoreError says why otherwise."""
    fac = FACTORY
    flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(str(fac.parent.parent), os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
    except OSError as e:
        raise ChatStoreError(f"{fac.parent.parent} cannot be opened ({type(e).__name__})")
    try:
        for name in (fac.parent.name, fac.name, OWNER_CHAT_NAME):
            if create and name == OWNER_CHAT_NAME:
                try:
                    os.mkdir(name, 0o700, dir_fd=fd)
                except FileExistsError:
                    pass
            try:
                st = os.lstat(name, dir_fd=fd)
            except FileNotFoundError:
                os.close(fd)
                return None  # no store (owner-chat or a parent missing)
            if stat.S_ISLNK(st.st_mode) or not stat.S_ISDIR(st.st_mode):
                raise ChatStoreError(f"{name} is a link or not a folder (the hook writes only a "
                                     "real folder)")
            nxt = os.open(name, flags, dir_fd=fd)
            os.close(fd)
            fd = nxt
        st = os.fstat(fd)
        if stat.S_IMODE(st.st_mode) != 0o700 or st.st_uid != os.getuid():
            raise ChatStoreError(f"{OWNER_CHAT_NAME}/ is mode {stat.S_IMODE(st.st_mode):o} owned "
                                 f"by uid {st.st_uid} (the hook's folder is 0700 and this user's)")
        return fd
    except ChatStoreError:
        os.close(fd)
        raise
    except OSError as e:
        os.close(fd)
        raise ChatStoreError(f"{OWNER_CHAT_NAME}/ cannot be opened without following a link "
                             f"({type(e).__name__})")


def chat_store_problem() -> str | None:
    """Why the owner-chat store breaks the hook's rules, or None (also when
    there is no store)."""
    try:
        fd = _chat_dir_fd()
    except ChatStoreError as e:
        return str(e)
    if fd is not None:
        os.close(fd)
    return None


def chat_read(name: str) -> str | None:
    """The text of owner-chat/<name>, or None when it does not exist. Fix
    round 5: opened without following a link, and only a regular file with
    one name (no hard link elsewhere) owned by this user is read;
    ChatStoreError otherwise."""
    fd = _chat_dir_fd()
    if fd is None:
        return None
    try:
        try:
            f = os.open(name, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
                        | getattr(os, "O_NONBLOCK", 0), dir_fd=fd)
        except FileNotFoundError:
            return None
        except OSError as e:
            raise ChatStoreError(f"{name} is a link or cannot be opened ({type(e).__name__})")
    finally:
        os.close(fd)
    try:
        st = os.fstat(f)
        if not stat.S_ISREG(st.st_mode) or st.st_nlink != 1 or st.st_uid != os.getuid():
            raise ChatStoreError(f"{name} is not a regular file with one name owned by this user "
                                 f"(links {st.st_nlink}; the hook writes only such a file)")
        with os.fdopen(f, "rb", closefd=False) as fh:
            return fh.read().decode("utf-8", errors="replace")
    finally:
        os.close(f)


def chat_records(ident: str) -> list[dict]:
    """Every line of owner-chat/<ident>.jsonl: {line, key, rec|None}. Fix
    round 5: a store or file that breaks the hook's rules gives one row with
    `bad` (the reason), which chat_problem rejects."""
    name = f"{ident}.jsonl"
    try:
        text = chat_read(name)
    except ChatStoreError as e:
        return [{"file": name, "line": 0, "key": None, "rec": None, "bad": str(e)}]
    except OSError:
        return []
    lines = text.splitlines() if text is not None else []
    out = []
    for n, line in enumerate(lines, 1):
        if not line.strip():
            continue
        try:
            rec = json.loads(line)
        except ValueError:
            rec = None
        out.append({"file": name, "line": n, "key": hashlib.sha256(line.encode()).hexdigest(),
                    "rec": rec if isinstance(rec, dict) else None})
    return out


def chat_used(ident: str) -> dict[str, dict]:
    """The used sidecar: record key -> its latest state ({"label": ...}).
    Fix round 5: ChatStoreError when it breaks the hook's rules (the caller
    then takes none of the id's records)."""
    out: dict[str, dict] = {}
    try:
        text = chat_read(f"{ident}.used")
    except ChatStoreError:
        raise
    except OSError:
        return out
    for line in (text or "").splitlines():
        try:
            e = json.loads(line)
        except ValueError:
            continue
        if isinstance(e, dict) and isinstance(e.get("key"), str):
            out[e["key"]] = {**out.get(e["key"], {}), **e}
    return out


def chat_mark(ident: str, entry: dict) -> None:
    """Append one line to the used sidecar (0600 in a 0700 folder). Fix
    round 5: through the folder's fd (_chat_dir_fd: no link anywhere)."""
    FACTORY.mkdir(parents=True, exist_ok=True)
    dfd = _chat_dir_fd(create=True)
    try:
        fd = os.open(f"{ident}.used", os.O_WRONLY | os.O_CREAT | os.O_APPEND
                     | getattr(os, "O_NOFOLLOW", 0), 0o600, dir_fd=dfd)
    finally:
        os.close(dfd)
    try:
        os.fchmod(fd, 0o600)
        os.write(fd, (json.dumps(entry) + "\n").encode())
    finally:
        os.close(fd)


class chat_lock:
    """Fix round 3: an exclusive lock on owner-chat/<id>.lock (0600, no
    links) for the job id and its Linear id, sorted, held around reading the
    used sidecar and posting (chat_answers, chat_post). Two `F answers` runs
    on one job (the orchestrator, the review loop, the session the hook told)
    then never both post one answer. No lock when neither id has records, so
    a job without chat answers creates no owner-chat folder."""

    def __init__(self, d: dict):
        self.ids = sorted({d["id"]} | ({d["linear"]} if d.get("linear") else set()))
        self.fds: list = []

    def __enter__(self):
        import fcntl
        folder = owner_chat_dir()
        if not any(os.path.lexists(folder / f"{i}.jsonl") for i in self.ids):
            return self
        # Fix round 5: through the folder's fd; a store that breaks the hook's
        # rules takes no lock (chat_answers rejects every record in it).
        try:
            dfd = _chat_dir_fd()
        except ChatStoreError:
            return self
        if dfd is None:
            return self
        try:
            for ident in self.ids:
                fd = os.open(f"{ident}.lock", os.O_RDWR | os.O_CREAT
                             | getattr(os, "O_NOFOLLOW", 0), 0o600, dir_fd=dfd)
                self.fds.append(fd)
                os.fchmod(fd, 0o600)
                fcntl.flock(fd, fcntl.LOCK_EX)
        except BaseException:
            self.__exit__()
            raise
        finally:
            os.close(dfd)
        return self

    def __exit__(self, *exc):
        for fd in self.fds:
            os.close(fd)  # closing releases the lock
        self.fds = []
        return False


def transcript_entries(path: str):
    """The transcript's JSON entries, one per line; bad lines skipped. Fix
    round 5 (review 4.3, minor): opened without following a link, and read
    only as a regular file with one name (OSError otherwise): a hard link is
    a second name a session can append through."""
    fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0))
    st = os.fstat(fd)
    if not stat.S_ISREG(st.st_mode) or st.st_nlink != 1:
        os.close(fd)
        raise OSError(errno.EMLINK, "transcript is not a regular file with one name")
    size = 0
    with open(fd, encoding="utf-8", errors="replace") as fh:
        for line in fh:
            size += len(line)
            if size > CHAT_SCAN_MAX:
                return
            try:
                e = json.loads(line)
            except ValueError:
                continue
            if isinstance(e, dict):
                yield e


def _harness_user_entry(e: dict, sid: str) -> bool:
    """A main-session user entry the harness wrote (not a subagent's, not a
    meta or compact entry). Fix round 4: its sessionId is the record's (a
    missing one rejects) and it has no agentId."""
    return (e.get("type") == "user" and not e.get("isSidechain") and not e.get("isMeta")
            and not e.get("isCompactSummary") and "agentId" not in e
            and e.get("sessionId") == sid
            and (e.get("message") or {}).get("role") == "user")


def _typed_by_a_person(e: dict) -> str | None:
    """Why a prompt entry was not typed by a person, or None. The harness
    marks a prompt the owner typed (or queued) with origin.kind "human" in
    every entry point (cli, claude-desktop, claude-vscode, sdk-cli), but also
    a `claude --bg` command-line prompt (fix round 3: _not_interactive); a
    `claude -p` or Agent SDK prompt has turnOrigin "sdk" and no origin, a
    scheduled, synthetic, continued or notification turn its own turnOrigin
    (fix round 1: such a prompt is never an owner answer)."""
    kind = (e.get("origin") if isinstance(e.get("origin"), dict) else {}).get("kind")
    turn = e.get("turnOrigin")
    # Fix round 4: turnOrigin is required (every entry since 2.1.295 has it).
    if kind != "human" or turn != "human":
        return f"origin {kind or 'none'}, turnOrigin {turn or 'none'}"
    why = _not_interactive(e)
    if why:
        return why
    # Fix round 4.2 (review 4.2, minor): how the prompt reached the input
    # box. suggestion_accepted is a prompt the model wrote (Claude Code's
    # prompt suggestion) and the owner accepted with one key, which a
    # session can steer; an unknown or missing value rejects (fail closed).
    src = e.get("promptSource")
    if src not in CHAT_PROMPT_SOURCES.get(e.get("entrypoint"), ()):
        return (f"promptSource {src or 'none'} for entrypoint {e.get('entrypoint')} (not a "
                "prompt the owner typed or queued; suggestion_accepted is a model-written "
                "suggestion)")
    return None


# Fix round 3: the harness also marks origin "human" on the prompt given on a
# `claude --bg` command line (first prompt and `--resume` prompts), which any
# session can run. Fix round 4: only an interactive client counts, checked
# against this Mac's main transcripts (279, last 30 days, 2026-11-26; fields
# only, no text kept):
#   - every prompt the owner typed: origin.kind "human", turnOrigin "human"
#     (present on every entry since Claude Code 2.1.295), no sessionKind,
#     entrypoint cli, claude-desktop or claude-vscode;
#   - `claude --bg` (first and `--resume` prompts): sessionKind "bg",
#     entrypoint sdk-cli; `claude -p` and the Agent SDK: turnOrigin "sdk", no
#     origin, entrypoint sdk-cli;
#   - Remote Control (the phone or the desktop app driving a terminal
#     session): entrypoint sdk-cli, or none, with clientPlatform ios or
#     desktop_app. Rejected: that is the shape an SDK caller writes too. The
#     desktop app's own sessions are accepted (entrypoint claude-desktop, with
#     or without clientPlatform, ios included: a desktop session continued
#     from the phone);
#   - sessionKind: only absent or "bg" was ever seen; any value rejects.
# A missing field rejects (fail closed).
CHAT_ENTRYPOINTS = {"cli", "claude-desktop", "claude-vscode"}
# Fix round 4.2: the promptSource of each entry point's owner-typed prompts
# (same 279 transcripts, metadata only, 2026-11-26): cli typed (68) or queued
# (152); claude-desktop sdk (1088). Also seen: none on a slash command's
# command-message (never an `owner:` prompt) and suggestion_accepted (1).
# claude-vscode was not seen on this Mac: typed or queued as for cli, or sdk
# as for the desktop app (the extension drives Claude Code the way the app
# does); check at install on a Mac that uses it.
CHAT_PROMPT_SOURCES = {"cli": ("typed", "queued"), "claude-vscode": ("typed", "queued", "sdk"),
                       "claude-desktop": ("sdk",)}
# 2026-11-30 (the owner's decision): a slash command entered in an
# interactive terminal session (`/swe-factory --linear GOO-n`, `/loop
# /swe-factory next`) also counts, for an AskUserQuestion answered later in
# that session. Factory sessions start that way, and before this every ask
# answer in them rejected. Its entry: origin human, turnOrigin human,
# entrypoint cli, no sessionKind, no promptSource, and text in the harness's
# command form. The entry is the same whether the owner typed the command or
# a program sent it through herdr (`herdr agent prompt`): the GOO-485 and
# GOO-616 sessions were started by another Claude session that way, and
# factory-up's own `/loop` sends look the same. So this shows an interactive
# session, not that a person typed in it; the AskUserQuestion result's own
# checks are what show the owner answered. It never stands for an `owner:`
# prompt.
CHAT_SLASH = re.compile(r"<command-message>[^<\n]{1,200}</command-message>\s*"
                        r"<command-name>/[^<\s]{1,200}</command-name>")


def _interactive_slash_command(e: dict) -> bool:
    """A slash command entered in an interactive terminal session, typed or
    sent through herdr (CHAT_SLASH): counts as a person's prompt for an ask
    answer, never as an owner answer."""
    kind = (e.get("origin") if isinstance(e.get("origin"), dict) else {}).get("kind")
    if kind != "human" or e.get("turnOrigin") != "human" or _not_interactive(e):
        return False
    if e.get("entrypoint") != "cli" or e.get("promptSource") is not None:
        return False
    c = (e.get("message") or {}).get("content")
    return isinstance(c, str) and CHAT_SLASH.match(c) is not None


def _not_interactive(e: dict) -> str | None:
    """Why an entry is not from an interactive session the owner types in,
    or None."""
    if "sessionKind" in e:
        kind = e.get("sessionKind")
        return (f"sessionKind {kind} (a background session, `claude --bg`, which any "
                "session can start)" if kind == "bg" else f"sessionKind {kind}")
    ep = e.get("entrypoint")
    if ep in CHAT_ENTRYPOINTS:
        return None
    if not ep:
        return "no entrypoint (not an interactive client)"
    return (f"entrypoint {ep} (not an interactive client: sdk-cli is `claude -p`, the "
            "Agent SDK, `claude --bg` and Remote Control)")


# Fix round 4.1 (review 4.1, majors 2 and 3): the hook records the process
# chain above it (each process's `ps` command name and whether it is a
# Claude Code process; fix round 4.2: its real path and code signature too,
# which are what the checks read), from its parent up to the process launchd
# started.
# The Claude count alone missed two launches: a claude started with nohup or
# `( ... & )` is adopted by launchd once the launching shell exits (it then
# counts 1), and an SDK caller can set CLAUDE_CODE_ENTRYPOINT=claude-desktop
# and stamp origin human on its message (the desktop app's own shape).
# Checked on this Mac (2026-11-26, ps, names only): an owner session is
# `claude` under herdr's `-zsh` (herdr under launchd), or the desktop app's
# Claude Code binary under .../Helpers/disclaimer under the app's main
# process (under launchd); every `claude --bg` host is under launchd.
# So the session's Claude process must not have launchd as its parent, the
# top of the chain must be a host the owner types in (by its exact path),
# and the entry's entrypoint must be that host's: claude-desktop only under
# the desktop app (through disclaimer), cli only under a terminal (or VS
# Code's terminal), claude-vscode only under VS Code. A host not listed here
# (tmux or screen servers, other terminals) rejects: add its path to use it.
# Seen again on 2026-11-30 (the hook's recorded chains): the owner now starts
# herdr from a Ghostty window, so an owner session is `claude` under herdr's
# `-zsh`, then herdr (client and server, both ~/.local/bin/herdr), then the
# window's `-zsh`, /usr/bin/login and Ghostty. herdr is a listed host either
# way, so under a terminal it may also stand between the session and that
# terminal (chat_host): the same host, the same path-only match and residual.
CHAT_DESKTOP_APP = "/Applications/Claude.app/Contents/MacOS/Claude"
CHAT_DESKTOP_HELPER = "/Applications/Claude.app/Contents/Helpers/disclaimer"
CHAT_TERMINALS = ("/System/Applications/Utilities/Terminal.app/Contents/MacOS/Terminal",
                  "/Applications/iTerm.app/Contents/MacOS/iTerm2",
                  "/Applications/Ghostty.app/Contents/MacOS/ghostty")
CHAT_VSCODE = ("/Applications/Visual Studio Code.app/Contents/MacOS/Electron",
               "/Applications/Visual Studio Code.app/Contents/MacOS/Code",
               "/Applications/Cursor.app/Contents/MacOS/Cursor")
CHAT_EP_HOSTS = {"cli": ("terminal", "vscode"), "claude-desktop": ("desktop",),
                 "claude-vscode": ("vscode",)}
CHAT_CHAIN_MAX = 128
# Fix round 4.2 (review 4.2, major): every check below reads what the kernel
# says each process runs, never its `ps` name (argv[0], which any process
# sets: a link named cc, `exec -a`, os.execv). The hook records the real
# path of each executable (proc_pidpath) and the signature of the running
# code (/usr/bin/codesign on the pid, against Apple's roots), as (anchor,
# identifier, team): anchor "apple" is Apple's own code, "developer" a
# Developer ID chain whose leaf names the team. The session's own process
# must be Claude Code as Anthropic signs it. A host is matched by its real
# path and, where it has one, its vendor's signature. herdr is ad hoc
# signed: path only (a stated residual). Identities seen on this Mac
# (codesign, 2026-11-26): Claude Code (~/.local/share/claude/versions/* and
# the desktop app's claude-code copy), the desktop app and its disclaimer,
# Terminal, Ghostty, /usr/bin/login and the shells. iTerm2, VS Code and
# Cursor are not installed here: their team ids are pinned from the
# vendors' published signatures and must be checked at install on the Mac
# that uses them (a wrong pin rejects, it never accepts).
# GOO-1045: the hook reads the signatures within one time budget, the
# session's Claude Code process first. It does not read them for the
# processes matched here by path only at system paths (CHAT_SHELLS,
# CHAT_LOGIN: sig None), and reads only the identifier and team of herdr and
# the desktop session server (anchor None; the Claude count reads the
# identifier). A signature it could not read in time is recorded with
# "error": "timeout": it never matches and a chain holding one is never
# accepted. Where reading it could change the verdict, the reason says it
# ran out of time and that a retry when the Mac is less busy can work.
CHAT_CC_SIG = ("developer", "com.anthropic.claude-code", "Q6L2SF6YDW")
CHAT_SHELLS = ("/bin/zsh", "/bin/bash", "/bin/sh", "/bin/dash", "/bin/ksh", "/bin/tcsh",
               "/bin/csh")
CHAT_LOGIN = "/usr/bin/login"
CHAT_HOST_SIGS = {
    CHAT_DESKTOP_APP: ("developer", "com.anthropic.claudefordesktop", "Q6L2SF6YDW"),
    CHAT_DESKTOP_HELPER: ("developer", "disclaimer", "Q6L2SF6YDW"),
    CHAT_TERMINALS[0]: ("apple", "com.apple.Terminal", None),
    CHAT_TERMINALS[1]: ("developer", "com.googlecode.iterm2", "H7V7XYVQ7D"),
    CHAT_TERMINALS[2]: ("developer", "com.mitchellh.ghostty", "24VZTF6M5V"),
    CHAT_VSCODE[0]: ("developer", "com.microsoft.VSCode", "UBF8T346G9"),
    CHAT_VSCODE[1]: ("developer", "com.microsoft.VSCode", "UBF8T346G9"),
    CHAT_VSCODE[2]: ("developer", None, "VDXQ22DGB9"),
}


def chat_herdr() -> str:
    """herdr's path, the one terminal host matched by path only."""
    return str(HOME / ".local" / "bin" / "herdr")


# 2026-11-30 (the owner's decision): the desktop app on this Mac also runs
# its Claude Code sessions (~/.claude/remote/ccd-cli/<version>, signed by
# Anthropic) directly under ~/.claude/remote/srv/<40 hex>/server, a helper
# under launchd that is ad hoc signed (identifier a.out). Remote Control from
# the phone drives these sessions too. Accepted as the desktop host by path
# only, with the session directly under it: a stated residual, wider than
# herdr's, since a program a session puts at such a path passes and the
# desktop entry shape is one an SDK caller can write.
def chat_desktop_server(path: str) -> bool:
    """Is this the desktop app's session server (path only)?"""
    srv = re.escape(str(HOME / ".claude" / "remote" / "srv"))
    return re.fullmatch(srv + r"/[0-9a-f]{40}/server", path) is not None


def chat_terminals() -> tuple:
    """The terminal hosts: the listed apps and herdr at ~/.local/bin/herdr."""
    return CHAT_TERMINALS + (chat_herdr(),)


def _chat_sig_is(p: dict, want) -> bool:
    """The recorded signature is `want` (anchor, identifier or None for any,
    team or None); want None: no signature asked (path only)."""
    if want is None:
        return True
    anchor, ident, team = want
    s = p.get("sig")
    return isinstance(s, dict) and s.get("anchor") == anchor and s.get("error") is None \
        and (ident is None or s.get("id") == ident) and s.get("team") == team


def _chat_claude_like(p: dict) -> bool:
    """Any sign of Claude Code: its signature or identifier, the hook's own
    verdict, or a ps name or real path named claude (not the desktop app's
    main process). Counting more only rejects more."""
    s = p.get("sig") if isinstance(p.get("sig"), dict) else {}
    if p.get("claude") is True or s.get("id") == CHAT_CC_SIG[1]:
        return True
    for name in (p.get("comm") or "", p.get("path") or ""):
        if name in (CHAT_DESKTOP_APP,) or name.endswith("/Claude.app/Contents/MacOS/Claude"):
            continue
        base = name.rsplit("/", 1)[-1].split()
        if base and base[0].lower() in ("claude", "node", "bun"):
            return True
    return False


def _chat_name(p: dict) -> str:
    return Path(p.get("path") or p.get("comm") or "").name or repr(p.get("comm"))


def _chat_is_late(p) -> bool:
    """GOO-1045: the hook could not read this process's signature in time."""
    s = p.get("sig") if isinstance(p, dict) else None
    return isinstance(s, dict) and s.get("error") == "timeout"


def _chat_late(p: dict) -> str:
    """GOO-1045: the note for a signature the hook could not read in time,
    else ''. Added only where reading it could change the verdict."""
    if _chat_is_late(p):
        return ("; reading its code signature ran out of time (the Mac was busy), and a check "
                "that ran out of time never counts as signed: answer again when the Mac is less "
                "busy, a retry can work")
    return ""


def _chat_late_chain(chain, unread: bool = False) -> str | None:
    """GOO-1045: why a chain with a signature the hook could not read in
    time is not accepted, else None: an identifier it could not read may be
    Claude Code's, so the count of Claude processes is not known. unread
    (for a count): only entries whose identifier was not read either; one
    that was read already counts, and reading again cannot change that."""
    late = [p for p in chain if _chat_is_late(p) and not (unread and p["sig"].get("id"))] \
        if isinstance(chain, list) else []
    if not late:
        return None
    return (f"the hook could not read the code signature of {_chat_name(late[0])!r} in time, so "
            "it cannot tell how many Claude Code processes are above the session" + _chat_late(late[0]))


def chat_host(rec: dict) -> tuple[str | None, str | None]:
    """(host, None) for the recorded process chain (desktop, terminal or
    vscode), else (None, why). The chain, from the hook's parent up: the
    hook's shell (system shells only, at most 3), the session's Claude Code
    process (signed by Anthropic), then the host side: under the desktop app
    exactly disclaimer and the app, or nothing but the app's session server
    (~/.claude/remote/srv/<hash>/server); under a terminal or VS Code only system
    shells, /usr/bin/login and processes signed by the host's own vendor
    (under a terminal also herdr, itself a listed terminal host, started from
    that terminal's window), then the host, the process launchd started."""
    chain = rec.get("chain")
    if not isinstance(chain, list) or not chain or len(chain) > CHAT_CHAIN_MAX or not all(
            isinstance(p, dict) and isinstance(p.get("comm"), str)
            and isinstance(p.get("claude"), bool) for p in chain):
        return None, ("the hook did not record the process chain above the session (or ps "
                      "could not walk it to launchd)")
    if not all(isinstance(p.get("path"), str) and p["path"].startswith("/")
               and (p.get("sig") is None or isinstance(p.get("sig"), dict)) for p in chain):
        return None, ("the hook did not record each process's real executable path and "
                      "signature (fix round 4.2: ps names are argv[0], which any process sets)")
    n = sum(1 for p in chain if _chat_claude_like(p))
    i = 0
    while i < min(3, len(chain)) and chain[i]["path"] in CHAT_SHELLS \
            and not _chat_claude_like(chain[i]):
        i += 1
    if n != 1:
        # More reads only add Claude processes: out of time matters for 0,
        # and only where an identifier was not read.
        return None, ((n == 0 and _chat_late_chain(chain, unread=True))
                      or f"{n} Claude processes in the recorded process chain")
    if i == len(chain) or not _chat_claude_like(chain[i]):
        return None, ("the process that runs the hook's shell is not the session's Claude Code "
                      f"({_chat_name(chain[i]) if i < len(chain) else 'none'})")
    s = chain[i]
    if not _chat_sig_is(s, CHAT_CC_SIG):
        sig = s.get("sig") or {}
        if _chat_late(s):
            return None, ("the hook could not check in time that the session's process is Claude "
                          f"Code as Anthropic signs it (real path {_chat_name(s)!r})" + _chat_late(s))
        return None, ("the session's process is not Claude Code as Anthropic signs it (real "
                      f"path {_chat_name(s)!r}, signature {sig.get('id') or 'none'}/"
                      f"{sig.get('team') or 'no team'}/{sig.get('anchor') or 'not anchored'})")
    rest = chain[i + 1:]
    if not rest:
        return None, ("the session's Claude process has launchd as its parent (started with "
                      "nohup or & from a shell that has exited, not from a terminal or an app)")
    top, mid = rest[-1], rest[:-1]
    path = top["path"]
    if path == CHAT_DESKTOP_APP:
        if [p["path"] for p in mid] != [CHAT_DESKTOP_HELPER] or not _chat_sig_is(
                mid[0], CHAT_HOST_SIGS[CHAT_DESKTOP_HELPER]):
            at_helper = [p["path"] for p in mid] == [CHAT_DESKTOP_HELPER]
            return None, ("under the desktop app, but not started the way the app starts its "
                          "sessions (through Helpers/disclaimer)"
                          + (_chat_late(mid[0]) if at_helper else ""))
        kind = "desktop"
    elif chat_desktop_server(path):
        if mid:
            return None, ("under the desktop app's session server, but not started the way it "
                          f"starts its sessions (directly; {_chat_name(mid[0])!r} between)")
        kind = "desktop"
    elif path in chat_terminals():
        kind = "terminal"
    elif path in CHAT_VSCODE:
        kind = "vscode"
    else:
        return None, ("the session does not run under a terminal, the desktop app or VS Code "
                      f"that bin/factory lists (top process {_chat_name(top)!r})")
    want = CHAT_HOST_SIGS.get(path)
    if not _chat_sig_is(top, want):
        return None, (f"the top process runs {_chat_name(top)!r} from the listed path, but its "
                      "code signature is not that host's vendor's" + _chat_late(top))
    if kind != "desktop":
        team = want[2] if want else None
        for p in mid:
            if p["path"] in CHAT_SHELLS or p["path"] == CHAT_LOGIN:
                continue
            if team and _chat_sig_is(p, ("developer", None, team)):
                continue
            # herdr started from a terminal window: a listed host under
            # another, matched by real path as when it is the top.
            if kind == "terminal" and p["path"] == chat_herdr():
                continue
            # Only a vendor team admits a signed process here: with none
            # (Terminal), reading it in time would not change the verdict.
            return None, (f"a process the host does not start sessions through ({_chat_name(p)!r})"
                          " between the session and its host" + (_chat_late(p) if team else ""))
    # GOO-1045: an identifier read out of time may be a second Claude Code
    # (herdr and the session server are matched by path only).
    late = _chat_late_chain(chain)
    if late:
        return None, late
    return kind, None


def _host_problem(e: dict, host: str | None) -> str | None:
    """Fix round 4.1: why the entry's entrypoint is not the recorded host's."""
    ep = e.get("entrypoint")
    if host and host in CHAT_EP_HOSTS.get(ep, ()):
        return None
    return (f"entrypoint {ep} but the session runs under {host or 'no known host'} (an SDK "
            "caller can set its own entrypoint)")


# Fix round 4.1 (review 4.1, major 1): a session can answer its own
# AskUserQuestion with a hook (PreToolUse or PermissionRequest returning
# updatedInput, also from a skill's frontmatter). Every answer a person gave
# on this Mac since Claude Code 2.1.293 carries permissionDecision
# {decision: accept, source: user_temporary} on the result entry (279 main
# transcripts, metadata only); a hook's carries source hook. A result that
# resolved on its own (afkTimeoutMs: the owner was away) or a followUp or
# response result is not an answer either. A missing field rejects.
CHAT_ASK_NOT_ANSWERS = ("afkTimeoutMs", "followUp", "response")


def _ask_decided_by_a_person(e: dict) -> str | None:
    pd = e.get("permissionDecision")
    if not isinstance(pd, dict) or pd.get("decision") != "accept" \
            or pd.get("source") != "user_temporary":
        src = pd.get("source") if isinstance(pd, dict) else None
        dec = pd.get("decision") if isinstance(pd, dict) else None
        return (f"permissionDecision {dec or 'none'}/{src or 'none'}, not accept/user_temporary "
                "(not answered by a person in the question dialog; a hook can answer it)")
    res = e.get("toolUseResult")
    for k in CHAT_ASK_NOT_ANSWERS:
        if isinstance(res, dict) and k in res:
            return f"the result has {k} (not an answer the owner submitted)"
    return None


def _prompt_entry_text(e: dict):
    """The prompt text of a plain user entry (no tool result), else None."""
    if "toolUseResult" in e:
        return None
    c = (e.get("message") or {}).get("content")
    if isinstance(c, str):
        return c
    if not isinstance(c, list) or any(isinstance(b, dict) and b.get("type") == "tool_result"
                                      for b in c):
        return None
    texts = [b.get("text") for b in c if isinstance(b, dict) and b.get("type") == "text"]
    return texts  # a list: the prompt is one of its text blocks


def _entry_key(sid: str, e: dict, extra: str = "") -> str | None:
    """Which transcript entry a record matched: (session id, entry uuid),
    plus the question for an ask answer (one tool result answers several
    questions). Fix round 4 (design review D-e): an entry without a uuid
    matches nothing (None)."""
    ident = e.get("uuid")
    if not isinstance(ident, str) or not ident:
        return None
    return hashlib.sha256(f"{sid}\n{ident}\n{extra}".encode()).hexdigest()


def _within(rec: dict, t) -> bool:
    """Fix round 4: the entry's time is within CHAT_RECORD_WINDOW of the
    record's (the hook writes its record as the harness writes the entry)."""
    r = epoch(rec.get("ts")) if isinstance(rec.get("ts"), str) else None
    return isinstance(t, (int, float)) and r is not None and abs(t - r) <= CHAT_RECORD_WINDOW


def _options(q) -> list | None:
    """A question's options as [(label, description)], else None."""
    opts = q.get("options") if isinstance(q, dict) else None
    if not isinstance(opts, list):
        return None
    return [(o.get("label"), o.get("description") or "") for o in opts if isinstance(o, dict)]


def transcript_match(rec: dict) -> tuple[list, str | None]:
    """([(time, entry key)] of every harness entry in the record's transcript
    that holds it, oldest first, None) or ([], why not). Fix round 2: every
    matching entry, so an answer typed again (the same text at a later
    question) finds its own, newer entry; chat_answers picks one."""
    tp, sid = rec.get("transcript_path"), rec.get("session_id")
    if not isinstance(tp, str) or not tp or not isinstance(sid, str) or not sid:
        return [], "no transcript_path or session_id"
    real = os.path.realpath(tp)
    root = os.path.realpath(str(CLAUDE_PROJECTS))
    if real != tp:
        # Fix round 4: the harness hands the hook the transcript's own path.
        return [], ("transcript_path is not its own real path (a link, a relative or a "
                    "non-normal path)")
    if not real.startswith(root + os.sep):
        return [], "transcript is not under ~/.claude/projects/"
    parts = Path(real).relative_to(root).parts
    if len(parts) != 2 or parts[1] != f"{sid}.jsonl":
        return [], ("not the main transcript of the record's session "
                    "(<project>/<session>.jsonl)")
    if not os.path.isfile(real):
        return [], "transcript missing"
    try:
        st = os.lstat(real)
    except OSError:
        return [], "transcript missing"
    if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode) or st.st_nlink != 1:
        # Fix round 5 (review 4.3, minor): a hard link (cp -l, ln) gives the
        # transcript a second name a session can append through.
        return [], (f"transcript is not a regular file with one name (links {st.st_nlink}: "
                    "a hard link is a second name a session can append through)")
    found: list = []
    far = False  # fix round 4: a match outside CHAT_RECORD_WINDOW of the record
    host, _ = chat_host(rec)  # fix round 4.1: None rejects every entry
    try:
        if rec.get("source") == "prompt":
            prompt, not_typed = rec.get("prompt"), None
            for n, e in enumerate(transcript_entries(real), 1):
                if not _harness_user_entry(e, sid):
                    continue
                c = _prompt_entry_text(e)
                if not (c == prompt or (isinstance(c, list) and prompt in c)):
                    continue
                why = _typed_by_a_person(e) or _host_problem(e, host)
                if why:
                    not_typed = why
                    continue
                key, t = _entry_key(sid, e), epoch(e.get("timestamp"))
                if key is None:
                    not_typed = not_typed or "the entry has no uuid"
                    continue
                if not _within(rec, t):
                    far = True
                    continue
                found.append((t, key))
            if found:
                return found, None
            if far:
                return [], ("the transcript entry with that text is more than "
                            f"{CHAT_RECORD_WINDOW:.0f} s from the record's time")
            if not_typed:
                return [], ("the transcript entry with that text was not typed by a person "
                            f"({not_typed})")
            return [], "no user prompt with exactly that text in the transcript"
        q, ans, tid = rec.get("question"), rec.get("answer"), rec.get("tool_use_id")
        notes = rec.get("notes") or None
        want = _options({"options": rec.get("options")})
        asks: set = set()
        moved = False  # fix round 4: the question's options are not the record's
        human = False  # a prompt typed by a person came before (not a `claude -p` session)
        no_human = False
        bg_ask = None  # fix round 3: answered in a `claude --bg` session
        for n, e in enumerate(transcript_entries(real), 1):
            c = (e.get("message") or {}).get("content")
            if not isinstance(c, list):
                if _harness_user_entry(e, sid) and isinstance(c, str) and (
                        not _typed_by_a_person(e) or _interactive_slash_command(e)):
                    human = True
                continue
            if e.get("type") == "assistant" and not e.get("isSidechain"):
                for b in c:
                    if not (isinstance(b, dict) and b.get("type") == "tool_use"
                            and b.get("name") == "AskUserQuestion"):
                        continue
                    for x in ((b.get("input") or {}).get("questions") or []):
                        if isinstance(x, dict) and x.get("question") == q:
                            if _options(x) == want:
                                asks.add(b.get("id"))
                            else:
                                moved = True
                continue
            if not _harness_user_entry(e, sid):
                continue
            if _prompt_entry_text(e) is not None:
                human = human or not _typed_by_a_person(e)
                continue
            res = e.get("toolUseResult")
            for b in c:
                if not (isinstance(b, dict) and b.get("type") == "tool_result"
                        and b.get("tool_use_id") in asks and (not tid or b.get("tool_use_id") == tid)):
                    continue
                if not isinstance(res, dict) or (res.get("answers") or {}).get(q) != ans:
                    continue
                # Notes exactly as the tool result's annotation (fix round 1:
                # never a substring of the question, labels or descriptions).
                ann = (res.get("annotations") or {}).get(q) \
                    if isinstance(res.get("annotations"), dict) else None
                got = ann.get("notes") if isinstance(ann, dict) else None
                got = got if isinstance(got, str) and got.strip() else None
                if got != notes:
                    continue
                if not human:
                    no_human = True
                    continue
                # Fix round 4: entrypoint too. Fix round 4.1: answered by a
                # person in the dialog, and the entrypoint is the host's.
                bg = _not_interactive(e) or _ask_decided_by_a_person(e) or _host_problem(e, host)
                if bg:
                    bg_ask = bg
                    continue
                key, t = _entry_key(sid, e, f"{tid}\n{q}"), epoch(e.get("timestamp"))
                if key is None:
                    continue
                if not _within(rec, t):
                    far = True
                    continue
                found.append((t, key))
        if found:
            return found, None
        if far:
            return [], ("the AskUserQuestion result is more than "
                        f"{CHAT_RECORD_WINDOW:.0f} s from the record's time")
        if bg_ask:
            return [], (f"the AskUserQuestion was not answered by a person in an interactive "
                        f"session ({bg_ask})")
        if no_human:
            return [], ("the AskUserQuestion was answered in a session no person "
                        "typed a prompt or a slash command in (a `claude -p`, SDK or "
                        "`claude --bg` session)")
        if moved and not asks:
            return [], "the question in the transcript has other options than the record"
        return [], ("no AskUserQuestion result naming that answer for that question in the "
                    "transcript")
    except OSError as e:
        return [], f"transcript unreadable ({type(e).__name__})"


def chat_problem(r: dict, ident: str) -> str | None:
    """Why a record is malformed, before its transcript is read."""
    if r.get("bad"):
        return r["bad"]  # fix round 5: the store or file breaks the hook's rules
    rec = r["rec"]
    if rec is None:
        return "not a JSON object"
    if rec.get("id") != ident:
        return f"id {rec.get('id')!r} is not the file's {ident}"
    if rec.get("source") == "prompt":
        if chat_prompt_parse(rec.get("prompt")) != (ident, rec.get("text")):
            return "text is not the answer its prompt gives"
    elif rec.get("source") == "ask":
        q = rec.get("question")
        m = CHAT_MARKER.search(q) if isinstance(q, str) else None
        if not m or chat_id(m.group(1)) != ident:
            return "question has no [owner-answer <id>] marker for this id"
        if not isinstance(rec.get("answer"), str) or not rec["answer"].strip():
            return "no answer"
        if rec.get("notes") is not None and not isinstance(rec.get("notes"), str):
            return "notes are not text"
        if not isinstance(rec.get("options"), list):
            return "no options recorded (fix round 4: the hook records them)"
    else:
        return f"unknown source {rec.get('source')!r}"
    if rec.get("sha256") != chat_sha(rec):
        return "sha256 does not match the text"
    # Fix round 4 (design review D-e): the hook counts the Claude processes
    # above it. A session started by a session (claude under a session's
    # Bash, also under script, unbuffer or expect, while that shell runs) has
    # two or more, whatever name it runs under (fix round 4.2: counted by
    # real path and signature too). One orphaned to launchd counts 1: the
    # chain check below.
    n = rec.get("claude_ancestors")
    if not isinstance(n, int) or isinstance(n, bool):
        return "the hook did not count the Claude processes above the session"
    if n != 1:
        # GOO-1045: a count of 0 with an identifier read out of time is not final.
        return (f"{n} Claude processes above the hook (a session started by a session)"
                if n > 1 else _chat_late_chain(rec.get("chain"), unread=True)
                or "no Claude process above the hook")
    # Fix round 4.1: the chain above the session ends at a host the owner
    # types in, and the session's Claude process is not launchd's child.
    return chat_host(rec)[1]


def chat_text(rec: dict, question: str | None = None) -> str:
    """The answer text a record stands for. Fix round 4: a typed answer
    carries the question it answers (decision.md's `## For the human`, up to
    1500 characters)."""
    if rec.get("source") == "prompt":
        if not question:
            return rec["text"]
        q = question.strip()
        q = q if len(q) <= 1500 else q[:1500].rstrip() + " ..."
        return f"{rec['text']}\n\nQuestion: {q}"
    q = CHAT_MARKER.sub("", rec["question"]).strip()
    notes = rec.get("notes")
    return (rec["answer"].strip() + (f"\n\nNotes: {notes.strip()}" if notes else "")
            + (f"\n\nQuestion: {q}" if q else ""))


CHAT_MALFORMED = (ValueError, TypeError, AttributeError, KeyError, OSError)
# Fix round 4.2 (review 4.2, minor): the marker's hash names the job's
# current question, but any session can print the marker (`F ask-marker`)
# and put it on another question ("Run the tests now?"). So the question the
# owner saw, without the marker, must be decision.md's `## For the human`
# word for word (spacing aside): all of it, or a part of at least this many
# characters (one decision of several, as the skill asks them).
# 2026-11-30 (the owner's decision, GOO-485): the question may go on after
# that part with words the session added (a session's own context in
# parentheses rejected both GOO-485 answers). It must still start with the
# job's words: all of the section, or at least this many characters of it.
CHAT_ASK_TEXT_MIN = 20


def _chat_ask_start(bare: str, sect: str) -> int:
    """The length of the longest start of `bare` that `sect` holds word for
    word (a start that sect holds has every shorter start in sect too)."""
    lo, hi = 0, len(bare)
    while lo < hi:
        mid = (lo + hi + 1) // 2
        if bare[:mid] in sect:
            lo = mid
        else:
            hi = mid - 1
    return lo


def chat_ask_text_problem(asked: str, question: str | None) -> str | None:
    """Why an AskUserQuestion's text is not the job's question, or None."""
    bare = " ".join(CHAT_MARKER.sub("", asked).split())
    sect = " ".join((question or "").split())
    if bare and sect and (bare.startswith(sect)
                          or _chat_ask_start(bare, sect) >= CHAT_ASK_TEXT_MIN):
        return None
    return ("the question the owner was asked does not start with the job's question (it "
            "must start with decision.md's `## For the human` word for word, all of it or a "
            f"part of at least {CHAT_ASK_TEXT_MIN} characters; then the `F ask-marker` marker)")


def chat_answers(d: dict, asked: float, others: list | None = None) -> dict:
    """The job's owner-chat records, by job id and by its Linear issue id:
    {accepted: [...], rejected: [...]}. Accepted: well formed, a harness
    entry found in its transcript that is newer than the question and that
    no other record took. The entry's time is the answer's time.

    One transcript entry is one owner answer (fix round 1): a second record
    of the same entry (the hook firing twice, a replayed line) is rejected,
    and the record already posted for an entry keeps it. Fix round 2: a
    record takes the first of its matching entries that is newer than the
    question and still free (the same text typed again at a later question
    is its own answer), and a malformed record is rejected, never a crash.

    Fix round 4: records filed under a GOO-n id that more than one job
    carries (others: those jobs) are rejected, and an ask answer's marker
    must carry the hash of the job's current question."""
    ids = [d["id"]] + ([d["linear"]] if d.get("linear") else [])
    question = chat_question(d)
    qhash = chat_qhash(question)
    rows, rejected = [], []
    used_all: dict[str, dict] = {}
    store_why = chat_store_problem()
    if store_why:
        # Fix round 5 (review 4.3, minor): a store the hook would not write
        # (a linked folder or parent, another mode or owner) is not read.
        return {"accepted": [], "rejected": [{"file": OWNER_CHAT_NAME, "line": 0,
                                              "why": store_why}]}
    for ident in ids:
        try:
            used = chat_used(ident)
        except ChatStoreError as e:
            rejected.append({"file": f"{ident}.used", "line": 0, "why": str(e)})
            continue
        used_all.update(used)
        for r in chat_records(ident):
            try:
                why = chat_problem(r, ident)
                if not why and ident != d["id"] and others:
                    why = (f"{ident} names more than one job ({', '.join(sorted(others + [d['id']]))}):"
                           " answer with the job id")
                if not why and r["rec"].get("source") == "ask":
                    m = CHAT_MARKER.search(r["rec"]["question"])
                    got = m.group(2).lower() if m and m.group(2) else None
                    if not got:
                        why = "the question's marker has no q=<hash> (ask with `F ask-marker <job>`)"
                    elif got != qhash:
                        why = (f"the answer is to an older question (marker q={got}, the current "
                               f"question is q={qhash or 'none'})")
                    else:
                        why = chat_ask_text_problem(r["rec"]["question"], question)
                cands: list = []
                if not why:
                    cands, why = transcript_match(r["rec"])
            except CHAT_MALFORMED as e:
                cands, why = [], f"malformed record ({type(e).__name__})"
            if why:
                rejected.append({"file": r["file"], "line": r["line"], "why": why})
                continue
            rows.append({**r, "ident": ident, "cands": cands, "used": used.get(r["key"])})
    posted_by: dict[str, str] = {}  # entry -> the key of the record posted for it
    for state in used_all.values():
        if isinstance(state.get("entry"), str):
            posted_by.setdefault(state["entry"], state.get("key"))
    accepted, taken = [], set()
    # Records already posted first: each keeps the entry it was posted for.
    for a in sorted(rows, key=lambda a: (not a["used"], a["file"], a["line"])):
        mine = (a["used"] or {}).get("entry")
        pick, why = None, None
        newer = [(t, k) for t, k in a["cands"] if isinstance(t, (int, float)) and t > asked]
        if isinstance(mine, str):
            pick = next(((t, k) for t, k in a["cands"] if k == mine), None)
            if pick is None or pick not in newer:
                why = "answered before the question"
        else:
            free = [(t, k) for t, k in newer if k not in taken and posted_by.get(k, a["key"]) == a["key"]]
            pick = free[0] if free else None
            if pick is None:
                why = ("its transcript entry was already used by another record" if newer
                       else "answered before the question")
        if pick is not None and pick[1] in taken:
            why = "its transcript entry was already used by another record"
        if why:
            rejected.append({"file": a["file"], "line": a["line"], "why": why})
            continue
        taken.add(pick[1])
        accepted.append({**{k: v for k, v in a.items() if k != "cands"}, "t": pick[0], "entry": pick[1]})
    accepted.sort(key=lambda a: a["t"])
    return {"accepted": accepted, "rejected": rejected}


def decision_verdict(d: dict) -> str:
    """The job's decision line 1 (APPROVE, ESCALATE): the shared decision,
    else this Mac's decision.md."""
    v = (d.get("decision") or {}).get("verdict") if isinstance(d.get("decision"), dict) else None
    if isinstance(v, str) and v:
        return v.strip()
    dec = JOBS / d["id"] / "decision.md"
    try:
        return (dec.read_text().splitlines() or [""])[0].strip() if dec.exists() else ""
    except OSError:
        return ""


def waits_on_owner(d: dict) -> bool:
    """The job waits on an owner answer: escalated POLICY or DEFECT, or a
    [needs decision] PR (pr-open, decision ESCALATE, POLICY or DEFECT).
    Fix round 2: the second case, so a chat answer to a [needs decision] PR
    takes factory-escalated off and the review loop's section 6 resumes it."""
    if escalation_kind(d) not in ("POLICY", "DEFECT"):
        return False
    if d.get("phase") == "escalated":
        return True
    return d.get("phase") == "pr-open" and decision_verdict(d).startswith("ESCALATE")


def human_question(d: dict, width: int = 160) -> str:
    """The first line of decision.md's `## For the human`, one line, cut to
    `width`, with how many more numbered questions follow; else where to
    read it."""
    dec = JOBS / d["id"] / "decision.md"
    try:
        text = dec.read_text() if dec.exists() else ""
    except OSError:
        text = ""
    body = section(text, "For the human") or ""
    lines = [ln.strip() for ln in body.splitlines() if ln.strip()]
    if not lines:
        url = ((d.get("docs") or {}).get("decision") or {}).get("url")
        return f"(no question on this Mac: {url or 'F show ' + d['id']})"
    first = re.sub(r"\s+", " ", re.sub(r"^\d+[.)]\s*", "", lines[0]))
    first = first if len(first) <= width else first[:width - 3].rstrip() + "..."
    more = sum(1 for ln in lines[1:] if re.match(r"\d+[.)]\s", ln))
    return first + (f" (+{more} more)" if more else "")


def cmd_waiting() -> None:
    """F waiting: one line per job that waits on a human, with its question,
    for `/swe-factory next` and the status line. A job waits on a human when
    it is escalated (any kind: POLICY and DEFECT wait for the owner's
    answer, SENSITIVE for the owner's own work) or is a [needs decision]
    draft PR (waits_on_owner). Read-only; Linear down: this Mac's cache,
    exit 4."""
    try:
        shared, stale = STORE.list(), None
        jobs = sorted((merge(x, read_local(x["id"])) for x in shared), key=lambda d: d["id"])
    except StoreError as e:
        jobs, stale = cached_jobs(), str(e)
    waiting = [d for d in jobs if d.get("phase") == "escalated" or waits_on_owner(d)]
    print(f"WAITING ON HUMAN: {len(waiting)}" + (f" (STALE, offline: {stale})" if stale else ""))
    for d in waiting:
        kind = escalation_kind(d) or "?"
        where = (f"PR #{d['pr']}" if d.get("phase") == "pr-open" and d.get("pr")
                 else f"escalated at {d.get('escalated_stage') or '?'}")
        tag = f" {d['linear']}" if d.get("linear") else ""
        print(f"{d['id']}{tag} {kind} {where}: {human_question(d)}")
    by = {d["id"]: d for d in jobs}
    parked = [d for d in jobs if is_waiting(d)]
    if parked:
        print(f"WAITING ON JOB: {len(parked)}")
    for d in parked:
        tag = f" {d['linear']}" if d.get("linear") else ""
        for w in d["waits_on"]:
            if not isinstance(w, dict):
                continue
            h = by.get(w.get("job"))
            ht = (h or {}).get("linear") or w.get("job")
            print(f"{d['id']}{tag} waits on {ht} ({(h or {}).get('phase') or 'gone'}, {w.get('kind')}): "
                  f"{unblock_action(h, d['id'])}")
    if stale:
        sys.exit(4)


def chat_trailer(body: str):
    """GOO-889: the chat trailer `answers` posted, on the body's last line
    or, when Linear moved it on save, on any line from the end up; None
    when there is none. GOO-898: also read with Linear's Markdown escapes
    removed (`\\(from chat, ...\\)`), and anywhere in the body, across
    lines. Each reading only adds trailers, never removes one the plain
    line has: a trailer makes an answer chat-tier (weaker), never stronger."""
    for line in reversed(body.strip().splitlines()):
        line = line.strip()
        m = CHAT_TRAILER.match(line) or CHAT_TRAILER.match(MD_ESCAPE.sub("", line).strip())
        if m:
            return m
    return CHAT_TRAILER_ANY.search(body) or CHAT_TRAILER_ANY.search(MD_ESCAPE.sub("", body))


def trailer_host() -> str:
    """GOO-898: host() as the trailer carries it: letters, digits, `.`, `_`
    and `-` only (any other character becomes `-`), at most 40 characters,
    `mac` when nothing is left. A line break in FACTORY_HOST split the
    trailer over two lines, and the answer did not read as chat-tier."""
    return re.sub(r"[^A-Za-z0-9._-]", "-", host())[:40].strip("-") or "mac"


def chat_ref(body: str) -> str | None:
    """The `ref` of the chat trailer of a comment `answers` posted, else None."""
    m = chat_trailer(body)
    return m.group(1) if m else None


def chat_tier(body: str) -> bool:
    """A Linear `Owner:` comment `answers` posted from chat (its trailer)."""
    return chat_trailer(body) is not None


def owner_linear(c: dict, me: str) -> bool:
    """GOO-868: a Linear comment the owner wrote: by the Linear user of the
    factory's API key (`me`, STORE.viewer_id), not by a bot or integration."""
    return bool(me) and c.get("user") == me and not c.get("bot")


def chat_marker(key: str) -> str:
    """GOO-876: the marker of the comment that posts the record with this key
    (sha256 of its line): `ref <its first 12 hex>`, as the trailer has carried
    it since fix round 4. The trailer's format stays, so older helpers still
    read it (chat_tier, chat_ref)."""
    return f"ref {key[:12]}"


def chat_marked(body: str, marker: str) -> bool:
    """GOO-876: the body carries the marker anywhere, not only in a trailer
    read off its last line (Linear may rewrite a body on save)."""
    word, _, ref = marker.partition(" ")
    return re.search(rf"(?<![0-9A-Za-z]){re.escape(word)}\s+{re.escape(ref)}(?![0-9A-Za-z])",
                     body) is not None


def chat_link(rec: dict) -> str | None:
    """GOO-821: the conversation a record came from: its Remote Control page
    when the session has one on this Mac, else the command that resumes it.
    None for a session id that is not one (CHAT_SESSION_ID)."""
    sid = rec.get("session_id")
    if not isinstance(sid, str) or not CHAT_SESSION_ID.fullmatch(sid):
        return None
    rc = remote_control_id(sid)
    return f"https://claude.ai/code/{rc}" if rc else f"claude --resume {sid}"


def chat_unlinked(body: str) -> str:
    """GOO-821: a chat answer's body without its conversation line."""
    return CHAT_LINK_LINE.sub("", body) if chat_tier(body) else body


def chat_post(d: dict, chat: dict, keep_label: bool = False) -> dict:
    """Post each accepted, unused record once as a Linear `Owner:` comment,
    mark it used, and remove factory-escalated when the job waits on the
    owner (waits_on_owner). Exit 4 when Linear fails; a
    rerun posts nothing twice and retries a label removal left pending.
    GOO-827: `keep_label` (F resolve, which takes the label off itself, last)
    posts and leaves the label as it is; the records stay `pending`.
    GOO-876: idempotent as pr-comment is: before each post, the owner's own
    `Owner:` comments on the issue are searched for the record's marker; one
    found is recorded and nothing is posted."""
    posted, pending = [], []
    owned: list | None = None  # the owner's own `Owner:` comment bodies, read once
    for a in chat["accepted"]:
        state = a["used"] or {}
        if state and state.get("label") != "posting":
            if state.get("label") == "pending":
                pending.append(a)
            continue
        if not d.get("linear"):
            chat["rejected"].append({"file": a["file"], "line": a["line"],
                                     "why": "the job has no Linear issue to post to"})
            continue
        at = dt.datetime.fromtimestamp(a["t"], dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        question = chat_question(d)
        qh = chat_qhash(question)
        marker = chat_marker(a["key"])
        # GOO-821: the conversation link on its own line above the trailer,
        # which stays the last line (older helpers read it there).
        link = chat_link(a["rec"])
        body = (f"Owner: {chat_text(a['rec'], question)}\n\n"
                + (f"Conversation: {link}\n\n" if link else "")
                + f"(from chat, {trailer_host()}, {at}"
                + (f", q={qh}" if qh else "") + f", {marker})")
        # The post may be on Linear already (fix round 3: a run died between
        # the post and its mark). GOO-876: looked up before every post, not
        # only after a "posting" mark (a crash can lose that mark with the post
        # already on Linear), with the marker anywhere in the body. Only an
        # `Owner:` comment by the owner's own Linear user counts (fix round 5,
        # GOO-868): a session's comment with the marker is not the post.
        if owned is None:
            try:
                me = STORE.viewer_id()
                owned = [c.get("body") or "" for c in STORE.comments(d["linear"])
                         if owner_linear(c, me) and owner_prefixed(c.get("body") or "")]
            except StoreError as e:
                store_fail(e)
        if any(chat_marked(b, marker) for b in owned):
            chat_mark(a["ident"], {"key": a["key"], "entry": a["entry"], "job": d["id"],
                                   "label": "pending", "recovered": stamp()})
            pending.append(a)
            continue
        # Marked before the post: a failure after it never posts twice.
        chat_mark(a["ident"], {"key": a["key"], "entry": a["entry"], "job": d["id"],
                               "label": "posting", "posting_at": stamp()})
        try:
            cid = STORE.post_comment(d["linear"], body, comment_uuid(a["key"]), marker=marker)
        except StoreError as e:
            store_fail(e)
        try:
            chat_mark(a["ident"], {"key": a["key"], "entry": a["entry"], "job": d["id"],
                                   "comment": cid, "posted_at": stamp(), "label": "pending"})
        except OSError as e:
            # Fix round 4: the "posting" line written before the post stays the
            # pending mark: the next run finds this comment by its ref and
            # posts nothing again.
            die(f"posted the chat answer for {d['id']} to {d['linear']} but could not mark it "
                f"used ({type(e).__name__}); the next `F answers` finds the comment by its "
                "ref and does not post it again", 4)
        a["body"] = body
        posted.append(a)
        pending.append(a)
    removed = False
    if pending and not keep_label:
        waiting = waits_on_owner(d)
        if waiting:
            try:
                if ESCALATED_LABEL in STORE.issue_labels(d["linear"]):
                    removed = bool(STORE.remove_label(d["linear"], ESCALATED_LABEL))
            except StoreError as e:
                store_fail(e)
        for a in pending:
            chat_mark(a["ident"], {"key": a["key"], "label": "done" if waiting else "n/a"})
    return {"posted": posted, "label_removed": removed}


def cmd_chat_pending() -> None:
    """Jobs waiting on the owner (waits_on_owner) that have owner-chat
    records on this Mac not yet posted, recorded after the question (fix
    round 2: the hook only records; the loops run `F answers <job>` for each
    job listed, so an answer typed into any session is posted even when the
    session that asked is gone). Records are not checked here: `F answers`
    does that. Exit 0: jobs listed. 1: none. 4: Linear failing. Writes
    nothing (allowed under --read-only)."""
    try:
        shared = STORE.list()
    except StoreError as e:
        store_fail(e)
    out = []
    for s in sorted(shared, key=lambda s: s["id"]):
        d = merge(s, read_local(s["id"]))
        if not waits_on_owner(d):
            continue
        asked = epoch(d.get("escalated_at") or d.get("asked_at"))
        n = 0
        for ident in [d["id"]] + ([d["linear"]] if d.get("linear") else []):
            try:
                used = chat_used(ident)
            except ChatStoreError:
                continue  # fix round 5: `F answers` rejects such a store
            for r in chat_records(ident):
                if r.get("bad"):
                    continue
                if r["key"] in used and used[r["key"]].get("label") != "posting":
                    continue  # posted (a "posting" one needs a rerun: fix round 3)
                try:
                    t = epoch((r["rec"] or {}).get("ts"))
                except CHAT_MALFORMED:
                    t = None
                if asked is None or t is None or t > asked:
                    n += 1
        if n:
            out.append({"id": d["id"], "linear": d.get("linear"), "phase": d.get("phase"),
                        "here": d.get("home") == host(), "records": n})
    print(json.dumps({"pending": out}))
    if not out:
        sys.exit(1)


def chat_owner_hook():
    """Load the installed hook from the exact bytes verified against the sync record."""
    import types
    path = BIN / "factory-owner-chat"
    data, why = checked_bytes(".claude/factory/bin/factory-owner-chat", path)
    if data is None:
        die(f"Owner-chat could not verify the current hook ({why}). {CHAT_RETRY}", 4)
    mod = types.ModuleType("factory_owner_chat")
    mod.__file__ = str(path)
    try:
        exec(compile(data, str(path), "exec", dont_inherit=True), vars(mod))
    except (ImportError, OSError, SyntaxError):
        die(f"Owner-chat could not load the current hook. {CHAT_RETRY}", 4)
    if getattr(mod, "HOOK_REV", None) != CHAT_HOOK_REV:
        die(f"Owner-chat needs the current hook revision. {CHAT_RETRY}", 4)
    return mod


def chat_claude_pid() -> int | None:
    """Match the signed Claude process as SessionStart does, even under a versioned name."""
    hook = chat_owner_hook()
    count, chain = hook.process_chain(include_pid=True)
    if any(_chat_is_late(p) for p in chain or []):
        die(f"Owner-chat timed out checking the current session. {CHAT_RETRY}", 4)
    if count != 1 or not chain:
        return None
    return next((p.get("pid") for p in chain
                 if p["claude"] and _chat_sig_is(p, CHAT_CC_SIG)), None)


def cmd_chat_ready() -> None:
    """Check the startup receipt and apply the same host policy as collection."""
    sid = session_id()
    if not sid or not CHAT_SESSION_ID.fullmatch(sid):
        die(f"No Claude session for owner-chat. {CHAT_RETRY}", 4)
    try:
        receipt = json.loads(chat_read(f"{sid}.ready") or "null")
    except (ChatStoreError, ValueError):
        die(f"This session's owner-chat startup receipt could not be read. {CHAT_RETRY}", 4)
    if (not isinstance(receipt, dict) or receipt.get("session_id") != sid
            or receipt.get("revision") != CHAT_HOOK_REV):
        die(f"The current owner-chat hook did not confirm startup for this session. {CHAT_RETRY}", 4)
    _, why = chat_host(receipt)
    if why:
        die(f"This session cannot record an owner answer: {why}. {CHAT_RETRY}", 4)
    hook_pid = next((p.get("pid") for p in receipt["chain"] if p.get("claude")), None)
    live_pid = chat_claude_pid()
    if live_pid is None:
        die(f"Owner-chat could not verify a single signed Claude process. {CHAT_RETRY}", 4)
    if type(hook_pid) is not int or hook_pid != live_pid:
        die(f"The owner-chat startup receipt is from a different Claude process. {CHAT_RETRY}", 4)
    print(json.dumps({"asked_since": dt.datetime.now(dt.timezone.utc).isoformat()}))


def cmd_answers(job: str, posted: list[str] | None = None, keep_label: bool = False,
                asked_since: str | None = None) -> None:
    """Collect the owner's answers to the job's question, deterministically.
    `posted` (GOO-827, F resolve): `Owner:` comment bodies this process just
    posted to the job's Linear issue, kept when Linear does not list them yet.
    `keep_label` (F resolve): answers from chat are posted, but
    factory-escalated stays on; F resolve takes it off after its reopen.
    GitHub: PR comments by the repository OWNER account that start with
    `Owner:`. Linear: issue comments that start with `Owner:`. Both only
    after the question was asked (escalated_at, else asked_at). Writes
    <folder>/answers.md. Exit 0: answers found. 1: none. 4: Linear or GitHub
    failing. 2: usage, or no question on record. 5: answers.md was written,
    but a concurrent write kept the `answered` record of a job built on a
    rule the owner delegated: run it again before any reopen.
    `asked_since` (GOO-855, from `F chat-ready`): only a dialog answer this
    session recorded after that time counts; none is exit 4, not success."""
    sid = session_id() if asked_since is not None else None
    since = epoch(asked_since)
    if asked_since is not None and (not sid or not CHAT_SESSION_ID.fullmatch(sid) or since is None):
        die("answers --asked-since needs the asking Claude session and the timestamp from chat-ready")
    d = load(job)
    asked_s = d.get("escalated_at") or d.get("asked_at")
    # Jobs parked before asked_at existed: count from the PR's creation, else
    # the job's. `asked_from` in the output says so.
    fallback = epoch(asked_s) is None
    found, pr_data = [], {}
    if d.get("pr"):
        res = gh_pr("pr", "view", str(d["pr"]), "--repo", CTX.GH_REPO, "--json",
                    "comments,createdAt" if fallback else "comments")
        if res.returncode != 0:
            die("gh pr view failed: " + res.stderr.strip()[-200:], 4)
        pr_data = json.loads(res.stdout or "{}")
    if fallback:
        asked_s = pr_data.get("createdAt") or d.get("created")
    asked = epoch(asked_s)
    if asked is None:
        die(f"job {job} has no question on record (no escalated_at, asked_at, PR or "
            "creation time)")
    # Printed in UTC with `Z`, the form GitHub and Linear stamp comments in:
    # escalated_at is this Mac's local time without an offset.
    asked_s = dt.datetime.fromtimestamp(asked, dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    extra = {"asked_at": asked_s, **({"asked_from": "fallback"} if fallback else {})}
    # Owner answers from chat: verified, then posted to Linear once, so the
    # Linear read below (and every other Mac) finds them as Owner: comments.
    others: list = []
    if d.get("linear") and (owner_chat_dir() / f"{d['linear']}.jsonl").exists():
        # Fix round 4: a GOO-n that more than one job carries is ambiguous.
        try:
            others = [s["id"] for s in STORE.list()
                      if s.get("linear") == d["linear"] and s["id"] != d["id"]]
        except StoreError as e:
            store_fail(e)
    with chat_lock(d):
        chat = chat_answers(d, asked, others)
        if since is not None:
            chat["accepted"] = [a for a in chat["accepted"]
                                if a["rec"].get("source") == "ask" and a["rec"].get("session_id") == sid
                                and a["t"] >= since]
            if not chat["accepted"] or not d.get("linear"):
                why = chat["rejected"][-1]["why"] if chat["rejected"] else "no matching dialog answer"
                if not d.get("linear"):
                    why = "the job has no Linear issue"
                die(f"Owner answer not recorded for {job} in this session ({why}). "
                    f"Retry this command after delivery or use the job's Linear issue.", 4)
        sent = (chat_post(d, chat, keep_label=keep_label) if chat["accepted"]
                else {"posted": [], "label_removed": False})
    if chat["accepted"] or chat["rejected"]:
        extra["chat"] = {"new": len(sent["posted"]), "accepted": len(chat["accepted"]),
                         "rejected": chat["rejected"], "label_removed": sent["label_removed"]}
    if d.get("pr"):
        for c in pr_data.get("comments") or []:
            t = epoch(c.get("createdAt"))
            # The repo is public: the prefix tells the owner from sessions, the
            # author tells the owner from everyone else. Both are required.
            if (c.get("authorAssociation") == "OWNER" and owner_prefixed(c.get("body") or "")
                    and t is not None and t > asked):
                found.append({"source": f"GitHub PR #{d['pr']}", "at": c["createdAt"],
                              "t": t, "body": c["body"].strip()})
    if d.get("linear"):
        try:
            comments = STORE.comments(d["linear"])
            me = STORE.viewer_id()
        except StoreError as e:
            store_fail(e)
        for c in comments:
            t = epoch(c.get("createdAt"))
            # GOO-868: the prefix tells the owner from sessions; the author
            # (the key's own user, never an integration or bot relaying
            # someone else's text) tells the owner from everyone else.
            if (owner_linear(c, me) and owner_prefixed(c.get("body") or "")
                    and t is not None and t > asked):
                # Fix round 4 (design review D-e): an answer posted from chat
                # is chat-tier, named in its source (answers.md headings).
                tier = " (from chat)" if chat_tier(c["body"]) else ""
                found.append({"source": f"Linear {d['linear']}{tier}", "at": c["createdAt"],
                              "t": t, "body": c["body"].strip()})
    for a in sent["posted"]:
        # Linear may not list a comment made a moment ago: keep the one posted.
        if not any(f["body"] == a["body"].strip() for f in found):
            found.append({"source": f"Linear {d['linear']} (from chat)", "t": time.time(),
                          "body": a["body"].strip(),
                          "at": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")})
    for body in posted or []:
        if d.get("linear") and not any(f["body"] == body.strip() for f in found):
            found.append({"source": f"Linear {d['linear']}", "t": time.time(), "body": body.strip(),
                          "at": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")})
    found.sort(key=lambda a: a["t"])
    # GOO-821: the conversation link stays on Linear.
    answers = [{"source": a["source"], "at": a["at"], "body": chat_unlinked(a["body"])}
               for a in found]
    if not answers:
        print(json.dumps({"answers": [], "file": None, **extra}))
        sys.exit(1)
    dec = JOBS / job / "decision.md"
    text = dec.read_text() if dec.exists() else ""
    asked_text = section(text, "For the human") \
        or "(decision.md has no `## For the human` section on this Mac)"
    why = section(text, "Why")
    parts = ["## The factory asked", asked_text, ""]
    if why:
        # Nested under the question (### never ends a ## section): the
        # approver reads the factory's reasons next to the owner's answer.
        parts += ["### Why", why, ""]
    parts += ["## The owner answered"]
    for a in answers:
        parts += [f"### {a['source']}, {a['at']}", a["body"], ""]
    out = JOBS / job / "answers.md"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text("\n".join(parts).rstrip() + "\n")
    record_answered(job, found[-1]["t"], len(answers), file_sha(out),
                    retry_push=bool(d.get("retry_push")) and plain_push_retry(answers))
    print(json.dumps({"answers": answers, "file": str(out), **extra}))


def plain_push_retry(answers: list[dict]) -> bool:
    """Only one unqualified owner retry. Never infer intent from the question."""
    if len(answers) != 1:
        return False
    body = answers[0]["body"].strip()
    if chat_tier(body):
        choice, _, context = body.partition("\n\nQuestion: ")
        question, _, trailer = context.partition("\n\n")
        if not question or "\n" in question or not CHAT_TRAILER.fullmatch(trailer):
            return False
        body = choice
    return bool(re.fullmatch(r"Owner: (?:I'll restore them; )?retry(?: \(Recommended\))?", body, re.I))


def record_answered(job: str, t: float, count: int, sha: str | None, *, retry_push: bool = False) -> None:
    """Keep `answered` (helper-kept): the time of the latest owner answer
    `F answers` found. The rules the owner delegated read it (provisional
    decisions, dissent at the cap). Written for a parked job only: an active
    one belongs to the session that leases it."""
    if READ_ONLY:
        return
    d: dict = {}
    try:
        d = load(job)
        if d.get("phase") not in PARKED:
            return
        at = dt.datetime.fromtimestamp(t, dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        old = d.get("answered") or {}
        if (epoch(old.get("at")) or 0) >= epoch(at) and old.get("sha") == sha:
            return
        d["answered"] = {"at": at, "count": count, "sha": sha}
        if d.get("retry_push"):
            if retry_push:
                d["retry_push"]["answer_sha"] = sha
            else:
                d["retry_push"].pop("answer_sha", None)
        save(d)
    except SystemExit:
        # Linear refused or a concurrent write won. A job built on a rule the
        # owner delegated needs the record before it is reopened: exit as the
        # save did (4 or 5: run F answers again). Any other job goes on.
        if d.get("provisional") or d.get("xmodel_dissent") or d.get("retry_push"):
            raise
        print("factory: the answer time was not recorded (no delegated rule needs it)",
              file=sys.stderr)


# Fix round 4 (design review D-e): the fields `answers` reads on an entry
# the owner typed. A Claude Code update that drops or renames one makes every
# chat answer fail closed; doctor says so.
CHAT_SHAPE = ("type", "uuid", "sessionId", "timestamp", "entrypoint", "origin", "turnOrigin",
              "promptSource", "message")
CHAT_SHAPE_TAIL = 4 * 1024 * 1024  # bytes read from the end of each transcript


def chat_shape_doctor() -> dict:
    """The newest typed prompt in this Mac's newest main transcripts: its
    Claude Code version and any field `answers` needs that it lacks. Reads
    metadata only; no text is kept or printed."""
    try:
        files = sorted((p for p in CLAUDE_PROJECTS.glob("*/*.jsonl") if p.is_file()),
                       key=lambda p: p.stat().st_mtime, reverse=True)[:5]
    except OSError:
        files = []
    for f in files:
        try:
            with open(f, "rb") as fh:
                size = fh.seek(0, os.SEEK_END)
                fh.seek(max(0, size - CHAT_SHAPE_TAIL))
                lines = fh.read().decode("utf-8", "replace").splitlines()
        except OSError:
            continue
        for line in reversed(lines):
            try:
                e = json.loads(line)
            except ValueError:
                continue
            if not isinstance(e, dict) or e.get("type") != "user" or e.get("isSidechain") \
                    or e.get("isMeta") or "toolUseResult" in e:
                continue
            c = (e.get("message") or {}).get("content") if isinstance(e.get("message"), dict) else None
            o = e.get("origin")
            # A prompt (not a notification, a scheduled or an SDK turn, not a
            # background session) by the fields both old and new shapes keep.
            if not isinstance(c, str) or "sessionKind" in e:
                continue
            # Fix round 4.2: a slash command's entry has no promptSource.
            if c.lstrip().startswith(("<command-message>", "<command-name>")):
                continue
            if (isinstance(o, dict) and o.get("kind") != "human") or                     e.get("turnOrigin") not in (None, "human"):
                continue
            if not (isinstance(o, dict) or e.get("promptSource") in ("typed", "queued", "sdk")):
                continue
            missing = [k for k in CHAT_SHAPE if k not in e]
            if isinstance(o, dict) and "kind" not in o:
                missing.append("origin.kind")
            src = e.get("promptSource")
            if "promptSource" in e and src != "suggestion_accepted" and \
                    src not in CHAT_PROMPT_SOURCES.get(e.get("entrypoint"), ()):
                missing.append(f"a known promptSource ({src!r} for entrypoint "
                               f"{e.get('entrypoint')!r})")
            out = {"version": e.get("version"), "missing": missing}
            if missing:
                out["warning"] = (f"Claude Code {e.get('version') or '(unknown version)'} writes "
                                  f"typed prompts without {', '.join(missing)}: `F answers` "
                                  "rejects every owner answer from chat until bin/factory "
                                  "reads the new shape")
            return out
    return {"version": None, "missing": [], "note": "no typed prompt found in the newest transcripts"}
