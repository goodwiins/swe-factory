# The helper's read-only mode (GOO-882): `F --read-only <cmd>`, and how it
# keeps the write primitives from writing.
#
# A part of bin/factory, not a module: the helper runs this file in its own
# namespace when it loads its parts (HELPER_PARTS), as if the text stood
# there. Every name here is a name of the helper (F.<name>), and the code
# here calls any other part's names directly. Run the helper, not this file.
from __future__ import annotations

import os
import re
import subprocess
import sys
from pathlib import Path


# ------------------------------------------------------------ read-only --
# `F --read-only <cmd> ...` (factory-UI finding of 2026-11-26: list, stats,
# show, gc, active, claimable and evidence all wrote under ~/.claude). Only
# the commands in RO_COMMANDS run under it; any other exits 2. Under it
# nothing is written, enforced at the write primitives, each checking the
# one flag READ_ONLY:
#   - the helper's own: write_local and write_targets skip (cache refreshes),
#     save and every Linear write (ReadOnlyStore, and a GraphQL mutation in
#     LinearStore.gql) raise ReadOnlyViolation;
#   - Python's: an audit hook (sys.addaudithook) refuses every open for
#     writing, mkdir, rename, remove, chmod, utime, rmtree, copy, a kill
#     with a real signal, and any subprocess that is not a known read (git
#     and gh read forms, ps, lsof, node --version, the firewall's --get*).
#     os.mkfifo and os.mknod raise no audit event: ro_enable swaps them for
#     refusals (fix round 2).
# A refused write is an internal error: exit 2 naming the path or the call.
# Reads (Linear, gh, git) stay allowed. Without the flag nothing changes.
READ_ONLY = False
# active is refused: it hands the caller the job's lease (take_lease, save).
# claimable runs with `git ls-remote` in place of its `git fetch`.
RO_COMMANDS = ("list", "show", "stats", "flow", "verdicts", "doctor", "budget", "evidence", "ci-report", "gc",
               "shortlist", "claimable", "chat-pending", "chat-ready", "ask-marker", "profile", "findings", "growth", "who", "waiting", "session",
               "host", "constants", "checks", "review-target", "review-context")
_RO_WRITE_FLAGS = (os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_APPEND | os.O_TRUNC
                   | getattr(os, "O_EXCL", 0))
_RO_FS_EVENTS = {
    "os.mkdir", "os.remove", "os.rename", "os.rmdir", "os.symlink", "os.link", "os.chmod",
    "os.lchmod", "os.chown", "os.lchown", "os.chflags", "os.lchflags", "os.truncate",
    "os.utime", "os.setxattr", "os.removexattr",
    "shutil.rmtree", "shutil.copyfile", "shutil.copymode", "shutil.copystat",
    "shutil.copytree", "shutil.move", "shutil.make_archive", "shutil.unpack_archive",
    "tempfile.mkstemp", "tempfile.mkdtemp", "os.system", "os.posix_spawn", "os.spawn",
    "os.exec", "os.fork", "os.forkpty",
    # Fix round 4 (design review D-g): a lock is state other runs see.
    "fcntl.flock", "fcntl.lockf"}
_RO_HOOKED: list = []
# git subcommands that only read (status runs with GIT_OPTIONAL_LOCKS=0; diff
# is checked on its own: a worktree-vs-index diff refreshes the index). Fix
# round 3: describe is not here (`describe --dirty` rewrites .git/index even
# with GIT_OPTIONAL_LOCKS=0); no read-only command calls it.
RO_GIT_READS = {"rev-parse", "ls-remote", "log", "show", "merge-base", "status",
                "cat-file", "ls-files", "ls-tree", "for-each-ref", "rev-list", "show-ref",
                "name-rev", "blame", "grep", "check-ignore", "check-attr", "var",
                "version", "diff-tree", "diff-files", "diff-index", "cherry", "shortlog"}
RO_GIT_PATCHES = {"diff", "show", "log", "diff-tree", "diff-index", "diff-files", "blame"}
# --quiet is not here: a quiet diff still runs textconv to compare contents.
RO_GIT_NO_PATCH = ("--name-only", "--name-status", "-s", "--no-patch")
RO_GIT_PATCH_FLAGS = ("-p", "-u", "--patch", "--stat", "--numstat", "--shortstat", "--raw",
                      "--patch-with-stat", "--patch-with-raw", "--cc", "-c", "--textconv",
                      "--ext-diff", "-L", "--follow", "--dirstat", "--summary")
# Fix round 4.2 (review 4.2, minor): config that makes a read run a command.
# `git status` runs core.fsmonitor (a session can plant it in the repo's
# shared .git/config, and the real repo uses the builtin daemon, which
# writes a socket) and every filter driver's clean command on changed
# files; a remote read runs core.sshCommand, credential helpers, askpass,
# a local remote's uploadpack and the ext:: transport (only ssh, https and
# file are allowed; the factory reads only origin). ro_enable sets these, and empties every filter driver the config
# names, through GIT_CONFIG_COUNT/KEY_n/VALUE_n (the environment, so
# ro_git_problem's `-c` refusal still holds), last so they win.
RO_GIT_CONFIG = (("core.fsmonitor", "false"), ("core.hooksPath", "/dev/null"),
                 ("core.untrackedCache", "false"), ("core.sshCommand", "ssh"),
                 ("core.askPass", ""), ("credential.helper", ""),
                 ("protocol.allow", "never"), ("protocol.ssh.allow", "always"),
                 ("protocol.https.allow", "always"), ("protocol.file.allow", "always"),
                 ("remote.origin.uploadpack", "git-upload-pack"), ("submodule.recurse", "false"),
                 ("status.submoduleSummary", "false"), ("diff.ignoreSubmodules", "all"),
                 ("log.showSignature", "false"),
                 # Fix round 5 (review 4.3, minor): a planted cookie jar
                 # (http.cookieFile + http.saveCookies) is overwritten by an
                 # https read. These general keys lose to a URL-scoped
                 # http.<url>.* key, so remote reads also run with no config
                 # file at all (ro_ls_remote).
                 ("http.cookieFile", ""), ("http.saveCookies", "false"))
# Fix round 5 (review 4.3, minor): a planted protocol.ext.allow=always is more
# specific than protocol.allow=never and wins over it; GIT_ALLOW_PROTOCOL
# overrides every protocol.* key. Set by ro_git_env, with RO_GIT_CONFIG.
RO_GIT_PROTOCOLS = "https:ssh:file"
# Environment a remote read under --read-only runs with: no system, global or
# repository config file, so no planted key (URL-scoped http.<url>.*,
# credential.<url>.helper, url.<base>.insteadOf, include.path) applies.
RO_REMOTE_ENV = {"GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull,
                 "GIT_ALLOW_PROTOCOL": RO_GIT_PROTOCOLS, "GIT_TERMINAL_PROMPT": "0",
                 "GIT_OPTIONAL_LOCKS": "0", "GIT_NO_LAZY_FETCH": "1"}
# Fix round 6 (review 5.1, minor and nit): a planted partial clone
# (extensions.partialClone, remote.<r>.promisor) makes a read fetch missing
# objects lazily, which writes packs and .git/config and runs a fetch with
# the repository's own config: GIT_NO_LAZY_FETCH=1 turns that off. And the
# caller's own GIT_CONFIG_PARAMETERS (read after GIT_CONFIG_COUNT, so it
# beat RO_GIT_CONFIG), GIT_TRACE* (trace files) and the variables that move
# git to another repository, index or object store are dropped for every
# read-only git call (ro_disable puts them back).
RO_GIT_SCRUB = ("GIT_CONFIG_PARAMETERS", "GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE",
                "GIT_COMMON_DIR", "GIT_OBJECT_DIRECTORY", "GIT_ALTERNATE_OBJECT_DIRECTORIES",
                "GIT_NAMESPACE", "GIT_EXTERNAL_DIFF", "GIT_SSH", "GIT_SSH_COMMAND",
                "GIT_ASKPASS", "GIT_EXEC_PATH")
RO_GIT_LIST_FLAGS = re.compile(
    r"^(?:-a|--all|-r|--remotes|-l|--list|-v|-vv|--verbose|--show-current|--no-color|"
    r"--color(?:=\S*)?|--column(?:=\S*)?|--no-column|-q|--quiet|"
    r"--(?:format|sort|contains|no-contains|merged|no-merged|points-at)(?:=.*)?)$")
RO_GH_READS = {"pr": {"view", "list", "diff", "checks", "status"},
               "issue": {"view", "list", "status"}, "repo": {"view"},
               "run": {"view", "list"}, "auth": {"status"}, "search": None}
RO_TOOLS = {"ps", "lsof", "pgrep", "uname", "sw_vers", "id", "true"}
RO_SYMREF_FLAGS = ("-q", "--quiet", "--short", "--no-short", "--recurse", "--no-recurse")


class ReadOnlyViolation(BaseException):
    """A write under --read-only: an internal error (exit 2). A BaseException,
    so no `except Exception` or `except OSError` in the helper swallows it."""


def ro_refuse(what: str) -> None:
    """The check of the helper's own write primitives."""
    if READ_ONLY:
        raise ReadOnlyViolation(what)


def ro_git_problem(args: list, env: dict | None = None) -> str | None:
    """Why a git call is not a read, or None."""
    args = [str(a) for a in args]
    i = 0
    while i < len(args) and args[i].startswith("-"):
        a = args[i]
        if a == "-C":
            i += 2
            continue
        if a == "-c" or a.startswith("--config-env") or a.startswith("--exec-path="):
            return "git -c (a config override)"
        i += 1
    sub, rest = (args[i], args[i + 1:]) if i < len(args) else ("", [])
    if any(a.startswith("--output") for a in rest):
        return f"git {sub} --output"
    pos = [a for a in rest if not a.startswith("-")]
    # Fix round 4.2 (review 4.2, minor): a read that prints a patch runs the
    # repo's configured diff drivers (diff.external, diff.<driver>.command,
    # textconv), which a session can plant in the shared .git/config. Under
    # --read-only such a read must turn them off; no read-only command needs
    # them (it reads names and refs, never patches).
    if sub in RO_GIT_PATCHES and not any(a in RO_GIT_NO_PATCH for a in rest) and (
            "--no-ext-diff" not in rest or "--no-textconv" not in rest) and (
            sub not in ("log", "shortlog") or any(a in RO_GIT_PATCH_FLAGS for a in rest)):
        return f"git {sub} without --no-ext-diff --no-textconv (runs the repo's diff drivers)"
    if sub == "status":
        locks = (env if env is not None else os.environ).get("GIT_OPTIONAL_LOCKS")
        return None if locks == "0" or "--no-optional-locks" in args[:i] else \
            "git status without GIT_OPTIONAL_LOCKS=0 (refreshes the index)"
    if sub == "diff":
        # Fix round 2: a plain `git diff` (worktree against the index) rewrites
        # .git/index even with GIT_OPTIONAL_LOCKS=0. A diff against a commit,
        # of the index (--cached) or of two paths (--no-index) leaves it.
        revs = rest[:rest.index("--")] if "--" in rest else rest
        if any(a in ("--cached", "--staged", "--no-index") for a in revs) or any(
                not a.startswith("-") for a in revs):
            return None
        return "git diff of the worktree against the index (refreshes the index)"
    if sub in RO_GIT_READS:
        return None
    if sub in ("branch", "tag"):
        flags = [a for a in rest if a.startswith("-")]
        if all(RO_GIT_LIST_FLAGS.match(f) for f in flags) and (
                not pos or any(f in ("-l", "--list") for f in flags)):
            return None
    elif sub == "worktree" and rest[:1] == ["list"]:
        return None
    elif sub == "config" and rest and rest[0] in ("--get", "--get-all", "--get-regexp", "-l",
                                                  "--list"):
        return None
    elif sub == "remote" and (not rest or rest in (["-v"],) or rest[:1] == ["get-url"]):
        return None
    elif sub == "symbolic-ref" and len(pos) == 1 and all(
            a in RO_SYMREF_FLAGS for a in rest if a.startswith("-")):
        return None  # reads one ref; -d/--delete and a second argument write
    elif sub == "stash" and rest[:1] in (["list"], ["show"]):
        return None
    return f"git {' '.join(args[i:i + 2]) or '(no subcommand)'}"


def ro_pr_window(args: list[str]) -> bool:
    """Only our two exact queries. In particular no extra flags, files or mutations."""
    if args[:3] != ["api", "graphql", "-f"] or not 8 <= len(args) <= 8 + 2 * PR_WINDOW:
        return False
    search = args[5].startswith("q0=")
    keys = []
    for value in args[5 if search else 9::2]:
        match = re.fullmatch(r'q[0-9]+=\( "([A-Za-z][A-Za-z0-9]*-[0-9]+)" \) repo:\S+ type:pr'
                             if search else r"n[0-9]+=([1-9][0-9]{0,8})", value)
        if not match:
            return False
        keys.append(match[1])
    return 2 <= len(keys) <= PR_WINDOW and args == pr_window_args(search, keys)


def ro_gh_problem(args: list) -> str | None:
    """Why a gh call is not a read, or None."""
    args = [str(a) for a in args]
    i = 0
    while i < len(args) and args[i] in ("-R", "--repo"):
        i += 2
    sub, rest = (args[i], args[i + 1:]) if i < len(args) else ("", [])
    if sub == "api":
        if ro_pr_window(args):
            return None
        method, k = "GET", 0
        while k < len(rest):
            a = rest[k]
            if a in ("-X", "--method") and k + 1 < len(rest):
                method = rest[k + 1].upper()
                k += 1
            elif a.startswith("-X") and len(a) > 2:
                method = a[2:].lstrip("=").upper()  # -XPUT, -X=PUT (fix round 2)
            elif a.startswith("--method="):
                method = a.split("=", 1)[1].upper()
            elif a in ("-f", "-F", "--field", "--raw-field", "--input") or a.startswith(
                    ("--field=", "--raw-field=", "--input=")):
                return "gh api with fields (a write by default)"
            k += 1
        return None if method == "GET" else f"gh api -X {method}"
    if sub in RO_GH_READS:
        verbs = RO_GH_READS[sub]
        if verbs is None or (rest and rest[0] in verbs):
            if "--web" in rest or "-w" in rest:
                return f"gh {sub} --web"
            return None
    return f"gh {' '.join(args[i:i + 2]) or '(no subcommand)'}"


def ro_command_problem(argv, env: dict | None = None) -> str | None:
    """Why a subprocess is not a known read, or None."""
    if isinstance(argv, (str, bytes)):
        return f"a shell command line ({str(argv)[:60]})"
    argv = [os.fsdecode(a) if isinstance(a, bytes) else str(a) for a in argv or []]
    if not argv:
        return "an empty command"
    if tuple(argv) == CODEX_WRITER_VERIFY:  # verify the fixed Codex executable for admission
        return None
    # chat-ready reads the signature of each process above it, by pid
    # (signature() in bin/factory-owner-chat). Only its two forms: codesign
    # also signs files, strips signatures and extracts certificates.
    if argv[0] == "/usr/bin/codesign" and re.fullmatch(r"[0-9]+", argv[-1]) and (
            argv[1:-1] == ["-dv"]
            or (len(argv) == 4 and argv[1] == "-v" and argv[2].startswith("-R=anchor apple "))):
        return None
    name = os.path.basename(argv[0])
    if name == "git":
        return ro_git_problem(argv[1:], env)
    if name == "gh":
        return ro_gh_problem(argv[1:])
    if name in RO_TOOLS:
        return None
    if name == "sysctl" and argv[1:] and not any(
            a == "-w" or "=" in a or (a.startswith("-") and "w" in a) for a in argv[1:]):
        return None  # a read; -w and name=value set
    if name == "hostname" and argv[1:] in ([], ["-s"], ["-f"]):
        return None  # any other argument sets the name
    if name == "node" and argv[1:] == ["--version"]:
        return None
    if name == "socketfilterfw" and argv[1:] and all(a.startswith("--get") for a in argv[1:]):
        return None
    return f"run {name}"


def _ro_audit(event: str, args: tuple) -> None:
    """sys.addaudithook: the Python half of the write primitives. Inert
    unless READ_ONLY (in-process tests share the hook)."""
    if not READ_ONLY:
        return
    if event == "open":
        path, mode, flags = (tuple(args) + (None, None, None))[:3]
        if isinstance(path, int) or path is None:
            return  # an fd that is already open (subprocess pipes)
        p = os.fsdecode(path) if isinstance(path, bytes) else str(path)
        if p == os.devnull:
            return
        if (isinstance(mode, str) and any(c in mode for c in "wax+")) or (
                isinstance(flags, int) and flags & _RO_WRITE_FLAGS):
            raise ReadOnlyViolation(f"open {p} for writing")
    elif event in _RO_FS_EVENTS:
        raise ReadOnlyViolation(f"{event} {' '.join(str(a) for a in args[:2])}"[:300])
    elif event in ("os.kill", "os.killpg", "signal.pthread_kill"):
        if len(args) > 1 and args[1] != 0:
            raise ReadOnlyViolation(f"{event} {args[0]} signal {args[1]}")
    elif event == "subprocess.Popen":
        argv = args[1] if len(args) > 1 else None
        env = args[3] if len(args) > 3 and isinstance(args[3], dict) else None
        why = ro_command_problem(argv, env)
        if why:
            raise ReadOnlyViolation(why)


class ReadOnlyStore:
    """STORE under --read-only: reads pass to the store, every other call
    raises ReadOnlyViolation (FakeLinear in tests is wrapped the same way)."""
    READS = ("get", "list", "backlog", "dependency_window", "comments", "comment_window",
             "issue_labels", "issue_projects", "ping", "key", "viewer_id")

    def __init__(self, inner) -> None:
        self._inner = inner

    def __getattr__(self, name: str):
        attr = getattr(self._inner, name)
        if name in self.READS or not callable(attr):
            return attr

        def refused(*a, **k):
            raise ReadOnlyViolation(f"Linear write ({name})")
        return refused


def _ro_refused_call(name: str):
    def refused(*a, **k):
        raise ReadOnlyViolation(f"{name} {' '.join(str(x) for x in a[:1])}"[:300])
    return refused


_RO_SWAPPED: dict = {}  # os functions that raise no audit event, swapped while READ_ONLY


def ro_enable() -> None:
    global READ_ONLY, STORE
    # Fix round 5 (review 4.3, minor): the environment first, while the audit
    # hook is inert. A second ro_enable in one process (tests, an importing
    # UI) refused its own `git config --name-only` read, left READ_ONLY set
    # and STORE unwrapped.
    os.environ["GIT_OPTIONAL_LOCKS"] = "0"
    ro_git_env()
    READ_ONLY = True
    for name in ("mkfifo", "mknod"):
        if hasattr(os, name) and name not in _RO_SWAPPED:
            _RO_SWAPPED[name] = getattr(os, name)
            setattr(os, name, _ro_refused_call(f"os.{name}"))
    sys.dont_write_bytecode = True  # a lazy import must never try a .pyc write
    if not isinstance(STORE, ReadOnlyStore):
        STORE = ReadOnlyStore(STORE)
    if not _RO_HOOKED:
        sys.addaudithook(_ro_audit)
        _RO_HOOKED.append(True)


def ro_git_filters(cwd: Path | str | None = None) -> list:
    """(key, value) pairs that empty every filter driver git's config names
    for the repo (system, global and the repo's own), as _git_filters_off
    does for verify. Fix round 6 (review 5.1): git reads config again per
    folder (includeIf onbranch: and gitdir:, a worktree's config.worktree),
    so a call in a job's worktree lists them with that worktree as cwd."""
    try:
        res = subprocess.run(["git", "config", "--get-regexp", "--name-only", r"^filter\."],
                             capture_output=True, text=True, errors="replace",
                             cwd=str(cwd or CTX.REPO), timeout=10)
    except (OSError, subprocess.SubprocessError):
        return []
    out: list = []
    for key in sorted(set(res.stdout.split())):
        drv = key[len("filter."):].rsplit(".", 1)[0]
        if drv and "\n" not in drv:
            for k, v in (("clean", ""), ("smudge", ""), ("process", ""), ("required", "false")):
                if (f"filter.{drv}.{k}", v) not in out:
                    out.append((f"filter.{drv}.{k}", v))
    return out


_RO_ENV: dict = {}  # environment ro_git_env changed: name -> old value (None: unset)


def ro_git_env() -> None:
    """Append RO_GIT_CONFIG and the emptied filter drivers to the
    environment's git config (after any GIT_CONFIG_COUNT pairs the caller
    set, so they win; the caller's GIT_CONFIG_PARAMETERS, which git reads
    after them, is dropped with RO_GIT_SCRUB), and GIT_NO_LAZY_FETCH=1."""
    for name in [n for n in os.environ if n in RO_GIT_SCRUB or n.startswith("GIT_TRACE")]:
        _RO_ENV.setdefault(name, os.environ.get(name))
        del os.environ[name]  # first: the filter listing below is a git call too
    pairs = list(RO_GIT_CONFIG) + ro_git_filters()
    try:
        n0 = int(os.environ.get("GIT_CONFIG_COUNT") or 0)
    except ValueError:
        n0 = 0
    n0 = max(n0, 0)
    env = {"GIT_CONFIG_COUNT": str(n0 + len(pairs)), "GIT_ALLOW_PROTOCOL": RO_GIT_PROTOCOLS,
           "GIT_NO_LAZY_FETCH": "1"}
    for k, (key, value) in enumerate(pairs, n0):
        env[f"GIT_CONFIG_KEY_{k}"], env[f"GIT_CONFIG_VALUE_{k}"] = key, value
    for name, value in env.items():
        _RO_ENV.setdefault(name, os.environ.get(name))
        os.environ[name] = value


def ro_call_env(cwd: Path | str | None) -> dict | None:
    """The environment of a git call under --read-only in `cwd`: os.environ
    plus the filter drivers git's config names there (fix round 6, review
    5.1: an includeIf onbranch:/gitdir: file or a worktree's
    config.worktree is read only in that worktree). None (inherit) outside
    --read-only and for the repo itself, whose drivers ro_git_env emptied."""
    if not READ_ONLY or cwd is None:
        return None
    try:
        if Path(cwd).resolve() == Path(CTX.REPO).resolve():
            return None
    except OSError:
        pass
    env = dict(os.environ)
    pairs = ro_git_filters(cwd)
    try:
        n0 = max(int(env.get("GIT_CONFIG_COUNT") or 0), 0)
    except ValueError:
        n0 = 0
    env["GIT_CONFIG_COUNT"] = str(n0 + len(pairs))
    for k, (key, value) in enumerate(pairs, n0):
        env[f"GIT_CONFIG_KEY_{k}"], env[f"GIT_CONFIG_VALUE_{k}"] = key, value
    return env


def ro_ls_remote(args: list) -> subprocess.CompletedProcess:
    """Fix round 5 (review 4.3, minor): `git ls-remote` under --read-only.
    A URL-scoped key (http.<url>.cookieFile/saveCookies, credential.<url>
    .helper) is more specific than any general override and wins over it, and
    url.<base>.insteadOf can move the URL. So the read runs outside the
    repository (cwd /), with `origin` replaced by its URL as the repository's
    config states it, no config file read (RO_REMOTE_ENV), only https, ssh
    and file, every caller GIT_* variable dropped, and RO_GIT_CONFIG as the
    only config."""
    url = ""
    if "origin" in args:
        try:
            got = subprocess.run(["git", "config", "--get", "remote.origin.url"], cwd=str(CTX.REPO),
                                 capture_output=True, text=True, errors="replace", timeout=10)
            url = got.stdout.strip()
        except (OSError, subprocess.SubprocessError):
            url = ""
        if not url or "\n" in url or url.startswith("-"):
            return subprocess.CompletedProcess(["git", "ls-remote", *args], 128, "",
                                               "no usable remote.origin.url")
        args = [url if a == "origin" else a for a in args]
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update(RO_REMOTE_ENV, GIT_CONFIG_COUNT=str(len(RO_GIT_CONFIG)))
    for k, (key, value) in enumerate(RO_GIT_CONFIG):
        env[f"GIT_CONFIG_KEY_{k}"], env[f"GIT_CONFIG_VALUE_{k}"] = key, value
    return subprocess.run(["git", "ls-remote", *args], cwd="/", env=env, capture_output=True,
                          text=True, errors="replace")


def ro_disable(store) -> None:
    """Back to normal after an in-process call (tests call main())."""
    global READ_ONLY, STORE
    READ_ONLY = False
    STORE = store
    for name, old in list(_RO_ENV.items()):
        if old is None:
            os.environ.pop(name, None)
        else:
            os.environ[name] = old
        del _RO_ENV[name]
    for name, fn in list(_RO_SWAPPED.items()):
        setattr(os, name, fn)
        del _RO_SWAPPED[name]
