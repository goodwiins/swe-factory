# The helper's store (GOO-882): the Linear store, where each job's shared
# state lives, the job.json cache of this Mac, and the repo profiles.
#
# A part of bin/factory, not a module: the helper runs this file in its own
# namespace when it loads its parts (HELPER_PARTS), as if the text stood
# there. Every name here is a name of the helper (F.<name>), and the code
# here calls any other part's names directly. Run the helper, not this file.
from __future__ import annotations

import errno
import hashlib
import json
import math
import os
import re
import socket
import stat
import sys
import time
from pathlib import Path


# ------------------------------------------------------------- the store --
# Linear is the source of truth (LINEAR-STATE-DESIGN.md). Each job's shared
# state is the JSON `metadata` of one attachment on its Linear issue, whose url
# is the job branch's public GitHub URL. job.json keeps only the fields that
# belong to this Mac (worktree, port) plus a cache of the last shared read.

LOCAL_FIELDS = ("worktree", "folder", "port")
CTX.JOB_URL = f"https://github.com/{GH_REPO_OLD}/tree/factory/"  # NOUS: the old spelling (GOO-876)
KEY_FILE = Path(os.environ.get("FACTORY_LINEAR_KEY_FILE")
                or HOME / ".config" / "nous-factory" / "linear.key")
LINEAR_API = "https://api.linear.app/graphql"
CTX.LINEAR_TEAM = "GOO"
CTX.LINEAR_PROJECT = "NOUS"
SETTLE = 2.0  # seconds between a write and its read-back (emulated CAS)
SCHEMA = 1


# ---------------------------------------------------------- repo profiles --
# Phase 2: the factory builds on any repo that has a profile in
# factory/repos/<name>.json (next to bin/). A job records its profile's name
# in the shared field `repo` at init; a job without one (made before
# profiles) is a NOUS job. Every job command switches the repo constants
# (CTX) to its job's profile first (dispatch), so the code below reads
# CTX.REPO, CTX.GH_REPO, CTX.BASE, ... NOUS stays the default and its
# constants are the built-in values above: repos/nous.json mirrors them (a
# test keeps the two equal) and is read by the hooks, never to change NOUS.
REPOS_DIR = BIN.parent / "repos"
DEFAULT_REPO = "nous"
CTX.REPO_NAME = DEFAULT_REPO
CTX.BASE_BRANCH = CTX.BASE.split("/", 1)[1]
PROFILE_NAME = re.compile(r"[a-z0-9][a-z0-9-]{0,39}")
PROFILE_BRANCH = re.compile(r"[A-Za-z0-9][A-Za-z0-9._/-]{0,99}")
PROFILE_GH_REPO = re.compile(r"[A-Za-z0-9][A-Za-z0-9-]{0,38}/[A-Za-z0-9._-]{1,100}")
PROFILE_TEAM = re.compile(r"[A-Z][A-Z0-9]{0,9}")
PROFILE_OWNER = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,37}[A-Za-z0-9])?")  # a GitHub login
PROFILE_LENSES = (*ALWAYS_LENSES, *UI_LENSES, "xmodel", VERIFY_LENS)  # every lens the factory runs
# GitHub's no-reply address of an account: <id>+<login>. Its login is the
# commit's name too, so a profile cannot name a personal address or person.
PROFILE_COMMIT_EMAIL = re.compile(r"[1-9][0-9]*\+(?P<login>[A-Za-z0-9](?:[A-Za-z0-9-]{0,37}[A-Za-z0-9])?)"
                                  r"@users\.noreply\.github\.com")
PROFILE_HOST = re.compile(r"[a-z0-9][a-z0-9-]{0,62}")  # a Mac, as `F host` prints its name
PROFILE_UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")  # a Linear id
# The constants a profile sets (CTX's); repo_ctx saves and restores exactly these.
REPO_KEYS = ("REPO_NAME", "REPO", "GH_REPO", "GH_OWNER", "WORKTREES", "BASE", "BASE_BRANCH",
             "JOB_URL", "LINEAR_TEAM", "LINEAR_PROJECT", "CI_WORKFLOW", "UI_PATH", "COMMIT_EMAIL")
_BUILTIN = {k: getattr(CTX, k) for k in REPO_KEYS}
_BUILTIN_PATH = "~/" + CTX.REPO.relative_to(HOME).as_posix()   # at import: tests move HOME
# What a profile may turn off that NOUS has on: the verify lens and its
# runners (pytest/vitest/playwright in the NOUS layout) and the CI freshness
# check (F ci-stale / evidence / ci-refresh).
NOUS_FEATURES = {"verify": True, "ci_stale": True}


class ProfileError(Exception):
    pass


def _profile_path(name: str) -> Path:
    if not isinstance(name, str) or not PROFILE_NAME.fullmatch(name):
        raise ProfileError(f"bad repo profile name {name!r}")
    return REPOS_DIR / f"{name}.json"


def read_profile(name: str) -> dict:
    """The checked profile `name`. Raises ProfileError on any doubt: a
    missing file (other than NOUS's), bad JSON, a missing or malformed field."""
    p = _profile_path(name)
    if not p.exists():
        if name == DEFAULT_REPO:
            return builtin_profile()
        raise ProfileError(f"no repo profile {name!r} ({p})")
    try:
        prof = json.loads(p.read_text())
    except (OSError, ValueError) as e:
        raise ProfileError(f"repo profile {name!r} is unreadable: {e}") from None
    if not isinstance(prof, dict) or prof.get("name") != name:
        raise ProfileError(f"repo profile {p.name}: `name` must be {name!r}")
    for key, rx in (("gh_repo", PROFILE_GH_REPO), ("base", PROFILE_BRANCH)):
        if not isinstance(prof.get(key), str) or not rx.fullmatch(prof[key]) or ".." in prof[key]:
            raise ProfileError(f"repo profile {name!r}: bad `{key}`")
    if (not isinstance(prof.get("path"), str) or not prof["path"].startswith("~/")
            or ".." in prof["path"].split("/")):
        raise ProfileError(f"repo profile {name!r}: `path` must start with ~/ and hold no `..`")
    owner = prof.get("gh_owner")
    if owner is not None:
        if not isinstance(owner, str) or not PROFILE_OWNER.fullmatch(owner):
            raise ProfileError(f"repo profile {name!r}: bad `gh_owner` (a GitHub login)")
        prof["gh_owner"] = owner.lower()  # GOO-868: compared with GitHub's logins in any case
    # GOO-825 (G6): who F commit's commits are by; absent, git's own config.
    email = prof.get("commit_email")
    if email is not None and (not isinstance(email, str) or not PROFILE_COMMIT_EMAIL.fullmatch(email)):
        raise ProfileError(f"repo profile {name!r}: bad `commit_email` (<id>+<login>@users.noreply.github.com)")
    # `lenses` and `public` are for the agents (`F profile`); the helper
    # decides the lenses by its own rules (`F lenses`) and reads neither.
    # GOO-868: both are checked here, so a profile cannot carry nonsense.
    lenses = prof.get("lenses")
    if lenses is not None and (not isinstance(lenses, list) or not lenses
                               or any(x not in PROFILE_LENSES for x in lenses)):
        raise ProfileError(f"repo profile {name!r}: bad `lenses` (a list of {', '.join(PROFILE_LENSES)})")
    if not isinstance(prof.get("public", False), bool):
        raise ProfileError(f"repo profile {name!r}: bad `public` (true or false)")
    for key, kind in (("related_tests", dict), ("lint", dict), ("build_prompt", str)):
        if prof.get(key) is not None and not isinstance(prof[key], kind):
            raise ProfileError(f"repo profile {name!r}: bad `{key}`")
    # GOO-891: a lanes profile names its unit lane, or a change outside
    # every lane fails the related-tests gate (factory-related-tests,
    # NO_UNIT_LANE); refused here, when the profile is read, instead.
    rt = prof.get("related_tests") or {}
    if rt.get("mapping") == "lanes":
        lanes = rt.get("lanes") if isinstance(rt.get("lanes"), list) else []
        names = [l.get("name") for l in lanes if isinstance(l, dict)]
        if not isinstance(rt.get("unit_lane"), str) or rt["unit_lane"] not in names:
            raise ProfileError(f"repo profile {name!r}: a lanes `related_tests` needs "
                               "`unit_lane`, the name of one of its lanes")
    # GOO-841: the doc-snippet check factory-related-tests runs on a job's
    # changed docs (the gate checks the key again itself).
    if rt.get("doc_snippets") is not None and not doc_snippets_ok(rt["doc_snippets"]):
        raise ProfileError(f"repo profile {name!r}: bad `related_tests.doc_snippets` (`script`: a path "
                           "in the repo; `argv`: the command, a list of strings that holds `script`; "
                           "`paths`: repo path prefixes; `timeout`: seconds, more than 0)")
    lin = prof.get("linear")
    if not (isinstance(lin, dict) and isinstance(lin.get("team"), str)
            and PROFILE_TEAM.fullmatch(lin["team"]) and isinstance(lin.get("project"), str)
            and lin["project"].strip() and '"' not in lin["project"] and "\\" not in lin["project"]):
        raise ProfileError(f"repo profile {name!r}: bad `linear` (team key, project name)")
    # GOO-885: the project's Linear id, for the skills: an issue in a renamed
    # project still matches it.
    pid = lin.get("project_id")
    if pid is not None and (not isinstance(pid, str) or not PROFILE_UUID.fullmatch(pid)):
        raise ProfileError(f"repo profile {name!r}: bad `linear.project_id` (the project's Linear id)")
    # GOO-879: `autonomous: false` keeps the autonomous loop off the repo
    # (claimable, init --autonomous, active, slot). True when absent.
    if not isinstance(prof.get("autonomous", True), bool):
        raise ProfileError(f"repo profile {name!r}: bad `autonomous` (true or false)")
    # GOO-885: the Mac whose review loop syncs the repo's Linear issues. For
    # the skills; the helper does not read it.
    sync = prof.get("sync_host")
    if sync is not None and (not isinstance(sync, str) or not PROFILE_HOST.fullmatch(sync)):
        raise ProfileError(f"repo profile {name!r}: bad `sync_host` (a Mac's name as `F host` prints it)")
    ui = prof.get("ui_path")
    if ui is not None:
        try:
            re.compile(ui)
        except (TypeError, re.error):
            raise ProfileError(f"repo profile {name!r}: bad `ui_path`") from None
    if not isinstance(prof.get("ci_workflow", ""), (str, type(None))):
        raise ProfileError(f"repo profile {name!r}: bad `ci_workflow`")
    circleci_app = prof.get("circleci_checks_app_id")
    if circleci_app is not None and (type(circleci_app) is not int or circleci_app <= 0):
        raise ProfileError(f"repo profile {name!r}: bad `circleci_checks_app_id`")
    feats = prof.get("features", {})
    if not isinstance(feats, dict) or any(not isinstance(v, bool) for v in feats.values()):
        raise ProfileError(f"repo profile {name!r}: bad `features`")
    prof["autonomous"] = prof.get("autonomous", True)
    return prof


def repo_relative(path) -> bool:
    """A path inside the repo: a non-empty relative string with no `..`
    part (and no NUL or backslash)."""
    return (isinstance(path, str) and bool(path) and not path.startswith(("/", "~"))
            and ".." not in path.split("/") and "\0" not in path and "\\" not in path)


# factory-related-tests' DOC_SCRIPT_RE: its doc_snippets_of refuses what
# doc_snippets_ok refuses, so a profile the helper loads never fails the gate
DOC_SCRIPT_RE = re.compile(r"[A-Za-z0-9_.-]+(?:/[A-Za-z0-9_.-]+)*")


def doc_snippets_ok(ds) -> bool:
    """GOO-841: `related_tests.doc_snippets` is {"script": a path in the
    repo of DOC_SCRIPT_RE's characters, "argv": a non-empty list of strings
    that holds it, "paths": a non-empty list of repo path prefixes,
    "timeout": seconds, a finite number more than 0 (optional)}."""
    if not isinstance(ds, dict):
        return False
    script, argv, paths, timeout = ds.get("script"), ds.get("argv"), ds.get("paths"), ds.get("timeout", 600)
    return (isinstance(script, str) and bool(DOC_SCRIPT_RE.fullmatch(script)) and repo_relative(script)
            and isinstance(argv, list) and bool(argv) and all(isinstance(a, str) for a in argv) and script in argv
            and isinstance(paths, list) and bool(paths) and all(repo_relative(p) for p in paths)
            and isinstance(timeout, (int, float)) and not isinstance(timeout, bool)
            and math.isfinite(timeout) and timeout > 0)


def builtin_profile() -> dict:
    """NOUS as the built-in constants describe it."""
    b = _BUILTIN
    return {"name": DEFAULT_REPO, "path": _BUILTIN_PATH,
            "gh_repo": b["GH_REPO"], "gh_owner": b["GH_OWNER"], "base": b["BASE_BRANCH"],
            "commit_email": b["COMMIT_EMAIL"],
            "linear": {"team": b["LINEAR_TEAM"], "project": b["LINEAR_PROJECT"]},
            "ci_workflow": b["CI_WORKFLOW"], "ui_path": b["UI_PATH"].pattern,
            "features": dict(NOUS_FEATURES), "autonomous": True, "sync_host": "mini"}


def profile_names() -> list[str]:
    """Every profile on this Mac, NOUS first."""
    names = [DEFAULT_REPO]
    try:
        names += sorted(p.stem for p in REPOS_DIR.glob("*.json")
                        if p.stem != DEFAULT_REPO and PROFILE_NAME.fullmatch(p.stem))
    except OSError:
        pass
    return names


# Attachment metadata is untrusted input. These shared fields name a
# folder under JOBS, a profile file, a Linear issue or a git ref.
JOB_LINEAR = re.compile(r"[A-Z][A-Z0-9]{0,9}-\d{1,9}")
JOB_REF = re.compile(r"[A-Za-z0-9][A-Za-z0-9._/-]{0,199}")   # never an option, never `..`


SHARED_SHA = re.compile(r"[0-9a-f]{7,64}")
# GOO-1074: the shared fields the helper hands to gh, git and gc, or walks
# as a map or a list, and the shape the factory writes each in. `F set`
# stores a number as an int and other text as a str, so a count may be either.
SHARED_COUNTS = ("round", "max_rounds", "rev")
SHARED_MAPS = ("verify_runs", "verify_shadow")   # round -> one run's record
SHARED_ROWS = ("reopens", "overlaps")            # a list of records


def job_state_ok(doc: dict) -> bool:
    """Whether a shared document names a job and the fields the helper
    reads have the shapes the factory writes. Other versions may add fields."""
    def ref(v) -> bool:
        return isinstance(v, str) and bool(JOB_REF.fullmatch(v)) and ".." not in v

    def count(v) -> bool:
        return (v is None or isinstance(v, int) and not isinstance(v, bool) and v >= 0
                or isinstance(v, str) and v.isascii() and v.isdigit())

    def pr(v) -> bool:
        return v in (None, "") or count(v) and str(v) != "0"

    def timestamp(v) -> bool:
        try:
            return _store_num(v)
        except OverflowError:
            return False  # too large for the float used by init_rival

    def docs(v) -> bool:
        # `F set <job> <field>=null` stores null, so null reads as cleared.
        return v is None or isinstance(v, dict) and all(isinstance(r, dict) for r in v.values())

    def rows(v) -> bool:
        return v is None or isinstance(v, list) and all(isinstance(r, dict) for r in v)

    def runs(v) -> bool:
        return v is None or isinstance(v, dict) and all(isinstance(r, dict) for r in v.values())

    return (isinstance(doc.get("id"), str) and bool(JOB_ID.fullmatch(doc["id"]))
            and (doc.get("repo") in (None, "")
                 or isinstance(doc["repo"], str) and bool(PROFILE_NAME.fullmatch(doc["repo"])))
            and (doc.get("linear") in (None, "")
                 or isinstance(doc["linear"], str) and bool(JOB_LINEAR.fullmatch(doc["linear"])))
            and all(doc.get(k) is None or ref(doc[k]) for k in ("branch", "base"))
            and (doc.get("lease") is None or isinstance(doc["lease"], dict))
            and (doc.get("phase") is None or doc["phase"] in PHASES)
            and pr(doc.get("pr"))
            and (doc.get("pushed_head") in (None, "")
                 or isinstance(doc["pushed_head"], str) and bool(SHARED_SHA.fullmatch(doc["pushed_head"])))
            and (doc.get("base_sha") in (None, "")
                 or isinstance(doc["base_sha"], str) and bool(SHARED_SHA.fullmatch(doc["base_sha"])))
            and (doc.get("registered_at") is None or timestamp(doc["registered_at"]))
            and (doc.get("created") is None or isinstance(doc["created"], str))
            and docs(doc.get("docs"))
            and (doc.get("pr_review") is None or isinstance(doc["pr_review"], str))
            and all(count(doc.get(k)) for k in SHARED_COUNTS)
            and all(runs(doc.get(k)) for k in SHARED_MAPS)
            and all(rows(doc.get(k)) for k in SHARED_ROWS)
            and (doc.get("files") is None or isinstance(doc["files"], dict)))


def job_repo(d: dict) -> str:
    """The profile a job's state names; a job made before profiles is NOUS."""
    return d.get("repo") or DEFAULT_REPO


def feature(name: str) -> bool:
    """A NOUS-only feature: on for NOUS, and for another repo only when its
    profile's `features` turns it on."""
    if CTX.REPO_NAME == DEFAULT_REPO:
        return NOUS_FEATURES.get(name, False)
    try:
        return bool(read_profile(CTX.REPO_NAME).get("features", {}).get(name, False))
    except ProfileError:
        return False


def autonomous_ok(name: str) -> bool:
    """GOO-879: may the autonomous loop pick, start or resume a job of
    profile `name`? The profile's `autonomous` (true when absent). A profile
    that does not load: no, the loop could not drive its jobs anyway."""
    try:
        return read_profile(name)["autonomous"]
    except ProfileError:
        return False


def manual_only(name: str) -> str:
    return f"repo profile {name!r} is manual-only (autonomous: false): the owner drives its jobs"


def repo_folder_missing(name: str) -> str | None:
    """GOO-899: why the autonomous loop skips the jobs of profile `name` on
    this Mac although the profile lets it drive them: its repo folder (the
    profile's `path`, under HOME) is not a folder here. factory-job-session
    opens a job's session there and refuses a job without it, so `active`,
    `slot` and `claimable` skip such a job, as a manual-only one, instead
    of handing it out on every pass. None when the folder is there, or when
    the profile does not load (autonomous_ok already says no)."""
    try:
        path = read_profile(name)["path"]
    except ProfileError:
        return None
    try:
        if (HOME / path[2:]).is_dir():
            return None
    except OSError:
        pass
    return f"repo folder not on this Mac: {path}"


def resume_skip(d: dict) -> str | None:
    """Use the same eligibility check for selection, admission and wake.
    A missing repo or unverifiable local answer keeps this job out of the
    queue. Another session's live lease still occupies the Mac. An explicit
    claim or wake checks the answer again before taking the lease."""
    if lease_state(d) == "other":
        return None
    return repo_folder_missing(job_repo(d)) or saved_answer_problem(d)


def loop_skip(d: dict) -> str | None:
    """GOO-904: why the autonomous loop never hands out job `d` on this
    Mac in parallel mode on, or None: its profile is manual-only (GOO-879,
    whoever holds it) or it cannot resume here (resume_skip). The
    one test `_active_on` and admit's `drive <job> first` share: a queued
    job the loop never hands out holds back no new job, or new work would
    wait on it for good. A job a session drives runs (is_running), so it
    fills its slot whatever this says. Mode off keeps resume_skip alone:
    there a manual-only job still occupies this Mac."""
    name = job_repo(d)
    return manual_only(name) if not autonomous_ok(name) else resume_skip(d)


def manual_project_issues(issues: list[str], *, titles: dict | None = None) -> dict[str, str]:
    """GOO-879: {issue: profile} for the issues that sit in the Linear
    project of a manual-only profile, matched by the project's id
    (`linear.project_id`) or its name (`linear.project`). One Linear read,
    none when no profile is manual-only. Linear failing exits 4: an issue
    is never called free on a guess."""
    manual = []
    for name in profile_names():
        try:
            prof = read_profile(name)
        except ProfileError:
            continue
        if not prof["autonomous"]:
            manual.append((name, prof["linear"]))
    if not manual or not issues:
        return {}
    try:
        projects = STORE.issue_projects(issues)
    except StoreError as e:
        store_fail(e)
    out = {}
    for iss in issues:
        proj = projects.get(iss.upper())
        if titles is not None and proj and proj.get("issue_title"):
            titles[iss] = proj["issue_title"]
        for name, lin in manual if proj else ():
            if proj.get("name") == lin["project"] or (lin.get("project_id") and proj.get("id") == lin["project_id"]):
                out[iss] = name
                break
    return out


def use_repo(name: str) -> None:
    """Point the repo constants at profile `name`. The current repo is left
    alone (tests and callers may have set its constants). NOUS always comes
    back as the built-in values. Dies on a bad profile: a job is never run
    against a repo the factory cannot name."""
    if name == CTX.REPO_NAME:
        return
    vars(CTX).update(profile_values(name))


def profile_values(name: str) -> dict:
    """The REPO_KEYS values of profile `name`: the built-in ones for NOUS.
    Dies on a bad profile."""
    if name == DEFAULT_REPO:
        return dict(_BUILTIN)
    try:
        prof = read_profile(name)
    except ProfileError as e:
        die(f"{e}; refusing", 2)
    path = HOME / prof["path"][2:]
    return dict(
        REPO_NAME=name, REPO=path, GH_REPO=prof["gh_repo"],
        GH_OWNER=(prof.get("gh_owner") or prof["gh_repo"].split("/")[0]).lower(),
        WORKTREES=path / ".claude" / "worktrees",
        BASE=f"origin/{prof['base']}", BASE_BRANCH=prof["base"],
        JOB_URL=f"https://github.com/{prof['gh_repo']}/tree/factory/",
        LINEAR_TEAM=prof["linear"]["team"], LINEAR_PROJECT=prof["linear"]["project"],
        CI_WORKFLOW=prof.get("ci_workflow") or "", COMMIT_EMAIL=prof.get("commit_email") or "",
        UI_PATH=re.compile(prof["ui_path"]) if prof.get("ui_path") else None)


def reset_repo_key(key: str) -> None:
    """GOO-895: `del F.<key>` puts the key back to its value in the active
    profile (CTX.REPO_NAME's; REPO_NAME itself stays). So
    unittest.mock.patch.object(F, "REPO", x), which deletes on exit
    because the name is not in the module's __dict__, ends with the
    profile's value, not the patched one; to get back a value set by hand
    before the patch, use monkeypatch."""
    if key == "REPO_NAME":
        return
    setattr(CTX, key, profile_values(CTX.REPO_NAME)[key])


def in_job_repo(fn):
    """Run fn(d, ...) with the constants of job d's own repo: loops over
    every job (admission, gc, stats) meet jobs of several repos."""
    import functools

    @functools.wraps(fn)
    def wrapper(d, *a, **k):
        with repo_ctx(job_repo(d) if isinstance(d, dict) else CTX.REPO_NAME):
            return fn(d, *a, **k)
    return wrapper


class repo_ctx:
    """`with repo_ctx(name):` runs a block with profile `name`, then puts
    back exactly the constants it found (loops over jobs of many repos)."""

    def __init__(self, name: str) -> None:
        self.name = name

    def __enter__(self) -> None:
        self.saved = {k: getattr(CTX, k) for k in REPO_KEYS}
        use_repo(self.name)

    def __exit__(self, *exc) -> None:
        vars(CTX).update(self.saved)


def job_urls() -> list[tuple[str, str]]:
    """(profile, attachment url prefix) of every profile; the current one
    first, then NOUS. A profile that does not load is skipped with a warning:
    its jobs cannot be driven here anyway."""
    out = [(CTX.REPO_NAME, CTX.JOB_URL)]
    for name in profile_names():
        if name == CTX.REPO_NAME:
            continue
        if name == DEFAULT_REPO:
            out.append((name, _BUILTIN["JOB_URL"]))
            continue
        try:
            out.append((name, f"https://github.com/{read_profile(name)['gh_repo']}/tree/factory/"))
        except ProfileError as e:
            print(f"factory: {e}; its jobs are skipped", file=sys.stderr)
    return out


def job_url_of(doc: dict) -> str:
    """The attachment url prefix of the job's own repo (never the current
    one's by accident: a loop may hold another repo's constants)."""
    name = job_repo(doc)
    for n, url in job_urls():
        if n == name:
            return url
    raise StoreError(f"job {doc.get('id')}: no loadable repo profile {name!r}")


_PENDING_JOB = [None]   # a job dispatch could not place: load() switches to its repo


def repo_of_job(job: str, pending: bool = False) -> str:
    """The profile of a job by id, from this Mac's cache; NOUS when the
    cache does not know the job. With `pending`, the job's first load()
    switches to the repo its Linear document names (no extra Linear call
    here: a command that never reads Linear stays as it was)."""
    loc = read_local(job)
    cached = loc.get("cache") if isinstance(loc.get("cache"), dict) else None
    if cached is not None:
        return job_repo(cached)
    if pending:
        _PENDING_JOB[0] = job
    return DEFAULT_REPO


def repo_of_job_known(job: str) -> str:
    """The job's profile from the cache, else from its Linear document (a
    lookup under every profile's url); NOUS when neither knows it."""
    loc = read_local(job)
    if isinstance(loc.get("cache"), dict):
        return job_repo(loc["cache"])
    try:
        doc = STORE.get(job)
    except StoreError as e:
        store_fail(e)
    return job_repo(doc or {})


def cmd_profile(argv: list[str]) -> None:
    """F profile [<job> | --repo NAME | --list]: print a profile as JSON."""
    if argv == ["--list"]:
        out = []
        for name in profile_names():
            try:
                out.append(read_profile(name))
            except ProfileError as e:
                out.append({"name": name, "error": str(e)})
        print(json.dumps(out, indent=2))
        return
    if len(argv) == 2 and argv[0] == "--repo":
        name = argv[1]
    elif len(argv) == 1 and not argv[0].startswith("-"):
        name = repo_of_job_known(argv[0])
    else:
        die("usage: profile <job> | --repo NAME | --list")
    try:
        prof = read_profile(name)
    except ProfileError as e:
        die(str(e), 2)
    print(json.dumps(prof, indent=2))


def host() -> str:
    """This Mac's short name, e.g. `mini` or `mbp`. FACTORY_HOST overrides."""
    h = os.environ.get("FACTORY_HOST")
    if not h:
        f = HOME / ".config" / "nous-factory" / "host"
        h = f.read_text().strip() if f.exists() else socket.gethostname().split(".")[0]
    return h.lower()


class StoreError(Exception):
    """Linear unreachable, key missing, or an API error. Never holds the key."""


class LinearTransportError(StoreError):
    """No definitive reply. A mutation may already have taken effect."""
    retry_after = 0


def linear_page_info(page: dict) -> dict:
    info = page.get("pageInfo") if isinstance(page, dict) else None
    if not isinstance(info, dict) or not isinstance(info.get("hasNextPage"), bool):
        raise StoreError("Linear sent invalid pagination information")
    return info


def linear_cursor(page: dict, seen: set) -> str | None:
    """Fail the pass rather than loop forever or return a partial inventory."""
    info = linear_page_info(page)
    if not info["hasNextPage"]:
        return None
    cursor = info.get("endCursor")
    if not isinstance(cursor, str) or not cursor.strip() or cursor in seen:
        raise StoreError("Linear sent an empty or repeated page cursor")
    seen.add(cursor)
    return cursor


def comment_uuid(key: str) -> str:
    """GOO-889: a UUID v4-shaped id derived from a record key (hex), the
    same on every Mac and every rerun."""
    import hashlib
    h = bytearray(hashlib.sha256(("factory-comment:" + key).encode()).digest()[:16])
    h[6] = (h[6] & 0x0F) | 0x40
    h[8] = (h[8] & 0x3F) | 0x80
    x = h.hex()
    return f"{x[:8]}-{x[8:12]}-{x[12:16]}-{x[16:20]}-{x[20:]}"


# GOO-898: Linear refused CommentCreateInput's `id` field by name (a Linear
# that takes no caller's id), read after LINEAR_ECHO cut out the input Linear
# repeats before the reason (`got invalid value {...};`): it holds the answer.
ID_FIELD_REFUSED = re.compile(r'[Ff]ield \\?"id\\?" is not defined by type \\?"CommentCreateInput\\?"'
                              r'|[Uu]nknown (?:field|argument)\W{0,4}id\b[^;]{0,40}?\bCommentCreateInput\b')
LINEAR_ECHO = re.compile(r"got invalid value .*;", re.S)


def linear_messages(text: str) -> list[str]:
    """GOO-898: each error message of a Linear error body, whole; the body
    itself when it holds none."""
    try:
        msgs = [str(x.get("message")) for x in json.loads(text).get("errors") or []]
    except (ValueError, AttributeError, TypeError):
        msgs = []
    return msgs or [text]


COMMENT_FIELDS = "id parentId body createdAt editedAt user{id} botActor{id} onBehalfOf{id} externalUser{id}"


class LinearStore:
    def __init__(self) -> None:
        self._key: str | None = None
        self._ids: dict[str, str] = {}  # job id -> attachment id
        self._issue_ids: dict[str, str] = {}  # pin the issue through attachment creation
        self._viewer: str | None = None  # the key's own Linear user id (viewer_id)

    def key(self) -> str:
        if self._key is None:
            if not KEY_FILE.exists():
                raise StoreError(f"Linear key file missing ({KEY_FILE.name}); see LINEAR-STATE-DESIGN.md")
            if KEY_FILE.stat().st_mode & 0o077:
                raise StoreError(f"Linear key file {KEY_FILE.name} must be mode 0600")
            self._key = KEY_FILE.read_text().strip()
            if not self._key:
                raise StoreError("Linear key file is empty")
        return self._key

    def gql(self, query: str, variables: dict | None = None) -> dict:
        if query.lstrip().startswith("mutation"):
            ro_refuse("Linear mutation " + query.lstrip()[:60])
        import urllib.request
        req = urllib.request.Request(
            LINEAR_API, data=json.dumps({"query": query, "variables": variables or {}}).encode(),
            headers={"Content-Type": "application/json", "Authorization": self.key()})
        # Both operations use POST. Only explicit queries get a second
        # attempt, and it must fit within the original socket timeout budget.
        deadline = time.monotonic() + 20
        try:
            return self._request(req, 20)
        except LinearTransportError as e:
            if not re.match(r"\s*query\b", query):
                raise
            import random
            delay = e.retry_after + random.uniform(0.1, 0.5)
            if time.monotonic() + delay >= deadline:
                raise
            time.sleep(delay)
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise
        return self._request(req, remaining)

    @staticmethod
    def _request(req, timeout: float) -> dict:
        import http.client
        import urllib.error
        import urllib.request
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                out = json.loads(r.read())
        except urllib.error.HTTPError as e:
            # GOO-898: the message is cut for display; `messages` keeps each
            # whole (Linear repeats the input before the reason it refused it).
            try:
                with e:
                    raw = e.read()
            except (OSError, http.client.HTTPException):
                raw = b""
            # Long or unparseable server delays belong to a later pass.
            # Do not hold a job lock waiting out a rate limit.
            after = (e.headers or {}).get("Retry-After")
            transient = e.code in (502, 503, 504) or (e.code == 429 and after is not None)
            if after is not None and not re.fullmatch(r"[0-2]", after.strip()):
                transient = False
            error = LinearTransportError if transient else StoreError
            err = error(f"Linear HTTP {e.code}: {raw[:300].decode(errors='replace')}")
            if transient and after is not None:
                err.retry_after = int(after)
            err.messages = linear_messages(raw.decode(errors="replace"))
            raise err from None
        except (OSError, http.client.IncompleteRead) as e:
            reason = getattr(e, "reason", e)
            retry = isinstance(reason, (TimeoutError, ConnectionError, http.client.IncompleteRead)) or (
                isinstance(reason, socket.gaierror) and reason.errno == socket.EAI_AGAIN)
            error = LinearTransportError if retry else StoreError
            raise error(f"Linear unreachable: {reason}") from None
        except (ValueError, http.client.HTTPException) as e:
            # A gateway page or a cut body is Linear failing, not a helper bug.
            raise StoreError(f"Linear sent a bad response: {type(e).__name__}") from None
        if not isinstance(out, dict) or not isinstance(out.get("data"), dict) and not out.get("errors"):
            raise StoreError("Linear sent a response without data")
        if out.get("errors"):
            if not isinstance(out["errors"], list) or not all(isinstance(x, dict) for x in out["errors"]):
                raise StoreError("Linear sent malformed errors")
            msgs = [str(x.get("message")) for x in out["errors"]]
            err = StoreError("Linear: " + "; ".join(msgs)[:300])
            err.messages = msgs
            raise err
        return out["data"]

    @staticmethod
    def _doc(node: dict, url: str) -> dict | None:
        """The job document of an attachment, or None when its metadata is
        not job state. Anyone who can edit the issue can write an attachment
        under a job url, so the document must name the job its url names
        (`url` + id) and carry well-formed fields the helper builds paths
        and git arguments from. LOCAL_FIELDS (a worktree path, a folder, a
        port) are this Mac's own and never read from Linear: save strips them
        on write, so a shared copy can only be forged."""
        meta = node.get("metadata")
        if not isinstance(meta, dict) or meta.get("schema") != SCHEMA:
            return None
        if node.get("url") != url + str(meta.get("id")) or not job_state_ok(meta):
            return None
        return {k: v for k, v in meta.items() if k not in LOCAL_FIELDS}

    @staticmethod
    def _attachments(page: dict) -> list:
        if not isinstance(page, dict) or not isinstance(page.get("nodes"), list):
            raise StoreError("Linear sent an invalid job list")
        for node in page["nodes"]:
            if not isinstance(node, dict) or not isinstance(node.get("id"), str) or not node["id"].strip():
                raise StoreError("Linear sent an invalid job attachment")
        return page["nodes"]

    def get(self, job: str, linear: str | None = None) -> dict | None:
        """The job's document, looked up under the current repo's url first,
        then every other profile's (repo profiles, phase 2). A document must
        name the repo whose url it sits under (none: NOUS), else it is no
        job of that repo. `linear`: only a document of that issue (two inits
        on two Macs that picked one id each wrote one on their own issue)."""
        for name, url in job_urls():
            data = self.gql("query($u:String!){attachmentsForURL(url:$u){nodes{id url metadata}}}",
                            {"u": url + job})
            for n in self._attachments(data.get("attachmentsForURL")):
                doc = self._doc(n, url)
                if doc and doc["id"] == job and job_repo(doc) == name and linear in (None, doc.get("linear")):
                    self._ids[job] = n["id"]
                    return doc
        return None

    def list(self) -> list[dict]:
        """Read up to four profiles per request, each with its own cursor.
        Keep profile order and publish attachment ids only after a complete scan."""
        profiles = job_urls()
        rows = [[] for _ in profiles]
        for start in range(0, len(profiles), 4):
            active = {i: None for i in range(start, min(start + 4, len(profiles)))}
            seen = {i: set() for i in active}
            while active:
                args = ",".join(f"$p{i}:String!,$a{i}:String" for i in active)
                fields = " ".join(
                    f"r{i}:attachments(first:100,after:$a{i},filter:{{url:{{startsWith:$p{i}}}}})"
                    "{nodes{id url metadata}pageInfo{hasNextPage endCursor}}" for i in active)
                variables = {f"p{i}": profiles[i][1] for i in active}
                variables.update({f"a{i}": cursor for i, cursor in active.items()})
                data = self.gql(f"query({args}){{{fields}}}", variables)
                more = {}
                for i in active:
                    name, url = profiles[i]
                    page = data.get(f"r{i}")
                    cursor = linear_cursor(page, seen[i])
                    nodes = self._attachments(page)
                    for node in nodes:
                        if not isinstance(node.get("url"), str) or "metadata" not in node:
                            raise StoreError("incomplete Linear job attachment")
                        doc = self._doc(node, url)
                        if doc and job_repo(doc) == name:
                            rows[i].append((doc, node["id"]))
                    if cursor is not None:
                        if not nodes:
                            raise StoreError("Linear sent an empty job page with a next cursor")
                        more[i] = cursor
                active = more
        out = []
        for group in rows:
            for doc, aid in group:
                self._ids[doc["id"]] = aid
                out.append(doc)
        return out

    def issue_id(self, linear: str) -> str:
        if linear not in self._issue_ids:
            issue = self.gql("query($i:String!){issue(id:$i){id}}", {"i": linear}).get("issue")
            if not issue or not issue.get("id"):
                raise StoreError(f"Linear issue {linear} not found")
            self._issue_ids[linear] = issue["id"]
        return self._issue_ids[linear]

    def write(self, doc: dict) -> None:
        title, sub = f"Factory job {doc['id']}", summary(doc)
        aid = self._ids.get(doc["id"])
        if aid:
            res = self.gql("mutation($i:String!,$in:AttachmentUpdateInput!){attachmentUpdate(id:$i,input:$in){success}}",
                           {"i": aid, "in": {"title": title, "subtitle": sub, "metadata": doc}})
            receipt = res.get("attachmentUpdate")
            if not isinstance(receipt, dict) or receipt.get("success") is not True:
                raise StoreError("Linear did not confirm attachmentUpdate")
            return
        if not doc.get("linear"):
            raise StoreError(f"job {doc['id']} has no Linear issue")
        issue_id = self.issue_id(doc["linear"])
        res = self.gql("mutation($in:AttachmentCreateInput!){attachmentCreate(input:$in)"
                       "{success attachment{id}}}",
                       {"in": {"issueId": issue_id, "url": job_url_of(doc) + doc["id"], "title": title,
                               "subtitle": sub, "metadata": doc}})
        receipt = res.get("attachmentCreate")
        if not isinstance(receipt, dict) or receipt.get("success") is not True:
            raise StoreError("Linear did not confirm attachmentCreate")
        attachment = receipt.get("attachment")
        aid = attachment.get("id") if isinstance(attachment, dict) else None
        if not isinstance(aid, str) or not aid.strip():
            raise StoreError("Linear attachmentCreate returned no attachment id")
        self._ids[doc["id"]] = aid

    def create_issue(self, title: str, body: str) -> str:
        """A new issue in the current repo profile's Linear team and project
        (NOUS: Goodwiinz/NOUS), in In Progress. Returns e.g. GOO-n."""
        t = self.gql("query($k:String!){teams(filter:{key:{eq:$k}}){nodes{id "
                     "states{nodes{id name}} projects(filter:{name:{eq:\"" + CTX.LINEAR_PROJECT +
                     "\"}}){nodes{id}}}}}", {"k": CTX.LINEAR_TEAM})["teams"]["nodes"]
        if not t:
            raise StoreError(f"Linear team {CTX.LINEAR_TEAM} not found")
        team = t[0]
        state = next((s["id"] for s in team["states"]["nodes"] if s["name"] == "In Progress"), None)
        inp = {"teamId": team["id"], "title": title[:80], "description": body}
        if state:
            inp["stateId"] = state
        if team["projects"]["nodes"]:
            inp["projectId"] = team["projects"]["nodes"][0]["id"]
        res = self.gql("mutation($in:IssueCreateInput!){issueCreate(input:$in){issue{identifier}}}",
                       {"in": inp})
        return res["issueCreate"]["issue"]["identifier"]

    def put_doc(self, linear: str, doc_id: str | None, title: str, content: str) -> dict:
        """Create or update one Linear document on the job's issue."""
        if doc_id:
            r = self.gql("mutation($i:String!,$in:DocumentUpdateInput!){documentUpdate(id:$i,input:$in)"
                         "{document{id url}}}", {"i": doc_id, "in": {"title": title, "content": content}})
            return r["documentUpdate"]["document"]
        iss = self.gql("query($i:String!){issue(id:$i){id}}", {"i": linear})["issue"]
        r = self.gql("mutation($in:DocumentCreateInput!){documentCreate(input:$in){document{id url}}}",
                     {"in": {"title": title, "content": content, "issueId": iss["id"]}})
        return r["documentCreate"]["document"]

    @staticmethod
    def comment_rows(page: dict) -> list[dict]:
        if (not isinstance(page, dict) or not isinstance(page.get("nodes"), list)
                or not all(isinstance(n, dict) and (n.get("user") is None or isinstance(n["user"], dict))
                           and (n.get("body") is None or isinstance(n["body"], str))
                           and (n.get("createdAt") is None or isinstance(n["createdAt"], str))
                           for n in page["nodes"])):
            raise StoreError("Linear sent an invalid comment list")
        return [{"id": n.get("id"), "parentId": n.get("parentId"), "editedAt": n.get("editedAt"),
                 "body": n.get("body") or "", "createdAt": n.get("createdAt"),
                 "user": (n.get("user") or {}).get("id"),
                 "bot": any(n.get(k) is not None for k in ("botActor", "onBehalfOf", "externalUser"))}
                for n in page["nodes"]]

    def _remember_viewer(self, data: dict) -> None:
        viewer = data.get("viewer")
        if viewer is not None:
            if not isinstance(viewer, dict) or not isinstance(viewer.get("id"), str) or not viewer["id"]:
                raise StoreError("Linear sent an invalid viewer")
            self._viewer = viewer["id"]

    def comment_window(self, issues: list[str]) -> dict[str, list]:
        """One read for a normal picker window. Fall back to the paginated
        reader for long threads. Missing issues stay unchecked."""
        out = {}
        for start in range(0, len(issues), 15):
            ids = {f"i{k}": v for k, v in enumerate(issues[start:start + 15])}
            args = ",".join(f"${k}:String!" for k in ids)
            fields = " ".join(f"{k}:issue(id:${k})" +
                              "{comments(first:20){nodes{" + COMMENT_FIELDS +
                              "}pageInfo{hasNextPage}}}" for k in ids)
            data = self.gql(f"query({args}){{viewer{{id}} {fields}}}", ids)
            self._remember_viewer(data)
            for k, issue in ids.items():
                entry = data.get(k)
                if entry is None:
                    continue
                page = entry.get("comments") if isinstance(entry, dict) else None
                out[issue] = (self.comments(issue) if linear_page_info(page)["hasNextPage"]
                              else self.comment_rows(page))
        return out

    def comments(self, linear: str) -> list[dict]:
        """Every comment on the issue, including replies, oldest
        first. `user`: the author's user id (None for an integration's);
        `bot`: an integration or bot wrote it (GOO-868: answers count only
        the key's own user, never a bot)."""
        out, after, seen = [], None, set()
        while True:
            viewer = "viewer{id} " if self._viewer is None else ""
            data = self.gql("query($i:String!,$a:String){" + viewer +
                            "issue(id:$i){url comments(first:100,after:$a)"
                            "{nodes{" + COMMENT_FIELDS + "}pageInfo{hasNextPage endCursor}}}}",
                            {"i": linear, "a": after})
            self._remember_viewer(data)
            issue = data.get("issue")
            page = issue.get("comments") if isinstance(issue, dict) else None
            if page is None:
                raise StoreError(f"Linear issue {linear} not found")
            out.extend(dict(row, issue_url=issue.get("url")) for row in self.comment_rows(page))
            after = linear_cursor(page, seen)
            if after is None:
                return sorted(out, key=lambda c: c["createdAt"] or "")

    def issue_labels(self, linear: str) -> list[str]:
        """The names of the issue's labels (one query; the first 50)."""
        data = self.gql("query($i:String!){issue(id:$i){labels(first:50){nodes{name}}}}",
                        {"i": linear})
        iss = data.get("issue")
        if not iss:
            raise StoreError(f"Linear issue {linear} not found")
        return [n.get("name") or "" for n in (iss.get("labels") or {}).get("nodes") or []]

    def backlog(self, team: str):
        """Read metadata only. Never rank a partial page or loop on a stuck cursor."""
        query = """query($team:String!,$after:String){
          issues(first:50,after:$after,filter:{team:{key:{eq:$team}},state:{name:{in:["Backlog","Todo"]}}}){
            nodes{identifier title priority createdAt team{key} state{name} project{id name}
                  labels(first:20){nodes{name} pageInfo{hasNextPage}} children(first:1){nodes{id}}}
            pageInfo{hasNextPage endCursor}
          }
        }"""
        after, cursors = None, set()
        for _ in range(100):
            page = self.gql(query, {"team": team, "after": after}).get("issues")
            if not isinstance(page, dict) or not isinstance(page.get("nodes"), list):
                raise StoreError("incomplete Linear backlog page")
            yield from page["nodes"]
            info = page.get("pageInfo")
            if not isinstance(info, dict) or type(info.get("hasNextPage")) is not bool:
                raise StoreError("missing Linear backlog pagination")
            if not info["hasNextPage"]:
                return
            after = info.get("endCursor")
            if not isinstance(after, str) or not after or after in cursors or not page["nodes"]:
                raise StoreError("Linear backlog cursor did not advance")
            cursors.add(after)
        raise StoreError("Linear backlog exceeds 100 pages")

    def dependency_window(self, issues: list[str]) -> dict[str, dict]:
        """Fresh A6 snapshot. An incoming 'blocks' edge points FROM the blocker
        (issue) TO this candidate (relatedIssue). Never infer from outgoing links."""
        fields = """{identifier title description priority createdAt team{key} state{name}
            project{id name} assignee{id}
            labels(first:20){nodes{name} pageInfo{hasNextPage}}
            children(first:1){nodes{id} pageInfo{hasNextPage}}
            inverseRelations(first:25,includeArchived:true){
              nodes{type issue{identifier state{name}} relatedIssue{identifier}}
              pageInfo{hasNextPage}}}"""
        out = {}
        for start in range(0, len(issues), PR_WINDOW):
            ids = {f"i{k}": v for k, v in enumerate(issues[start:start + PR_WINDOW])}
            args = ",".join(f"${k}:String!" for k in ids)
            query = " ".join(f"{k}:issue(id:${k})" + fields for k in ids)
            data = self.gql(f"query({args}){{viewer{{id}} {query}}}", ids)
            viewer = data["viewer"]["id"]
            if not isinstance(viewer, str) or not viewer.strip():
                raise StoreError("missing Linear viewer")
            for alias, key in ids.items():
                row = data.get(alias)
                if (not isinstance(row, dict) or row.get("identifier") != key
                        or row["team"]["key"] != key.split("-")[0]):
                    raise StoreError(f"missing or mismatched issue for {key}")
                for field in ("labels", "children", "inverseRelations"):
                    page = row[field]
                    more = linear_page_info(page)["hasNextPage"]
                    # One child already conclusively excludes a parent.
                    if not isinstance(page["nodes"], list) or (more and not (field == "children" and page["nodes"])):
                        raise StoreError(f"incomplete {field} for {key}")
                blocked_by = {}
                for edge in row["inverseRelations"]["nodes"]:
                    if edge["relatedIssue"]["identifier"] != key:
                        raise StoreError(f"wrong relation target for {key}")
                    if edge["type"] in ("related", "duplicate", "similar"):
                        continue
                    source = edge["issue"]
                    other, state = source["identifier"], source["state"]["name"]
                    if (edge["type"] != "blocks" or not isinstance(other, str) or not other.strip()
                            or not isinstance(state, str) or not state.strip() or other in blocked_by):
                        raise StoreError(f"invalid blocker for {key}")
                    blocked_by[other] = state
                assignee = row["assignee"]
                if assignee is not None:
                    if not isinstance(assignee["id"], str) or not assignee["id"].strip():
                        raise StoreError(f"missing assignee id for {key}")
                    assignee = "viewer" if assignee["id"] == viewer else "other"
                out[key] = dict(row, blockedBy=blocked_by, assignee=assignee)
        return out

    def issue_projects(self, linears: list[str]) -> dict[str, dict]:
        """Project id, name and issue title for the issues that are in
        a project; one query per 50 issues (GOO-879). An id Linear does not
        know matches nothing and is left out."""
        out: dict[str, dict] = {}
        for k in range(0, len(linears), 50):
            data = self.gql("query($i:[ID!]){issues(first:50,filter:{id:{in:$i}})"
                            "{nodes{identifier title project{id name}}}}", {"i": linears[k:k + 50]})
            for n in (data.get("issues") or {}).get("nodes") or []:
                p = n.get("project")
                if p and n.get("identifier"):
                    out[n["identifier"].upper()] = {"id": p.get("id"), "name": p.get("name"),
                                                    "issue_title": n.get("title")}
        return out

    def post_comment(self, linear: str, body: str, cid: str | None = None,
                     marker: str | None = None, *, factory: bool = False,
                     parent_id: str | None = None) -> str:
        """A comment on the issue (owner answers from chat, cmd_answers).
        Returns the comment id. GOO-889: with `cid` (a UUID v4 the caller
        derives from what it posts) Linear creates the comment under that
        id, so a rerun that does not yet see the first post (Linear's read
        lag) cannot post it twice: the second create fails, and a comment
        found under `cid` is the first post. A Linear that does not take a
        caller's id (the field refused by name) gets the plain create.
        GOO-898: the comment found under `cid` counts as the first post only
        when it is on this issue, by the key's own user, still an `Owner:`
        answer, and carries `marker` (chat_marked; with no marker: the same
        body). Any other comment there
        fails the post (StoreError), so nothing is recorded as posted.
        Factory questions and confirmations require a stable ID, the exact
        thread and their own text, including on recovery after a lost write."""
        issue_id = self.issue_id(linear)
        q = "mutation($in:CommentCreateInput!){commentCreate(input:$in){success comment{id}}}"
        inp = {"issueId": issue_id, "body": body}
        if parent_id:
            inp["parentId"] = parent_id
        try:
            r = self.gql(q, {"in": {**inp, "id": cid} if cid else inp})
        except StoreError as e:
            if not cid:
                raise
            # GOO-898: matched on each whole message, not the display cut,
            # with the input Linear repeats (the answer) cut out.
            if not factory and any(ID_FIELD_REFUSED.search(LINEAR_ECHO.sub("", m))
                                   for m in getattr(e, "messages", None) or [str(e)]):
                r = self.gql(q, {"in": inp})
            else:
                try:
                    got = self.gql("query($c:String!){comment(id:$c){issue{id} " + COMMENT_FIELDS +
                                   "}}", {"c": cid}).get("comment")
                except StoreError:
                    got = None
                if not got or got.get("id") != cid:
                    raise
                text = got.get("body") or ""
                row = self.comment_rows({"nodes": [got]})[0]
                same = (got.get("issue") or {}).get("id") == issue_id and owner_linear(row, self.viewer_id())
                if factory:
                    if (not same or row["parentId"] != parent_id or row["editedAt"]
                            or not same_factory_text(text, body)):
                        raise StoreError(f"Linear could not confirm the Factory comment on {linear}") from None
                    return cid
                if (not same or not owner_prefixed(text)
                        or not (chat_marked(text, marker) if marker else text.strip() == body.strip())):
                    want = f"the marker `{marker}`" if marker else "the same body"
                    raise StoreError(
                        f"Linear refused the comment on {linear}: its id {cid} is taken by a comment "
                        f"that is not this post (another issue, another author, no `Owner:` answer, "
                        f"or without {want}); "
                        "the answer is not recorded as posted: check that comment on Linear") from None
                return cid
        res = r.get("commentCreate") or {}
        if not res.get("success"):
            raise StoreError(f"Linear did not create the comment on {linear}")
        written = (res.get("comment") or {}).get("id") or ""
        if factory and (not written or written != cid):
            raise StoreError(f"Linear did not confirm the Factory comment ID on {linear}")
        return written


    def remove_label(self, linear: str, name: str) -> bool:
        """Remove the label `name` from the issue; False when it had none."""
        data = self.gql("query($i:String!){issue(id:$i){id labels(first:50){nodes{id name}}}}",
                        {"i": linear})
        iss = data.get("issue")
        if not iss:
            raise StoreError(f"Linear issue {linear} not found")
        self._issue_ids[linear] = iss["id"]  # reuse for the in-thread confirmation
        ids = [n["id"] for n in (iss.get("labels") or {}).get("nodes") or []
               if n.get("name") == name and n.get("id")]
        for lid in ids:
            r = self.gql("mutation($i:String!,$l:String!){issueRemoveLabel(id:$i,labelId:$l)"
                         "{success}}", {"i": iss["id"], "l": lid})
            if not (r.get("issueRemoveLabel") or {}).get("success"):
                raise StoreError(f"Linear did not remove the label {name} from {linear}")
        return bool(ids)

    def add_label(self, linear: str, name: str) -> bool:
        """Put the label `name` (the issue's team's, else the workspace's) on
        the issue; False when it carries it already. Confirmed only when the
        result lists the label on the issue (GOO-869: F escalate)."""
        data = self.gql("query($i:String!){issue(id:$i){id team{id} labels(first:50){nodes{name}}}}",
                        {"i": linear})
        iss = data.get("issue")
        if not iss:
            raise StoreError(f"Linear issue {linear} not found")
        self._issue_ids[linear] = iss["id"]  # reuse for the question
        if any(n.get("name") == name for n in (iss.get("labels") or {}).get("nodes") or []):
            return False
        team = (iss.get("team") or {}).get("id")
        found = (self.gql("query($n:String!){issueLabels(first:50,filter:{name:{eq:$n}})"
                          "{nodes{id team{id}}}}", {"n": name}).get("issueLabels") or {}).get("nodes") or []
        lid = (next((n["id"] for n in found if (n.get("team") or {}).get("id") == team), None)
               or next((n["id"] for n in found if not n.get("team")), None))
        if not lid:
            raise StoreError(f"Linear has no label {name} for the team of {linear}")
        r = self.gql("mutation($i:String!,$l:String!){issueAddLabel(id:$i,labelId:$l)"
                     "{success issue{labels(first:50){nodes{name}}}}}", {"i": iss["id"], "l": lid})
        res = r.get("issueAddLabel") or {}
        names = [n.get("name") for n in ((res.get("issue") or {}).get("labels") or {}).get("nodes") or []]
        if not res.get("success") or name not in names:
            raise StoreError(f"Linear did not confirm the label {name} on {linear}")
        return True

    def set_state(self, linear: str, name: str) -> None:
        """Move the issue to its team's workflow state `name` (Todo, ...).
        Confirmed only when the result names that state (GOO-869)."""
        data = self.gql("query($i:String!){issue(id:$i){id state{name} team{states{nodes{id name}}}}}",
                        {"i": linear})
        iss = data.get("issue")
        if not iss:
            raise StoreError(f"Linear issue {linear} not found")
        if (iss.get("state") or {}).get("name") == name:
            return
        sid = next((s["id"] for s in ((iss.get("team") or {}).get("states") or {}).get("nodes") or []
                    if s.get("name") == name), None)
        if not sid:
            raise StoreError(f"Linear has no state {name} for the team of {linear}")
        r = self.gql("mutation($i:String!,$s:String!){issueUpdate(id:$i,input:{stateId:$s})"
                     "{success issue{state{name}}}}", {"i": iss["id"], "s": sid})
        res = r.get("issueUpdate") or {}
        if not res.get("success") or ((res.get("issue") or {}).get("state") or {}).get("name") != name:
            raise StoreError(f"Linear did not confirm {linear} in {name}")

    def ping(self) -> str:
        return self.gql("query{viewer{id}}")["viewer"]["id"] and "ok"

    def viewer_id(self) -> str:
        """The Linear user id of the factory's API key (the owner's), read
        once per process."""
        if self._viewer is None:
            vid = (self.gql("query{viewer{id}}").get("viewer") or {}).get("id")
            if not isinstance(vid, str) or not vid:
                raise StoreError("Linear did not name the API key's user")
            self._viewer = vid
        return self._viewer


STORE = LinearStore()


def summary(doc: dict) -> str:
    """One line for the attachment subtitle in Linear."""
    parts = [doc.get("phase") or "?", f"round {doc.get('round')}"]
    if doc.get("pr"):
        parts.append(f"PR #{doc['pr']}")
    pr = doc.get("pr_review")
    if pr:
        parts.append("review " + ("waived" if pr.startswith("waived") else pr[:8]))
    ver = ((doc.get("verify_runs") or {}).get(str(doc.get("round"))) or {})
    if isinstance(ver, dict) and ver.get("verdict"):
        parts.append(f"verify {ver['verdict']}")
    if doc.get("hold"):
        parts.append("hold")
    lease = doc.get("lease") or {}
    if lease.get("host"):
        parts.append(f"leased on {lease['host']}")
    return " · ".join(parts)


def local_path(job: str) -> Path:
    """The job's local job.json path under JOBS/<job>/."""
    return JOBS / job / "job.json"


def read_local(job: str) -> dict:
    """The job's job.json as a dict, or {} when missing or malformed."""
    try:
        fd = _local_job_fd(job)
    except (FileNotFoundError, NotADirectoryError, ValueError, RuntimeError):
        # No folder yet, a link or a file in its place, not a job id, or a
        # jobs folder that is a link loop (RuntimeError from resolve).
        return {}
    except OSError as e:
        if e.errno not in (errno.ELOOP, errno.EINVAL, errno.ENAMETOOLONG):
            raise
        return {}
    try:
        return _read_local_at(fd)
    finally:
        os.close(fd)


def _local_job_fd(job: str, create: bool = False) -> int:
    """An fd of the job's folder under JOBS, opened without following a link
    at the folder. JOBS itself is the owner's own setup and may be a link, so
    it is resolved first."""
    if not isinstance(job, str) or Path(job).name != job or job in ("", ".", ".."):
        raise ValueError(f"bad job id {job!r}")
    return _dir_chain(JOBS.resolve(), [job], create=create)


def _read_local_at(fd: int) -> dict:
    """job.json in the open job folder as a dict, read without following a
    link; {} when it is missing, a link, not a plain file or not a JSON
    object."""
    try:
        f = os.open("job.json", os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
    except FileNotFoundError:
        return {}
    except OSError as e:
        if e.errno != errno.ELOOP:  # ELOOP: a link where job.json should be
            raise
        return {}
    try:
        if not stat.S_ISREG(os.fstat(f).st_mode):
            return {}
        with os.fdopen(os.dup(f)) as fh:
            loc = json.load(fh)
    except ValueError:
        return {}  # not JSON, or not text; a read error is raised, as before
    finally:
        os.close(f)
    return loc if isinstance(loc, dict) else {}


def merge(shared: dict, local: dict) -> dict:
    """The shared document with LOCAL_FIELDS overlaid from job.json and
    `folder` set to the job's local folder path."""
    d = dict(shared)
    for k in LOCAL_FIELDS:
        if k in local:
            d[k] = local[k]
    d["folder"] = str(JOBS / shared["id"])
    return d


def write_local(d: dict) -> None:
    if READ_ONLY:
        return  # a cache refresh: skipped under --read-only
    job = d["id"]
    JOBS.mkdir(parents=True, exist_ok=True)
    fd = _local_job_fd(job, create=True)
    try:
        cur = _read_local_at(fd)
        loc = {k: d[k] for k in LOCAL_FIELDS if k in d and k != "folder"}
        shared = {k: v for k, v in d.items() if k not in LOCAL_FIELDS}
        out = {**{k: v for k, v in cur.items() if k in LOCAL_FIELDS}, **loc,
               "id": job, "cache": shared, "cache_at": now()}
        # The temp name holds the process id: two helper calls for one job at
        # once must not share it (PARALLEL-SPEC.md 5.5, every mode).
        tmp = f"job.json.{os.getpid()}.tmp"
        # A helper that died mid-write may have left this name behind, and a
        # link may have been planted at it: remove whatever is there (never
        # following it), then create the file anew. The mode is the one
        # write_text gave it, less the umask.
        try:
            os.unlink(tmp, dir_fd=fd)
        except FileNotFoundError:
            pass
        f = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o666, dir_fd=fd)
        try:
            with os.fdopen(f, "w") as fh:
                fh.write(json.dumps(out, indent=2) + "\n")
            os.replace(tmp, "job.json", src_dir_fd=fd, dst_dir_fd=fd)
        except BaseException:
            try:
                os.unlink(tmp, dir_fd=fd)
            except FileNotFoundError:
                pass
            raise
    finally:
        os.close(fd)


def store_fail(e: StoreError) -> None:
    # Exit 4, never 2: callers read exit 2 as a stale review or a gate refusal.
    die(f"{e}; refusing (Linear is the job state)", 4)


def load(job: str) -> dict:
    """Fetch the job's shared document from Linear, overlay local fields,
    write the local cache, and return the merged dict. Dies (exit 4) when
    Linear is unreachable, or if the job is unknown."""
    try:
        shared = STORE.get(job)
    except StoreError as e:
        store_fail(e)
    if shared is None:
        die(f"no job {job!r} in Linear (run `migrate` for jobs made before the Linear store)")
    if _PENDING_JOB[0] == job:
        _PENDING_JOB[0] = None
        use_repo(job_repo(shared))   # the job dispatch named, unknown to this Mac's cache
    d = merge(shared, read_local(job))
    write_local(d)
    return d


JOB_WRITER_LOCKS: dict[Path, _FileLock] = {}


def draft_recovery_enabled(d: dict) -> bool:
    """Whether draft recovery (save_shared fencing under job_writer_lock) is
    active for this job: set by draft_intent, lease_generation, or the
    profile's draft_recovery feature flag."""
    return bool(d.get("draft_intent") or d.get("lease_generation") or feature("draft_recovery"))


def job_writer_lock(job: str) -> _FileLock:
    """The exclusive write lock for job `job`, created on first use and
    cached for the process lifetime (draft recovery, save_shared fence)."""
    name = hashlib.sha256(job.encode()).hexdigest()
    path = FACTORY / "writer-locks" / name
    return JOB_WRITER_LOCKS.setdefault(path, _FileLock(path, always=True))


def save(data: dict, *, pr_review: tuple[str, str] | None = None) -> None:
    """Write the job's shared document to Linear, then update the local
    cache. With `pr_review` = (head, text) the review is published first.
    Wraps save_shared under job_writer_lock when draft recovery is on.
    Exit 5 when Linear changed since the last read (run the command again)."""
    ro_refuse(f"Linear job state of {data.get('id')} (save)")
    if draft_recovery_enabled(data):
        with job_writer_lock(data["id"]):
            save_shared(data, pr_review, fence=True)
    else:
        save_shared(data, pr_review, fence=False)
    _STORE_PENDING.pop(data["id"], None)   # GOO-883: the take reached Linear
    if data["id"] in _STORE_HELD and not data.get("lease") and lease_store_on():
        store_release(data)   # GOO-883: a park ends this session's store lease too


def writer_identity(d: dict) -> tuple:
    """The (home, session, host, since) identity of a job's current writer,
    used by save_shared's fence to detect a writer change since the last read."""
    lease = d.get("lease") or {}
    return d.get("home"), lease.get("session"), lease.get("host"), lease.get("since")


# ------------------------------------------------------ phase history --
# Every change of a job's phase is recorded in its shared document under
# `phase_history`: one row {"at", "from", "to"} per change, oldest first.
# `at` is the `updated_at` of the save that made the change (epoch
# seconds), `from` the phase Linear held before it (null on a job's first
# write) and `to` the phase it stored.
# The rows Linear holds are the record. A save that keeps the phase writes
# them back as they are, and one that changes it adds a row to them. The
# caller's own copy is never written and `F set` refuses the key
# (HELPER_KEYS), so no command drops or rewrites a recorded change.
# A helper older than this one keeps the rows on a save but adds none.
# Its change leaves a join where a row's `from` is not the `to` of the row
# before; readers skip such a join (F flow counts it under `gaps`).
# The rows are evidence: no gate reads them. A malformed value must never
# hide a job, so job_state_ok does not check the key and every reader
# checks the shapes itself. The newest PHASE_HISTORY_MAX rows are kept:
# they count toward the 14 KB guard on the document (par_fit), at about
# 55 bytes a row.
PHASE_HISTORY_MAX = 32


def record_phase(doc: dict, cur: dict | None) -> None:
    """Give `doc`, about to be written over `cur` (None: the job's first
    write), the phase history Linear holds, with one more row when the
    write changes the phase. `doc` already carries its `updated_at`."""
    kept = (cur or {}).get("phase_history")
    before, after = (cur or {}).get("phase"), doc.get("phase")
    if before != after:
        rows = list(kept) if isinstance(kept, list) else []
        rows.append({"at": doc["updated_at"], "from": before, "to": after})
        kept = rows[-PHASE_HISTORY_MAX:]
    if kept is None:
        doc.pop("phase_history", None)
    else:
        doc["phase_history"] = kept


def save_shared(data: dict, pr_review: tuple[str, str] | None, *, fence: bool) -> None:
    """Write the shared document with emulated compare-and-set: refuse when
    Linear changed since this command read it, then read back after SETTLE and
    make sure our write is the one that stuck."""
    if data.get("phase") not in ACTIVE:
        data["lease"] = None  # parked and finished jobs belong to no session
    try:
        cur = STORE.get(data["id"])
        if cur is not None and cur.get("rev", 0) != data.get("rev", 0):
            die(f"job {data['id']} changed in Linear since this command read it "
                f"(rev {cur.get('rev')} by {cur.get('updated_by')}); run the command again", 5)
        generation = (cur or {}).get("lease_generation", 0)
        if fence and data.get("lease_generation", 0) != generation:
            die(f"job {data['id']} changed writers; reload before saving", 5)
        # Linear document mutations and state writes are separate calls.
        # Refuse known-stale input before touching either one.
        if pr_review is not None:
            head, review = pr_review
            safe_write(JOBS, f"{data['id']}/pr-review-{head[:9]}.md", review)
            publish_pr_review(data, head, review)
        project_local(data)
        publish_docs(data)
        # The publishes above can take several Linear calls, longer than
        # SETTLE: read the document again, so the check and the write are one
        # round trip apart and a writer that landed meanwhile is refused.
        again = STORE.get(data["id"])
        if ((again or {}).get("rev"), (again or {}).get("write_token")) != (
                (cur or {}).get("rev"), (cur or {}).get("write_token")):
            die(f"job {data['id']} changed in Linear since this command read it "
                f"(rev {(again or {}).get('rev')} by {(again or {}).get('updated_by')}); "
                "run the command again", 5)
        doc = {k: v for k, v in data.items() if k not in LOCAL_FIELDS}
        if fence:
            new_writer = not generation or writer_identity(cur or {}) != writer_identity(data)
            doc["lease_generation"] = generation + int(new_writer)
        token = os.urandom(8).hex()
        doc.update(schema=SCHEMA, rev=data.get("rev", 0) + 1, updated_by=host(),
                   updated_at=now(), write_token=token)
        record_phase(doc, cur)
        # The server can commit before the connection drops. Never replay
        # the mutation. Require the complete shared document, including our
        # fresh write token, in the normal read-back after a lost receipt.
        uncertain = None
        try:
            STORE.write(doc)
        except LinearTransportError as e:
            uncertain = e
        time.sleep(SETTLE)
        back = STORE.get(data["id"])
        if uncertain and back != doc:
            raise uncertain
    except StoreError as e:
        store_fail(e)
    if not back or back.get("write_token") != token:
        die(f"job {data['id']}: a concurrent write from {back and back.get('updated_by')} won; "
            "run the command again", 5)
    data.update({k: doc[k] for k in ("schema", "rev", "updated_by", "updated_at", "write_token")})
    # The rows as written: the caller's copy never outlives the save.
    if "phase_history" in doc:
        data["phase_history"] = doc["phase_history"]
    else:
        data.pop("phase_history", None)
    if fence:
        data["lease_generation"] = doc["lease_generation"]
    write_local(data)
    if fence and new_writer and (data.get("lease") or {}).get("session") not in (None, "handoff"):
        timing_event("claimed", data, admitted_from=generation)


def shared_jobs() -> list[dict]:
    """Fresh Linear inventory, in job order, without opening local worktrees or caches."""
    try:
        shared = STORE.list()
    except StoreError as e:
        store_fail(e)
    write_targets(shared)
    return sorted(shared, key=lambda d: d["id"])


def all_jobs(store: bool = False) -> list[dict]:
    """Every job of every repo profile. `store` (a decision: admission, F
    files): with the lease store on, its leases and claims laid over the
    Linear copy (store_overlay); an unreachable store exits 5."""
    jobs = [merge(s, read_local(s["id"])) for s in shared_jobs()]
    if store and lease_store_on():
        try:
            store_overlay(jobs)
        except LeaseStoreError as e:
            die(f"lease store unreachable ({e}); run again later", 5)
    return jobs


def write_targets(shared: list[dict]) -> None:
    """Every factory PR number and branch, for the gh-guard hook: job.json
    caches hold only the jobs this Mac has read. Skipped under --read-only
    (a refresh)."""
    if READ_ONLY:
        return
    where: dict = {}  # each PR number's profiles: the guard keys factory PRs by repo
    for s in shared:
        if s.get("pr"):
            where.setdefault(str(s["pr"]), set()).add(job_repo(s))
    data = {"prs": sorted(where),
            "branches": sorted({s["branch"] for s in shared if s.get("branch")}),
            "pr_repos": {n: sorted(r) for n, r in sorted(where.items())},
            "at": now()}
    try:
        tmp = FACTORY / f"factory-targets.json.{os.getpid()}.tmp"   # per process, every mode
        tmp.write_text(json.dumps(data) + "\n")
        tmp.replace(FACTORY / "factory-targets.json")
    except OSError:
        pass


def cached_jobs() -> list[dict]:
    """The last shared state this Mac read, for display while Linear is down."""
    out = []
    for jf in sorted(JOBS.glob("*/job.json")):
        loc = read_local(jf.parent.name)
        if loc.get("cache"):
            out.append({**merge(loc["cache"], loc), "_cache_at": loc.get("cache_at")})
    return out


def section(text: str, title: str) -> str | None:
    """Body of a `## <title>` markdown section, or None when it is absent."""
    m = re.search(rf"(?ms)^##[ \t]+{re.escape(title)}[ \t]*\n(.*?)(?=^##[ \t]|\Z)", text)
    return m.group(1).strip() if m else None


def flag(argv: list[str], name: str) -> str | None:
    """Value of `--name VALUE` in argv, or None."""
    if name in argv:
        i = argv.index(name)
        if i + 1 < len(argv):
            return argv[i + 1]
        die(f"{name} needs a value")
    return None
