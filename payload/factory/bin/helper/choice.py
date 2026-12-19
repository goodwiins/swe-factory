# Part of bin/factory. The Codex plugin calls codex_choice in-process from
# its stdio MCP server. No shell command accepts an answer from an agent.
from __future__ import annotations

import datetime as dt
import fcntl
import json
import os
import re
import subprocess
import sys
import unicodedata
from pathlib import Path

CODEX_TEAM = "2DC432GLL2"
CUSTOM_CHOICE = "Custom answer"
CHOICE_LIMIT = 65536
CHOICE_FALLBACK = "Use Reply under the current Factory question in Linear."


def codex_choice_host(chain) -> str | None:
    """Only a direct signed Codex client. The desktop app can use a signed
    helper. A terminal can have the npm CLI launcher directly above Codex."""
    if (not isinstance(chain, list) or not 2 <= len(chain) <= CHAT_CHAIN_MAX
            or any(not isinstance(p, dict) or not isinstance(p.get("path"), str)
                   or p.get("claude") is not False for p in chain)
            or not _chat_sig_is(chain[0], ("developer", "codex", CODEX_TEAM))
            or _chat_late_chain(chain)):
        return None
    top, mid = chain[-1], chain[1:-1]
    if _chat_sig_is(top, ("developer", "com.openai.codex", CODEX_TEAM)):
        if all(_chat_sig_is(p, ("developer", "com.openai.codex.helper", CODEX_TEAM)) for p in mid):
            return "desktop"
        return None
    if top["path"] not in chat_terminals() + CHAT_VSCODE:
        return None
    want = CHAT_HOST_SIGS.get(top["path"])
    if not _chat_sig_is(top, want):
        return None
    if mid and Path(mid[0]["path"]).name == "node":
        mid = mid[1:]
    if all(p["path"] in CHAT_SHELLS + (CHAT_LOGIN, chat_herdr())
           or (want and want[2] and _chat_sig_is(p, ("developer", None, want[2]))) for p in mid):
        return "cli"
    return None


def codex_local_invocation(block: bytearray, size: int) -> bool:
    """Use only Darwin's counted arguments. ps flattens the boundaries
    between a subcommand, a quoted prompt and a path containing spaces."""
    if not 4 < size <= len(block):
        return False
    count = int.from_bytes(block[:4], sys.byteorder, signed=True)
    if not 1 <= count <= size - 4:
        return False
    pos = block.find(b"\0", 4, size)  # skip the saved executable path and padding
    if pos <= 4:
        return False
    executable = os.path.basename(bytes(block[4:pos]))
    while pos < size and not block[pos]:
        pos += 1
    values = {b"-p", b"--profile", b"-c", b"--config", b"--enable", b"--disable", b"-m", b"--model",
              b"--sandbox", b"-s", b"-C", b"--cd", b"--add-dir", b"-a", b"--ask-for-approval",
              b"-i", b"--image", b"--local-provider"}
    excluded = {b"--remote", b"--cloud", b"--approve-for-me", b"--dangerously-bypass-approvals-and-sandbox",
                b"--dangerously-bypass-hook-trust"}
    commands = {b"app-server", b"exec", b"e", b"review", b"mcp-server", b"debug", b"exec-server",
                b"remote-control"}
    skip_value = False
    for i in range(count):
        end = block.find(b"\0", pos, size)
        if end < 0:
            return False
        if i == 0:
            # Padding can conceal an empty program name. Never let a
            # positional argument take its place. Keep the codex symlink.
            if os.path.basename(bytes(block[pos:end])) not in (executable, b"codex"):
                return False
        elif not skip_value:
            word = bytes(block[pos:end])
            if word.partition(b"=")[0] in excluded or word in commands:
                return False
            skip_value = word in values
        else:
            skip_value = False
        pos = end + 1
    return not skip_value


def codex_interactive_cli(pid: int) -> bool:
    """Only the verified direct parent on an attached Mac terminal.
    Inspect its launch mode in memory. Never save or print arguments."""
    import ctypes
    if sys.platform != "darwin" or pid != os.getppid():
        return False
    try:
        row = subprocess.run(["/bin/ps", "-p", str(pid), "-o", "tty="],
                             text=True, capture_output=True, timeout=2, check=True)
        if not re.fullmatch(r"(?:/dev/)?tty[A-Za-z0-9]+", row.stdout.strip()):
            return False
        block = bytearray(os.sysconf("SC_ARG_MAX"))
        size = ctypes.c_size_t(len(block))
        mib = (ctypes.c_int * 3)(1, 49, pid)  # CTL_KERN, KERN_PROCARGS2, direct parent
        data = ctypes.c_char.from_buffer(block)
        try:
            result = ctypes.CDLL(None).sysctl(mib, 3, ctypes.byref(data), ctypes.byref(size), None, 0)
            return (result == 0 and pid == os.getppid() and codex_local_invocation(block, size.value))
        finally:
            ctypes.memset(ctypes.byref(data), 0, len(block))
    except (AttributeError, ValueError, OSError, subprocess.SubprocessError):
        return False


def choice_options(question: str) -> list[str]:
    """Only a final explicit options block. Old free-form questions remain
    free-form. Never turn an arbitrary Markdown list into decisions."""
    lines = question.strip().splitlines()
    if lines.count("Options:") != 1 or "~~~" in question or "```" in question:
        return []
    idx = lines.index("Options:")
    rows = lines[idx + 1:]
    if not idx or not 2 <= len(rows) <= 4 or any(not s.startswith("- ") for s in rows):
        return []
    labels = [s[2:] for s in rows]
    if len({s.casefold() for s in labels + [CUSTOM_CHOICE]}) != len(labels) + 1:
        return []
    for label in labels:
        normal = unicodedata.normalize("NFKC", label).lower()
        if (not 0 < len(label) <= 260 or label != label.strip() or label.startswith("[")
                or any(unicodedata.category(ch) in ("Cc", "Cf") for ch in label)
                or "(from chat," in normal or "[owner-answer " in normal or not direct_reply(label)):
            return []
    return labels


def choice_form(d: dict, question: str, *, custom: bool = False) -> dict:
    """A single required field. Some CLI clients cannot submit a blank
    optional field. Only open text entry when the owner asks for it."""
    options = [] if custom else choice_options(question)
    if options:
        question = question.partition("\nOptions:\n")[0].rstrip()
        fields = {"choice": {"type": "string", "title": "Decision", "enum": options + [CUSTOM_CHOICE]}}
    else:
        fields = {"custom": {"type": "string", "title": "Your decision", "maxLength": CHOICE_LIMIT}}
    return {"message": f"{d['linear']} · {d['id']}\n\n{question}",
            "requestedSchema": {"type": "object", "properties": fields, "required": list(fields)}}


def selected_choice(response: dict, options: list[str]) -> str | None:
    """An accepted form with exactly the field shown. Never assume a default."""
    data = response.get("content")
    if response.get("action") != "accept" or not isinstance(data, dict):
        return None
    if options:
        if set(data) == {"choice"} and data["choice"] in options:
            return data["choice"]
        return None
    if set(data) != {"custom"} or not isinstance(data["custom"], str):
        return None
    text = data["custom"].strip()
    # Preserve joining characters in words and emoji. A string of joiners
    # or whitespace alone is still empty.
    visible = text.replace("\u200c", "").replace("\u200d", "")
    if (visible.strip() and len(text) <= CHOICE_LIMIT
            and not any(unicodedata.category(ch) in ("Cc", "Cf", "Cs") and ch not in "\n\t\r"
                        for ch in visible)):
        return text
    return None


def codex_record_problem(rec: dict) -> str | None:
    """Verify the local delivery receipt. Like the Claude capture, this is
    ordinary decision evidence only. It never establishes owner-terminal authority."""
    if (not codex_choice_host(rec.get("chain"))
            or not re.fullmatch(r"[a-f0-9]{32}", rec.get("tool_use_id") or "")
            or not re.fullmatch(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}", rec.get("session_id") or "")
            or not epoch(rec.get("ts")) or not rec.get("binding")
            or not isinstance(rec.get("answer"), str) or not 0 < len(rec["answer"].strip()) <= CHOICE_LIMIT
            or rec.get("options") != choice_options(rec["question"])
            or rec.get("field") not in ("choice", "custom")
            or (rec["field"] == "choice" and rec["answer"] not in rec["options"])
            or rec.get("sha256") != chat_sha(rec)):
        return "invalid Codex choice receipt"
    return None


def codex_choice(job: str, thread: str, elicit) -> dict:
    """Select once, capture durably, then let the normal collector commit.
    The form waits with only a picker lock, never a job or shared store lock."""
    def status(state, message):
        return {"job": job, "status": state, "message": message}

    def applied(d, nonce=None):
        cleanup = d.get("answer_cleanup") or {}
        saved = d.get("answered") or {}
        scope = saved.get("scope") or {}
        phase = d.get("phase")
        outcome = cleanup.get("outcome")
        if (d.get("id") == job and not saved.get("deferred")
                and scope.get("kind") in ("POLICY", "DEFECT") and scope.get("linear") == d.get("linear")
                and outcome in ANSWER_OUTCOMES and phase == ("abandoned" if outcome == "rebuild" else outcome)
                and re.fullmatch(r"[a-f0-9]{32}", cleanup.get("token") or "")
                and d.get("linear") and cleanup.get("linear") == d["linear"]
                and cleanup.get("thread") == saved.get("thread") == question_thread(job, scope)
                and cleanup.get("dialog_id") and cleanup["dialog_id"] == saved.get("dialog_id")
                and (nonce is None or cleanup["dialog_id"] == nonce)):
            return {**status("applied", f"Factory {ANSWER_OUTCOMES[outcome]}."),
                    "outcome": outcome, "cleanup_pending": pending_answer_label(d)}
        return None

    unavailable = status("rejected", "No verified local Codex dialog is available. " + CHOICE_FALLBACK)
    if (READ_ONLY or not JOB_ID.fullmatch(job) or not re.fullmatch(
            r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}", thread)
            or codex_plugin_state() != "enabled"):
        return unavailable
    hook = chat_owner_hook()
    parent = os.getppid()
    count, chain = hook.process_chain()
    host_kind = codex_choice_host(chain)
    if (count != 0 or not host_kind or (host_kind == "cli" and not codex_interactive_cli(parent))
            or parent != os.getppid()):
        return unavailable
    if not dialog_files(job) or chat_store_problem():
        return unavailable
    fd = hook.open_chat_file(job + ".picker", os.O_RDWR)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return status("pending", "A dialog is already open for this job. Wait for it to finish.")
        use_repo(repo_of_job(job, pending=True))
        d = load(job)
        if d["id"] != job or d.get("home") not in (None, host()) or d.get("hold") or resolving(d):
            return unavailable
        if not waits_on_owner(d):
            return applied(d) or status(
                "rejected", "No ordinary decision is pending. Keep privileged steps in the owner's terminal.")
        if problem := question_refresh(d):
            return status("rejected", problem)
        if not d.get("linear") or not dialog_consistent(d) or not question_id(d):
            return unavailable
        saved = status("saved", "Decision saved. Follow the normal answer workflow now. Do not ask again.")
        binding = dialog_binding(d)
        before = collect_answers(d)
        if before.get("status") == "saved":
            return saved
        if problem := question_refresh(d):
            return status("rejected", problem)
        if current_answer(d) and d["answered"].get("deferred") == "missing":
            return status("pending", "Checking the last reply. Retry collection without asking again.")
        if dialog_unavailable(d) or not dialog_consistent(d) or binding != dialog_binding(d):
            return unavailable
        check_answer_revision(d)
        if before.get("needs_question"):
            post_question(d)
        question = chat_question(d)
        if not question or binding != dialog_binding(d):
            return unavailable
        nonce = os.urandom(16).hex()
        deferred_at = dialog_deferred_at(d)
        options = choice_options(question)
        response = elicit(choice_form(d, question))
        custom = not options
        changed = status("rejected", "The job changed while the form was open. Refresh the decision.")
        if (options and isinstance(response, dict) and response.get("action") == "accept"
                and response.get("content") == {"choice": CUSTOM_CHOICE}):
            if parent != os.getppid() or binding != dialog_binding(d):
                return changed
            custom = True
            response = elicit(choice_form(d, question, custom=True))
        if not isinstance(response, dict) or response.get("action") in ("cancel", "decline"):
            return status("cancelled", "No choice submitted. The job is still waiting. " + CHOICE_FALLBACK)
        answer = selected_choice(response, [] if custom else options)
        if not answer or parent != os.getppid():
            return status("rejected", "No single choice was verified. " + CHOICE_FALLBACK)
        rec = {"id": job, "source": "codex", "session_id": thread, "tool_use_id": nonce,
               "chain": chain, "question": question, "answer": answer, "field": "custom" if custom else "choice",
               "options": options, "binding": binding, "deferred_at": deferred_at,
               "ts": dt.datetime.now(dt.timezone.utc).isoformat()}
        rec["sha256"] = chat_sha(rec)
        if not dialog_matches(d, rec):
            return changed
        # No network read between Accept and fsync. If the process exits
        # after capture, the next collector verifies the same binding.
        try:
            hook.append(rec)
        except (OSError, ValueError):
            return status("unconfirmed", "Local delivery is uncertain. Check F answers before asking again.")
        try:
            latest = load(job)
            committed = applied(latest, nonce)
            if committed:
                return committed
            if (latest.get("id") != job or not dialog_consistent(latest)
                    or not waits_on_owner(latest) or binding != dialog_binding(latest)
                    or rec["deferred_at"] != dialog_deferred_at(latest)):
                return changed
            if latest.get("hold") or resolving(latest):
                return status("pending", "Captured on this Mac. The job is paused. Do not ask again.")
            result = collect_answers(latest)
            if result.get("status") == "saved":
                if result.get("dialog_id") == nonce:
                    return saved
                return status("superseded", "Another answer is current or tied. Follow the saved decision "
                              "without asking again. Do not attribute it to this form.")
            if result.get("deferred"):
                return status("pending", "Captured on this Mac. Recheck this decision without asking again.")
            return status("rejected", "The choice could not be verified. Check the current decision.")
        except (SystemExit, StoreError, OSError, ValueError):
            return status("pending", "Captured on this Mac. Retry F answers for this job without asking again.")
    except (SystemExit, StoreError, OSError, ValueError):
        return status("rejected", "Factory could not check the current decision. Retry F answers before asking.")
    finally:
        os.close(fd)
