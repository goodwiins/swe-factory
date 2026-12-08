#!/usr/bin/env python3
"""Gate integrity (GOO-880): the factory's gate files checked against the
plugin's own lock when a hook runs, and who wrote a gate record.

One macOS user runs the orchestrating session, its subagents and the helper,
so every file under ~/.claude can be written by the agents the gates police.
This module raises the bar and makes tampering visible. It does not make
tampering impossible: see "Limits".

1. Gate files. GATES are the helper (bin/factory, where `F push` and
   `F evidence` live), the hook gates and this module. When the plugin's
   gh-guard or linear-guard runs, guard() checks each one, as installed under
   ~/.claude/factory and as shipped in the plugin, against payload.lock.json
   in the plugin folder that holds this file. The installed copy must hold
   the lock's sha256, or one the lock's history lists (an older release that
   stays installed while a job runs); the plugin's copy must hold the lock's
   own. The sync state file is never read. On a mismatch gh-guard refuses
   every Bash call that runs the helper or a gate script, and linear-guard
   refuses its calls (fail closed). Outside a plugin (the test suite, a hand
   install) there is no lock, so nothing is checked.

2. Writers. The PostToolUse hook (`gate_integrity.py record`) notes, for a
   Write, Edit or MultiEdit of a gate record in a job folder (decision.md,
   round-N/review-<lens>.md, pr-review.md), the file's sha256 after the
   write, the agent type, agent id and session id Claude Code put in the hook
   input, signed with an HMAC key. The helper notes its own records (bind) and
   reads a record's writer back (binding): it counts only while the signature
   holds and the file still has the noted sha256. A file written any other way
   (Bash, a copy, an edit after the write) has no writer.

Keys. gate-private/key is 32 random bytes, mode 0600, made by the first hook
or helper that needs it. gh-guard refuses a Bash command that names it or
the verify record key (verify-private/.record-key). The helper's run
sandboxes (verify runs, the builder's checked commands) read nothing under
the home but their own folders, so a run there cannot read either; an
agent's own Bash call is not sandboxed (see Limits).

Limits. A same-user process can still read the key by a name built at run
time, or replace it, and sign what it likes; it can also edit the plugin's
lock together with a gate. What it cannot do is pass a gate by writing a
record or editing a gate file alone. Claude Code's sandbox, with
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
import stat
import sys
import time
from pathlib import Path

# Relative to ~/.claude, and to payload/ in the plugin.
GATES = ("factory/bin/factory", "factory/bin/gh-guard", "factory/bin/linear-guard",
         "factory/bin/factory-edit-check", "factory/bin/factory-related-tests",
         "factory/bin/factory-owner-chat", "factory/lib/gate_integrity.py")
# The hooks load the plugin's own copy of this module; the installed one is
# only the helper's. It is new in this release: while an upgrade waits for a
# running job, it is not installed yet. Present, it must match.
INSTALLED_MAY_BE_MISSING = ("factory/lib/gate_integrity.py",)
SHA = re.compile(r"[0-9a-f]{64}")
# A Bash call that runs the helper or a gate script: the helper by path, the
# `F` the skills call it, or `factory` as a word (gh-guard's HELPER_REMOTE).
GATE_CALL = re.compile(
    r"factory/bin/(?:factory|factory-related-tests|factory-edit-check|factory-owner-chat)(?![\w.-])"
    r"|(?:^|[\s;&|(`'\"])\$?\{?F\}?(?=[\s;&|)`'\"]|$)"
    r"|(?:^|[\s;&|(`'\"/])factory(?=[\s;&|)`'\"]|$)")
# The two HMAC keys, by name, after quotes, backslashes and blanks are dropped.
KEY_NAME = re.compile(r"(?i)gate-private|record-key")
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
    `missing`, `not a regular file`, `unreadable`. A link is never followed."""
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
        h = hashlib.sha256()
        while True:
            chunk = os.read(fd, 1 << 20)
            if not chunk:
                break
            h.update(chunk)
        return h.hexdigest()
    except OSError:
        return "unreadable"
    finally:
        os.close(fd)


def _seen(state: str) -> str:
    return f"sha256 {state[:12]}" if SHA.fullmatch(state) else state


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
        lock = json.loads((root / "payload.lock.json").read_bytes())
        files = {e["dst"]: e for e in lock["files"]}
        history = lock.get("history") or {}
        if not isinstance(history, dict):
            raise TypeError("history")
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as e:
        return [f"the plugin's payload.lock.json cannot be read ({type(e).__name__})"]
    out = []
    # A home with no ~/.claude/factory has no helper, records or installed
    # gates to protect (a new Mac before its first factory-sync); its plugin
    # copies are still checked.
    installed = os.path.lexists(home / ".claude" / "factory")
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
            continue
        if got not in shipped:
            out.append(f"~/{dst} ({_seen(got)}, which no release of the plugin shipped)")
    return out


def gate_refusal(problems: list[str]) -> str:
    return ("Blocked a factory call (GOO-880): these gate files differ from the plugin's lock, "
            f"so no gate can be trusted until they match: {'; '.join(problems[:6])}"
            + (f" and {len(problems) - 6} more" if len(problems) > 6 else "")
            + ". A new session restores the guards (factory-sync); a changed helper or lib stays "
            "until the owner runs factory-sync --status, then --force <path>, in a terminal.")


def bash_reason(command: str) -> str | None:
    """Why gh-guard refuses this Bash command before its own checks, or None."""
    if KEY_NAME.search(re.sub(r"[\s\"'\\]", "", command)):
        return ("Blocked a command that names a factory key (gate-private/ or the verify record "
                "key, GOO-880): only the hooks and the helper read them.")
    if GATE_CALL.search(command):
        probs = gate_problems()
        if probs:
            return gate_refusal(probs)
    return None


def hook_reason(data: dict, name: str) -> str | None:
    if name == "linear-guard":
        probs = gate_problems()
        return gate_refusal(probs) if probs else None
    if data.get("tool_name") in FILE_TOOLS:
        return None
    ti = data.get("tool_input")
    cmd = ti.get("command") if isinstance(ti, dict) else None
    return bash_reason(cmd) if isinstance(cmd, str) else None


def guard(run, name: str) -> int:
    """The entry of gh-guard and linear-guard: refuse the call when the gate
    files differ from the lock (or, for gh-guard, when a command names a
    key), else hand the same input to the guard's own main()."""
    raw = sys.stdin.read()
    try:
        data = json.loads(raw)
        why = hook_reason(data, name) if isinstance(data, dict) else None
    except ValueError:
        why = None  # unreadable input: the guard's own rules decide
    if why:
        print(json.dumps({"hookSpecificOutput": {
            "hookEventName": "PreToolUse",
            "permissionDecision": "deny",
            "permissionDecisionReason": why,
        }}))
        return 0
    sys.stdin = io.StringIO(raw)
    return run()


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


def bind(job: str, rel: str, writer: str, factory: Path | None = None, **meta) -> bool:
    """Note, signed, that `writer` wrote the record's current content. False
    when the record or the key cannot be read, or the note not written."""
    if not JOB_ID.fullmatch(job or "") or not RECORD.fullmatch(rel or ""):
        return False
    sha = file_state(record_path(job, rel, factory))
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


def binding(job: str, rel: str, factory: Path | None = None) -> tuple[dict | None, str]:
    """(the signed note on the record's current content, "") or (None, why
    the record has no writer)."""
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
    except (OSError, ValueError):
        return None, "the writer note cannot be read"
    if not isinstance(body, dict):
        return None, "the writer note cannot be read"
    mac = body.pop("mac", None)
    if not isinstance(mac, str) or not hmac.compare_digest(mac, _mac(key, body)):
        return None, "the writer note's signature does not match (changed outside the hook)"
    if body.get("job") != job or body.get("path") != rel:
        return None, "the writer note is for another record"
    if file_state(record_path(job, rel, factory)) != body.get("sha256"):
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
