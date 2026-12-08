# The helper's store (GOO-882): the Linear store, where each job's shared
# state lives, the job.json cache of this Mac, and the repo profiles.
#
# A part of bin/factory, not a module: the helper runs this file in its own
# namespace when it loads its parts (HELPER_PARTS), as if the text stood
# there. Every name here is a name of the helper (F.<name>), and the code
# here calls any other part's names directly. Run the helper, not this file.
from __future__ import annotations

import hashlib
import json
import os
import re
import socket
import stat
import sys
import time
from fnmatch import fnmatchcase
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
PROFILE_HOST = re.compile(r"[a-z0-9][a-z0-9-]{0,62}")  # a Mac, as `F host` prints its name
PROFILE_UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")  # a Linear id
# The constants a profile sets (CTX's); repo_ctx saves and restores exactly these.
REPO_KEYS = ("REPO_NAME", "REPO", "GH_REPO", "GH_OWNER", "WORKTREES", "BASE", "BASE_BRANCH",
             "JOB_URL", "LINEAR_TEAM", "LINEAR_PROJECT", "CI_WORKFLOW", "UI_PATH")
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


def builtin_profile() -> dict:
    """NOUS as the built-in constants describe it."""
    b = _BUILTIN
    return {"name": DEFAULT_REPO, "path": _BUILTIN_PATH,
            "gh_repo": b["GH_REPO"], "gh_owner": b["GH_OWNER"], "base": b["BASE_BRANCH"],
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


def manual_project_issues(issues: list[str]) -> dict[str, str]:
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
    if name == DEFAULT_REPO:
        vars(CTX).update(_BUILTIN)
        return
    try:
        prof = read_profile(name)
    except ProfileError as e:
        die(f"{e}; refusing", 2)
    path = HOME / prof["path"][2:]
    vars(CTX).update(
        REPO_NAME=name, REPO=path, GH_REPO=prof["gh_repo"],
        GH_OWNER=(prof.get("gh_owner") or prof["gh_repo"].split("/")[0]).lower(),
        WORKTREES=path / ".claude" / "worktrees",
        BASE=f"origin/{prof['base']}", BASE_BRANCH=prof["base"],
        JOB_URL=f"https://github.com/{prof['gh_repo']}/tree/factory/",
        LINEAR_TEAM=prof["linear"]["team"], LINEAR_PROJECT=prof["linear"]["project"],
        CI_WORKFLOW=prof.get("ci_workflow") or "",
        UI_PATH=re.compile(prof["ui_path"]) if prof.get("ui_path") else None)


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


class LinearStore:
    def __init__(self) -> None:
        self._key: str | None = None
        self._ids: dict[str, str] = {}  # job id -> attachment id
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
        import urllib.error
        import urllib.request
        req = urllib.request.Request(
            LINEAR_API, data=json.dumps({"query": query, "variables": variables or {}}).encode(),
            headers={"Content-Type": "application/json", "Authorization": self.key()})
        import http.client
        try:
            with urllib.request.urlopen(req, timeout=20) as r:
                out = json.loads(r.read())
        except urllib.error.HTTPError as e:
            raise StoreError(f"Linear HTTP {e.code}: {e.read()[:300].decode(errors='replace')}") from None
        except (urllib.error.URLError, TimeoutError, OSError) as e:
            raise StoreError(f"Linear unreachable: {getattr(e, 'reason', e)}") from None
        except (ValueError, http.client.HTTPException) as e:
            # A gateway page or a cut body is Linear failing, not a helper bug.
            raise StoreError(f"Linear sent a bad response: {type(e).__name__}") from None
        if not isinstance(out, dict) or not isinstance(out.get("data"), dict) and not out.get("errors"):
            raise StoreError("Linear sent a response without data")
        if out.get("errors"):
            raise StoreError("Linear: " + "; ".join(str(x.get("message")) for x in out["errors"])[:300])
        return out["data"]

    @staticmethod
    def _doc(node: dict) -> dict | None:
        meta = node.get("metadata") or {}
        if meta.get("schema") != SCHEMA:
            return None
        return meta

    def get(self, job: str, linear: str | None = None) -> dict | None:
        """The job's document, looked up under the current repo's url first,
        then every other profile's (repo profiles, phase 2). A document must
        name the repo whose url it sits under (none: NOUS), else it is no
        job of that repo. `linear`: only a document of that issue (two inits
        on two Macs that picked one id each wrote one on their own issue)."""
        for name, url in job_urls():
            data = self.gql("query($u:String!){attachmentsForURL(url:$u){nodes{id metadata}}}",
                            {"u": url + job})
            for n in data["attachmentsForURL"]["nodes"]:
                doc = self._doc(n)
                if doc and job_repo(doc) == name and linear in (None, doc.get("linear")):
                    self._ids[job] = n["id"]
                    return doc
        return None

    def list(self) -> list[dict]:
        """Every job of every repo profile on this Mac."""
        out = []
        for name, url in job_urls():
            after = None
            while True:
                data = self.gql(
                    "query($p:String!,$a:String){attachments(first:100,after:$a,"
                    "filter:{url:{startsWith:$p}}){nodes{id metadata}"
                    "pageInfo{hasNextPage endCursor}}}", {"p": url, "a": after})
                page = data["attachments"]
                for n in page["nodes"]:
                    doc = self._doc(n)
                    if doc and doc.get("id") and job_repo(doc) == name:
                        self._ids[doc["id"]] = n["id"]
                        out.append(doc)
                if not page["pageInfo"]["hasNextPage"]:
                    break
                after = page["pageInfo"]["endCursor"]
        return out

    def write(self, doc: dict) -> None:
        title, sub = f"Factory job {doc['id']}", summary(doc)
        aid = self._ids.get(doc["id"])
        if aid:
            self.gql("mutation($i:String!,$in:AttachmentUpdateInput!){attachmentUpdate(id:$i,input:$in){success}}",
                     {"i": aid, "in": {"title": title, "subtitle": sub, "metadata": doc}})
            return
        if not doc.get("linear"):
            raise StoreError(f"job {doc['id']} has no Linear issue")
        iss = self.gql("query($i:String!){issue(id:$i){id}}", {"i": doc["linear"]})["issue"]
        res = self.gql("mutation($in:AttachmentCreateInput!){attachmentCreate(input:$in)"
                       "{success attachment{id}}}",
                       {"in": {"issueId": iss["id"], "url": job_url_of(doc) + doc["id"], "title": title,
                               "subtitle": sub, "metadata": doc}})
        self._ids[doc["id"]] = res["attachmentCreate"]["attachment"]["id"]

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

    def comments(self, linear: str) -> list[dict]:
        """Every comment on the issue: [{body, createdAt, user, bot}], oldest
        first. `user`: the author's user id (None for an integration's);
        `bot`: an integration or bot wrote it (GOO-868: answers count only
        the key's own user, never a bot)."""
        out, after = [], None
        while True:
            data = self.gql("query($i:String!,$a:String){issue(id:$i){comments(first:100,after:$a)"
                            "{nodes{body createdAt user{id} botActor{id}}pageInfo{hasNextPage endCursor}}}}",
                            {"i": linear, "a": after})
            page = (data.get("issue") or {}).get("comments")
            if page is None:
                raise StoreError(f"Linear issue {linear} not found")
            out += [{"body": n.get("body") or "", "createdAt": n.get("createdAt"),
                     "user": (n.get("user") or {}).get("id"), "bot": n.get("botActor") is not None}
                    for n in page["nodes"]]
            if not page["pageInfo"]["hasNextPage"]:
                return sorted(out, key=lambda c: c["createdAt"] or "")
            after = page["pageInfo"]["endCursor"]

    def issue_labels(self, linear: str) -> list[str]:
        """The names of the issue's labels (one query; the first 50)."""
        data = self.gql("query($i:String!){issue(id:$i){labels(first:50){nodes{name}}}}",
                        {"i": linear})
        iss = data.get("issue")
        if not iss:
            raise StoreError(f"Linear issue {linear} not found")
        return [n.get("name") or "" for n in (iss.get("labels") or {}).get("nodes") or []]

    def issue_projects(self, linears: list[str]) -> dict[str, dict]:
        """{GOO-n: {"id", "name"} of its project} for the issues that are in
        a project; one query per 50 issues (GOO-879). An id Linear does not
        know matches nothing and is left out."""
        out: dict[str, dict] = {}
        for k in range(0, len(linears), 50):
            data = self.gql("query($i:[ID!]){issues(first:50,filter:{id:{in:$i}})"
                            "{nodes{identifier project{id name}}}}", {"i": linears[k:k + 50]})
            for n in (data.get("issues") or {}).get("nodes") or []:
                p = n.get("project")
                if p and n.get("identifier"):
                    out[n["identifier"].upper()] = {"id": p.get("id"), "name": p.get("name")}
        return out

    def post_comment(self, linear: str, body: str) -> str:
        """A comment on the issue (owner answers from chat, cmd_answers).
        Returns the comment id."""
        iss = self.gql("query($i:String!){issue(id:$i){id}}", {"i": linear}).get("issue")
        if not iss:
            raise StoreError(f"Linear issue {linear} not found")
        r = self.gql("mutation($in:CommentCreateInput!){commentCreate(input:$in)"
                     "{success comment{id}}}", {"in": {"issueId": iss["id"], "body": body}})
        res = r.get("commentCreate") or {}
        if not res.get("success"):
            raise StoreError(f"Linear did not create the comment on {linear}")
        return (res.get("comment") or {}).get("id") or ""

    def remove_label(self, linear: str, name: str) -> bool:
        """Remove the label `name` from the issue; False when it had none."""
        data = self.gql("query($i:String!){issue(id:$i){id labels(first:50){nodes{id name}}}}",
                        {"i": linear})
        iss = data.get("issue")
        if not iss:
            raise StoreError(f"Linear issue {linear} not found")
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
    return JOBS / job / "job.json"


def read_local(job: str) -> dict:
    p = local_path(job)
    try:
        return json.loads(p.read_text()) if p.exists() else {}
    except ValueError:
        return {}


def merge(shared: dict, local: dict) -> dict:
    d = dict(shared)
    for k in LOCAL_FIELDS:
        if k in local:
            d[k] = local[k]
    d["folder"] = str(JOBS / shared["id"])
    return d


def write_local(d: dict) -> None:
    if READ_ONLY:
        return  # a cache refresh: skipped under --read-only
    folder = JOBS / d["id"]
    folder.mkdir(parents=True, exist_ok=True)
    cur = read_local(d["id"])
    loc = {k: d[k] for k in LOCAL_FIELDS if k in d and k != "folder"}
    shared = {k: v for k, v in d.items() if k not in LOCAL_FIELDS}
    out = {**{k: v for k, v in cur.items() if k in LOCAL_FIELDS}, **loc,
           "id": d["id"], "cache": shared, "cache_at": now()}
    # The temp name holds the process id: two helper calls for one job at
    # once must not share it (PARALLEL-SPEC.md 5.5, every mode).
    dest = local_path(d["id"])
    tmp = dest.with_name(f"{dest.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(out, indent=2) + "\n")
    tmp.replace(dest)


def store_fail(e: StoreError) -> None:
    # Exit 4, never 2: callers read exit 2 as a stale review or a gate refusal.
    die(f"{e}; refusing (Linear is the job state)", 4)


def load(job: str) -> dict:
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


DOC_MAX = 200_000  # characters per Linear document


def _artifact_job_fd(job: str) -> int:
    if Path(job).name != job:
        raise ValueError("expected a single job directory name")
    return _dir_chain(JOBS, [job])


def _artifact_text(dir_fd: int, name: str) -> str | None:
    """Read a bounded UTF-8 prefix of a regular artifact with one hard link."""
    raw = _artifact_raw(dir_fd, name)
    return None if raw is None else _artifact_decode(raw)


def _artifact_decode(raw: bytes) -> str:
    return raw.decode("utf-8", errors="replace").replace("\r\n", "\n").replace("\r", "\n")


def _artifact_raw(dir_fd: int, name: str) -> bytes | None:
    """The bytes of a bounded prefix of a regular artifact with one hard link."""
    if not name or "/" in name or name in (".", ".."):
        return None
    try:
        fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=dir_fd)
        try:
            st = os.fstat(fd)
            if not stat.S_ISREG(st.st_mode) or st.st_nlink != 1:
                return None
            with os.fdopen(fd, "rb", buffering=0, closefd=False) as f:
                raw = f.read(4 * DOC_MAX)  # a UTF-8 character occupies at most four bytes
        finally:
            os.close(fd)
    except (OSError, ValueError):
        return None
    return raw


def _artifact_round_fd(job_fd: int, name: str) -> int:
    if "/" in name or not name.startswith("round-"):
        raise ValueError("expected a single round directory name")
    return os.open(name, _DIR_FLAGS, dir_fd=job_fd)


def project_local(d: dict) -> None:
    """On the home Mac, copy local review verdicts and the decision into the
    shared state."""
    if d.get("home") != host():
        return
    try:
        fd = _artifact_job_fd(d["id"])
    except (OSError, ValueError):
        return
    try:
        verdicts = d.setdefault("verdicts", {})
        for rnd, lenses in (d.get("lenses_round") or {}).items():
            try:
                round_fd = _artifact_round_fd(fd, f"round-{rnd}")
            except (OSError, ValueError):
                continue
            row = {}
            try:
                for lens in lenses:
                    raw = _artifact_raw(round_fd, f"review-{lens}.md")
                    if raw is not None:
                        v, h, b = _review_header_lines(_artifact_decode(raw).splitlines())
                        rel = f"round-{rnd}/review-{lens}.md"
                        row[lens] = {"verdict": v.removeprefix("VERDICT: "), "head": h, "base": b,
                                     "writer": record_writer(
                                         d, rel, hashlib.sha256(raw).hexdigest())[0]}
            finally:
                os.close(round_fd)
            if row:
                verdicts[rnd] = row
        raw = _artifact_raw(fd, "decision.md")
        # A Mac that just adopted the job lacks its files, and reopen clears
        # the decision itself.
        if raw is not None:
            lines = _artifact_decode(raw).splitlines() + ["", ""]
            m = re.fullmatch(r"KIND:\s*(\w+)", lines[1].strip())
            d["decision"] = {"verdict": lines[0].strip(), "kind": m.group(1).upper() if m else None,
                             "round": d.get("round"), "head": decision_head(lines),
                             "writer": record_writer(
                                 d, "decision.md", hashlib.sha256(raw).hexdigest())[0]}
        mode, since = writers_mode()
        if mode == "on" and not d.get("writers_pin") and str(d.get("created") or "")[:10] >= since:
            d["writers_pin"] = since  # GOO-880: a later mode change does not release the job
    finally:
        os.close(fd)


def doc_bodies(job: str, *, require_spec: bool = False) -> dict[str, str]:
    """The job's working files, grouped into up to five Linear documents."""
    try:
        fd = _artifact_job_fd(job)
    except (OSError, ValueError):
        return {}

    def ordered_names(dir_fd: int) -> list[str]:
        return sorted(os.listdir(dir_fd), key=lambda name: [
            int(part) if part.isascii() and part.isdigit() else part
            for part in re.split(r"([0-9]+)", name)
        ])

    groups = {
        "spec": ("spec.md", "provisional.md", "answers-*.md", "answers.md"),
        "build": ("build.md", "rework-*.md", "rework-note.md"),
        "reviews": ("pr-review-*.md",),
        "decision": ("decision-*.md", "decision.md"),
    }
    parts: dict[str, list[str]] = {kind: [] for kind in (*groups, "verify")}
    lengths = dict.fromkeys(parts, 0)
    dropped = []

    def add(kind: str, label: str, text: str | None) -> None:
        if text is None:
            return
        part = f"## {label}\n\n{text.strip()}\n"
        if kind == "verify":
            parts[kind].append(part[:DOC_MAX])
            lengths[kind] += min(len(part), DOC_MAX) + 6
            # Leave out older evidence first and keep whole recent rounds
            # where possible (section 6.7).
            while len(parts[kind]) > 1 and lengths[kind] - 6 + 200 > DOC_MAX:
                first = parts[kind].pop(0)
                dropped.append(first.split("\n", 1)[0].removeprefix("## "))
                lengths[kind] -= len(first) + 6
        else:
            remaining = DOC_MAX - lengths[kind]
            parts[kind].append(part[:remaining])
            lengths[kind] += min(remaining, len(part) + 6)

    try:
        spec = _artifact_text(fd, "spec.md")
        if require_spec and spec is None:
            return {}  # this Mac lacks the job's files; keep the existing documents
        names = ordered_names(fd)
        for round_name in names:
            if not fnmatchcase(round_name, "round-*"):
                continue
            try:
                round_fd = _artifact_round_fd(fd, round_name)
            except (OSError, ValueError):
                continue
            try:
                for name in ordered_names(round_fd):
                    if name == "review-verify.md" or name == "shadow-verify.md":
                        continue
                    if fnmatchcase(name, "review-*.md") and lengths["reviews"] < DOC_MAX:
                        add("reviews", f"{round_name}/{name}", _artifact_text(round_fd, name))
                for name in ("review-verify.md", "shadow-verify.md"):
                    add("verify", f"{round_name}/{name}", _artifact_text(round_fd, name))
            except OSError:
                continue
            finally:
                os.close(round_fd)
        for kind, patterns in groups.items():
            matching = dict.fromkeys(name for pattern in patterns for name in names
                                     if fnmatchcase(name, pattern))
            for name in matching:
                if lengths[kind] == DOC_MAX:
                    break
                add(kind, name, spec if name == "spec.md" else _artifact_text(fd, name))
    except OSError:
        return {}
    finally:
        os.close(fd)
    out = {kind: "\n---\n\n".join(body)[:DOC_MAX] for kind, body in parts.items() if body}
    if dropped:
        notice = f"Left out to stay under the size limit, oldest first: {', '.join(dropped)}.\n\n"
        out["verify"] = (notice + out["verify"])[:DOC_MAX]
    return out


def publish_docs(d: dict) -> None:
    """On the job's home Mac, mirror its working files into Linear documents on
    the issue, so either Mac and the owner can read spec, build notes, reviews
    and decisions. Only changed groups are sent. A failure warns, never blocks."""
    if d.get("home") != host() or not d.get("linear"):
        return
    bodies = doc_bodies(d["id"], require_spec=True)
    if not bodies:
        return
    docs = d.setdefault("docs", {})
    for kind, body in bodies.items():
        sha = hashlib.sha1(body.encode()).hexdigest()
        cur = docs.get(kind) or {}
        if cur.get("sha") == sha:
            continue
        try:
            res = STORE.put_doc(d["linear"], cur.get("id"), f"Factory {d['id']} · {kind}", body)
        except StoreError as e:
            print(f"factory: could not publish the {kind} document: {e}", file=sys.stderr)
            continue
        docs[kind] = {"id": res["id"], "url": res.get("url"), "sha": sha}


JOB_WRITER_LOCKS: dict[Path, _FileLock] = {}


def draft_recovery_enabled(d: dict) -> bool:
    return bool(d.get("draft_intent") or d.get("lease_generation") or feature("draft_recovery"))


def job_writer_lock(job: str) -> _FileLock:
    name = hashlib.sha256(job.encode()).hexdigest()
    path = FACTORY / "writer-locks" / name
    return JOB_WRITER_LOCKS.setdefault(path, _FileLock(path, always=True))


def save(data: dict, *, pr_review: tuple[str, str] | None = None) -> None:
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
    lease = d.get("lease") or {}
    return d.get("home"), lease.get("session"), lease.get("host"), lease.get("since")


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
        STORE.write(doc)
        time.sleep(SETTLE)
        back = STORE.get(data["id"])
    except StoreError as e:
        store_fail(e)
    if not back or back.get("write_token") != token:
        die(f"job {data['id']}: a concurrent write from {back and back.get('updated_by')} won; "
            "run the command again", 5)
    data.update({k: doc[k] for k in ("schema", "rev", "updated_by", "updated_at", "write_token")})
    if fence:
        data["lease_generation"] = doc["lease_generation"]
    write_local(data)
    if fence and new_writer and (data.get("lease") or {}).get("session") not in (None, "handoff"):
        timing_event("claimed", data, admitted_from=generation)


def all_jobs(store: bool = False) -> list[dict]:
    """Every job of every repo profile. `store` (a decision: admission, F
    files): with the lease store on, its leases and claims laid over the
    Linear copy (store_overlay); an unreachable store exits 5."""
    try:
        shared = STORE.list()
    except StoreError as e:
        store_fail(e)
    write_targets(shared)
    jobs = sorted((merge(s, read_local(s["id"])) for s in shared), key=lambda d: d["id"])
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
