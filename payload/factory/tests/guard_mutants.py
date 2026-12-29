"""Mutant sweep for the plain-read and dot-rule rules of bin/gh-guard (fix
rounds 6.2 and 6.3). Not a test module (pytest does not collect it) and not shipped
in the guard.

Each mutant removes or flips one rule: an alternative of the plain-read
regex (and the heredoc checks next to it), a SYS_BIN folder, an operator or
group the plain-read join allows, a DOTGLOB alternative, a redirect rule of
_plain_redirect, or a part of the shell -c option scan. Fix round 6.3 adds
the reader checks (rg, sed, find, sort, uniq, a prefix assignment), the `$`
and glob checks on words and `<` targets, the dot rule itself, the lookup
budget, deadline and slow roots, and each nested site that carries the
outer dot switch (from review 6.2's extra mutants). GOO-872 adds the
hook's own deadline and the size limit of a risky command. For each one the
stage tree is copied, the rule is changed in the copy's bin/gh-guard, and
the copy's tests are run (test_owner_chat.py unless the mutant names
others). A mutant whose tests all pass survives: no test pins that rule.

Usage (from any folder; pytest must be importable by this python):
    python guard_mutants.py --out DIR [--jobs N] [--only ID,ID] [--stage ROOT]
ROOT is the folder that mirrors ~/.claude (default: two levels above this
file's folder). Results: DIR/results.json and one line per mutant on stdout.
Add --baseline: when the unchanged copy fails, every "killed" is worthless.
"""
from __future__ import annotations

import argparse
import concurrent.futures as cf
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent

PLAIN = 'plain = not bodies and "<<" not in command and not re.search(r"\\$\\(|`|[<>]\\(", raw)'
DOTGLOB_HEAD = r"dot_?glob|glob_?dots|globignore|setopt|shopt|\bset\s+-o|emulate".split("|")
DOTGLOB_QUAL = r"(?-i:\(\s*[^()\s]*D)"  # a zsh qualifier list holding D
DOTGLOB_LINE = ('DOTGLOB = re.compile(r"(?i)' + "|".join(DOTGLOB_HEAD) + '"\n'
                '                     r"|' + DOTGLOB_QUAL + '")')
SYS_BIN = ["/bin", "/usr/bin", "/usr/local/bin", "/opt/homebrew/bin"]
SYS_BIN_LINE = "SYS_BIN = {" + ", ".join(f'"{d}"' for d in SYS_BIN) + "}"
OP_LINE = 'if op and (not set(op) <= set(";&|()\\n") or ";;" in op):'
STRIP_LINE = 'while argv and argv[0] in ("{", "}", "!"):'
DEVNULL_OPS = [">", ">>", "&>", "&>>", ">&"]
DEVNULL_LINE = "PLAIN_REDIRECT_DEVNULL = {" + ", ".join(f'"{o}"' for o in DEVNULL_OPS) + "}"
FD_LINE = 'return op in (">&", "<&") and bool(re.fullmatch(r"\\d+-?|-", target))'


# Mutants no test can kill, with why. They are still run: one that a test
# kills is reported, since then the reason here is wrong.
EQUIVALENT = {
    "plain-drop-bodies": "every heredoc in `bodies` leaves its `<<` line in `command` "
                         "(_heredoc_split keeps the line), so `\"<<\" not in command` "
                         "already makes the call not plain",
    "group-drop-}": "a segment that starts with `}` is `}` alone (or `} }`) in valid "
                    "bash and zsh; the trailing-`}` strip clears it; a `}` followed by "
                    "words is a syntax error, and the mutant only denies more",
    # fix round 6.3 (review 6.2)
    "prefix-assign-allowed": "an argv[0] that matches ASSIGN holds `=`: with a `/` its folder "
                             "holds `=` and is not in SYS_BIN; with no `/` its basename holds "
                             "`=` and is no PLAIN_READERS name, so the next checks refuse it "
                             "anyway (prefix-assign-skipped is the form a test can kill)",
}


def _plain(regex: str | None = None, bodies: bool = True, heredoc: bool = True) -> str:
    out = "plain = "
    parts = []
    if bodies:
        parts.append("not bodies")
    if heredoc:
        parts.append('"<<" not in command')
    parts.append(f'not re.search(r"{regex}", raw)' if regex else "True")
    return out + " and ".join(parts)


def mutants() -> list[dict]:
    """id, group, [(old, new), ...], tests."""
    ms: list[dict] = []

    def add(mid, group, pairs, tests=("test_owner_chat.py",)):
        ms.append({"id": mid, "group": group, "pairs": pairs, "tests": list(tests)})

    # plain-read regex alternatives, and the two heredoc checks beside it
    alts = [r"\$\(", "`", r"[<>]\("]
    for i, a in enumerate(alts):
        rest = "|".join(x for k, x in enumerate(alts) if k != i)
        add(f"plain-drop-{['subst', 'backtick', 'procsub'][i]}", "plain-regex", [(PLAIN, _plain(rest))])
    add("plain-procsub-only-<(", "plain-regex", [(PLAIN, _plain(r"\$\(|`|[<]\("))])
    add("plain-procsub-only->(", "plain-regex", [(PLAIN, _plain(r"\$\(|`|[>]\("))])
    add("plain-drop-bodies", "plain-regex", [(PLAIN, _plain("|".join(alts), bodies=False))])
    add("plain-drop-heredoc", "plain-regex", [(PLAIN, _plain("|".join(alts), heredoc=False))])
    # SYS_BIN folders
    for d in SYS_BIN:
        line = "SYS_BIN = {" + ", ".join(f'"{x}"' for x in SYS_BIN if x != d) + "}"
        add(f"sysbin-drop-{d}", "sys-bin", [(SYS_BIN_LINE, line)])
    add("sysbin-any-folder", "sys-bin", [('if "/" in w and os.path.dirname(w) not in SYS_BIN:',
                                           "if False:")])
    # operators and groups a plain read may use
    for ch, name in [(";", "semicolon"), ("&", "amp"), ("|", "pipe"), ("(", "lparen"),
                     (")", "rparen"), ("\\n", "newline")]:
        chars = ";&|()\\n".replace(ch, "", 1)
        add(f"op-drop-{name}", "operator",
            [(OP_LINE, f'if op and (not set(op) <= set("{chars}") or ";;" in op):')])
    add("op-allow-;;", "operator", [(OP_LINE, 'if op and (not set(op) <= set(";&|()\\n")):')])
    add("op-allow-any", "operator", [(OP_LINE, "if False:")])
    for tok, name in [("{", "lbrace"), ("}", "rbrace"), ("!", "bang")]:
        kept = ", ".join(f'"{x}"' for x in ("{", "}", "!") if x != tok)
        add(f"group-drop-{tok}", "operator", [(STRIP_LINE, f"while argv and argv[0] in ({kept},):")])
    add("group-drop-trailing-rbrace", "operator",
        [('while argv and argv[-1] == "}":', "while False:")])
    # DOTGLOB alternatives, and flips
    def dot(alts, flags="(?i)"):
        return [(DOTGLOB_LINE, f'DOTGLOB = re.compile(r"{flags}' + "|".join(alts) + '")')]
    dalts = DOTGLOB_HEAD + [DOTGLOB_QUAL]
    for i, a in enumerate(dalts):
        add(f"dotglob-drop-{a}", "dotglob", dot([x for k, x in enumerate(dalts) if k != i]))
    add("dotglob-case-sensitive", "dotglob", dot(dalts, flags=""))
    add("dotglob-qualifier-D-first", "dotglob", dot(DOTGLOB_HEAD + [r"\(\s*\^?D"]))
    # redirect rules of _plain_redirect
    add("redir-<-not-plain", "redirect", [('    if op == "<":\n        return True  # reads',
                                           '    if op == "<":\n        return False  # reads')])
    for o in DEVNULL_OPS:
        line = "PLAIN_REDIRECT_DEVNULL = {" + ", ".join(f'"{x}"' for x in DEVNULL_OPS if x != o) + "}"
        add(f"redir-devnull-drop-{o}", "redirect", [(DEVNULL_LINE, line)])
    add("redir-devnull-any-target", "redirect",
        [("if op in PLAIN_REDIRECT_DEVNULL and target == os.devnull:",
          "if op in PLAIN_REDIRECT_DEVNULL:")])
    add("redir-fd-drop->&", "redirect", [(FD_LINE, FD_LINE.replace('(">&", "<&")', '("<&",)'))])
    add("redir-fd-drop-<&", "redirect", [(FD_LINE, FD_LINE.replace('(">&", "<&")', '(">&",)'))])
    add("redir-fd-no-close", "redirect", [(FD_LINE, FD_LINE.replace(r"\d+-?|-", r"\d+-?"))])
    add("redir-fd-no-move", "redirect", [(FD_LINE, FD_LINE.replace(r"\d+-?|-", r"\d+|-"))])
    add("redir-fd-any-target", "redirect", [(FD_LINE, FD_LINE.replace(r"\d+-?|-", ".+"))])
    add("redir-fd-none", "redirect", [(FD_LINE, "return False")])
    add("redir-check-off", "redirect",
        [("            if not _plain_redirect(op_, target):\n                plain = False",
          "            if False:\n                plain = False")])
    # the shell -c option scan (fix round 6.2) and the dot switch it carries
    add("shellc-old-scan", "shell-c",
        [("                b, dot = shell_c_body(argv, k)\n",
          '                b, dot = (k + 2, False) if k + 2 < len(argv) and re.fullmatch('
          'r"-[a-z]*c", argv[k + 1]) else (None, False)\n')])
    add("shellc-named-not-dot", "shell-c",
        [("dot = dot or bool(named) or bool(re.search(r\"\\d\", letters))",
          "dot = dot or bool(re.search(r\"\\d\", letters))")])
    add("shellc-digit-not-dot", "shell-c",
        [("dot = dot or bool(named) or bool(re.search(r\"\\d\", letters))",
          "dot = dot or bool(named)")])
    add("shellc-long-not-dot", "shell-c",
        [("            dot = True\n            j += 2 if a in SHELL_OPT_ARG else 1",
          "            j += 2 if a in SHELL_OPT_ARG else 1")])
    add("shellc-long-arg-not-skipped", "shell-c",
        [("j += 2 if a in SHELL_OPT_ARG else 1", "j += 1")])
    add("shellc-named-arg-not-skipped", "shell-c", [("            j += 1 + named\n", "            j += 1\n")])
    add("shellc-no-digit-options", "shell-c",
        [('if re.fullmatch(r"[-+][a-zA-Z0-9]+", a):', 'if re.fullmatch(r"[-+][a-zA-Z]+", a):')])
    add("shellc-plus-c-counts", "shell-c",
        [('has_c = has_c or (a[0] == "-" and "c" in letters)', 'has_c = has_c or "c" in letters')])
    add("shellc-dashdash-not-end", "shell-c", [('        if a in ("--", "-"):\n            j += 1\n            break',
                                                '        if a == "-":\n            j += 1\n            break')])
    add("shellc-body-dot-not-passed", "shell-c",
        [('here or "", depth + 1, dotglob or dot)', 'here or "", depth + 1, dotglob)')])
    add("shellc-no-inherit", "shell-c",
        [("    dotglob = dotglob or bool(DOTGLOB.search(whole))\n",
          "    dotglob = bool(DOTGLOB.search(whole))\n")])
    add("shellc-outer-switch-not-carried", "shell-c",
        [("    dotglob = dotglob or bool(DOTGLOB.search(whole))\n", "")])
    add("shellc-chat-ignores-flag", "shell-c",
        [("prot.dotglob = dotglob or bool(DOTGLOB.search(raw))",
          "prot.dotglob = bool(DOTGLOB.search(raw))")])
    add("shellc-runs-helper-old-scan", "shell-c",
        [("            b, _ = shell_c_body(argv, c)\n",
          '            b = c + 2 if c + 2 < len(argv) and re.fullmatch(r"-[a-z]*c", argv[c + 1]) '
          "else None\n")], tests=("test_owner_chat.py", "test_guard.py"))
    # fix round 6.3, from review 6.2 (extra_mutants.py): the reader checks of
    # _plain_segment, the word and redirect checks of the plain read, the dot
    # rule, and the lookup limits
    for mid, old, new in [
        ("reader-any-command", "check = PLAIN_READERS.get(os.path.basename(w))",
         "check = PLAIN_READERS.get(os.path.basename(w), _any_ok)"),
        ("reader-rg-any", "PLAIN_READERS.update(rg=_rg_ok,", "PLAIN_READERS.update(rg=_any_ok,"),
        ("reader-sed-any", "sed=_sed_ok", "sed=_any_ok"),
        ("reader-sed-program-any", "return bool(progs) and all(SED_PRINT.fullmatch(p) for p in progs)",
         "return True"),
        ("reader-sed-swap-any-flag", r'\1[gpI0-9]*")', r'\1.*")'),
        ("reader-sed-swap-with-more", "        len(progs) == 1 and bool(SED_SWAP.fullmatch(progs[0])))",
         "        bool(progs) and all(SED_SWAP.match(p) for p in progs))"),
        ("reader-sed-options-any", "            return False  # -i, -I, -f, -s, ...",
         "            pass  # mutant"),
        ("reader-find-any", "find=_find_ok", "find=_any_ok"),
        ("reader-sort-any", "sort=_sort_ok", "sort=_any_ok"),
        ("reader-sort-no-T", 're.search(r"[oT]", a[1:])', 're.search(r"[o]", a[1:])'),
        ("reader-sort-no-o", 're.search(r"[oT]", a[1:])', 're.search(r"[T]", a[1:])'),
        ("reader-uniq-any", "uniq=_uniq_ok)", "uniq=_any_ok)"),
        ("prefix-assign-allowed", "    if ASSIGN.match(argv[0]):\n        return False  # RIPGREP",
         "    if False:\n        return False  # RIPGREP"),
        ("prefix-assign-skipped", "    if ASSIGN.match(argv[0]):\n        return False  # RIPGREP",
         "    if ASSIGN.match(argv[0]):\n        return _plain_segment(argv[1:])  # RIPGREP"),
    ]:
        add(mid, "reader", [(old, new)])
    for mid, old, new in [
        ("dollar-word-allowed", 'if "$" in a and getattr(a, "dollar", True) or OPAQUE in a:',
         "if OPAQUE in a:"),
        ("folders-in-groups", 'if any(set(op) & set("()") or {"{", "}", "!"} & set(argv) or', "if any("),
        ("folders-shell-names", "if (m and m.group(1).upper() not in SHELL_NAMES\n", "if (m\n"),
        ("folders-shell-name-prefix", "and not SHELL_NAME.fullmatch(m.group(1).upper()) and", "and"),
        ("folders-printf-word", "and not PRINTF_FORMAT.match(", "and False and not PRINTF_FORMAT.match("),
        ("read-escaped-line-end", "        plain = False  # an escaped backslash", "        pass  # an escaped backslash"),
        ("folders-any-next-operator",
         '                and (k == last or re.fullmatch(r"(?:;|&&|\\n)\\n*", segs[k + 1][2]))\n', ""),
        ("folders-last-operator-only", "[], [], op + t  # `|| `", "[], [], t  # `|| `"),
        ("folders-set-twice",
         '{m.group(1)}(?:\\+?=|\\[)", raw)) == 1):', '{m.group(1)}(?:\\+?=|\\[)", raw)) >= 1):'),
        ("glob-word-allowed", "                if globbed:\n                    plain = False  # no glob",
         "                if False:\n                    plain = False  # no glob"),
        ("glob-redirect-allowed", "                if w and globbed:\n                    plain = False",
         "                if False:\n                    plain = False"),
    ]:
        add(mid, "plain-word", [(old, new)])
    for mid, new in [("dot-rule-always-off", "prot.dotglob = True"),
                     ("dot-rule-never-off", "prot.dotglob = False")]:
        add(mid, "dotglob", [("prot.dotglob = dotglob or bool(DOTGLOB.search(raw))", new)])
    add("deadline-off", "lookup", [("time.monotonic() + LOOKUP_SECONDS", "time.monotonic() + 1e9")])
    add("budget-deny-off", "lookup", [("    if prot.exhausted and not plain:", "    if False:")])
    for r in ["/net/", "/home/", "/network/", "/system/volumes/data/home/", "/system/volumes/data/net/"]:
        add(f"slowroot-drop-{r.strip('/').replace('/', '_')}", "lookup",
            [(f'"{r}"', '"/zz-mutant-never/"')])
    # fix round 6.3, from review 6.2 (extra_mutants2.py): each nested verdict
    # site that carries the outer dot switch
    for mid, old, new in [
        ("inherit-heredoc-off", 'else verdict(body, "" if kind == "ssh" else cwd, depth + 1, dotglob))',
         'else verdict(body, "" if kind == "ssh" else cwd, depth + 1))'),
        ("inherit-subst-off", "        why = verdict(inner, cwd, depth + 1, dotglob)",
         "        why = verdict(inner, cwd, depth + 1)"),
        ("inherit-eval-off",
         '            why = verdict(text, cur or "", depth + 1, dotglob)\n            if why:',
         '            why = verdict(text, cur or "", depth + 1)\n            if why:'),
        ("inherit-c-body-outer-off", 'here or "", depth + 1, dotglob or dot)',
         'here or "", depth + 1, dot)'),
        ("inherit-ssh-off", 'why = verdict(rcmd, "", depth + 1, dotglob)',
         'why = verdict(rcmd, "", depth + 1)'),
    ]:
        add(mid, "inherit", [(old, new)], tests=("test_owner_chat.py", "test_guard.py"))
    # GOO-872 finding 3: the one deadline for the whole hook, and the size
    # limit for a risky-shaped command
    for mid, old, new in [
        ("hook-deadline-off",
         "        _WATCH[0].start()\n"
         "        signal.setitimer(signal.ITIMER_REAL, max(time_left(), 0.001))\n",
         "        pass\n"),
        # PR #58 review, P0: the deadline holds whatever the checks do
        ("hook-kill-off", "        while time_left(GRACE) > 0:", "        while True:"),
        ("hook-kill-allows",
         '        sys.stderr.write(f"Blocked {reason}: {DEADLINE_HINT}\\n")\n        return 2',
         "        return 0"),
        ("hook-child-status-ignored", "if done and status == 0 else None", "if done else None"),
        ("owner-prefix-unbounded",
         'text = re.sub(r"<!--.*?(?:-->|$)", "", text[:4096], flags=re.S)',
         'text = re.sub(r"<!--.*?(?:-->|$)", "", text, flags=re.S)'),
        ("hook-deadline-allows",
         '        why = deny(f"a call the guard could not check within {DEADLINE:g} s", DEADLINE_HINT)',
         "        why = None"),
        ("max-command-off", "            elif len(cmd) > MAX_COMMAND and risky(cmd):",
         "            elif False:"),
    ]:
        add(mid, "deadline", [(old, new)], tests=("test_guard.py",))
    # GOO-872 findings 6 to 14: the deny paths the guard review added
    for mid, group, old, new in [
        ("invisible-no-bidi", "owner-text",
         '"\\u200b-\\u200f\\u202a-\\u202e\\u2060-\\u2064\\u2066-\\u2069\\u3164"',
         '"\\u200b-\\u200f\\u2060-\\u2064\\u3164"'),
        ("file-first-path-only", "file-tool", "    for p in file_paths(tool_input):",
         "    for p in file_paths(tool_input)[:1]:"),
        ("mcpl-command-word-only", "mcpl",
         '        m = next((i for i, n in enumerate(names) if n == "mcpl"), None)',
         '        m = c if word == "mcpl" else None'),
        ("mcpl-linear-servers-only", "mcpl",
         '    words = [a for a in args[i + 1:] if not a.startswith("-")]',
         '    words = [a for a in args[i + 1:] if not a.startswith("-")]\n'
         '    if len(words) < 2 or "linear" not in words[0].lower():\n'
         '        return None'),
        ("mcpl-options-not-skipped", "mcpl",
         "        i += 2 if args[i] in MCPL_VALUE_OPTS else 1",
         "        return None"),
        ("pr-create-unread-branch-allowed", "branch",
         'return deny(f"gh pr create with no --head {BRANCH_UNREAD}; name --head")', "pass"),
        ("pr-unread-branch-allowed", "branch",
         'return deny(f"gh pr {sub} with no PR named {BRANCH_UNREAD}; name the PR")', "pass"),
        ("pr-moved-ignored", "branch", '                             bool(state.get("moved")))',
         "                             False)"),
        ("call-state-per-verdict", "branch", "    git_state = CALL_STATE\n",
         "    git_state = {}\n"),
        ("gh-env-ignored", "branch", "state=git_state, ghenv=gh_env(argv[:g], env))",
         "state=git_state, ghenv=None)"),
        ("gh-repo-state-ignored", "branch", 'if state.get("repo") and repo is None',
         "if False and repo is None"),
        ("push-leak-off", "push", "        if src and not delete:", "        if False:"),
        ("push-delete-leak-checked", "push", "        if src and not delete:", "        if src:"),
        ("push-leak-tip-only", "push",
         "if s == sha), None) or leak_reached(cur, [sha], leaks)", 'if s == sha), None) or ""'),
        ("push-leak-reach-off", "push", '    if alone == every:\n        return ""',
         '    if True:\n        return ""'),
        ("push-tags-reach-off", "push", '        hit = leak_reached(cur, ["--tags"], leaks)',
         '        hit = ""'),
        ("push-tags-leak-off", "push",
         '    if "tags" in opts:  # GOO-872 (finding 8)',
         "    if False:  # GOO-872 (finding 8)"),
        ("push-head-leak-off", "push",
         '            why = why or head_leak(cur, branches, "HEAD", state)', "            why = why"),
        ("push-config-off", "push", "            why, specs = push_config(cur, remote)",
         "            why, specs = None, []"),
        ("push-config-specs-unread", "push",
         "                why = push_verdict([remote, *specs], cur, branches, moved, state)",
         "                pass"),
        ("push-colon-spec-allowed", "push", '        if spec == ":":', "        if False:"),
        ("push-env-ignored", "push", "        if envvars:  # GOO-872 (finding 8)",
         "        if False:  # GOO-872 (finding 8)"),
        ("push-env-exported-ignored", "push",
         "    names = [k for k in env if GIT_PUSH_ENV.match(k)]", "    names = []"),
        ("push-refs-state-ignored", "push",
         "        why = refs_verdict(sub, args[i + 1:], cur, branches, state)", "        why = None"),
        ("git-alias-off", "push",
         "    if sub and sub not in GIT_BUILTINS and not unreadable(sub):", "    if False:"),
        ("git-shell-alias-off", "push", '    if value.startswith("!"):',
         '    if value.startswith("!"):\n        return None\n    if False:'),
        ("git-dashed-off", "push",
         'if n.startswith("git-") and n[4:] in GIT_BUILTINS), None)', "if False), None)"),
        ("stdin-off", "runner",
         "        why = stdin_verdict(argv, c, word, stdin, stdin_word, whole, here, depth, dotglob,\n"
         "                            pipe_in, segs[seg_at - 1] if pipe_in and seg_at else None)",
         "        why = None"),
        ("stdin-herestring-unread", "runner", "        return reread(stdin_word, cur, depth, dotglob)",
         "        return None"),
        ("stdin-heredoc-cmdword-off", "runner",
         "        elif (any(n in SHELLS for n in names[:2]) or word in SHELLS",
         "        elif (any(n in SHELLS for n in names[:2])"),
        ("shell-operand-unreadable-is-file", "runner",
         '    return ("unreadable" if OPAQUE in argv[j] else "file"), j\n\n\ndef code_letters',
         '    return "file", j\n\n\ndef code_letters'),
        ("shells-extended-off", "runner",
         '"ash", "csh", "tcsh", "mksh", "oksh", "pdksh", "yash", "posh", "rbash"}', '"ash"}'),
        ("interp-options-unread", "runner", '            elif interp and a.startswith("-"):',
         "            elif False:"),
        ("interp-cluster-unread", "runner", "    return [m.group(2)] if m.group(2) else nxt",
         "    return []"),
        ("string-flags-off", "runner", "                vals = flag_strings(argv, k, STRING_FLAGS[n])",
         "                vals = []"),
        ("blank-runners-off", "runner", "        if word in BLANK_RUNNERS:  # GOO-872 (finding 6)",
         "        if False:  # GOO-872 (finding 6)"),
        ("awk-off", "runner", "                if prog is not None and AWK_RUNS.search(prog) and (",
         "                if False and ("),
        ("git-runs-off", "runner", "            for text in git_runs(gargs):",
         "            for text in []:"),
        ("config-push-key-off", "push", "        key = config_push_key(rest)", "        key = None"),
        ("remote-set-url-push-off", "push", 'p[:1] == ["set-url"] and "--push" in rest', "False"),
        ("remote-add-mirror-off", "push",
         'p[:1] == ["add"] and any(a.startswith("--mirror") for a in rest)', "False"),
        ("push-config-any-remote", "push",
         '(remote is None or k == f"remote.{remote}.push")', "True"),
        ("code-push-off", "push", "    for m in CODE_GIT_PUSH.finditer(code):  # GOO-872",
         "    for m in []:  # GOO-872"),
        ("code-push-place-off", "push", "        if text is None or CODE_GIT_PLACE.search(code):",
         "        if text is None:"),
        ("code-push-join-off", "push",
         "    if close is None or CODE_JOIN.match(code, close.end()):", "    if close is None:"),
        ("code-push-option-allowed", "push",
         """    if re.sub(r"[\\s'\\",\\[\\](]", "", between) not in ("", "-"):""",
         "    if False:"),
    ]:
        add(mid, group, [(old, new)], tests=("test_guard.py",))
    # PR #58 review: the gaps the review of the guard fixes found
    for mid, group, old, new in [
        ("segments-quoted-ops-off", "lex", "    command = mark_quoted(command, SEG_MARKS)\n",
         '    command = mark_quoted(command, {"}": BRACE_MARK})\n'),
        ("chat-quoted-ops-off", "lex", "CHAT_MARKS = {**QUOTED_OP, **QUOTED_GLOB}",
         "CHAT_MARKS = dict(QUOTED_GLOB)"),
        ("refs-takes-off", "refs", '    takes = state.get("takes")', "    takes = None"),
        ("refs-dest-hard-off", "refs", '    if state.get("dest_hard"):', "    if False:"),
        ("refs-upstream-off", "refs", '    if state.get("upstream") and len(words) < 2:',
         "    if False:"),
        ("refs-leak-gate-off", "refs", "    if leaks == {}:  # no factory commit",
         "    if False:  # no factory commit"),
        ("refs-fetched-rev-off", "refs",
         '        if state.get("fetched") and any(FETCHED_REV.match(rev)',
         "        if False and any(FETCHED_REV.match(rev)"),
        ("refs-hard-off", "refs", '    if state.get("refs_hard"):', "    if False:"),
        ("refs-sources-unchecked", "refs", "        why = push_leak(where, branches, rev)",
         "        why = None"),
        ("push-made-ignored", "refs",
         "why = head_leak(cur, branches, made.get(name, src), state)",
         "why = head_leak(cur, branches, src, state)"),
        ("push-urls-ignored", "refs", "slugs[remote] = remote_slug(urls.get(remote, remote), cur)",
         "slugs[remote] = remote_slug(remote, cur)"),
        ("gh-checkout-takes-off", "refs", '                state.setdefault("takes", "gh pr checkout")\n',
         ""),
        ("rebase-always-moves", "refs", '        return {"moved", "refs"} if len(rpos) > 1 else {"refs"}',
         '        return {"moved", "refs"}'),
        ("code-runs-gate-off", "code", "    if lang and not CODE_RUNS[lang].search(code):",
         "    if lang:"),
        ("code-runs-gate-all-langs", "code", "    if lang and not CODE_RUNS[lang].search(code):",
         '    if not CODE_RUNS["py"].search(code):'),
        ("code-comment-skip-all", "code",
         "    for m in CODE_GIT_PUSH.finditer(code):  # GOO-872: git push, git send-pack, git-push\n"
         "        if in_comment(code, m.start(), interp):",
         "    for m in CODE_GIT_PUSH.finditer(code):  # GOO-872: git push, git send-pack, git-push\n"
         "        if True:"),
        ("code-comment-strings-ignored", "code",
         "        elif ch in \"'\\\"\" or (js and ch == \"`\"):\n            q = ch",
         "        elif False:\n            q = ch"),
        ("segment-dir-off", "dir", "        here = segment_dir(argv, names, cur, env)",
         "        here = cur"),
        ("segment-dir-unknown-off", "dir", "        unknown |= DIR_UNKNOWN.get(n, set())", ""),
        ("segment-dir-moves-uncapped", "dir",
         'if a in unknown or a.split("=", 1)[0] in unknown or moves > 4:',
         'if a in unknown or a.split("=", 1)[0] in unknown:'),
        ("segment-dir-named-off", "dir", "        if n not in DIR_OPTS:\n            continue",
         "        if True:\n            continue"),
        ("env-value-off", "dir", '    if "$" not in text or env is None:\n        return None',
         "    return None"),
        ("env-value-home-unset", "dir", '    env = {"HOME": [str(Path.home())], **env}', ""),
        ("env-value-many-values", "dir", "len(set(env.get(n) or ())) != 1", "not env.get(n)"),
        ("toplevel-off", "dir", "    if dest.startswith(TOPLEVEL) and not unreadable(dest[len(TOPLEVEL):]):",
         "    if False:"),
        ("toplevel-subst-off", "dir", "(lambda inner: TOPLEVEL if TOPLEVEL_CMD.fullmatch(inner)",
         "(lambda inner: TOPLEVEL if False and TOPLEVEL_CMD.fullmatch(inner)"),
        ("cd-raw-off", "dir", "        _, d = chat_cd(argv, raw=True)", "        _, d = chat_cd(argv)"),
        ("git-c-env-off", "dir", '            gargs = [(env_value(a, env) or a) if k and gargs[k - 1] == "-C" else a',
         "            gargs = [a"),
        ("outside-word-always", "words", "        elif pipe_in or not outside_word(own, env, call_text):",
         "        elif pipe_in:"),
        ("outside-word-never", "words", "        elif pipe_in or not outside_word(own, env, call_text):",
         "        elif True:"),
        ("pipe-in-ignored", "words", "        elif pipe_in or not outside_word(own, env, call_text):",
         "        elif not outside_word(own, env, call_text):"),
        ("own-words-ignored", "words", '        if risky_call(" ".join(own)):\n            where = "in a command"',
         '        if False:\n            where = "in a command"'),
        ("own-herestring-ignored", "words",
         '        own = [*argv, *([stdin_word] if stdin == "<<<" and stdin_word else [])]',
         "        own = list(argv)"),
        ("loads-vars-off", "words", "    if LOADS_VARS.search(text):\n        return True", ""),
        ("declares-off", "words", "        if m and re.search(", "        if False and re.search("),
        ("shell-set-off", "words", "            if n in SHELL_SET or any(n in names for names in seen):",
         "            if any(n in names for names in seen):"),
        ("names-seen-off", "words", "            if n in SHELL_SET or any(n in names for names in seen):",
         "            if n in SHELL_SET:"),
        ("env-names-unreadable-ok", "words",
         "                if len(env[n]) > 4 or any(unreadable(v) for v in env[n]):\n"
         "                    return False",
         "                pass"),
        ("word-expansions-ok", "words", '        if OPAQUE in w or re.search(r"[$`]", CHAT_VAR.sub("", w)):',
         "        if False:"),
        ("runner-moves-off", "words", "        runner_moves(argv, c, cur)\n", ""),
        ("runner-takes-off", "words", '        CALL_STATE.setdefault("takes", "gh pr checkout")', "        pass"),
        ("runner-ref-effects-off", "words",
         '        ref_effects(rest[i], rest[i + 1:], cur, TARGETS["targets"][1], CALL_STATE)', "        pass"),
        ("home-word-off", "words", "        known = env_value(word, env)", "        known = None"),
        ("heredoc-unknown-runner-off", "words",
         '        elif c < len(words) and unreadable(words[c]):  # PR #58 review: "$SH" <<EOF',
         "        elif False:"),
        ("heredoc-unknown-runner-no-code", "words",
         '            run += [("sh", "sh?", text), ("code", words[c], text)]',
         '            run += [("sh", "sh?", text)]'),
        ("pipe-flag-off", "words", '                pipe = op in ("|", "|&")', "                pipe = False"),
        ("pipe-paren-group-off", "words",
         "                        boundaries.append(op)\n"
         "                        groups.append(pipe or bool(groups and groups[-1]))",
         "                        boundaries.append(op)\n                        groups.append(False)"),
        ("pipe-brace-group-off", "words",
         '            if t == "{":\n                groups.append(pipe or bool(groups and groups[-1]))',
         '            if t == "{":\n                groups.append(False)'),
        ("pipe-group-ignored", "words",
         "            cur.pipe_in, pipe = pipe or bool(groups and groups[-1]), False",
         "            cur.pipe_in, pipe = pipe, False"),
        ("make-runner-off", "stdin", "    elif word in MAKES or word == \"crontab\":  # PR #58 review",
         "    elif False:"),
        ("make-eval-off", "stdin", "        for text in evals:  # make --eval='all: ; CMD'",
         "        for text in ():"),
        ("make-stdin-file-off", "stdin",
         '    src = ("stdin" if any(f in STDIN_PATHS for f in files) else',
         '    src = ("file" if any(f in STDIN_PATHS for f in files) else'),
        ("make-glued-f-off", "stdin",
         "        elif re.fullmatch(r\"-[a-eg-zA-Z]*f.*\", a) and not a.startswith(\"--\"):",
         "        elif False:"),
        ("crontab-stdin-off", "stdin", '        src = pos[0] if pos else "-"', '        src = pos[0] if pos else "x"'),
        ("crontab-list-reads", "stdin", '        if any(a in ("-l", "-e", "-r", "-i") for a in rest):',
         "        if False:"),
        ("heredoc-stdin-runners-off", "stdin",
         '              or word in STDIN_RUNNERS | MAKES | {"crontab"}):  # PR #58 review: and at',
         "              or False):"),
        ("risky-escapes-off", "stdin", '            "\\\\" in text and risky(ESCAPE.sub(',
         '            False and risky(ESCAPE.sub('),
        ("code-git-move-off", "refs", "        CALL_STATE.update(moved=True, refs=True, refs_hard=True, heads_hard=True)  # GOO-897",
         "        pass"),
        ("code-git-fetch-takes-off", "refs",
         '            CALL_STATE.setdefault("takes", f"a git {m.group(1)} in {interp} code")',
         "            pass"),
        ("code-git-move-comments-read", "refs",
         "    for m in CODE_GIT_MOVE.finditer(code):  # PR #58 review: python3 -c \"...git reset...\"\n"
         "        if in_comment(code, m.start(), interp):",
         "    for m in CODE_GIT_MOVE.finditer(code):  # PR #58 review: python3 -c \"...git reset...\"\n"
         "        if False:"),
        ("alias-c-value-off", "refs", '                  and a.split("=", 1)[0].lower() == f"alias.{sub.lower()}"), None)',
         "                  and False), None)"),
        ("alias-c-case", "refs", '                  and a.split("=", 1)[0].lower() == f"alias.{sub.lower()}"), None)',
         '                  and a.split("=", 1)[0] == f"alias.{sub}"), None)'),
        ("alias-env-config-off", "refs",
         "    if value is None and config and (runs or piped):  # PR #58 review: GIT_CONFIG_KEY_0=...",
         "    if False:"),
        ("alias-env-nosystem", "refs", '        n.startswith("GIT_CONFIG") and n != "GIT_CONFIG_NOSYSTEM")), None)',
         '        n.startswith("GIT_CONFIG"))), None)'),
        ("gate-own-timer", "deadline",
         '            gate.guard(lambda: print(checks(), end="") or 0, "gh-guard", time_left)',
         '            gate.guard(lambda: print(checks(), end="") or 0, "gh-guard")'),
        ("gate-not-in-child", "deadline", "            child_checks(w, gated)",
         "            child_checks(w)"),
        ("gh-git-env-off", "dir",
         '        other = next((k for k in GH_ENV if k.startswith("GIT_") and k in ghenv), None)',
         "        other = None"),
    ]:
        add(mid, group, [(old, new)], tests=("test_guard.py", "test_owner_chat.py"))
    for mid, old, new in [
        ("compiled-runs-code", "return RUNS_CODE.search(fh.read()) is not None", "return False"),
        ("compiled-too-large-to-search", "if size > 128 * 1024 * 1024:", "if False:"),
        ("compiled-any-arguments", "    text = whole if any(unreadable(a) for a in args) else", "    return False\n    text ="),
        ("compiled-hidden-argument", "text = whole if any(unreadable(a) for a in args) else", "text ="),
        ("compiled-files-unread", "or files_with_a_write(text, here)", "or False"),
        ("compiled-by-magic-alone",
         'return head.startswith(PROGRAM_MAGIC) and b"\\x00" in head.split(b"\\n", 1)[0]',
         "return head.startswith(PROGRAM_MAGIC)"),
        ("template-any-slash-is-a-regex", "if k > 0 and _REGEX_ONLY.search(seen):", "if k > 0:"),
        ("template-code-unread", 'for text in inside)', 'for text in ())'),
        ("template-any-slash-divides", "if k > 0 and not divides and re.search(", "if False and re.search("),
        ("template-if-is-a-call", 'head = head or c == "(" and bool(_HEAD.search(seen))', "pass"),
        ("template-line-comment-is-code", 'if code.startswith("//", j):\n            m =', "if False:\n            m ="),
        ("template-comment-is-code", 'elif code.startswith("/*", j):\n            j, c =', "elif False:\n            j, c ="),
        ("template-in-a-template-is-text", 'j, c = _template_end(code, j, deep) + 1, "x"',
         'j, c = code.find("`", j + 1) + 1, "x"'),
        ('sed-any-script-is-text', 'if not (SED_SWAP.fullmatch(a) or SED_LINES.fullmatch(a))]',
         'if False]'),
        ('sed-globbed-files', 'return args if any(unreadable(w) or re.search(r"[*?\\[{]", w) for w in out) else out',
         'return out'),
        ('gh-any-output-is-null', 'any(t != os.devnull for t in outs)',
         'False'),
        ('folder-as-typed-unseen', 'got = got if all(o[0] == got for o in others) else None',
         'pass'),
        ('folder-typed-in-full-unseen', '            path, os.path.join(os.path.realpath(top)',
         '            real, os.path.join(os.path.realpath(top)'),
        ('folder-typed-from-a-link-unseen', 'if path.startswith(top) else path))[1]:',
         'if False else path))[1]:'),
        ('folder-lines-unbounded', 'if len(named) > 20:', 'if False:'),
        ('folder-after-a-local-import', 'unknown = unknown or any(os.path.lexists(f) for f in files)',
         'pass'),
        ('folder-in-a-function', 'if runs == "called":', 'if False:'),
        ('folder-in-a-loop', 'if runs == "again" \\\n', 'if False \\\n'),
        ('folder-after-another-folder', 'if at <= line_no], [folder, *bases[:n]])', 'if at <= line_no], [folder])'),
        ('folder-imports-as-text', 'mods += [mod for _, mod in py_names(code)[-1]]', 'pass'),
        ('folder-import-from-a-package', 'lines += [(n.lineno, start), *(', 'lines += [(n.lineno, start)] or [*('),
        ('folder-other-loaders', 'r"importlib|import_module|__import__|runpy|pkgutil|zipimport)', 'r"zipimport)'),
        ('folder-is-a-zip', 'return None if got and os.path.isfile(got) else got, runs', 'return got, runs'),
        ('folder-steps-unbounded', 'if left[0] < 0:', 'if False:'),
        ('folder-parts-as-text', 'return joined(PurePosixPath, [n.left, n.right])',
         'return joined(os.path.join, [n.left, n.right])'),
        ('folder-link-dots', 'got = os.path.realpath(got) if got and os.path.isabs(got) else None',
         'got = os.path.normpath(got) if got and os.path.isabs(got) else None'),
        ('folder-from-the-hook', 'if not isinstance(got, PurePosixPath) or not got.is_absolute():',
         'if not isinstance(got, PurePosixPath):'),
        ('folder-rebinds-unseen', '    if PY_REBINDS.search(re.sub(',
         '    if False and PY_REBINDS.search(re.sub('),
        ('wrapper-text-code', 'any(JS_TEXT_CODE.fullmatch(x[0]) for x in lits)',
         'False'),
        ('wrapper-eval', '(?<![\\w$])(?:eval|Function)(?![\\w$])|\\.\\s*(?:constructor|caller|callee)\\b"',
         '(?!)"'),
        ('wrapper-with', 'r"|(?<![\\w$.])with\\s*\\(", masked)',
         '"", "x")'),
        ('wrapper-words-used-twice', 'len(uses(name, body)) != 1',
         'False'),
        ('wrapper-words-in-a-template', 'or uses(name, late)',
         'or False'),
        ('wrapper-arguments', 'uses("arguments", body + late)',
         'False'),
        ('wrapper-global-this', 'if head["fn"] and re.search(\n',
         'if False and re.search(\n'),
        ('wrapper-a-value', 'if masked[:head.start()].rstrip()[-1:] not in ("", ";", "}", "{", "\\x02"):',
         'if False:'),
        ('wrapper-two-lists', 'if got and len(got[0]) == 1 else None\n        if not isinstance(words, list):',
         'if got else None\n        if not isinstance(words, list):'),
        ('wrapper-unread-list', '        if not isinstance(words, list):\n            return None\n        out.append(words)',
         '        if not isinstance(words, list):\n            continue\n        out.append(words)'),
        ('wrapper-escaped-name', 'or "\\\\" in masked:\n        return None  # a',
         'or False:\n        return None  # a'),
        ('variable-shell-names', 'if name.upper() in SHELL_NAMES or SHELL_NAME.fullmatch(name.upper()):\n        return None\n    m =',
         'if False:\n        return None\n    m ='),
        ('variable-may-not-be-set', 'or MAY_NOT_RUN.search(call[:m.start()]) or len(', 'or len('),
        ('variable-set-twice', '{name}(?!\\w)", call)) != 1:', '{name}(?!\\w)", call)) < 1:'),
        ('variable-glued-to-a-flag', 'len(\n            re.findall(rf"(?:(?<![\\w$])|-\\w*){name}',
         'len(\n            re.findall(rf"(?<![\\w$]){name}'),
        ('variable-home-is-set', 'return None if re.search(rf"(?:(?<![\\w$])|-\\w*){name}(?!\\w)", call) else "/"',
         'return "/"'),
        ('variable-value-unread', 'return value if PLAIN_WORD.fullmatch(value) else None', 'return value'),
        ('variable-set-unseen', 'and not SETS_UNSEEN.search(bare) and', 'and'),
        ('variable-after-a-keyword', '    while argv and argv[0] in LEADING:\n        argv = argv[1:]\n    c = command_word(argv)\n    if c >= len(argv):\n        return False',
         '    c = command_word(argv)\n    if c >= len(argv):\n        return False'),
        ('variable-dot-command', 'base_name(word) or word  # `.`', 'base_name(word)'),
        ('variable-short-forms', 'if "{" in rest or "}" in rest or "]]" in rest[:-1]:', 'if False:'),
        ('variable-loop-name', 'return any(unreadable(a) for a in rest[:rest.index("in") if "in" in rest else 1])',
         'return False'),
        ('variable-print-flags', 'and not rest[0].startswith("-") and not unreadable(rest[0])', 'and not unreadable(rest[0])'),
        ('variable-print-unread', 'and not rest[0].startswith("-") and not unreadable(rest[0])', 'and not rest[0].startswith("-")'),
        ('variable-command-unread', 'return not PLAIN_WORD.fullmatch(word) or name in RUNS_TEXT or', 'return name in RUNS_TEXT or'),
        ('variable-code-in-text', 'or name in RUNS_TEXT or name in SETS_NAMES', 'or name in SETS_NAMES'),
        ('variable-names-unread', 'unreadable(a) or a.startswith("-C") for a in rest)', 'a.startswith("-C") for a in rest)'),
        ('variable-callback', 'unreadable(a) or a.startswith("-C") for a in rest)', 'unreadable(a) for a in rest)'),
        ('variable-call-unread', '    except ValueError:\n        return False\n    bare =',
         '    except ValueError:\n        parts = []\n    bare ='),
        ('variable-part-of-a-chain', '(?:^|[;\\n])[ \\t]*{name}=',
         '(?:^|[;\\n]|&&|\\|\\|)[ \\t]*{name}='),
        ('variable-set-in-a-pipe', '(?:;(?!;)|\\n|&&|$)", call)',
         '(?:;|\\n|&|\\||$)", call)'),
        ('hash-in-arithmetic', 'elif three == "((" and i + 1 not in failed:',
         'elif False:'),
        ('hash-in-an-arithmetic-command', 'and (f[1] and not glued or f[3] == 2)',
         'and False'),
        ('hash-in-a-for-loop', 'and (f[1] and not glued or f[3] == 2)',
         'and (f[1] and not glued)'),
        ('hash-in-an-index', 'elif two == "[":',
         'elif False:'),
        ('hash-in-an-expansion', 'elif two == "{":',
         'elif False:'),
        ('hash-after-a-backslash', '                if s[i + 1:i + 2] != "\\n":  # a line',
         '                if False:  # a line'),
        ('hash-in-ansi-quotes', 'if two == "\'" and kind != "dq" and not quoted:',
         'if False:'),
        ('hash-after-a-substitution', 'space = {"cmd": f[4] != "$", "array": None}.get(kind, False)',
         'space = True'),
        ('hash-in-backticks', 'self.ticks(s, idx, i + 1, j, kind == "dq")',
         'pass'),
        ('hash-in-nested-backticks', 'if s[i] == "\\\\" and i + 1 < j and s[i + 1] in drop:',
         'if False:'),
        ('hash-in-a-pattern', 'if kind == "pat" or space is None:',
         'if space is None:'),
        ('hash-after-an-array', 'if kind == "pat" or space is None:',
         'if kind == "pat":'),
        ('variable-home-by-tilde', 'r"^(?:~|\\$(?:HOME|PWD)\\0?)/"',
         'r"^(?:\\$(?:HOME|PWD)\\0?)/"'),
        ('heredoc-in-ruby-code', '                if end is None:\n                    continue',
         '                if True:\n                    continue'),
        ('heredoc-past-ruby-code', 'stop = bisect.bisect_left(starts, end)',
         'stop = len(lines)'),
        ('heredoc-rest-of-ruby-code', '                body += lines[i:]\n',
         ''),
        ('heredoc-ruby-name-in-quotes', 'HEREDOC_CODE.search(re.sub(r"[\\\\\'\\"]", "", s[:i]))',
         'HEREDOC_CODE.search(s[:i])'),
        ('hash-after-a-nested-brace', 'if m and not f[3] and "{" in m.group():',
         'if False:'),
        ('hash-after-a-quoted-brace', 'if m and not f[3] and "{" in m.group():',
         'if m and "{" in m.group():'),
        ('hash-not-sure', 'and not shell_text(command).sure and risky(command):',
         'and False and risky(command):'),
        ('hash-in-a-case', 'f[2] and f[2][-1] != "body"):',
         'False):'),
        ('hash-case-ends-a-part', 'if kind == "cmd" and f[2] and f[2][-1] == "pattern":',
         'if False:'),
        ('hash-two-subshells', 'if s[i + 1:i + 2] == ")":\n                        stack.pop()',
         'if True:\n                        stack.pop()'),
        ('hash-comment-after-join', '    command = strip_comments(command)  # first: a comment ends at a `\\` too\n    command = command.replace("\\\\\\n", "")  # line continuations join the words\n',
         '    command = command.replace("\\\\\\n", "")\n    command = strip_comments(command)\n'),
        ('hash-after-a-heredoc', 'in shell_text(s, bodies=False).comments:',
         'in shell_text(s).comments:'),
        ('hash-in-a-heredoc-body', '                        if self.bodies:\n',
         '                        if False:\n'),
        ('subst-in-quotes', 'hide.update(p for p in at if p not in kept)',
         'pass'),
        ('subst-around-parentheses',
         'hide.update(m.start() for m in PARENS.finditer(s, a, b) if m.start() not in keep)',
         'pass'),
        ('subst-whole-in-quotes', 'kept = text_substs(s, at, doc)',
         'kept = set()'),
        ('subst-not-sure', 'elif SUBST_OPEN.search(command) and risky(command):',
         'elif False:'),
        ('subst-backslashes-in-backticks', 'text.translate(SHOWN if m.group(2) is None else TICKS_SHOWN)',
         'text.translate(SHOWN)'),
        ('subst-quotes-in-backticks', 'lambda m: m.group() if m.group() == \'\\\\"\' and not quoted else',
         'lambda m: m.group() if m.group() == \'\\\\"\' else'),
        ('subst-in-a-heredoc', 'placed = placed_substs(body, doc=True)',
         'placed = placed_substs(body)'),
        ('subst-escaped-in-a-heredoc', 'in ("$", "<", ">") and not (doc and s[p - 2:p] == "\\\\$")])',
         'in ("$", "<", ">")])'),
        ('subst-after-two-subshells', '*([i] if start == "$" else [])])',
         '])'),
        ('subst-heredoc-in-backticks', 'if a < start + m.start() < b):',
         'if False):'),
        ('subst-arithmetic', 'if PARENS.search(s, a, b) and next(',
         'if False and next('),
        ('case-after-a-word', 'and cases and cur[-2:-1] == ["case"]:',
         'and cases and len(cur) == 2 and cur[0] == "case":'),
        ('parenthesis-in-an-expansion', '    command = mark_parens(command, "${")\n',
         ''),
        ('parenthesis-in-an-array', 'whole, command = command, mark_parens(command)',
         'whole = command'),
        ('ansi-quotes-after-a-dollar', 'command = ansi_quotes(command, _ansi_quoted)',
         'command = CHAT_ANSI.sub(_ansi_quoted, command)'),
        ('ansi-quotes-in-a-group', 'ansi_quotes(command, lambda m: "$\'" + "_" * len(m.group(1)) + "\'")',
         'command'),
        ('parenthesis-closes-nothing', '                if cur or cur.outs:  # review round 3',
         '                if (cur or cur.outs) and (groups or ctl[0] != ")"):  # review round 3'),
        ('heredoc-in-text', 'if t.sure and start + m.start() not in t.docs:',
         'if False:'),
        ('heredoc-in-a-part', 'if len(stack) != level or s.find("\\n", start, i - 1) >= 0:',
         'if s.find("\\n", start, i - 1) >= 0:'),
        ('heredoc-after-a-two-line-string', 'if len(stack) != level or s.find("\\n", start, i - 1) >= 0:',
         'if len(stack) != level:'),
        ('hash-line-in-a-script-string', 'for a, b in shell_text(text).comments if shell_text(text).sure else ():',
         'for a, b in [m.span() for m in re.finditer(r"(?m)^[ \\t]*#.*$", text)]:'),
        ('folder-module-replaced', 'bound.get(name) == modules.get(name)',
         'True'),
        ('folder-name-set-twice', 'n.id != "__file__" and \\\n                bound[n.id] == 1 else None',
         'n.id != "__file__" else None'),
        ('folder-file-reassigned', 'if is_name(n, "__file__", 0):',
         'if is_name(n, "__file__", bound.get("__file__", 0)):'),
        ('folder-str-replaced', 'if is_name(f, "str", 0) and len(args) == 1:',
         'if is_name(f, "str", bound.get("str", 0)) and len(args) == 1:'),
        ('folder-path-replaced', 'if is_name(f, "Path", 1) and "Path" in imported or',
         'if is_name(f, "Path", bound.get("Path", 0)) or'),
        ('folder-step-replaced', '                n.attr in PY_FOLDER_STEPS:\n            return None\n',
         '                n.attr in PY_FOLDER_STEPS:\n            pass\n'),
        ('folder-star-import', 'and any(a.name == "*" for a in n.names):\n            return None\n        if isinstance(n, ast.ImportFrom):  #',
         'and any(a.name == "*" for a in n.names):\n            pass\n        if isinstance(n, ast.ImportFrom):  #'),
        ('folder-two-on-a-line', 'if len(adds) != 1 or adds[0].keywords or',
         'if not adds or adds[0].keywords or'),
        ('folder-relative', 'got = os.path.realpath(got) if got and os.path.isabs(got) else None',
         'got = os.path.realpath(got) if got else None'),
    ]:
        add(mid, "scripts", [(old, new)], ("test_guard.py",))
    for mid, old, new in [
        ('saved-past-words', 'or "<<" in raw or PAST_WORDS.search(raw):',
         'or "<<" in raw:'),
        ('saved-in-a-string', 'if len(named) != len(found):',
         'if not named:'),
        ('saved-any-reader', 'if not _plain_segment(argv) or CD_WORDS',
         'if CD_WORDS'),
        ('saved-any-redirect', 'if not _plain_segment(argv) or CD_WORDS & set(argv[:1]) or not all(\n                    _plain_redirect(*r) for r in red):',
         'if not _plain_segment(argv) or CD_WORDS & set(argv[:1]):'),
        ('saved-a-folder', 'or CD_WORDS & set(argv[:1]) or', 'or'),
        ('saved-a-link', 'if os.path.realpath(file) != os.path.realpath(home) + file[len(home):]:',
         'if False:'),
        ('saved-after-a-changer', 'elif not argv or argv[0] in SHELL_CHANGERS or not re.fullmatch(',
         'elif not argv or not re.fullmatch('),
        ('saved-after-an-unread-word', 'or not re.fullmatch(r"[\\w./+:\\[-]+", argv[0]):',
         'or False:'),
        ('saved-any-operator', 'if op not in ("", ";", "&&", "||", "|"):',
         'if False:'),
        ('saved-pipe-unseen', 'last + 1 < len(segs) and segs[last + 1][2].strip("\\n") == "|"',
         'False'),
    ]:
        add(mid, "scripts", [(old, new)], ("test_owner_chat.py",))
    return ms


def apply(text: str, pairs) -> str:
    for old, new in pairs:
        n = text.count(old)
        if n != 1:
            raise SystemExit(f"anchor found {n} times: {old!r}")
        text = text.replace(old, new)
    return text


def run_one(m: dict, stage: Path, out: Path) -> dict:
    root = out / m["id"].replace("/", "_")
    if root.exists():
        raise SystemExit(f"{root} exists; use a new --out")
    shutil.copytree(stage, root, ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
    hooks = root / "settings" / "factory-hooks.json"
    if hooks.is_file():  # a repo's payload/: run-tests.sh stages this file the same way
        shutil.copy2(hooks, root / "settings.json")
    guard = root / "factory" / "bin" / "gh-guard"
    old = guard.read_text()
    new = apply(old, m["pairs"]) if m["pairs"] else old
    if m["pairs"] and new == old:
        raise SystemExit(f"{m['id']}: no change")
    compile(new, str(guard), "exec")
    guard.write_text(new)
    # As run-tests.sh: a home of its own, never the caller's ~/.claude, with an
    # empty repo in place of the real checkout.
    home = root / "factorytester"
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update(HOME=str(home), GIT_CONFIG_NOSYSTEM="1", PYTHONDONTWRITEBYTECODE="1")
    for who in ("AUTHOR", "COMMITTER"):
        env.update({f"GIT_{who}_NAME": "Factory Test Author",
                    f"GIT_{who}_EMAIL": "factory-tests@example.invalid"})
    # with env: the caller's GIT_DIR would send this to their own repository
    subprocess.run(["git", "init", "-q", str(home / "development" / "RAG_system")],
                   env=env, check=True)
    p = subprocess.run([sys.executable, "-m", "pytest", "-x", "-q", "-p", "no:cacheprovider",
                        *m["tests"]], cwd=root / "factory" / "tests", env=env,
                       capture_output=True, text=True, timeout=1800)
    tail = [ln for ln in p.stdout.splitlines() if ln.strip()][-3:]
    failed = re.findall(r"^FAILED (\S+)", p.stdout, re.M)
    status = {0: "survived", 1: "killed"}.get(p.returncode, f"error({p.returncode})")
    return {"id": m["id"], "group": m["group"], "status": status,
            "first_failure": failed[0] if failed else None, "tail": tail}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", required=True)
    ap.add_argument("--jobs", type=int, default=6)
    ap.add_argument("--only", default="")
    ap.add_argument("--stage", default=str(HERE.parent.parent))
    ap.add_argument("--baseline", action="store_true", help="also run the unchanged copy")
    a = ap.parse_args()
    stage, out = Path(a.stage).resolve(), Path(a.out).resolve()
    out.mkdir(parents=True, exist_ok=True)
    ms = mutants()
    ids = [m["id"] for m in ms]
    assert len(ids) == len(set(ids)), "duplicate ids"
    text = (stage / "factory" / "bin" / "gh-guard").read_text()
    for m in ms:  # every anchor before any run
        apply(text, m["pairs"])
    if a.only:
        want = set(a.only.split(","))
        ms = [m for m in ms if m["id"] in want]
    if a.baseline:
        ms = [{"id": "baseline", "group": "none", "pairs": [],
               "tests": ["test_owner_chat.py", "test_guard.py"]}] + ms
    with cf.ThreadPoolExecutor(a.jobs) as ex:
        res = list(ex.map(lambda m: run_one(m, stage, out), ms))
    for r in res:
        print(f"{r['status']:10} {r['group']:12} {r['id']:36} {r['first_failure'] or ''}")
    base = [r for r in res if r["id"] == "baseline"]
    res = [r for r in res if r["id"] != "baseline"]
    surv = [r["id"] for r in res if r["status"] == "survived" and r["id"] not in EQUIVALENT]
    equiv = [r["id"] for r in res if r["status"] == "survived" and r["id"] in EQUIVALENT]
    wrong = [r["id"] for r in res if r["status"] == "killed" and r["id"] in EQUIVALENT]
    errs = [r["id"] for r in res if r["status"].startswith("error")]
    summary = {"mutants": len(res), "survived": surv, "equivalent": equiv,
               "equivalent_but_killed": wrong, "errors": errs,
               "baseline": base[0]["status"] if base else None, "results": res}
    (out / "results.json").write_text(json.dumps(summary, indent=1))
    print(f"mutants {len(res)}, survived {len(surv)} (+{len(equiv)} equivalent), "
          f"errors {len(errs)}, baseline {summary['baseline']}")
    return 1 if surv or wrong or errs or (base and base[0]["status"] != "survived") else 0


if __name__ == "__main__":
    sys.exit(main())
