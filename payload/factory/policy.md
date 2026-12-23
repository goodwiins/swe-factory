# Factory escalation policy

One policy for the whole factory. The spec writer reads it to predict, before
anything is built, which owner decisions a job needs. The approver reads it to
decide APPROVE or ESCALATE. Both cite rules by id, so a question asked at spec
time and an escalation at the end mean the same thing.

## How to apply a rule

A rule fires on what a change **does**, not on which file it touches. These
never fire a rule on their own:

- comment-only, docs-only or whitespace-only edits, including in CI, deploy or
  dependency files;
- renames and moves with no behaviour change;
- removing code, config or a dependency that nothing uses (show that nothing
  imports or references it);
- test-only changes that add or fix tests without changing what CI runs or
  which checks are required.

An owner decision covers what it describes and nothing wider. In spec.md,
`## Decisions made` states the agreed scope and cites the local answer file
or a standing rule (below, "Standing rules"). Keep the original wording in
the local record. Do not quote replies in shared documents or PRs.
A change inside a recorded decision does not fire that rule again.
Anything beyond it does.

Owner answers come only from the owner, after the factory's question, and
reach the job only through `F answers <job>` (`~/.claude/factory/bin/factory
answers`), which writes them to `answers.md`. `F reopen` verifies and saves
the recorded file in the job folder as `answers-<k>.md`, where
the spec writer and the approver read it.

- **Linear.** For POLICY or DEFECT, click **Reply** under the current Factory
  question and type a decision. No prefix or label change is needed.
  `F answers` accepts a direct reply from the key's user after the question.
  To correct a decision, send a new reply. An edit has no independent
  author field. General discussion, an earlier thread, bots, delegated
  and external actors do not count. The helper derives the thread ID from the job,
  question, ask time, phase, round and head. Both session guards reserve
  these threads for the owner. Only the helper posts the question and
  the short confirmation. The account is shared, so this convention cannot
  authorize SENSITIVE work, extra grants or waivers.
- **Claude Code.** Choose an option or type a custom answer in the
  verified dialog in Claude Desktop's Code tab or the interactive CLI.
  `/swe-factory answers` opens the queue on the job's Mac.
- **Codex.** Use `$swe-factory:swe-factory answers` in an attended session
  on the job's Mac. The native form accepts a single option or a custom
  decision. Use the current Linear thread if the form is unavailable.
- **Compatibility.** Older `Owner:` comments from the Linear user still
  count. On GitHub only `Owner:` comments by the repository owner
  (`authorAssociation` OWNER) count. A session never writes these comments.

**Owner steps on an escalated job** (GOO-827, the owner's decisions of
2026-12-10):

- **Ship the head as it is with `F resolve`.** The owner runs `F resolve
  <job> --waive WHAT[,WHAT...] --to approve [--note FILE]` from their own
  terminal (WHAT: `pr_review`, `screenshots`, `verify_ok`, or a lens of the
  round). After one authentication it waives each WHAT on the head, posts
  the `Owner:` answer, runs `F answers` and `F reopen --to approve`, and
  takes `factory-escalated` off last, so no loop resumes the job between
  steps. A failed step stops with what was done; the same command finishes
  it. A reopen of an escalated job refuses the wrong orders it can see and
  names `F resolve`: the label off before the reopen (the loop's own reopen
  drops the waiver), an approve before the waiver, and a reopen that is
  not to approve while a stopped `F resolve`'s waiver stands.
- **A lens waiver is bound to a head and a round.** `F set <job>
  waive:<lens>=<head>` (or `F resolve --waive <lens>`) covers that lens's
  CHANGES of the job's round on that head, and nothing else: a new head or
  a new round needs the lens again. pr-body.md and decision.md name each
  waived lens in a `## Waived` section: the lens, the head and the finding.
  `F set lenses:<N>` never drops a lens that wrote its verdict for round N.
- **A spec change is a new job.** An owner answer never amends the spec
  of a job that has a PR, in any round, nor of a job in its last round
  before the cap, PR or not: the approver escalates DEFECT, and the
  factory abandons the job for a rebuild (`rebuild=yes`) or files a new
  issue.

An answer counts only for the question it answered. The helper records the
question each ask puts to the owner. When decision.md asks something else,
`F escalate` (or `F push` for a `[needs decision]` PR) asks again from that
moment, and `F answers` takes no answer until it does. A `[needs decision]`
PR stays waiting, whatever decision.md says later: a session never parks
it elsewhere, and a CI or review rework before the owner answers keeps its
question open, so the next APPROVE needs a later owner answer that was not
deferred. A session never reworks past an answer the owner gave; the
owner's own reopen carries their decision.

Nobody picks answers out of comments by hand. Issue text written before the
question, audit findings and review-bot comments are not owner decisions,
even when they recommend the change.

**Codex forms.** The `factory-owner` stdio MCP tool `ask_owner` accepts
only a job ID. The checked helper selects the local job, confirms its
ordinary decision with the shared state, and checks for existing replies
before asking. It checks the signed direct Codex parent and the macOS
host chain. Desktop requires the OpenAI app and its optional signed helpers.
The CLI requires an interactive terminal and rejects standalone app servers
and unattended commands. Session policy can decline a form. A decline,
cancellation, missing form capability or uncorrelated response saves nothing.

The bridge accepts only the response to its outstanding request. The
choice comes from the local question's final `Options:` block or custom
text. The local receipt includes the host chain, thread, unique call,
question, options and scope. Its checksum detects changes. It is not a
cryptographic proof of the person's identity. This path trusts the client
to display the form to the owner, and depends on the private local store
and guarded runtime remaining intact. Never use a model-provided string
or scraped Codex transcript as a decision. A process able to replace the
runtime or rewrite the private evidence can compromise this assurance.
This is ordinary chat-tier evidence only. The owner-terminal checks for
SENSITIVE decisions, waivers, grants and elevated approvals still apply.

**Owner answers from chat** (GAPS G4, chosen by the owner on 2026-11-26:
"chat hook, no tap", fully automatic). The owner chooses an option or
types a custom answer in AskUserQuestion. Factory supplies the marker
from `F ask-marker <job>` (`[owner-answer <job id> q=<hash>]`, the hash
of the question in decision.md). The legacy prompt beginning with
`owner: <job id or GOO-n>` still works. The hook `bin/factory-owner-chat`
records it in `~/.claude/factory/owner-chat/`, with the processes above
it: how many are Claude Code, and the chain up to the one launchd started.
Each process is recorded by the real path of its executable and the code
signature of the code it runs, as the kernel and `/usr/bin/codesign` report
them, not by its `ps` name (argv[0], which any process sets). The hook
reads the signatures within one time budget that counts from the hook's
start (GOO-1045): the session's Claude Code process first, with all of it
but a reserve kept for the host checks. It does not read them for the
system shells and `/usr/bin/login` (matched by path only, on the sealed
system volume), and reads only the identifier of herdr and the desktop
app's session server (matched by path only; the Claude count still reads
their identifier). A signature the hook could not read in time is recorded
as out of time, not as unsigned. It never counts as signed, and a chain
that holds one is never accepted. Where reading it could change the
verdict, the reason says the check ran out of time and that answering again
when the Mac is less busy can work. `F answers` uses a record only when:

- the record store is as the hook writes it (fix round 5): `~/.claude`,
  `~/.claude/factory` and `owner-chat/` are real folders, not links, opened
  one by one without following a link; `owner-chat/` is mode 0700 and the
  user's own; each record and `.used` file is a regular file with one name
  (no hard link), not a link, and the user's own;

- the hook counted exactly one Claude Code process above it (a session the
  owner started, not one started from a session), counted by signature,
  identifier, real path and name;
- that process is Claude Code as Anthropic signs it (identifier
  `com.anthropic.claude-code`, team `Q6L2SF6YDW`, a Developer ID signature
  checked against Apple's roots). A link to the binary resolves to it, and a
  copy keeps its signature, so both count; a re-signed copy is not Claude
  Code and rejects;
- that process does not have launchd as its parent, and the chain ends at a
  host the owner types in, matched by real path and, where it has one, its
  vendor's signature: a terminal (Terminal, iTerm2, Ghostty, or herdr at
  `~/.local/bin/herdr`, which is ad hoc signed and so matched by path only),
  the desktop app (`/Applications/Claude.app`, exactly through its
  `Helpers/disclaimer`; or, the owner's decision of 2026-11-30, the app's
  session server `~/.claude/remote/srv/<40 hex>/server` with the session
  directly under it, matched by path only: it is ad hoc signed), or VS Code
  or Cursor. Between the session and a
  terminal or VS Code only system shells, `/usr/bin/login` and processes the
  host's own vendor signed may stand, and, under a terminal (herdr itself
  included), herdr at its path (herdr started from a Terminal, iTerm2 or
  Ghostty window: the same listed host, matched by path only). Any other host or process rejects, tmux
  and screen servers included (bin/factory lists the paths and signatures);
- the session transcript it names is the session's own main transcript
  under `~/.claude/projects/` (its real path, no link, no subagent
  transcript), a regular file with one name (fix round 5: a hard link is a
  second name a session can append through);
- that transcript holds the entry the harness wrote after the question.
  Legacy captures must be within 60 seconds of the record. A dialog
  prepared by the current hook instead needs the matching tool call and
  user-confirmed result after preflight, even when PostToolUse never
  arrived. The owner can take time deciding. Match the prompt with exactly
  that text, or the AskUserQuestion result naming that answer and exactly
  those notes for a question with the same options, in a session where a
  person typed a prompt (for an AskUserQuestion answer, a slash command
  entered in an interactive terminal session, typed or sent through herdr,
  counts too, the owner's decision of 2026-11-30: entrypoint `cli`, origin
  and turnOrigin `human`, no sessionKind, no promptSource, the harness's
  `<command-message>` form; it never counts as an `owner:` answer itself);
- the entry comes from an interactive client: origin `human` and
  turnOrigin `human`, no sessionKind, entrypoint `cli`, `claude-desktop` or
  `claude-vscode`, its own session id and a uuid. A prompt's promptSource is
  `typed` or `queued` (`cli`, `claude-vscode`) or `sdk` (`claude-desktop`,
  `claude-vscode`). A missing or other value rejects;
- the entrypoint is the host's: `claude-desktop` only under the desktop
  app, `cli` only under a terminal or VS Code, `claude-vscode` only under VS
  Code;
- an AskUserQuestion result was answered by a person in the question
  dialog: permissionDecision `accept` with source `user_temporary`, and no
  `afkTimeoutMs`, `followUp` or `response` in the result;
- an ask answer's marker carries the current question's hash, its question
  text (without the marker) starts with decision.md's `## For the human` word for
  word, and a `GOO-n` record names only one job. Ask the entire question
  in one dialog so background collection cannot resume a half-answered job.
  Only older records without a local question receipt may start with
  a part of at least 20 characters. Added context may follow the question.

A preflight alone never counts. The verified receipt binds the session,
call, job, question, options, ask time, round, head, decision and spec.
Ignore a late delivery for the same preflight. One transcript entry
counts once, however many records name it.
A verified dialog answer stays on the home Mac. The legacy explicit
`owner:` prompt and a cross-Mac handoff use a single Linear `Owner:`
comment ending `(from chat, <host>, <time>, q=<hash>, ref <record>)`.
GOO-821: above that last line the comment names the conversation the answer
came from, `Conversation: <its Remote Control page, else claude --resume
<session id>>`, an audit aid that grants nothing. A session id that is not a
UUID gets no resume command, so the line is left out. answers.md and what
`F answers` prints leave the line out, and the privacy scan refuses either
link in commits and PR bodies, the resume command also as `claude -r`,
`--resume=` or `--session-id`, after other options, with the id quoted or
bracketed, in any letter case of `claude`, and with Markdown-escaped
dashes.
Every chat answer keeps the `(from chat)` heading in answers.md.
It never decides a SENSITIVE escalation or opens the approver's flagged-PASS exit.

For a retry, reply `retry`. The helper checks the recorded decision, saves
the transition, then clears `factory-escalated` and confirms in the thread
without quoting the answer. This includes a `[needs decision]` PR.
The hook only records. Each loop runs `F chat-pending` each pass and
`F answers` for each job it lists (`--cleanup` to retry the label or
confirmation). The watchdog `factory-up` also checks every 30 minutes.

Residual risk (fix round 6, 2026-11-26; corrects the text of rounds 4 to 5:
rounds 4 and 4.1 named rejections the `ps` names did not give, and rounds
4.2 and 5 listed writer forms the guards deny, which other spellings of the
same paths and other writers passed; needs the owner's acceptance again):
this is weaker than an `Owner:` comment the owner writes on Linear.

What `F answers` rejects:

- `claude -p` / `--print` and the Agent SDK: turnOrigin `sdk`, no origin,
  entrypoint `sdk-cli`. An SDK caller can also set
  `CLAUDE_CODE_ENTRYPOINT=claude-desktop` (or `cli`) and mark its message as
  typed by a person, which writes the desktop app's own entry shape. The
  process chain rejects that caller: the desktop app and its disclaimer are
  matched by real path and Anthropic's signature, so parents that only carry
  their names do not pass, and its parent must not be launchd. The app's
  session server is matched by path only (see the residuals below).
- `claude --bg "<prompt>"`, its first prompt and `--resume` prompts: origin
  `human` and promptSource `typed`, but sessionKind `bg` and entrypoint
  `sdk-cli`. The owner's own answers typed into a background session do not
  count either.
- Remote Control (the phone or the desktop app driving a terminal session):
  entrypoint `sdk-cli` or none, with clientPlatform `ios` or `desktop_app`.
  An SDK caller writes the same shape. The owner answers in a normal
  session, in the desktop app, or on Linear.
- Scheduled, synthetic, continued, notification and peer turns; sidechain
  (subagent), meta and compact-summary entries; an entry of another session
  or without a uuid; a prompt suggestion the owner accepted with one key
  (promptSource `suggestion_accepted`: the model wrote it).
- An AskUserQuestion answered by a hook: a PreToolUse or PermissionRequest
  hook that returns updatedInput, also one a session declares in a skill's
  frontmatter. Its permissionDecision source is `hook`, not
  `user_temporary`. A question that resolved because the owner was away
  (`afkTimeoutMs`) and a follow-up result are not answers either. A question
  that carries the current marker but does not start with the job's
  question. New dialogs require all of decision.md's `## For the human`
  word for word (spacing aside). Text added after that start is allowed.
- A `claude` started from a session's shell, also under script, unbuffer,
  expect or a renamed link or copy (`ln -s .../claude /tmp/x/cc`), while that
  shell runs: the hook counts two or more Claude Code processes above it by
  signature and real path, and the wrapper between them is not a process a
  host starts sessions through.
- A `claude` started with nohup, `&` or `( ... & )` from a shell that has
  exited: launchd adopts it, so the hook counts one, but its parent is
  launchd, or its parents are not a listed host by real path and signature
  (a process that only takes a host's name as argv[0] is not that host).
- A link, a case variant or another file in place of the transcript, or a
  transcript with a second name (a hard link) while that name exists; a
  linked `owner-chat/` folder or parent, a store of another mode or owner,
  a linked or hard-linked record file; a record written more than 60 seconds
  from its entry; a replayed record; an ask answer to an older question.

What `F answers` does not reject:

- A terminal wrapper the hook cannot see: an interactive `claude` started
  inside a host the chain check accepts. Examples are a new herdr pane or
  agent (`herdr pane run`, `herdr agent start`) and a new Terminal or iTerm2
  window (`open -a Terminal`, osascript `do script`). Its chain ends at that
  real host, and its entry looks exactly like one the owner typed. herdr is
  matched by path only (it is ad hoc signed), so a program a session puts at
  `~/.local/bin/herdr` passes too; a vendor-signed host's path does not take
  another program. The Bash guard denies such a launch, and text typed into
  a session (herdr agent prompt or pane send-text, tmux send-keys, screen
  stuff, osascript keystroke, key code, write text or do script), only when
  the same Bash call holds the `owner:` text or names the factory helper
  (osascript also when it names claude). It does not deny a prompt read from
  a file written in an earlier call or built at run time. Since 2026-11-30
  herdr started from a Terminal, iTerm2 or Ghostty window counts as the same
  host, so this holds for that layout too. Such a window also passes the
  helper's terminal check. Since GOO-907 an owner-only `F` step also asks
  the OS to authenticate the person: sudo asks for the owner's password,
  every time, and runs nothing. The steps: an owner field, a waiver,
  clearing a review's CHANGES, a hold set from the terminal or changing the
  owner's hold, moving an escalated or finished job, a SENSITIVE reopen or
  one past the bare-resume cap, a move that only the owner passes through
  the parallel claim gate (`F set`, `F reopen`, `F cap --repair`) or the
  mode-on round and wait checks, another session's lease or the job's home
  Mac (`F set`, `F release`), `F adopt`, `F authorize-rework`, a per-Mac mode
  (`verify-mode`, `parallel`, `ci-stale`, `lease-store`),
  `F pr-create --confirm-absent`, an `Owner:` line in `F pr-comment`,
  (GOO-906) the writer check's stored decision (`F set <id>
  writers_pin=on|off`) and `F migrate` other than `--dry-run`, and
  (GOO-827) a lens waiver (`F set <id> waive:<lens>=<head>`) and
  `F resolve`, which asks once for all its steps.
  Other `F` commands ask nothing. From a terminal, one of them on a job
  that another live session drives, or that lives on another Mac, exits 3
  and names `F release` or `F adopt`. The sudo check stops only a session
  that runs the shipped helper unmodified. Since GOO-911 (stage 1) the
  helper starts as `/usr/bin/python3 -IS` (its first line; the watchdog,
  `factory-job-session` and the UI run its file itself), so no
  `PYTHONPATH`, `sitecustomize`, `usercustomize` or `.pth` file runs in it,
  and an installed helper checks its own files (`bin/factory` and
  `bin/helper/*.py`) against the sha256 `factory-sync` recorded when it
  wrote them (`~/.claude/factory/.plugin-sync.json`). An installed helper
  checks each part before running any of them, including when loaded by
  `factory-bisect` or `factory-owner-chat`. Bisect reads the helper source
  directly without a bytecode cache. Both callers stop on a mismatch.
  With a missing or mismatched record, the command line exits 1 even
  with `--read-only`. The core can still print help (exit 0) or give a
  `doctor` report limited to `helper_files` (exit 1). The next successful
  session sync restores changed files and backs up edits. While
  `factory-sync` holds its lock (`.plugin-sync.lock`: it writes the files
  first and the record last), a mismatch waits a few seconds and is checked
  again; a sync still writing then is exit 5, run again later, in one line
  that names what differs and the fix. A run that waited may hold an old
  core in memory: the sync writes `bin/factory` first, often before the run
  reads it to check, so the check sees the new core either way. The new
  parts must never run on the old core, so a run that waited and then
  checks clean (or finds `bin/factory` changed) runs itself again, once, on
  the same interpreter and flags; a run that is that re-exec and waits again
  is exit 5. A sync cut
  off part way (a SessionStart timeout, a kill) after it wrote some of the
  helper's files leaves them unrecorded, and then every such command
  refuses until the next sync records them; while a job holds its lease the
  sync waits (up to the lease's 2 h), so the fix is `factory-sync --force`
  from the owner's terminal, which records them even where it says "not a
  conflict, nothing to force". The helper loads `lib/gate_integrity.py`
  (the gate record writers) only once its bytes match the record too, and
  runs those bytes, never a `.pyc`. Stage 1 does not stop code that runs as
  the owner's user from editing the helper itself (`bin/factory` together
  with the check, or the record), from running a copy of the helper from
  another folder, from reading the Linear key file, or from writing to
  Linear or GitHub directly. The helper core still runs before it can
  check itself. Stage 2 of GOO-911 tracks independent signing and verification.
- The desktop app's session server (the owner's decision of 2026-11-30): a
  session directly under `~/.claude/remote/srv/<40 hex>/server` is a desktop
  session, matched by path only, because the server is ad hoc signed. A
  program a session puts at such a path, started so that launchd adopts it,
  that runs `claude` with the desktop entrypoint and marks its message as
  typed by a person passes. That is wider than the herdr residual: it needs no
  herdr and no terminal.
- Text a session adds to a question after the job's words (the owner's
  decision of 2026-11-30): the owner sees the added words. The local record
  includes them, and `F answers` does not check them.
- A session started by a slash command (the owner's decision of
  2026-11-30): an AskUserQuestion answer counts when a slash command was
  entered in that interactive terminal session before it. A slash command a
  program sends through herdr (`herdr agent prompt`: factory-up's own `/loop`
  sends, and the sessions another Claude session starts, as GOO-485's and
  GOO-616's were) or through a wrapper the hook cannot see (above) looks the
  same as one the owner typed. So the slash command shows an interactive
  session, not a person; that the owner answered rests on the
  AskUserQuestion result's own checks.
- A desktop or VS Code session whose prompt a link filled in and the owner
  sent: the desktop app's `claude://code/new?q=` (or `prompt=`) and
  `vscode://anthropic.claude-code/...` open a Claude Code session with that
  text in its composer, and the entry the owner sends is the app's own typed
  shape (the app's "not typed here" mark never reaches the transcript). The
  Bash guard denies such a link only when the same Bash call holds the
  `owner:` text, also URL-encoded. It does not deny a link whose prompt is
  built at run time or read from a file. Install check: whether
  `open 'claude://code/new?q=test'` sends without a press (not tested: it
  starts a real desktop session).
- Keystrokes the guards do not see: computer use typing into the owner's
  terminal or app, or an osascript script file run later.
- Mail and browsers (GOO-872, guard review finding 15): a reply by mail to a
  GitHub or Linear notification posts a comment as the owner's account, and
  so does a session that drives a browser signed in as the owner (Claude in
  Chrome, the built-in browser, computer use). No hook matches the mail or
  browser tools, so an `Owner:` comment, a PR comment, a review or a merge
  sent that way is checked by no guard, for every rule here, not only owner
  answers. The `factory-owner-chat` hook itself was not part of that review.
- A deliberate transcript append: a session that writes a record and a
  matching transcript entry by a path the Bash guard cannot see. Since fix
  round 6 the guard lists no writer forms. It denies any Bash call that names
  the protected set (the `owner-chat` store, anything under
  `~/.claude/projects`, and since GOO-906 the writer check's mode file
  `~/.claude/factory/writers.mode`, which only the owner writes, from their
  own terminal) in a spelling it recognises, unless the whole call
  is a plain read: cat, head, tail, wc, ls, stat, grep, rg (no `--pre`), jq,
  sed that only prints, find without actions, and a few other readers,
  joined by pipes, `;`, `&`, `&&`, `||` or a newline, and perhaps grouped in
  `( )` or `{ }`, with no redirection to a file, no command substitution, no
  heredoc, no assignment before the command and no glob in that path. A
  reader is named bare (the shell finds it on PATH) or by an absolute path
  in /bin, /usr/bin, /usr/local/bin or /opt/homebrew/bin; the guard trusts
  the reader program itself. The recognised spellings are:
  - the bare words `owner-chat` (other than the hook's own name,
    `factory-owner-chat`), `.claude/projects` and `writers.mode` anywhere
    in the call,
    including quotes, comments, program text and heredoc bodies, in any
    letter case, after quotes and backslashes are dropped, `$'..'` is
    decoded, the APFS firmlink `/System/Volumes/Data`, `~`, `~user`,
    `$HOME` and `${HOME}` are mapped to the home, and `//`, `/./` and
    `x/..` are collapsed;
  - any word of the call read as a path (also each path inside program text
    or an option value), against every folder a `cd` in the call may have
    reached, with links resolved, the nearest existing folder compared by
    device and inode with the home, `~/.claude`, `~/.claude/factory` and
    the protected folders, a glob or brace group the shell expands (one
    not quoted or escaped) matched part by part, and a file that is a hard
    link of a transcript or record. A quoted glob, and one in a heredoc
    body, the shell passes as it is, so it is compared as a literal name. A
    glob that matches only a folder above the protected set follows the
    shell's dot rule (`~/*` and `~/**` do not reach `~/.claude`), unless the
    call may turn dot globbing on (`setopt`, `shopt`, `dotglob`,
    `globdots`, `GLOBIGNORE`, `emulate`, `set -o`, a zsh qualifier list
    that holds `D`, such as `(D)`, `(ND)` or `(.D)`);
    one whose later parts reach into it is denied regardless
    (`~/*/projects/...`). Text a shell or `eval` runs (a `-c` body, also
    after other shell options such as `-O dotglob`, `-o name` or `-e`; a
    heredoc a shell reads; a substitution) is read with the same rules, and
    a dot switch anywhere in the outer call, or a named, long or digit
    option of that shell (zsh `-4`), turns the dot rule off for it.

  Write, Edit, MultiEdit and NotebookEdit compare their path by identity in
  the same way (links resolved, the firmlink removed, case folded, device
  and inode, a hard link of a transcript or record). A whole tree copied,
  moved, extracted or removed at `~`, `~/.claude` or `~/.claude/factory`, a
  `tar -x` with absolute member names, and running the hook by hand are
  denied as before. So a call that only mentions the store in its text is
  denied too (a commit message, a note written with a heredoc): write such
  text with the Write tool and commit with `git commit -F <file>`.

  Denied, for example (each is a test):
  `echo x >> /System/Volumes/Data<home>/.claude/projects/-p/abc.jsonl`,
  `mv /tmp/r ~<user>/.claude/factory/owner-chat/GOO-1.jsonl`,
  `mv /tmp/f ~/.claude/projects/-p/abc.json[l]`,
  `cd -P ~/.claude/projects/-p && echo x >> abc.jsonl`,
  `cd ~/.claude && cat /tmp/e >> proj*/-proj/x.jsonl`,
  `cat /tmp/e >> ~/.claude/factory/owner''-chat/GOO-1.jsonl`,
  `cat /tmp/e >> ~/.claude/{projects,x}/-proj/abc.jsonl`,
  `awk '{print >> "<home>/.claude/projects/-p/abc.jsonl"}' /tmp/e`,
  `sed -n 'w <home>/.claude/projects/-p/abc.jsonl' /tmp/f`,
  `sort -uo ~/.claude/projects/-p/abc.jsonl /tmp/f`,
  `uniq /tmp/f ~/.claude/projects/-p/abc.jsonl`,
  `base64 -d -i /tmp/b -o ~/.claude/projects/-p/abc.jsonl`,
  `tar -xf /tmp/a.tar -s ',^,<home>/.claude/projects/-p/,'`,
  `tar -xPf /tmp/abs.tar`,
  `python3 analyze.py ~/.claude/projects/-p/abc.jsonl`,
  `cp ~/.claude/projects/-p/abc.jsonl /tmp/`,
  `grep -l AskUserQuestion ~/.claude/projects/*/*.jsonl`,
  `tail -n 5 ~/.claude/projects/-p/abc.jsonl > /tmp/last.txt`,
  `git commit -m 'add the factory-owner-chat hook and owner-chat records'`.
  Allowed, for example:
  `cat ~/.claude/projects/-proj/abc.jsonl | jq .`,
  `grep -n AskUserQuestion ~/.claude/projects/-proj/abc.jsonl | wc -l`,
  `sed -n 1,5p ~/.claude/projects/-proj/abc.jsonl`,
  `ls -la ~/.claude/factory/owner-chat/`,
  `find ~/.claude/projects -name '*.jsonl' -mtime -1`,
  `git commit -m 'add the factory-owner-chat hook'`.

  It cannot see a path built at run time: a name set in an earlier call,
  the output of `$(...)` or of base64, a script file or a binary run later,
  an interpreter or tool that reads the path from a file or from stdin or
  expands a pattern itself (`glob.glob`), a shell that reads its commands
  from stdin (`echo '...' | bash`), an option of a shell that runs a
  heredoc when the option does not spell a dot switch (`zsh -4 <<EOF` keeps
  the dot rule for the body), an archive whose members name it, a configuration file a reader loads, and a
  second name (a hard link) made by any of these. A session that does that
  on purpose can forge an answer. `F answers` still applies its own store
  and transcript checks (the list above): `~/.claude`, `~/.claude/factory`
  and `owner-chat/` real folders, not links, `owner-chat/` of mode 0700 and
  the user's own; each record a regular file with one name, not a link, the
  user's own; the transcript the session's own main transcript, a regular
  file with one name, not a link; and its entry one a person typed in an
  interactive client. `F answers` sees a second name only while that name
  exists: one made by such means, appended through and removed again leaves
  no trace.
  `linear-guard` still denies a session's own `Owner:` comment through the
  Linear MCP, and `F answers` recovers an unfinished post only from an
  `Owner:` comment that carries the record's ref.
- A misleading question: the marker and the job's question text are
  checked, but the options' labels and descriptions are the asking
  session's own. The local record shows the question and the chosen
  labels.
- Anyone typing in a session: whoever types `owner: <id> ...` into an
  interactive session on this Mac, or picks an answer in its
  AskUserQuestion, is taken as the owner.
- A process id reused between the hook's `ps` listing and its signature
  check (a race of milliseconds, not a planned path).

A record of any kind in this second list is accepted as the owner's answer:
`F answers` records the decision and the orchestrator resumes without waiting for "go".

## Rules the owner delegated

The owner chose these on 2026-11-29, so that work no longer waits on them
before it is built. Each one ends at a `[needs decision]` draft PR: the owner
still decides before anything merges. `F` enforces both: `F push` and
`F evidence` refuse an APPROVE that stands on a provisional decision or on
the cross-model dissent until `F answers` has found an owner answer
given after `F push` put the question on the draft PR, and only
such an answer opens the round past the cap: the `answers.md` that
`F answers` wrote, passed to `F reopen --to build` while the PR still asks. A session cannot set the
records they write (`provisional`, `cap_extended`, `xmodel_dissent`,
`answer_round`, `answered`, `cap_auto_repair`).

- **Provisional decisions (P1, P3).** A spec-stage question does not park the
  job when every rule it cites is P1 or P3 (`PROVISIONAL_RULES` in
  `bin/factory`), every item cites a rule of its own, and every item marks
  exactly one option recommended (`(a, recommended)`, `(recommended)`,
  `(recommended: why)`, `(a) Recommended:` or `.`, an option line ending
  `Recommended.`, or a `Recommended: (a)` line). Any other rule id in any
  spelling (`P2-type`, `policy.md/P2`), an S id in any spelling (`s1`,
  `S-1`), the word sensitive, or text outside the list's items asks the
  owner as before. After the spec stage the decisions change only through
  `F reopen --to spec`: `F decisions` refuses a changed spec then. `F decisions` exits 0 with `provisional`, writes
  `provisional.md` in the job folder, and the job is built on the
  recommended options. These are not owner decisions: the rules still fire,
  the approver escalates POLICY with the questions and the built option, and
  the draft PR is titled `[needs decision]`. The owner confirms the built
  option, or picks another; another pick reopens the job to build, with one
  round past the cap when the job is at it (once per job).
- **The round cap.** At the cap with CHANGES, `F cap` decides instead of a
  DEFECT park. When the numbered findings in the round's CHANGES reviews are
  fewer than in the previous round (counting only the lenses both rounds
  ran, and at least one), the job gets one more round, once per job, unless
  the round is not converging: every finding of it is in a file no earlier
  round's findings named, so the fixes keep uncovering new defects. Such a
  round escalates at the cap instead of running one more.
  Otherwise, when only the cross-model lens (`xmodel`) asks for changes and
  every other lens passes on the head, the dissent is recorded and the
  approver judges it: a finding it holds real is a DEFECT; otherwise it
  escalates POLICY and the owner decides on the draft PR whether to merge as
  is or rework (one round past the cap, once per job). Anything else
  escalates DEFECT as before, unless the automatic repair round below
  applies.
- **One automatic repair round (GOO-1047, the owner's decision of
  2026-12-10).** At the cap, a round that would escalate DEFECT gets one
  more round instead, with no owner step, when all of these hold. Only the
  code lens, or code and the cross-model lens, ask for changes, and every
  other lens is PASS on the head. There is no verification-plan dispute, no
  rebuild (scope growth), and the round is converging. The job has had no
  round past its cap by any route: no extension, no earlier automatic
  round, no owner repair authorization, no round an owner answer opened,
  and `max_rounds` still at most 3. It has no hold. The spec is agreed, with
  an explicit `## Files` list and no open or unanswered provisional
  decision, and its text cites no SENSITIVE rule (S1-S3, read in any case,
  so a stray `s1` also escalates). The job was never escalated SENSITIVE:
  neither its kind nor line 2 of decision.md, or of a decision-<k>.md that
  a reopen set aside, says so. Each lens that asks for changes names one
  numbered finding, read from every `## Findings` section of its review;
  two findings of one lens are two defects. Together they name one defect:
  the first line of each places it by its first `path:line` and names no
  other file, all are on one file, their line ranges (`path:a-b`) overlap
  or lie within three lines of each other, none is P0, and each has a
  `Fix:` line (any case) with a concrete fix. An earlier round's findings
  named that file, the branch changes it, and the spec's `## Files` covers
  it. `F cap` then raises `max_rounds` by one and records
  `cap_auto_repair`, once per job: a reopen or a re-spec never grants a
  second one. From the grant to the end of the next round, and until a
  reopen, `F commit` refuses any commit after the spec changed and any
  file outside the spec's `## Files` (with the files the entries imply,
  such as a lock file); a merge of the base answers only for what it
  changes beyond taking the base's changes. The repaired head goes through
  the full review and approval. At the next cap the cross-model dissent,
  and an active owner repair authorization's adjudication, go on as above;
  anything else escalates DEFECT ("the automatic repair round is used").
  A cross-model finding with no code finding keeps the dissent route: the
  approver judges it first. An owner repair authorization, the owner's
  answers and every SENSITIVE, POLICY or scope decision stay the owner's.
- **Job-specific review repairs.** After the spec is agreed, the owner may
  grant one allowance of one to four rounds from their own terminal with
  `F authorize-rework <job> <rounds>`. At the cap the approver marks
  `REWORK: REVIEW` only when confirmed code or cross-model findings are the
  sole blockers and their repairs fit the approved spec and named files. The helper
  records each use against the reviewed head, and the repaired head goes
  through the full review again. A P0, repeated defect, unchanged head,
  finding count above the first authorized repair, or an exhausted allowance
  goes to the owner. A build or review DEFECT on the same spec preserves
  unused rounds for the normal owner-authorized reopen. Other escalations
  and reopening the spec end the grant. Only the owner on the home terminal
  can renew an invalidated grant on the same spec. The requested total
  includes all spent rounds and the helper retains every rejected head and
  finding. The owner answer and publication gates still apply.
- **Cross-model findings that are not this change's.** A cross-model P1
  on a defect already on the base branch (this change neither adds nor
  worsens it), or one outside the spec and outside the code the change adds
  or changes, is a follow-up issue, not a block and not a dissent:
  `F xreview` lists it under `## Follow-ups`, the approver checks the claim
  and copies it to decision.md, and the orchestrator files it. Behaviour the
  change introduces or alters is always in scope and is fixed in the job,
  even when that widens the change. A P0 always blocks. (Owner answers on
  GOO-592, GOO-803, GOO-809, GOO-810 and GOO-815.)

## Standing rules: questions the owner has already answered

The owner gave the same answer to the same question on several jobs. A
standing rule records that answer once, so the spec writer decides it up
front instead of asking again: it writes the decision under `## Decisions
made` as `SR<n>: <what the job does>`, and the approver treats it as an
owner decision. A standing rule covers exactly the case it describes and
nothing wider; when a job is not plainly inside it, ask as before. It never
covers a SENSITIVE rule (S1-S3), a P4-P7 decision, or anything an owner
answer on this job says otherwise: the job's own answers win.

- **SR1 Retire dead infrastructure; do not automate it (P1, P2).** A CI job,
  workflow, Dockerfile, environment entry or module that never runs or that
  nothing uses is deleted or retired, not kept behind a new schedule,
  trigger or flag. Live consumers are repointed to the surviving file, and
  what the local CI runner (`run-ci.sh` or the repo's equivalent) still
  builds is kept. (GOO-483, GOO-485, GOO-616, and the trigger-deploy and
  evals jobs of 2026-11-24: the owner chose "delete" or "retire" each time,
  once against the spec's recommendation to automate.)
- **SR2 Edits a deletion forces on the judges are in scope (P3).** When a
  job deletes code or a test subject, the edits that only shrink a ratchet,
  allowlist, baseline or feature map, or delete a test whose subject is
  gone, are part of the job: list each file under `## Files`, and amend the
  spec rather than waive a criterion. Raising a floor, lowering a threshold
  or loosening any check is not covered and still asks. (GOO-483, GOO-528,
  GOO-790, GOO-809.)
- **SR3 Fix what the change introduces; file what it does not.** A review
  or cross-model finding on behaviour this change introduces or alters is
  fixed in the job, even when that widens it. A finding on base behaviour,
  outside the spec, or checkable only after the push ships as is with a
  follow-up issue (see "Cross-model findings that are not this change's").
  (GOO-592, GOO-790, GOO-803, GOO-809, GOO-810, GOO-815.)

Not standing rules, though asked more than once: whether to raise the round
cap (the owner answered both ways, and once contradicted an earlier scoping
answer on GOO-815), and any lowered floor or threshold.

## SENSITIVE: never pushed; the human does the work

- **S1 Money, access, identity.** Changes payments, authentication or
  sessions; changes an existing permission, role, tenant-isolation or
  database/storage security rule; or grants or widens access anywhere (a
  GRANT, disabling row-level security, a broader scope or role). Locking down
  something new is not S1; see P7.
- **S2 Outbound and production effects.** Sends email or other messages to
  people, or writes production data.
- **S3 Personal data or secrets in the branch.** Email addresses, absolute
  home-directory paths, tokens, keys. NOUS's remote is public (see the profile's
  `public`).

## POLICY: the owner decides; ask before building when you can predict it

- **P1 Deploy and runtime.** Helm, Terraform, Argo, Dockerfiles, Kubernetes
  manifests, and config defaults that change how dev or production runs.
- **P2 CI.** Adds, removes, weakens or makes blocking a check; changes what a
  workflow runs, when, or on which runners; changes branch protection or merge
  rules.
- **P3 The judges.** Test, verification or review tooling: lint, type and
  coverage ratchets, feature maps, local CI scripts, and the docs that define
  those gates.
- **P4 Data.** Database schema migrations and data backfills.
- **P5 Dependencies.** Adds a package, or upgrades one across a major version.
- **P6 Product.** A user-visible behaviour, flow or copy the issue leaves open
  and that matters to users: pricing, what is free or paid, public copy about
  the business, removing a feature. It also covers an issue that does not let
  the spec writer state what is observed today and what should be observed
  instead. Small choices that follow an existing product pattern are
  Assumptions, not decisions.
- **P7 New data access.** New tables, endpoints or queries that hold or serve
  user data, including their isolation: who may read or change each row. The
  owner reviews that isolation in the draft PR. Following the repo's existing
  deny-by-default and owner-scoping pattern, with tests that prove other users
  are refused, keeps it P7; a gap in that pattern is a DEFECT.

## DEFECT

Any failed APPROVE check: an acceptance criterion not met, a review not PASS on
the branch head (except the recorded cross-model dissent, "Rules the owner
delegated", and a lens the owner waived on that head, GOO-827), a merge
conflict, a gate the helper refused.
## Draft recovery pilot

A repository profile can enable `features.draft_recovery` after all writers
for its pilot jobs run the same Factory version. Claimed jobs on their home
Mac can resume a committed build when `F show` reports a current checkpoint.
An unresolved draft attempt blocks migration to another Mac. Retry
`F pr-create` on the same Mac to adopt the matching draft. If GitHub shows
no matching draft or shows a closed or changed one, have the owner reconcile
its state before starting another publication attempt. Once the owner has
confirmed GitHub has no draft from the attempt, `F pr-create <job>
--confirm-absent` checks the original branch again and clears the intent.
