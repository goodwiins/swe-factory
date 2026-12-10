"""Review and verify file headers, the hidden `## Re-run` section, and the
owner text no artifact shows."""

from __future__ import annotations

import re
from collections.abc import Callable

HIDDEN_NOTICE = "hidden: environment values; open the file on disk"

# A level-2 heading, as the helper's section() finds one: `##`, then a space
# or a tab. The Re-run redactor and the header parser share it.
_SECTION = r"##[ \t]"
# The body of a `## Re-run` section runs to the next level-2 heading or the
# end, like the helper's section(). A `###` heading inside stays in the body.
_RERUN = re.compile(
    rf"(?ms)^({_SECTION}[ \t]*Re-run\b[^\n]*)(?:\n|\Z)(.*?)(?=^{_SECTION}|\Z)"
)
_SECTION_START = re.compile(rf"^{_SECTION}")

# GOO-828: an artifact never hands the owner a step only they may take, nor
# the forms that answer for them. Each match becomes OWNER_NOTICE, to the end
# of its code span or line. The forms are the ones the helper and the
# owner-chat hook act on, as they spell them:
# - an owner command and its arguments: `F set|reopen|release|adopt|
#   authorize-rework ...`, the same through a path to `bin/factory`, or a bare
#   `factory <command>` before a job id, a GOO id or a `<...>` placeholder;
#   and `factory-sync ... --force`;
# - the chat prompt `owner: <job or GOO-n> ...` (also with a `<...>` id) and
#   the `[owner-answer ...]` marker (the helper's CHAT_PROMPT, CHAT_MARKER);
# - the line the owner-chat hook prints after an `owner:` prompt
#   (`owner answer recorded for ...; post it now: ...`);
# - an owner-chat link, one that opens a Claude session with a prompt filled
#   in (`claude://...`, `vscode://anthropic.claude-code/...`, a claude.ai link
#   with `q=` or `prompt=`): the whole markdown link when it is one.
# Every pattern scans a line at most once per match, so an artifact cut at
# 2 MB cannot hold a request for long.
OWNER_NOTICE = "(hidden: owner text)"
_CHAT_ID = r"(?:\d{4}-\d{2}-\d{2}-[a-z0-9](?:[a-z0-9-]{0,100}[a-z0-9])?|goo-\d{1,7})"
_REST = r"[^`\n]*"  # to the end of the code span or the line
_PATHED = r"(?:[\w.~$/-]*/)?"  # an optional path before a program's name
_OWNER_COMMANDS = r"(?:set|reopen|release|adopt|authorize-rework)"
_URL_REST = r"[^\s`<>\"')\]]*"
_CHAT_URL = re.compile(
    r"(?i)(?:(?<![a-z0-9+.-])(?:claude:/|[a-z][a-z0-9+.-]*://anthropic\.claude)"
    r"|https?://(?:[a-z0-9-]+\.)*claude\.ai/)" + _URL_REST
)
_PROMPT_QUERY = re.compile(r"(?i)[?&](?:q|prompt)=")


def _chat_link(url: str) -> bool:
    """A deep link that starts a Claude session, or a claude.ai link that
    fills in a prompt (`q=`, `prompt=`)."""
    m = _CHAT_URL.match(url)
    if not m:
        return False
    if not m.group().lower().startswith(("http:", "https:")):
        return True
    return _PROMPT_QUERY.search(m.group()) is not None


def _hidden_if(test: Callable[[re.Match[str]], object]) -> Callable[[re.Match[str]], str]:
    return lambda m: OWNER_NOTICE if test(m) else m.group()


_FORCE = re.compile(r"[ \t]--force(?![\w-])")
_OWNER: tuple[tuple[re.Pattern[str], str | Callable[[re.Match[str]], str]], ...] = (
    (
        re.compile(r"\[[^\[\]\n]*+\]\([ \t]*+([^()\[\]\s]*+)(?:[ \t][^()\n]*+)?\)"),
        _hidden_if(lambda m: _chat_link(m.group(1))),
    ),
    (_CHAT_URL, _hidden_if(lambda m: _chat_link(m.group()))),
    (re.compile(r"(?i)\[owner-answer\b[^\[\]\n]*+\]"), OWNER_NOTICE),
    (re.compile(r"(?i)owner answer recorded for\b[^\n]*"), OWNER_NOTICE),
    (re.compile(rf"(?i)(?<![\w-])owner[ \t]*:[ \t]*(?:{_CHAT_ID}(?![a-z0-9-])|<[^<>\n]*+>){_REST}"), OWNER_NOTICE),
    (re.compile(rf"(?<![\w./~$-])(?:F|{_PATHED}bin/factory)[ \t]+{_OWNER_COMMANDS}(?![\w-]){_REST}"), OWNER_NOTICE),
    (
        re.compile(
            rf"(?<![\w./~$-])factory[ \t]+{_OWNER_COMMANDS}[ \t]+"
            rf"(?=<|(?i:{_CHAT_ID})(?![a-z0-9-])){_REST}"
        ),
        OWNER_NOTICE,
    ),
    (
        re.compile(rf"(?<![\w./~$-]){_PATHED}factory-sync(?![\w-]){_REST}"),
        _hidden_if(lambda m: _FORCE.search(m.group())),
    ),
)

VERIFY_KEYS = (
    "VERDICT",
    "HEAD",
    "BASE",
    "MODE",
    "PROOF",
    "REPRO-SHA",
    "WHY",
    "CLAIMED",
    "OBSERVES",
)
_HEADER_LINE = re.compile(r"^([A-Z][A-Z-]*):[ \t]*(.*)$")


def hide_rerun(text: str) -> str:
    """Replace the body of every `## Re-run` section with HIDDEN_NOTICE.
    LF, CRLF and bare CR all end a line: the text is returned with LF line
    ends, so no line ending can hide a heading from the section matcher."""
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    return _RERUN.sub(lambda m: f"{m.group(1)}\n\n{HIDDEN_NOTICE}\n", text)


def hide_owner(text: str) -> str:
    """Replace every owner command, owner-chat link, `owner:` prompt,
    `[owner-answer]` marker and owner-chat hook line with OWNER_NOTICE."""
    for pattern, repl in _OWNER:
        text = pattern.sub(repl, text)
    return text


def hide(text: str) -> str:
    """An artifact as the page may show it: the `## Re-run` bodies and the
    owner text hidden."""
    return hide_owner(hide_rerun(text))


def review_header(text: str) -> tuple[str, str, str]:
    """Line 1, and HEAD and BASE from lines 2 and 3, as the helper's
    review_header reads them."""
    lines = text.splitlines() + ["", "", ""]
    return (
        lines[0].strip(),
        lines[1].strip().removeprefix("HEAD:").strip(),
        lines[2].strip().removeprefix("BASE:").strip(),
    )


def file_verdict(text: str) -> str | None:
    """The verdict word of line 1 (`VERDICT: PASS` gives `PASS`)."""
    first = review_header(text)[0]
    if not first:
        return None
    return first.removeprefix("VERDICT:").strip() or None


def verify_header(text: str) -> dict[str, object]:
    """The header lines of a verify file, up to the first level-2 heading:
    each key of VERIFY_KEYS once, and every `FLAG:` value as a list. The
    `## Re-run` body and the owner text are hidden first, so nothing from
    them can be returned."""
    out: dict[str, object] = {}
    flags: list[str] = []
    for line in hide(text).splitlines():
        if _SECTION_START.match(line):
            break
        m = _HEADER_LINE.match(line.strip())
        if not m:
            continue
        key, value = m.group(1), m.group(2).strip()
        if key == "FLAG":
            flags.append(value)
        elif key in VERIFY_KEYS and key not in out:
            out[key] = value
    out["FLAG"] = flags
    return out
