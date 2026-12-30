# The helper's jobs (GOO-882): job setup (init), the job state moves (set,
# escalate, reopen), gc, the autonomous loop's helpers (claimable, budget),
# and the commands list, constants, show, adopt and migrate.
#
# A part of bin/factory, not a module: the helper runs this file in its own
# namespace when it loads its parts (HELPER_PARTS), as if the text stood
# there. Every name here is a name of the helper (F.<name>), and the code
# here calls any other part's names directly. Run the helper, not this file.
from __future__ import annotations

import datetime as dt
import hashlib
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import time
from pathlib import Path


# ------------------------------------------------------------- job setup --

def slugify(text: str) -> str:
    """A safe, lowercase, hyphen-separated id fragment from `text`: at most
    six words, at most 48 characters, falling back to "job" when empty."""
    words = re.sub(r"[^a-z0-9]+", " ", text.lower()).split()
    return "-".join(words[:6])[:48].strip("-") or "job"


def port_free(port: int) -> bool:
    """True when nothing on 127.0.0.1 holds `port` (a bind probe)."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            s.bind(("127.0.0.1", port))
            return True
        except OSError:
            return False


def allocate_port(job: str) -> int:
    """A free 3-port block (p, p+1, p+2) for `job`, chosen deterministically
    from the job id's hash and not in use by any other active job on this Mac.
    Dies when the whole range [PORT_LO, PORT_HI] is exhausted."""
    taken = {d.get("port") for d in all_jobs()
             if d.get("phase") in ACTIVE and d.get("id") != job and d.get("home") == host()}
    slots = (PORT_HI - PORT_LO + 1) // 3
    start = int(hashlib.sha1(job.encode()).hexdigest(), 16) % slots
    for i in range(slots):
        p = PORT_LO + ((start + i) % slots) * 3
        if p not in taken and all(port_free(p + k) for k in range(3)):
            return p
    die("no free port block")
    return 0


INIT_USAGE = ("usage: init <request...> [--slug S] [--linear GOO-n] [--repo NAME] [--parallel] "
              "[--autonomous] [--adopt PR]\n"
              "  (a request word that starts with a dash goes after `--`)")


def ci_measurement(title: str) -> bool:
    """A deliverable hint for the picker. Never authorizes a claim."""
    return bool(re.search(r"\b(?:re[- ]?)?measure\b", title, re.I)
                and re.search(r"\b(?:CI|GitHub Actions|test pipeline)\b", title, re.I)
                and re.search(r"\b(?:critical path|timings?|duration|latency|runtime|wall time)\b", title, re.I)
                and not re.search(r"\b(?:deploy\w*|production|paid|rerun|re-run|owner|security)\b", title, re.I))


CI_AUDIT_BRIEF = (
    "Deliver one dated Markdown audit under docs/audits/ using only existing GitHub Actions "
    "records. No new runs or workflow changes. Respect the requested window and prerequisites. "
    "Record UTC bounds, sample counts, exclusions, median, p90, critical path and read-only "
    "reproduction commands. Pin attempts, check pagination and fail on incomplete data. "
    "Compare the replay with the original measurements. Do not publish raw logs."
)


# GOO-826 (G3). Added to the request, so every agent of the job reads it.
ADOPT_BRIEF = (
    "This job adopts pull request #{pr} at {head}. Its whole change is already staged in the "
    "worktree, on the current base, and nothing is committed yet. Treat it as a draft by someone "
    "else: specify and review all of it, and fix what is wrong. Never require it to stay unchanged. "
    "Leave pull request #{pr} open and do not comment on it: the owner decides what happens to it. "
    "pr-body.md needs this line on its own: Supersedes #{pr}."
)


def fetch_adopted(number: str) -> dict:
    """The outside PR that `init --adopt` starts from: {"pr", "head"}, its
    head fetched. It only reads GitHub. A fork's code is refused: only
    someone with write access can push a branch of this repo."""
    try:
        res = gh("pr", "view", number, "-R", CTX.GH_REPO, "--json",
                 "number,state,baseRefName,headRefName,headRefOid,isCrossRepository", timeout=60)
        pr = json.loads(res.stdout) if res.returncode == 0 else None
    except (OSError, subprocess.SubprocessError, ValueError):
        pr = None
    if not isinstance(pr, dict) or str(pr.get("number")) != number:
        die(f"init --adopt: cannot read PR #{number} of {CTX.GH_REPO}; run it again later", 5)
    sha = str(pr.get("headRefOid"))
    why = None
    if pr.get("state") != "OPEN":
        why = f"is {pr.get('state')}, not OPEN"
    elif pr.get("baseRefName") != CTX.BASE_BRANCH:
        why = f"targets {pr.get('baseRefName')}, not {CTX.BASE_BRANCH}"
    elif pr.get("isCrossRepository") is not False:
        why = "comes from a fork: the owner pushes a reviewed copy to this repo first"
    elif str(pr.get("headRefName")).startswith("factory/"):
        why = "is on a factory branch: resume or reopen its own job"
    elif not re.fullmatch(r"[0-9a-f]{40}", sha):
        why = "has no usable head"
    if why:
        die(f"init --adopt: PR #{number} {why}", 1)
    git("fetch", "origin", f"refs/pull/{number}/head", "--quiet", net=True)
    if git("rev-parse", "FETCH_HEAD") != sha:
        die(f"init --adopt: PR #{number} moved while it was read; run it again", 1)
    return {"pr": int(number), "head": sha}


def stage_adopted(adopts: dict, wt: Path) -> None:
    """Stage the adopted PR's whole change in the job's new worktree, with no
    commit: F commit then checks it and writes it under the job's identity."""
    # Git asks for a committer even here, where it commits nothing: a stand-in,
    # so that a Mac with no git identity can adopt a PR too.
    res = _git_run(["-c", "core.hooksPath=/dev/null", "-c", "user.name=factory",
                    "-c", "user.email=factory@example.invalid",
                    "merge", "--squash", "--quiet", adopts["head"]], wt)
    if res.returncode not in (0, 1):
        why = (res.stderr.strip().splitlines() or [f"git exited {res.returncode}"])[-1]
        die(f"init --adopt: git could not stage PR #{adopts['pr']}: {why}", 1)
    if res.returncode == 1:
        die(f"init --adopt: PR #{adopts['pr']} conflicts with {CTX.BASE}: update that PR first", 1)
    if not git("status", "--porcelain", cwd=wt):
        die(f"init --adopt: PR #{adopts['pr']} adds nothing to {CTX.BASE}", 1)


def cmd_init(argv: list[str]) -> None:
    slug = linear = repo = adopt = None
    parallel = autonomous = False
    words = []
    it = iter(argv)
    for a in it:
        if a in ("--slug", "--linear", "--repo", "--adopt"):
            value = next(it, None)
            if not value or value.startswith("-"):
                # GOO-840: `--slug --help` named a job "help" as well.
                die(f"init: {a} needs a value\n{INIT_USAGE}")
            if a == "--slug":
                slug = value
            elif a == "--linear":
                linear = value
            elif a == "--adopt":
                adopt = value
            else:
                repo = value
        elif a == "--parallel":
            parallel = True
        elif a == "--autonomous":
            autonomous = True
        elif a in ("-h", "--help"):
            print(INIT_USAGE)
            no_next()
            return
        elif a == "--":
            words.extend(it)  # the rest is the request, a leading dash included
        elif a.startswith("-") and a != "-":
            # Never a request word: `init --help` once made a job named "help".
            die(f"init: unknown option {a}\n{INIT_USAGE}")
        else:
            words.append(a)
    request = " ".join(words).strip()
    if not request:
        die("init needs a feature request")
    # The job's repo: --repo, else the one `F --repo` chose, else NOUS. A
    # profile that does not load refuses the init (use_repo dies).
    use_repo(repo or CTX.REPO_NAME)
    why = codex_writers_problem()
    if why:
        die(why, 1)
    if linear and not re.fullmatch(rf"{re.escape(CTX.LINEAR_TEAM)}-\d+", linear):
        die(f"linear id must look like {CTX.LINEAR_TEAM}-123, got {linear!r}")
    if adopt and not re.fullmatch(r"[1-9][0-9]{0,8}", adopt):
        die(f"init --adopt needs a pull request number, got {adopt!r}")
    if adopt and (autonomous or not linear):
        die("init --adopt needs --linear, and the autonomous loop never adopts a PR")
    if autonomous:
        # GOO-879: the autonomous loop never starts a job of a manual-only
        # profile, nor one for an issue in such a profile's Linear project.
        if not autonomous_ok(CTX.REPO_NAME):
            die(f"init --autonomous: {manual_only(CTX.REPO_NAME)}", 1)
        titles = {}
        owner = manual_project_issues([linear], titles=titles).get(linear) if linear else None
        if owner:
            die(f"init --autonomous: {linear} is in the Linear project of {manual_only(owner)}", 1)
        if (linear and CTX.REPO_NAME == "nous"
                and ci_measurement(titles.get(linear) or request.splitlines()[0])
                and re.search(r"\b(?:gh run list|github actions|workflow runs?)\b", request, re.I)):
            request += "\n\n" + CI_AUDIT_BRIEF
    adopts = fetch_adopted(adopt) if adopt else None
    mode, slots, _ = par_mode()
    if mode != "on":
        # parallel.lock is no lock in mode off: init.lock keeps two sessions
        # on this Mac from both passing the one-job check before either saves.
        with init_lock():
            _init_job(request, slug, linear, parallel, None, adopts)
        return
    # Parallel mode on (build step 6): the fetch first, then parallel.lock
    # from the job list to init_rival, the rollbacks included; one admit
    # for a new job replaces the one-job refusal.
    if parallel:
        print("factory: --parallel has no effect while parallel mode is on", file=sys.stderr)
    git("fetch", "origin", CTX.BASE_BRANCH, "--quiet", net=True)
    with par_lock():
        _init_job(request, slug, linear, parallel, slots, adopts)


def _init_job(request: str, slug: str | None, linear: str | None, parallel: bool,
              on_slots: int | None, adopts: dict | None = None) -> None:
    """The body of F init after its arguments. `on_slots` is None outside
    mode on (today's order and refusal); in mode on it is the slots, the
    caller holds parallel.lock and has fetched."""
    jobs = all_jobs(store=on_slots is not None)
    if linear:
        dup = [d for d in jobs if d.get("linear") == linear and d.get("phase") not in DONE]
        if dup:
            winner = dup[0]
            if lease_store_on():
                print(json.dumps(with_next({"linear": linear, "id": winner["id"], "home": winner.get("home"),
                                            "init_id": winner.get("init_id")}, "hold")))
            die(f"issue {linear} already has factory job {dup[0]['id']} ({dup[0].get('phase')}, "
                f"home {dup[0].get('home') or '?'}): one issue, one job", 3)

    # A job the loop cannot resume here holds back no new job.
    # The one-job-per-issue check above still applies.
    busy = [d for d in jobs if d.get("phase") in ACTIVE and d.get("home") == host()
            and not resume_skip(d)]
    if on_slots is not None:
        ok, why = admit(None, jobs, True, on_slots, session_id())
        if not ok:
            print(f"INIT: REFUSED {why}")
            sys.exit(1)
    elif busy and not parallel:
        die("unfinished job(s): " + ", ".join(
            f"{d['id']} ({d['phase']}, lease {lease_state(d)})" for d in busy)
            + ". Resume or finish them first, or pass --parallel only when the user "
            "asked for a second job at the same time.", 1)
    eligible_at = time.time()
    base_id = f"{dt.date.today().isoformat()}-{slugify(slug or request)}"
    known = {d["id"] for d in jobs}
    job, n = base_id, 2
    while job in known or (JOBS / job).exists() or git("branch", "--list", f"factory/{job}"):
        job, n = f"{base_id}-{n}", n + 1

    branch = f"factory/{job}"
    worktree = CTX.WORKTREES / f"factory-{job}"
    if on_slots is None:
        git("fetch", "origin", CTX.BASE_BRANCH, "--quiet", net=True)
    base_sha = git("rev-parse", CTX.BASE)
    init_id = reserve_issue(linear, jobs) if linear and lease_store_on() else None
    try:
        CTX.WORKTREES.mkdir(parents=True, exist_ok=True)
        git("worktree", "add", "--quiet", "-b", branch, str(worktree), base_sha)
    except BaseException:
        if init_id:
            cancel_preparation(linear, init_id)
        raise
    # A new branch must not track origin/develop, or a bare `git push` would
    # target develop.
    git("branch", "--unset-upstream", branch, check=False)

    try:
        if adopts:
            stage_adopted(adopts, worktree)
            request += "\n\n" + ADOPT_BRIEF.format(**adopts)
        if not linear:
            # Every job needs a Linear issue: it holds the job's state. Made
            # after the fetch and the worktree add, which can fail, so a
            # failed init that is run again leaves no issue behind.
            try:
                linear = STORE.create_issue(request, f"{request}\n\nCreated by the factory for job {job}.")
            except StoreError as e:
                store_fail(e)
            print(f"factory: created Linear issue {linear} for this job", file=sys.stderr)
            if lease_store_on():
                init_id = reserve_issue(linear, jobs)
        (JOBS / job).mkdir(parents=True)
        data = {
            "id": job,
            "request": request,
            "linear": linear,
            "branch": branch,
            "worktree": str(worktree),
            "folder": str(JOBS / job),
            "base": CTX.BASE,
            "base_sha": base_sha,
            "port": allocate_port(job),
            "round": 0,
            "max_rounds": MAX_ROUNDS,
            "phase": "spec",
            "pr": None,
            "created": dt.datetime.now().isoformat(timespec="seconds"),
            "lease": None,
            "home": host(),
            "rev": 0,
        }
        if CTX.REPO_NAME != DEFAULT_REPO:
            data["repo"] = CTX.REPO_NAME   # NOUS jobs keep today's document: no `repo` is NOUS
        if CTX.COMMIT_EMAIL:
            data["commit_email"] = CTX.COMMIT_EMAIL   # preflight holds this job's commits to it
        if adopts:
            data["adopts"] = adopts   # checked_pr_body: the body names the PR
        take_lease(data, acquire=True)
        if init_id:
            publish_issue(linear, init_id)
            data["init_id"] = init_id
        # Taken right before the first write: the order in which the two Macs
        # registered a job for one issue (see init_rival).
        data["registered_at"] = time.time()
        save(data)
        rival = init_rival(data)
        if not rival:
            timing_event("eligible", data, admitted_from=0, at=eligible_at)
    except BaseException:
        # Nothing of a job that never reached Linear may stay behind: a
        # leftover branch made `claimable` call the issue taken forever. A job
        # whose document did reach Linear is marked abandoned first, or
        # `active` would hand out a job with nothing behind it. When Linear
        # cannot say either way, nothing is rolled back: the job stays drivable.
        if "data" in locals() and not abandon_init(data):
            keep_init(data)
        rollback_init(job, branch, worktree)
        if init_id:
            cancel_preparation(linear, init_id)
        raise
    if rival:
        # The other Mac registered a job for this issue first: this one steps
        # aside, recorded as abandoned so nobody drives it.
        if not abandon_init(data, rival["id"]):
            keep_init(data)
        rollback_init(job, branch, worktree)
        die(f"issue {linear} already has factory job {rival['id']} (home "
            f"{rival.get('home') or '?'}), registered first; this init was rolled back", 3)
    print(json.dumps(with_next(data, "continue"), indent=2))


def init_rival(data: dict) -> dict | None:
    """After init's first write: an unfinished job for the same issue that
    was registered earlier (registered_at, then created; a tie goes to the
    smaller id). Two Macs that both passed the pre-check see each other here,
    and only the later one steps aside."""
    others = [d for d in all_jobs() if d.get("linear") == data["linear"]
              and d["id"] != data["id"] and d.get("phase") not in DONE]

    def order(d: dict) -> tuple:
        return (float(d.get("registered_at") or 0), d.get("created") or "", d["id"])

    first = min(others + [data], key=order)
    return None if first["id"] == data["id"] else first


def abandon_init(data: dict, rival: str | None = None) -> bool:
    """Before init rolls back: True when the rollback is safe, because this
    init's document is not in Linear (or is one this init did not write) or
    it was just saved abandoned over the document as read, with its real rev.
    False when Linear could not be read twice or the save failed: nothing is
    known, so nothing may be undone. Never acts on a guess."""
    cur, elsewhere = None, False
    for attempt in (1, 2):
        try:
            cur = STORE.get(data["id"])
            if cur is not None and cur.get("linear") != data.get("linear"):
                # Another Mac's init picked the same id the same day, for
                # another issue, and its document is the one found by id.
                # This init's own, if it landed, is on this init's issue.
                cur, elsewhere = STORE.get(data["id"], linear=data.get("linear")), True
            break
        except StoreError as e:
            if attempt == 2:
                print(f"factory: cannot read job {data['id']} in Linear ({e})", file=sys.stderr)
                return False
            time.sleep(SETTLE)
    if cur is None:
        return True  # never reached Linear
    if (cur.get("home") != data.get("home")
            or cur.get("registered_at") != data.get("registered_at")):
        return True  # not this init's document: left alone
    ab = dict(data, phase="abandoned", finished=dt.datetime.now().isoformat(timespec="seconds"),
              rev=cur.get("rev", 0), abandoned_by="init")
    if rival:
        ab["abandoned_for"] = rival
    if elsewhere:
        # save() reads by id and would find the other issue's document:
        # write over this init's own one, which get() above just found.
        doc = {k: v for k, v in ab.items() if k not in LOCAL_FIELDS}
        doc.update(lease=None, schema=SCHEMA, rev=ab["rev"] + 1, updated_by=host(),
                   updated_at=now(), write_token=os.urandom(8).hex())
        record_phase(doc, cur)   # this write goes around save()
        try:
            STORE.write(doc)
        except StoreError as e:
            print(f"factory: cannot mark job {data['id']} on {data.get('linear')} abandoned ({e})",
                  file=sys.stderr)
            return False
        return True
    try:
        save(ab)
    except SystemExit:
        return False
    return True


def keep_init(data: dict) -> None:
    """init failed and abandon_init could not confirm the job's state in
    Linear: keep its branch, worktree and folder, write job.json, exit 4."""
    write_local(data)
    die(f"init could not confirm in Linear that job {data['id']} ({data['linear']}) is absent "
        f"or abandoned: kept its branch, worktree and folder on this Mac. When Linear "
        f"answers, `F show {data['id']}`: drive it if it is there; if it is not, the "
        "leftovers claim nothing", 4)


def rollback_init(job: str, branch: str, worktree: Path) -> None:
    """Undo a failed `init` on this Mac: its worktree and branch go, and the
    job folder moves to <factory>/trash/<id> (never deleted)."""
    git("worktree", "remove", "--force", str(worktree), check=False)
    git("branch", "-D", branch, check=False)
    folder = JOBS / job
    if folder.exists():
        trash = FACTORY / "trash"
        trash.mkdir(parents=True, exist_ok=True)
        dest, n = trash / job, 2
        while dest.exists():
            dest, n = trash / f"{job}-{n}", n + 1
        shutil.move(str(folder), str(dest))


# ------------------------------------------------------ job state moves --

HELPER_KEYS = ("init_id", "rev", "schema", "write_token", "updated_by", "updated_at", "verdicts",
               "lease_generation", "draft_intent", "checkpoint", "commit_gate",
               "decision", "home", "docs", "pr_review_changes", "reworked_heads", "hold_by", "builder_runtime",
               "verify_pin", "verify_runs", "verify_shadow", "pre_respec",
               # Parallel jobs (spec 8.3): the claim, the park state and the
               # recorded overlaps are the helper's (F files, F commit, F wake).
               "files", "waits_on", "waiting_since", "overlaps",
               # Rules the owner delegated (2026-11-29): F decisions, F cap;
               # cap_auto_repair: F cap's automatic repair round (GOO-1047).
               "provisional", "cap_extended", "xmodel_dissent", "answer_round", "answered",
               "answer_cleanup", "review_rework", "cap_auto_repair",
               # The question each ask put to the owner (its hash), and a
               # [needs decision] question a rework left unanswered.
               "asked_q", "asked_local", "open_question", "reply_cutoff",
               # GOO-825 (G6): the identity init pinned for the job's commits.
               "commit_email",
               # GOO-826 (G3): the outside PR the job started from.
               "adopts",
               # GOO-906: set through `writers_pin=off`.
               "writers_off",
               # GOO-827: the owner's lens waivers (set through
               # `waive:<lens>=<head>` or F resolve) and F resolve's record.
               "waived", "resolve",
               # Every change of phase, recorded with the save (record_phase).
               "phase_history")
# Fields that decide who may move an escalated job, how many rounds it gets,
# and what the merge gate counts. A session never sets them.
# verify_reproducible=no is stored as no:<pin spec_sha>, verify_none_ok=yes
# as yes:<pin spec_sha> (GOO-863); verify_review is one of VERIFY_REVIEWS.
OWNER_KEYS = ("kind", "escalated_stage", "escalated_at", "asked_at", "max_rounds", "pushed_head",
              "reopens", "verify_reproducible", "verify_review", "verify_none_ok",
              # Parallel jobs (spec 4.3): holder ids whose relation to this job
              # is soft from now on, stored as a list.
              "overlap_ok")
WAIVABLE = ("pr_review", "screenshots", "verify_ok")
# The only keys a session sets (every `set` in the skills), each checked in
# session_set_problem. Everything else is the owner's, from their terminal.
# Not `pr` (GOO-868): pr-create records the PR, and adopts one it opened but
# failed to record; a session's `pr=<n>` pointed pr-edit, pr-comment, gc and
# answers at any PR.
SESSION_KEYS = ("phase", "round", "screenshots", "hold", "verify_shots", "rebuild")
MODEL_KEY = re.compile(r"model_[a-z]+")
PHASES = ACTIVE + PARKED + DONE


def pr_head(d: dict) -> str:
    res = gh_pr("pr", "view", str(d["pr"]), "--repo", CTX.GH_REPO, "--json", "headRefOid")
    if res.returncode != 0:
        die("gh pr view failed", 2)
    return json.loads(res.stdout)["headRefOid"]


def session_set_problem(d: dict, k: str, v: str) -> str | None:
    """Why a session may not set k=v, or None. Sessions set only what the
    skills tell them to, within these bounds."""
    if MODEL_KEY.fullmatch(k):
        return None
    if k not in SESSION_KEYS:
        return f"{k} is the owner's to set, from their own terminal"
    if k == "phase":
        return None if v in PHASES else f"unknown phase {v!r}"
    if k == "round":
        cur, cap = int(d.get("round") or 0), int(d.get("max_rounds") or MAX_ROUNDS)
        if not (v.isascii() and v.isdigit()) or not cur <= int(v) <= cap:
            return (f"round goes only up, from {cur} to at most max_rounds {cap}; at the cap, "
                    "run `F cap <job> <round>`")
        return None
    if k == "screenshots":
        return (None if v.isascii() and v.isdigit()
                else "screenshots takes the number of states; only the owner waives")
    if k == "verify_shots":
        return (None if v.isascii() and v.isdigit()
                else "verify_shots takes the number of states posted")
    if k == "rebuild":
        # GOO-856: the owner picked "Rebuild narrow"; cmd_set also requires
        # phase=abandoned in the same call.
        return None if v == "yes" else "rebuild takes only `yes`: rebuild=yes goes with phase=abandoned"
    # hold: a session sets a hold, and changes or clears only a hold a
    # session set. A hold without hold_by is the owner's.
    if d.get("hold") and d.get("hold_by") != "session":
        return "the job is on the owner's hold: only the owner changes or clears it"
    return None


def cmd_set(job: str, pairs: list[str]) -> None:
    """F set <job> <k=v>...: update the job's fields. Sessions may only set
    SESSION_KEYS; everything else is owner-only. HELPER_KEYS are never set
    directly; some keys (verify_reproducible, verify_none_ok, overlap_ok) have
    restricted value ranges; waivers name the current PR head. Active jobs
    need a lease before the save. The owner may abandon a job on another Mac
    with no lease (remote_abandon). Outputs the full updated document as JSON."""
    d = load(job)
    before = d.get("phase")
    # GOO-907: a session is refused each owner-only step where it meets it,
    # as before. A terminal (owner_terminal) goes through the same checks as
    # the owner would; the owner-only steps it meets are collected in
    # `needs`, and once every check has passed, before anything changes, it
    # is asked once (is_owner; refused: exit 1). A command with no such step
    # asks nothing. A waiver names the PR head read before the prompt, the
    # head the owner was shown.
    owner = owner_terminal()
    needs: list[str] = []

    def owner_only(why: str) -> None:
        if not owner:
            die(why, 1)
        needs.append(why)

    waiver = any(p.partition("=")[0] in WAIVABLE and p.partition("=")[2] == "waived" for p in pairs)
    waiver_head = pr_head(d) if waiver and d.get("pr") and owner else None
    updates, lens_updates, lens_waives = {}, {}, {}
    for p in pairs:
        k, _, v = p.partition("=")
        if k in OWNER_KEYS:
            owner_only(f"{k} is the owner's to set, from their own terminal")
        if k.startswith("lenses:"):
            rnd = k.split(":", 1)[1]
            if not rnd.isdigit():
                die(f"lenses:<round> needs a round number, got {k!r}")
            lens_updates[rnd] = [x for x in v.split(",") if x]
        elif k.startswith("waive:"):
            # GOO-827: the owner's waiver of one lens verdict on the head.
            owner_only("only the owner waives a lens verdict, from their own terminal")
            lens = k.split(":", 1)[1]
            if not re.fullmatch(r"[a-z]+", lens) or not v:
                die("waive:<lens>=<head> names a lens of the round and the head (7 to 40 hex), "
                    "or waive:<lens>=null")
            lens_waives[lens] = v
        elif k == "lease":
            die("use claim or release for the lease")
        elif k == "pr_review_changes" and v == "null":
            # The owner overrides a review's CHANGES (or waives the head instead).
            owner_only("only the owner clears pr_review_changes, from their own terminal")
            updates[k] = None
        elif k in HELPER_KEYS:
            die(f"{k} is kept by the helper" + ("; use adopt to move a job between Macs"
                                                if k == "home" else ""))
        elif k == "writers_pin":
            # GOO-906: whether the writer check applies to the job, as its home
            # Mac stored it. Every Mac follows it; only the owner changes it.
            owner_only(f"{k} is the owner's to set, from their own terminal")
            if v not in ("on", "off"):
                die("writers_pin takes `on` or `off`")
            # `off` is its own key: a 0.2.71 helper reads any writers_pin as on.
            updates["writers_pin"], updates["writers_off"] = ("on", None) if v == "on" else (None, True)
        elif k == "verify_reproducible":
            # The owner accepts that the pinned plan cannot be reproduced. The
            # answer holds for that plan only: a spec reopen re-pins.
            if v == "null":
                updates[k] = None
            elif v == "no":
                sha = (d.get("verify_pin") or {}).get("spec_sha")
                if not sha:
                    die("the job has no pinned verification plan (F decisions pins it)", 1)
                updates[k] = f"no:{sha}"
            else:
                die("verify_reproducible takes `no` or `null`")
        elif k == "verify_none_ok":
            # GOO-863 (4): the owner accepts Kind: none on a change to
            # backend/ or frontend/ source, for the pinned plan only.
            if v == "null":
                updates[k] = None
            elif v == "yes":
                sha = (d.get("verify_pin") or {}).get("spec_sha")
                if not sha:
                    die("the job has no pinned verification plan (F decisions pins it)", 1)
                updates[k] = f"yes:{sha}"
            else:
                die("verify_none_ok takes `yes` or `null`")
        elif k == "verify_review":
            if v not in (*VERIFY_REVIEWS, "null"):
                die(f"verify_review takes one of {', '.join(VERIFY_REVIEWS)} or null")
            updates[k] = None if v == "null" else v
        elif k == "overlap_ok":
            ids = [x.strip() for x in v.split(",") if x.strip()] if v != "null" else None
            if ids is not None and (not ids or not all(JOB_ID.fullmatch(x) for x in ids)):
                die("overlap_ok takes job ids, comma separated (overlap_ok=<id>[,<id>]), or null")
            updates[k] = list(dict.fromkeys(ids)) if ids else None
        elif k == "verify_ok" and v not in ("waived", "null"):
            die("verify_ok takes `waived` (the owner's waiver for the PR head) or `null`")
        elif k == "rebuild":
            # GOO-856: the job was abandoned for a narrow rebuild, so `claimable`
            # offers its issue again. Session and owner alike; the phase=abandoned
            # in the same call is checked after the loop.
            why = session_set_problem(d, k, v)
            if why:
                die(why, 1)
            updates[k] = True
        elif v == "waived" or (k == "pr_review" and v != "null"):
            # A waiver covers the PR head it was given for: new commits need a
            # new review and new screenshots.
            if k not in WAIVABLE or v != "waived":
                die("pr_review is recorded by `pr-review`; only the owner waives it "
                    "(`pr_review=waived`)", 1)
            owner_only(f"only the owner waives {k}, from their own terminal")
            if not d.get("pr"):
                die("waive once the PR exists: a waiver names the PR head", 1)
            updates[k] = f"waived:{waiver_head}"
        else:
            why = session_set_problem(d, k, v)
            if why:
                owner_only(why)
            if k == "hold" and v != "null" and owner:
                needs.append("the owner's hold")   # hold_by=owner: no session clears it
            if v.isdigit() and not v.isascii():
                die(f"{k}={v}: a number is written in ASCII digits (0-9)")  # GOO-868: int() raised
            updates[k] = int(v) if v.isdigit() else (None if v == "null" else v)
            if k == "hold":
                updates["hold_by"] = None if v == "null" else ("owner" if owner else "session")
    after = updates.get("phase", before)
    if job_state_ok(d) and not job_state_ok({**d, **updates}):
        # GOO-1074: such a value would be written, then refused on the next
        # read, and the job would be invisible to every command.
        die("set: a value here has a shape the helper does not read back as job state "
            "(for example digits where a commit id or a date goes); nothing changed", 1)
    if "model_builder" in updates and session_id():
        if (session_id() or "").startswith("codex-"):
            updates["builder_runtime"] = "codex"
        elif d.get("builder_runtime") == "codex":
            updates["builder_runtime"] = "claude"
    if updates.get("rebuild") and after != "abandoned":
        die("rebuild=yes goes with phase=abandoned", 1)
    if updates.get("phase") == "approve" and before in ACTIVE:
        check_saved_answers(d)
    if before not in ACTIVE and after in ACTIVE:
        die(f"job is {before}; use `reopen {job} --to {after}` to send it back", 1)
    if before == "escalated" and after not in ("escalated", *DONE):
        owner_only(f"an escalated job moves on only through `reopen {job}` or to "
                   f"{'/'.join(DONE)}")
    elif before == "pr-open" and after not in ("pr-open", *DONE) and waits_on_owner(d):
        # A [needs decision] PR waits on the owner like an escalation: a
        # move to blocked made `reopen` read it as no longer waiting.
        owner_only(f"job {job}'s [needs decision] PR waits on the owner's answer: it moves on "
                   f"only through `reopen {job}` or to {'/'.join(DONE)}")
    if before in DONE and after != before:
        owner_only(f"job is {before}: finished jobs stay finished; the owner decides otherwise")
    if ("round" in updates and after not in CLAIM_PHASES
            and str(updates["round"]) != str(d.get("round") or 0) and par_mode()[0] == "on"):
        # Final minors round (spec 3.2): the date pass of claim_problem
        # needs a job that has built (round 1 or more). In mode on a session
        # moves the round only in a gated phase or with a move into one, so
        # `F set phase=blocked round=1` cannot make a job that never left
        # the spec read as built. A round= that keeps the stored value
        # changes nothing and passes (close-out round, spec 3.2).
        owner_only(f"job {job} is {after}: in parallel mode on a session sets the round only in "
                   f"{', '.join(CLAIM_PHASES)}, or with phase=build")
    if lens_updates:
        for rnd, lenses in lens_updates.items():
            # GOO-827: a lens that wrote its verdict for the round stays in
            # the round's record; dropping it hid a CHANGES with no trace.
            dropped = [x for x in lenses_with_verdicts(d, rnd) if x not in lenses]
            if dropped:
                die(f"lenses:{rnd} drops {', '.join(dropped)}, which already wrote a verdict for "
                    f"round {rnd}; a verdict stays on record. Use the waiver instead: the owner runs "
                    f"`F set {job} waive:{dropped[0]}=<head>`, or `F resolve {job} --waive "
                    f"{','.join(dropped)} --to approve`, from their own terminal", 2)
        wt = Path(d.get("worktree") or "/nonexistent")
        files = changed_files(d) if wt.is_dir() else []
        mode = verify_mode()[0]
        if mode != "gate" and verify_recorded(d):
            die("this Mac's verify mode is weaker than the job's: a round of this job recorded "
                f"the verify lens and this Mac is `{mode}`; drive the job on a Mac in gate mode, "
                "or the owner sets this Mac's mode (F verify-mode gate --since <date>)", 1)
        if mode != "gate" and any(VERIFY_LENS in x for x in lens_updates.values()):
            die("the verify lens is recorded only in gate mode; record what `lenses` prints", 1)
        need = verify_needed(d, files)
        for rnd, lenses in lens_updates.items():
            probs = lens_problems(lenses, files, rnd, need_verify=need)
            if probs:
                die(probs[0] + "; record what `lenses` prints", 1)
    waive_lines: list[str] = []
    if lens_waives:
        # GOO-827: checked before the owner's prompt, which names each head.
        rnd = str(d.get("round") or 0)
        kept = dict(d.get("waived") or {})
        named = None
        for lens, v in lens_waives.items():
            if v == "null":
                kept.pop(lens, None)
                waive_lines.append(f"clear the waiver of the {lens} review")
                continue
            named = named or lens_waiver_head(d)
            why = lens_waiver_problem(d, lens, named)
            if why:
                die(f"waive:{lens}: {why}", 1)
            if not (re.fullmatch(r"[0-9a-f]{7,40}", v) and named.startswith(v)):
                die(f"waive:{lens}={v}: the job's head is {named[:9]}; a waiver names that head "
                    f"(waive:{lens}={named[:7]}, or the full sha)", 1)
            kept[lens] = {"head": named, "round": rnd, "at": stamp(), "by": "owner"}
            waive_lines.append(f"waive the {lens} review of round {rnd} on head {named}")
        updates["waived"] = kept or None
    away = d.get("home") not in (None, host())
    remote_abandon = owner and before in ACTIVE and after == "abandoned" and away
    if remote_abandon:
        # GOO-803: the owner closes an active job whose home Mac is off, from
        # any Mac, once no live session drives it there. Only the shared
        # document changes: home stays, so that Mac's gc cleans its own files.
        remote_abandon_check(d)
        updates.update(abandoned_by="owner", abandoned_on=host(), abandoned_home=d.get("home"),
                       finished=dt.datetime.now().isoformat(timespec="seconds"))
    if before in ACTIVE:
        if owner and lease_state(d) in ("other", "remote"):
            needs.append("another session's lease, or the job's home Mac")
        take_lease(d, owner=owner)
    if after != before and is_waiting(d) and par_mode()[0] == "on":
        # Fix round m56 (Step 6 review 1, minor 3; spec 4.6): no session
        # moves a waiting job out of its wait, so `F set phase=pr-open`
        # then `F reopen --to build` cannot pass the claim.
        owner_only(f"job {job} waits: only F wake sends it back")
    if after in CLAIM_PHASES and after != before:
        # Build step 6 (spec 3.2, appendix 8): the build needs a held claim
        # on the spec as it is now. Fix round m56 (Step 6 review 1, minor
        # 2): so do review, approve and pushed, from any phase.
        why = claim_problem(d, before, after, owner=False)
        if why and claim_problem(d, before, after, owner=True) is None:
            owner_only(why)
        elif why:
            die(why, 1)
    if needs:
        is_owner(d, f"PR head {waiver_head}" if waiver_head else "", *waive_lines)
    if before == "approve" and after in ("build", "review"):
        # The approver's verdict covered the old head: the next approve runs
        # it again (reopen archives the same way).
        archive_decision(JOBS / job, len(d.get("reopens") or []) + 1)
        d["decision"] = None
    closing = after == "abandoned" and queue_answer_closure(
        d, "rebuild" if updates.get("rebuild") else "abandoned")
    if (before == "pr-open" and (d.get("answered") or {}).get("deferred") is True
            and (any(v != "null" for v in lens_waives.values())
                 or str(updates.get("pr_review", "")).startswith("waived:"))):
        d["answered"].pop("deferred")
    if before == "escalated" and after != before:
        d.pop("asked_local", None)
    d.update(updates)
    for rnd, lenses in lens_updates.items():
        d.setdefault("lenses_round", {})[rnd] = lenses
    save(d)
    if closing:
        finish_answer_label(d)
    if remote_abandon:
        print(f"factory: job {job} abandoned from {host()}; nothing on {d.get('home')} was "
              f"touched. Commits never pushed are not deleted: they stay on {d.get('home')}'s "
              f"branch {d.get('branch') or 'factory/' + job}. When {d.get('home')} is back, its "
              "`F gc --apply` removes the job's worktree if it is clean and keeps the branch.",
              file=sys.stderr)
    print(json.dumps(d, indent=2))


def lenses_with_verdicts(d: dict, rnd) -> list[str]:
    """GOO-827: the lenses that wrote a verdict for round `rnd`: a review
    file in the job folder on this Mac, or a verdict the home Mac recorded."""
    folder = JOBS / d["id"] / f"round-{rnd}"
    found = ({f.stem.removeprefix("review-") for f in folder.glob("review-*.md")}
             if folder.is_dir() else set())
    found |= set((d.get("verdicts") or {}).get(str(rnd)) or {})
    return sorted(found)


def lens_waiver_head(d: dict) -> str:
    """GOO-827: the head a lens waiver names: the job's head on its home
    Mac (its reviews are there), which must also be its PR's head."""
    if d.get("home") not in (None, host()):
        die(f"job {d['id']} lives on {d.get('home')}, with its reviews: waive it there", 1)
    h = head(d)
    if d.get("pr"):
        on_pr = pr_head(d)
        if on_pr != h:
            die(f"PR #{d['pr']}'s head is {on_pr[:9]}, not the job's head {h[:9]}: someone pushed; "
                "nothing is waived", 1)
    return h


def lens_waiver_problem(d: dict, lens: str, h: str) -> str | None:
    """GOO-827: why the owner may not waive `lens` on head `h` now, or None:
    only a CHANGES of the job's round, on that head, by a lens the round
    recorded. The verify lens has its own waiver (verify_ok)."""
    rnd = str(d.get("round") or 0)
    if lens == VERIFY_LENS:
        return "the verify lens has its own waiver: verify_ok=waived"
    if lens not in ((d.get("lenses_round") or {}).get(rnd) or []):
        return f"round {rnd} recorded no {lens} review: nothing to waive"
    v, rh, _ = review_header(JOBS / d["id"] / f"round-{rnd}" / f"review-{lens}.md")
    if v != "VERDICT: CHANGES" or rh != h:
        return (f"the {lens} review of round {rnd} is {v.removeprefix('VERDICT: ') or 'missing'} "
                f"on {rh[:9] or '-'}, not CHANGES on the head {h[:9]}: nothing to waive")
    return None


def remote_abandon_check(d: dict) -> None:
    """Exit 3 when a live session still drives the job on its home Mac: it is
    abandoned there, or after the lease lapses. A lapsed or free lease passes."""
    if lease_state(d) != "other":
        return
    lease = d.get("lease") or {}
    until = dt.datetime.fromtimestamp(lease_expiry(d)).isoformat(timespec="minutes")
    die(f"job {d['id']} is leased by a live session on {lease.get('host') or d.get('home')} "
        f"until {until}; abandon it there, or after the lease lapses", 3)



def retire_answer(d: dict, *, keep_ask: bool = False, renewed: bool = True) -> None:
    """A flat comment has no ask identity. After a replacement even one
    we have never collected could predate it on a faster service clock."""
    old = d.pop("answered", None) or {}
    held = d.pop("reply_cutoff", None) or {}
    d.pop("answer_cleanup", None)
    if not (renewed or old or held):
        return
    scope = answer_scope(d)
    if d.get("asked_q"):
        # Bind the guard to the recorded question even during a file restore.
        scope["question"] = d["asked_q"]
    # An ordinary rework job has no decision thread. Keep optional notes
    # after its cutoff available even when a claim needed owner authority.
    d["reply_cutoff"] = {"scope": scope, "thread_only": waits_on_owner(d)}
    if keep_ask:
        # An interrupted resolution still owns the old ask time. Retire
        # pending local inputs through the time the branch moved too.
        until = max(time.time(), epoch(old.get("at")) or 0, epoch(held.get("at")) or 0)
        d["reply_cutoff"]["at"] = answer_time(until)


def renew_question(d: dict, question: str | None) -> str | None:
    """Start a fresh answer window while parked. Commit before posting so a
    lost response can retry the same thread with F answers --ask."""
    key = "escalated_at" if d["phase"] == "escalated" else "asked_at"
    if key == "asked_at":
        d.pop("escalated_at", None)  # answer_scope prefers the escalation time
    d[key] = dt.datetime.now(dt.timezone.utc).isoformat()
    # A decision tied to the old commit cannot be posted on the new PR.
    # Even after its file is repaired the worker must issue a fresh ask.
    problem = decision_problem(d) if waits_on_owner(d) else None
    if problem or not question:
        d.pop("asked_local", None)
        d["asked_q"] = None
    else:  # Keep the old hash when the question text changed during sync.
        d["asked_q"] = question
    retire_answer(d)
    save(d)
    if problem:
        die(problem, 1)
    return post_question(d) if question and not dialog_unavailable(d) and question_id(d) else None


def cmd_escalate(job: str, kind: str) -> None:
    """F escalate <job> POLICY|DEFECT|SENSITIVE: park an active or pr-open job
    as "escalated". decision.md must start with ESCALATE / KIND: <kind> and
    have a ## For the human section. The helper (not the session) flags the
    Linear issue (factory-escalated label, Todo state) before parking; a Linear
    write failure exits 4 with the job unchanged so the call can be retried.
    For a local, unheld job of the same kind, repair the flags or renew a
    changed or unrecorded ask. An interrupted terminal approval stays parked.
    Exit 5 if the PR branch is unreachable. Retry the check later.
    An unresolved branch conflict parks active work without offering a
    question and returns 1. A parked job stays unchanged in that case."""
    kind = kind.upper()
    if kind not in KINDS:
        die(f"kind must be one of {', '.join(KINDS)}")
    d = load(job)
    if d.get("phase") in ("escalated", "pr-open"):
        if d.get("hold"):
            die("The job is on hold. Leave its question parked.", 1)
        if d.get("home") not in (None, host()):
            die("Check the decision on the job's home Mac.", 1)

    def check_pr_head() -> str | None:
        # Reopening will check the published branch again. Do not ask
        # about an obsolete revision in the meantime or reset a worktree
        # while merely preparing a question.
        if kind not in ("POLICY", "DEFECT"):
            return None
        shared = d.get("decision")
        if shared is not None and not isinstance(shared, dict):
            if d["phase"] in PARKED:
                die("The job stays parked. Check the invalid shared decision before asking.", 1)
            die("Check the invalid shared decision before escalating.", 1)
        if d["phase"] == "escalated" and not dialog_consistent(d, refreshing=True):
            die(decision_problem(d) or "Restore the original decision.md before asking again.", 1)
        d.pop("asked_local", None)
        if not d.get("pr") or not d.get("pushed_head"):
            return None
        binding = dialog_binding(d)
        published = remote_head(d)
        if dialog_binding(d) != binding:
            die("The decision changed while checking the PR. Review it before asking again.", 1)
        if not published or not re.fullmatch(r"[0-9a-f]{40}", published):
            return "Check the missing or unverified PR branch before asking."
        # A prior reopen can already have recorded a new PR head while
        # decision.md still names the previous one. Check both on every ask.
        moved = published != d["pushed_head"]
        problem = decision_problem({**d, "pushed_head": published})
        stage = d.get("escalated_stage") if d["phase"] == "escalated" else d["phase"]
        if moved:
            if not d.get("worktree") or not Path(d["worktree"]).is_dir():
                return problem or (f"The PR moved to {published[:9]} with its worktree missing. Review the new "
                                   "revision from the owner's terminal. Do not reset the checkout.")
            local = local_rework_tip(d)
            if local != published:
                return problem or (f"The PR moved to {published[:9]}. Do not reset the checkout. Review the new "
                                   f"revision from the owner's terminal before retrying F escalate {job} {kind}.")
        elif stage in ACTIVE:
            local = local_rework_tip(d)
            if not local:
                return problem or "Check the unavailable local rework branch on the home Mac before asking."
            if local != published:
                # Unpublished work requires both a named tip and proof
                # that it descends from the unchanged published branch.
                if not problem:
                    return ("The decision does not name the current local rework. "
                            "Review the branch and decision before asking.")
                repo = local_rework_repo(d)
                if repo and is_ancestor(published, local, repo):
                    problem = decision_problem({**d, "phase": "escalated",
                                                "asked_local": {"pushed": published, "head": local}})
        if dialog_binding(d) != binding:
            die("The decision changed while checking the worktree. Review it before asking again.", 1)
        if problem:
            return problem
        if moved:
            d["pushed_head"] = published
            d.pop("retry_push", None)
        if stage in ACTIVE:
            d["asked_local"] = {"pushed": published, "head": local}
        return None

    def flag_issue() -> None:
        # The label indicates a pending decision. Only a reply can settle it.
        if not d.get("linear"):
            return
        binding = dialog_binding(d)
        try:
            STORE.add_label(d["linear"], ESCALATED_LABEL)
            STORE.set_state(d["linear"], "Todo")
        except StoreError as e:
            die(f"{e}; the job is unchanged ({d.get('phase')}): run `F escalate {job} {kind}` "
                "again", 4)
        if dialog_binding(d) != binding:
            die("The decision changed while flagging the issue. Review it before asking again.", 1)

    if d.get("phase") == "escalated":
        if resolving(d):
            # An interrupted terminal action owns the flags and the ask.
            die(f"Finish the interrupted F resolve {job} in the owner's terminal.", 1)
        # Repair missing flags without changing the recorded decision.
        if escalation_kind(d) != kind:
            die(f"job is escalated {escalation_kind(d) or 'unclassified'}, not {kind}", 1)
        question = chat_qhash(chat_question(d))
        if question_rewritten(d) or (ANSWER_NEEDS_ASKED_Q and not d.get("asked_q")
                                     and waits_on_owner(d)):
            # decision.md asks something else now, or (GOO-1083) the job was
            # asked before asked_q was recorded: a new ask. An answer to the
            # old question never counts for this one.
            if not question:
                die("decision.md needs a `## For the human` section", 1)
            if problem := check_pr_head():
                die(f"The job stays parked. {problem}", 1)
            flag_issue()
            settle_open_question(d)
            thread = renew_question(d, question)
            print(json.dumps({"id": job, "phase": "escalated", "kind": kind, "asked": d["escalated_at"],
                              **({"thread": thread} if thread else {})}))
            return
        flag_issue()
        print(json.dumps({"id": job, "phase": "escalated", "kind": kind, "flagged": d.get("linear")}))
        return
    if d.get("phase") not in ACTIVE and d.get("phase") != "pr-open":
        die(f"job is {d.get('phase')}; only an active or pr-open job escalates", 1)
    if d.get("phase") in ACTIVE:
        take_lease(d)
    dec = JOBS / job / "decision.md"
    text = dec.read_text() if dec.exists() else ""
    lines = text.splitlines() + ["", ""]
    if lines[0].strip() != "ESCALATE" or lines[1].strip() != f"KIND: {kind}":
        die(f"decision.md must start with `ESCALATE` then `KIND: {kind}`", 1)
    question = chat_qhash(section(text, "For the human"))
    if not question:
        die("decision.md needs a `## For the human` section", 1)
    spec = JOBS / job / "spec.md"
    needed = section(spec.read_text(), "Decisions needed") if spec.exists() else None
    if (d.get("phase") == "spec" and needed and kind != "SENSITIVE"
            and decision_kind(cited_rules(needed)) == "SENSITIVE"):
        die(f"spec.md's decisions cite {', '.join(cited_rules(needed))}: escalate SENSITIVE, "
            f"not {kind}", 1)
    renewed = waits_on_owner(d)
    previous = d.get("pushed_head")
    problem = check_pr_head()
    if problem and d["phase"] == "pr-open":
        die(f"The job stays parked. {problem}", 1)
    # Active work must still park when the branch itself is the problem.
    # Without a verified revision there is no question to answer yet.
    if question != chat_qhash(chat_question(d)):
        die("The decision changed or is unavailable. Check it before asking again.", 1)
    flag_issue()
    settle_open_question(d)
    d.update(phase="escalated", kind=kind, escalated_stage=d["phase"],
             escalated_at=dt.datetime.now(dt.timezone.utc).isoformat(),
             asked_q=None if problem else question)
    retire_answer(d, renewed=renewed or previous != d.get("pushed_head"))
    if not d.get("asked_at"):
        d["asked_at"] = stamp()
    grant = active_repair_grant(d)
    # Parking still stops the job. A build or review interruption leaves
    # unused rounds available after an ordinary, owner-authorized reopen.
    if grant and not (kind == "DEFECT" and d["escalated_stage"] in ("build", "review")
                      and len(grant["uses"]) < grant["rounds"]
                      and rework_spec(job)[0] == grant["spec_sha"]):
        grant["invalidated_at"] = stamp()
    escalated_attempt = d.copy()
    save(d)
    timing_event("owner-escalated", escalated_attempt)
    if problem:
        die(f"The job is parked without a question. {problem}", 1)
    thread = post_question(d) if not dialog_unavailable(d) and question_id(d) else None
    print(json.dumps({"id": job, "phase": "escalated", "kind": kind,
                      "stage": d["escalated_stage"], **({"thread": thread} if thread else {})}))


def escalation_kind(d: dict, *, local: bool = True) -> str | None:
    """POLICY, DEFECT or SENSITIVE for an escalated job (or one parked after
    it), else None. Jobs escalated before 2026-11-24 carry the kind only on
    decision.md line 2."""
    if d.get("kind"):
        return d["kind"]
    shared = d.get("decision")
    if isinstance(shared, dict) and shared.get("kind") in KINDS:
        return shared["kind"]
    if not local:
        return None
    dec = JOBS / d["id"] / "decision.md"
    lines = dec.read_text().splitlines()[:2] if dec.exists() else []
    m = re.fullmatch(r"KIND:\s*(\w+)", lines[1].strip()) if len(lines) > 1 else None
    kind = m.group(1).upper() if m else None
    if kind not in KINDS and d.get("phase") == "pr-open" and d.get("asked_at"):
        return "POLICY"   # the PR asked one (F push), whatever decision.md says now
    return kind if kind in KINDS else None


def authorizing_resolution(d: dict) -> bool:
    """Only the reopen within this authenticated F resolve has the terminal grant."""
    return resolving(d) and _OWNER_GRANT.get("job") == d["id"]


def sync_worktree(d: dict, *, authorized_tip: str | None = None) -> str | None:
    """Before rework on a job the factory pushed, bring the worktree to the PR
    branch's head: someone may have pushed on top of it, or the owner may have
    reset it. Rework then builds on what the PR holds and never republishes
    commits the owner removed. Dies when the worktree holds work that was
    never pushed while the branch moved."""
    wt = Path(d.get("worktree") or "/nonexistent")
    if not d.get("pushed_head") or not wt.is_dir():
        return None
    remote = remote_head(d)
    if not remote:
        die(f"branch {d['branch']} is gone from GitHub; the owner decides what happens next", 1)
    local = head(d)
    if authorizing_resolution(d) and (remote != d["resolve"].get("head") or local != remote):
        die("The job branch changed during resolution. Review it before retrying.", 1)
    # Worktree setup can fast-forward to a new published revision. Record
    # that move below so reopen retires the old authorization immediately.
    if authorized_tip and local != authorized_tip and not (local == remote != d["pushed_head"]):
        die("The local rework changed after authentication. Review it before reopening.", 1)
    if (not authorized_tip and remote == d["pushed_head"] and (d.get("asked_local") or active_pr_rework(d))
            and current_answer(d) and (d.get("asked_local") or {}).get("head", remote) != local):
        die("The local rework changed. Review the current decision before reopening.", 1)
    if remote == local:
        d["pushed_head"] = remote
        return None
    tracking = f"refs/remotes/origin/{d['branch']}"
    git("fetch", "origin", f"+refs/heads/{d['branch']}:{tracking}", "--quiet", cwd=wt, net=True)
    # Fetch can observe a newer PR or finish after local rework moved.
    # Retry with fresh evidence before any reset or answer consumption.
    if git("rev-parse", "--verify", tracking, cwd=wt) != remote or head(d) != local:
        die("The PR or local branch changed during fetch. The job is still parked. Retry the reopen.", 5)
    if remote == d["pushed_head"] and is_ancestor(remote, local, wt):
        # The PR branch is where the factory left it and the worktree is only
        # ahead (rework committed, not pushed yet): nothing to bring in.
        return None
    if git("status", "--porcelain", cwd=wt):
        die("the worktree has uncommitted changes and the PR branch moved; settle it by hand", 1)
    if local != d["pushed_head"] and not is_ancestor(local, remote, wt):
        die(f"the worktree holds commits that were never pushed ({local[:9]}) and the PR "
            f"branch moved to {remote[:9]}; settle it by hand", 1)
    # Nothing unpushed is lost: the worktree is clean and its commits are on
    # GitHub, or in the PR's history.
    git("reset", "--keep", remote, cwd=wt)
    d["pushed_head"] = remote
    return f"worktree moved from {local[:9]} to the PR head {remote[:9]}"


def preflight_rework(d: dict, *, new_rework: bool) -> tuple[str, str]:
    """Refuse known conflicts before authenticating a PR rework decision.
    This only reads references. The authorized sync must check them again."""
    local = local_rework_tip(d)
    if not local:
        die(rework_path_problem(d, diagnose=True)
            or "Verify the local job branch and worktree before authorizing a decision.", 1)
    published = remote_head(d)
    if not published:
        die("The PR branch is missing. Review the local rework before requesting authorization.", 1)
    stable = published == d["pushed_head"]
    if (stable and not new_rework and current_answer(d)
            and local != (d.get("asked_local") or {}).get("head", published)):
        die("The local rework changed. Review the branch before requesting authorization.", 1)
    if local not in (d["pushed_head"], published):
        repo = local_rework_repo(d)
        if not repo:
            die("Verify the local job branch and worktree before authorizing a decision.", 1)
        # Unpublished work must build on a stable PR. A changed PR must
        # include that work. Missing objects are not proof of divergence.
        older, newer = (published, local) if stable else (local, published)
        ancestry = _git_run(["--no-replace-objects", "merge-base", "--is-ancestor", older, newer],
                            repo, errors="replace", env=dict(ro_call_env(repo) or os.environ, GIT_NO_LAZY_FETCH="1"))
        if ancestry.returncode == 1:
            reason = ("The local rework is behind the PR or has diverged from it." if stable else
                      "The new PR revision does not include the local rework.")
            die(f"{reason} Review the branch before authorizing.", 1)
    return local, published


def saved_answer_set(d: dict) -> str:
    """The ordered digests verified on the home Mac, without any answer text."""
    digests = [row.get("answer_sha") for row in d.get("reopens") or []]
    return hashlib.sha256(json.dumps(digests).encode()).hexdigest()


def saved_answer_problem(d: dict, *, replacing: bool = False, local: bool = True) -> str | None:
    """GOO-1157: verify *every* answer the approver can read, including
    copies made for build rework. A later ask can replace d["answered"],
    but never the digest in that answer's own reopen record. A failed
    reopen may have written the next slot before saving its record. Only
    a retry about to replace that slot may ignore it. Remote evidence
    must still have the complete digest history before checking approval."""
    problem = ("Cannot verify a saved owner answer. Restore the original numbered answers on the "
               "home Mac. If the reopen predates verification, ask the owner to review the job.")
    history = d.get("reopens") or []
    expected = {}
    for k, row in enumerate(history, 1):
        name = f"answers-{k}.md"
        if "answer_sha" in row:
            if not isinstance(row["answer_sha"], str) or not re.fullmatch("[0-9a-f]{64}", row["answer_sha"]):
                return problem
            expected[name] = row["answer_sha"]
        elif (row.get("note") == name or row.get("answered")
              or (row.get("from") == "escalated" and row.get("note"))):
            # A written terminal decision can have answered=False. That flag
            # only records whether the collector supplied the answer.
            return problem
    if not local:
        return None
    try:
        fd = _local_job_fd(d["id"])
    except FileNotFoundError:
        return problem if expected else None
    except (OSError, ValueError, RuntimeError):
        return problem
    try:
        names = {n for n in os.listdir(fd) if n.startswith("answers-") and n.endswith(".md")}
        if replacing:
            names.discard(f"answers-{len(history) + 1}.md")
        if names != expected.keys():
            return problem
        for name, digest in expected.items():
            raw = _artifact_raw(fd, name, complete=True)
            if raw is None or hashlib.sha256(raw).hexdigest() != digest:
                return problem
    except OSError:
        return problem
    finally:
        os.close(fd)
    return None


def check_saved_answers(d: dict, *, replacing: bool = False) -> None:
    if problem := saved_answer_problem(d, replacing=replacing):
        die(problem, 1)


def cmd_reopen(job: str, argv: list[str]) -> None:
    """Send a parked job back: CI or review rework on an open PR (--to build),
    a fresh review of commits pushed to its PR outside the factory (--to
    review), an owner's answer to a [needs decision] PR (--to approve), or an
    owner's answer to an escalation. For an escalated job --to may be left
    out: return to spec when it stopped there, to the approver on a
    confirmed clean push retry, otherwise to build with the answer."""
    to, note = flag(argv, "--to"), flag(argv, "--note")
    d = load(job)
    ph = d.get("phase")
    default_target = to is None
    if to is None and ph == "escalated":
        stage = d.get("escalated_stage")
        to = "spec" if stage == "spec" or (stage is None and not d.get("round")) else "build"
    if to not in ("spec", "build", "review", "approve"):
        die("usage: reopen <job> [--to spec|build|review|approve] [--note FILE]")
    if ph not in PARKED:
        die(f"job is {ph}; only pr-open, escalated or blocked jobs reopen", 1)
    if is_waiting(d) and par_mode()[0] == "on":
        die(f"job {job} waits: only F wake sends it back", 1)
    # Reuse the exact artifact the collector produced. Never pick an
    # arbitrary answers.md left behind by an older question.
    rec = d.get("answered") or {}
    artifact = JOBS / job / "answers.md"
    if not note and rec.get("sha") and waits_on_owner(d) and to != "review" and current_answer(d):
        note = str(artifact)
    # GOO-907: the note is read once, here, and the reopen writes those
    # bytes: a file changed later, or during the owner's prompt, changes
    # nothing. A session is refused each owner-only step where it meets it,
    # as before; a terminal (owner_terminal) collects them in `needs` and is
    # asked once (is_owner; refused: exit 1), after every check, before
    # anything changes. A reopen with no such step asks nothing.
    note_raw = None
    if note:
        try:
            note_raw = Path(note).read_bytes()
        except FileNotFoundError:
            pass   # refused below, where it always was
        except OSError as e:
            die(f"note file {note} cannot be read ({e.strerror or e})")
    note_sha = hashlib.sha256(note_raw).hexdigest() if note_raw is not None else None
    owner = owner_terminal()
    needs: list[str] = []

    def owner_only(why: str) -> None:
        if not owner:
            die(why, 1)
        needs.append(why)

    if to in CLAIM_PHASES:
        # Fix round m56: a reopen is a way into the gated phases too. An
        # escalation that stopped in the spec never claimed: it reads as a
        # move out of spec.
        src = "spec" if ph == "escalated" and d.get("escalated_stage") == "spec" else ph
        why = claim_problem(d, src, to, owner=False)
        if why and claim_problem(d, src, to, owner=True) is None:
            owner_only(why)
        elif why:
            die(why, 1)
    if d.get("hold"):
        die(f"job is on hold: {d['hold']}. Never clear a hold to get past this; report it.", 1)
    if d.get("home") not in (None, host()):
        die(f"job {job} lives on {d.get('home')}, with its files and worktree: reopen it there", 1)
    if active_pr_rework(d) or first_push_recovery(d) or resolving(d):
        if problem := rework_path_problem(d):
            die(problem, 1)
    kind = escalation_kind(d)
    terminal_decision = kind == "SENSITIVE" or (ph == "escalated" and kind not in ("POLICY", "DEFECT"))
    if terminal_decision:
        # Only the owner sends a SENSITIVE or unclassified escalation back,
        # from whatever parked phase it reached, and the approver needs their
        # decision in writing.
        owner_only("SENSITIVE or unclassified escalations reopen only from the owner's own "
                   "terminal")
        if not note or (note_raw is not None and not note_raw.strip()):
            die("write your decision to a file and pass it with --note: the approver reads it", 1)
        if note_raw is not None and chat_only(note_raw.decode(errors="replace")):
            # Fix round 4 (design review D-e): chat-tier answers never decide
            # a SENSITIVE escalation.
            die("that note holds only answers given in chat (`(from chat)`); a SENSITIVE "
                "escalation needs your decision written in the note yourself", 1)
    if to == "spec" and d.get("pr"):
        die("the job already has a PR; reopen --to build or --to approve", 1)
    if to == "review" and (ph != "pr-open" or not d.get("pr")):
        die("--to review re-reviews new commits on an open PR; this job has none", 1)
    if to in ("build", "review") and not note:
        if ph == "escalated" and not owner:
            die(f"{kind} needs the current answer recorded by F answers {job}", 1)
        next_is("fix_input")
        die(f"reopen --to {to} needs --note with the reason", 1)
    if note and note_raw is None:
        die(f"note file {note} not found")
    collected = bool(note_sha and note_sha == rec.get("sha"))
    answered = collected and current_answer(d)
    # Rework notes with this section also become answers-<n>.md below.
    # A copied artifact can outlive the receipt retired by a fresh ask.
    answer_note = note_raw is not None and b"## The owner answered" in note_raw
    if ph in ("pr-open", "blocked") and not answered and (collected or answer_note):
        if (ph == "pr-open" and not collected and current_answer(d)
                and (to == "approve" or (to == "build" and Path(note).absolute() == artifact.absolute()))):
            owner_only("an edited decision needs the owner's terminal")
        else:
            die(question_refresh(d) or "The collected note is stale. Use a current rework note.", 1)
    retry_approval = False
    if ph == "escalated":
        retry = d.get("retry_push")
        retry_approval = (default_target and answered
                          and kind == "DEFECT" and d.get("escalated_stage") == "approve"
                          and not d.get("waived") and not d.get("review_rework")
                          and isinstance(retry, dict) and retry.get("answer_sha") == note_sha
                          and retry.get("round") == d.get("round")
                          and bool(retry.get("head")))
        if retry_approval:
            # Even the first push can lose its checkout before a retry.
            # Verify the retained branch before setup can recreate it.
            missing = not d.get("worktree") or not Path(d["worktree"]).is_dir()
            on_pr = active_pr_rework(d)
            tip = local_rework_tip(d) if missing or on_pr else head(d)
            if missing and not on_pr and tip != retry["head"]:
                die(rework_path_problem(d, diagnose=True)
                    or "Restore the reviewed job branch on the home Mac before retrying the first push.", 1)
            retry_approval = tip == retry["head"]
            if retry_approval:
                to = "approve"
        why = resolve_order_problem(d, to)
        if why:
            die(why, 1)
        if resolving(d) and _OWNER_GRANT.get("job") != job:
            owner_only(f"finish the interrupted F resolve {job} from the owner's terminal")
    # A session needs the collected reply for either escalation, even if
    # someone cleared the label. Explicit PR CI/review rework is separate.
    decision = waits_on_owner(d) and (ph == "escalated" or to == "approve" or answered
                                      or (note and Path(note).absolute() == artifact.absolute()))
    if decision and not answered:
        owner_only(f"{kind} needs the current answer recorded by F answers {job}")
        terminal_decision = True
        if not note_raw or not note_raw.strip():
            die("write your decision and pass it with --note", 1)
    if decision and rec.get("deferred") and current_answer(d):
        owner_only("this answer was deferred; wait for a new decision or waiver")
    # A CI or review rework of a [needs decision] PR that does not carry the
    # owner's answer leaves its question open (open_question). The owner's
    # own reopen carries their decision instead. A session never reworks
    # past an answer the owner gave: it reopens with that answer, and a
    # deferred one waits for a new decision.
    open_q = ph == "pr-open" and to in ("build", "review") and waits_on_owner(d) and not answered
    if open_q and current_answer(d):
        owner_only("this answer was deferred; wait for a new decision or waiver"
                   if rec.get("deferred") else
                   f"the owner answered the PR's question: reopen with the answer F answers {job} "
                   f"recorded (--note {artifact})")
    if open_q and owner:
        needs.append(f"rework job {job}'s [needs decision] PR on your decision, in the note")
        terminal_decision = True
        open_q = False
    cleanup = bool((decision or (ph == "escalated" and kind == "SENSITIVE"))
                   and d.get("linear") and not resolving(d))
    rnd, cap = d.get("round", 0), d.get("max_rounds", MAX_ROUNDS)
    # Rules the owner delegated (2026-11-29): the owner's answer on a
    # [needs decision] PR that the factory built on a recommended option, or
    # that carries the cross-model dissent at the cap, may ask for another
    # option or a fix. That rework gets one round past the cap, once per job.
    dis = (d.get("xmodel_dissent") or {}).get(str(rnd)) or {}
    # Only the owner's answer opens it: the PR still asks (decision ESCALATE),
    # and the note is the answers.md whose answer F answers recorded.
    owner_round = (to == "build" and ph == "pr-open" and rnd >= cap and not d.get("answer_round")
                   and waits_on_owner(d) and answered
                   and (owner_answered_after(d, d.get("provisional"))
                        or (dis.get("head") == d.get("pushed_head")
                            and owner_answered_after(d, dis))))
    if to in ("build", "review") and rnd >= cap and ph != "escalated" and not owner_round:
        next_is("escalate")
        die(f"round cap {cap} reached; escalate instead of reworking", 1)
    rework_head = d.get("pushed_head") if ph == "pr-open" and to == "build" else None
    if rework_head and rework_head in (d.get("reworked_heads") or []):
        next_is("escalate")
        die(f"head {rework_head[:9]} went back for rework once already and came back unchanged; "
            "escalate it instead of reworking it again", 1)
    # A plain owner decision is also an answer. Unrelated owner checks
    # (such as a claim exception) do not turn CI rework into a decision.
    saves_answer = note_raw is not None and (to in ("approve", "spec") or answer_note
                                           or answered or terminal_decision)
    if saves_answer:
        if not answered and not needs:
            owner_only("only a current collected reply or an authenticated owner note may be saved as an answer")
        if len(note_raw) > 4 * DOC_MAX:
            die("The answer is too large to verify. Supply a shorter decision.", 1)
    check_saved_answers(d, replacing=saves_answer)
    binding = dialog_binding(d) if needs else None
    # Bind a distinct terminal note to the exact local revision. Missing
    # local evidence cannot be replaced with a new branch from origin.
    authorized_tip = None
    moved_pr = ""
    new_rework = bool(needs and decision and to == "build" and not answered)
    # Clearing a waiver can send an interrupted resolution back to build.
    # Even old jobs without a recorded stage must show the actual local tip.
    interrupted_build = resolving(d) and to == "build" and d.get("pushed_head")
    if interrupted_build or (active_pr_rework(d) and not resolving(d)):
        # This includes a written SENSITIVE decision. It still requires
        # the terminal and never obtains authority from a chat reply.
        if needs:
            authorized_tip, published = preflight_rework(d, new_rework=new_rework)
            if published != d["pushed_head"]:
                moved_pr = f"PR moved to {published}. Synchronize only. A fresh decision is required."
        elif answered:
            # Setup can fast-forward a rewound branch and hide the mismatch.
            # A checkout already on the new PR may only refresh the question.
            local = local_rework_tip(d)
            if not local:
                die(rework_path_problem(d, diagnose=True)
                    or "Verify the local job branch on the home Mac before reopening.", 1)
            if local != (d.get("asked_local") or {}).get("head", d["pushed_head"]):
                if local == d["pushed_head"] or remote_head(d) != local:
                    die("The local rework changed. Review the branch before reopening.", 1)
                moved_pr = f"PR moved to {local}. A fresh decision is required."

    def check_authorization() -> None:
        if binding and binding != dialog_binding(d):
            die("The decision changed. Check it before reopening.", 1)
        if authorized_tip and local_rework_tip(d) != authorized_tip:
            die("The local rework changed after authentication. Review it before reopening.", 1)

    previous = d.get("pushed_head")
    approval = to == "approve" and resolving(d)
    first_retry = to == "approve" and first_push_recovery(d)
    reviewed_head = ""
    if needs and to == "approve" and d.get("worktree") and Path(d["worktree"]).is_dir():
        check_retry_clean(d)
    if approval and not authorizing_resolution(d):
        # A separate owner command may synchronize a changed PR, but
        # the old waiver never covers unpublished work on this Mac.
        expected = previous or d["resolve"].get("head")
        if previous:
            # The directory may be gone. Read the retained branch before
            # asking, then let setup reattach that branch under the grant.
            local = local_rework_tip(d)
            if not local:
                die("Restore the reviewed local job branch on the home Mac before reopening.", 1)
            published = remote_head(d)
            if not published:
                die("Restore the published job branch before reopening.", 1)
            if local not in (previous, published):
                die("The reviewed branch moved. Review the local commit before retrying.", 1)
            if published != previous:
                moved_pr = f"PR moved to {published}. Synchronize only. A fresh decision is required."
        else:
            if not expected or head(d) != expected:
                die("The reviewed branch moved. Review the local commit before retrying.", 1)
            check_resolve_publication(d, expected)
            reviewed_head = f"reviewed head {expected}"
    elif needs and first_retry and not approval:
        expected = d["retry_push"].get("head")
        if not expected or local_rework_tip(d) != expected:
            die("Restore the reviewed job branch before authorizing this retry.", 1)
        check_resolve_publication(d, expected)
        reviewed_head = f"reviewed head {expected}"
    if needs:
        is_owner(d, f"note sha256 {note_sha}" if note_sha else "", reviewed_head,
                 f"local rework {authorized_tip}" if authorized_tip else "", moved_pr)
        check_authorization()  # Before changing a worktree.
    # Synchronization can change the recorded PR head even when this Mac
    # already has the new commits. Never spend the extra round on a refusal.
    # A first push has no published revision to synchronize. Keep it
    # pinned even for an explicit reopen after an interrupted waiver.
    pinned = None
    if first_retry or (approval and (not previous or authorizing_resolution(d))):
        pinned = (d["resolve"] if resolving(d) else d["retry_push"]).get("head")
        if not pinned:
            die("The reviewed revision is missing. Check the job before reopening.", 1)
        ensure_worktree(d, retry_head=pinned)
    else:
        ensure_worktree(d)
    # Only a separate rework instruction can supersede a previously
    # answered revision. Approval keeps the original revision check.
    if authorized_tip and new_rework:
        synced = sync_worktree(d, authorized_tip=authorized_tip)
    else:
        synced = sync_worktree(d)
    if previous != d.get("pushed_head") and (needs or resolving(d) or answered):
        print(f"The PR moved to {d['pushed_head'][:9]}. The previous decision no longer applies.",
              file=sys.stderr)
        d.pop("retry_push", None)
        d.pop("asked_local", None)
        # Synchronization only advances the recorded revision after putting
        # this checkout on that commit. Bind a replacement ask to it too.
        if active_pr_rework(d) and kind in ("POLICY", "DEFECT") and not resolving(d):
            d["asked_local"] = {"pushed": d["pushed_head"], "head": d["pushed_head"]}
        if needs or resolving(d):
            # Authentication was bound to the old revision. Do not carry
            # it forward or replace an interrupted resolution's ask time.
            if resolving(d) or kind == "SENSITIVE" or not waits_on_owner(d):
                retire_answer(d, keep_ask=True)
                save(d)
            else:
                renew_question(d, None if question_changed(d) else d.get("asked_q"))
            die("The job is still parked. Review the new head from the owner's terminal.", 1)
        if decision:
            # GOO-1083. Preserve the original hash if the file changed
            # during sync. An edited question still needs an explicit ask.
            renew_question(d, rec["scope"].get("question"))
            die(f"The question is asked again on the new head. Wait for F answers {job}.", 1)
        # The reply was an optional rework note. An ordinary PR must stay
        # ordinary. Keep its digest to recognize a retry of the stale note.
        rec["deferred"] = True
        until = max(time.time(), epoch(rec.get("at")) or 0)
        d["reply_cutoff"] = {"scope": answer_scope(d), "at": answer_time(until)}
        save(d)
        die("Use a rework note for the current PR head.", 1)
    if moved_pr:
        # The PR moved back. A sync-only step cannot apply an old decision.
        die("The PR changed again during synchronization. Check the current revision before reopening.", 1)
    check_authorization()  # Recheck local files after synchronization.
    # Reading a surviving branch is enough to ask. Applying either a
    # reply or a terminal note needs the checkout reattached above.
    if (authorized_tip or (answered and d.get("asked_local"))) and (
            not d.get("worktree") or not Path(d["worktree"]).is_dir()):
        die("The local rework changed or is unavailable. Retry reopening on the home Mac.", 1)
    if answered and active_pr_rework(d):
        if problem := question_refresh(d):
            die(problem, 1)
        if not d.get("asked_local") and head(d) != d["pushed_head"]:
            die("Review the local rework before reopening.", 1)
    if answered and not current_answer(d):
        die(f"Job {job}'s decision changed during reopen. Check F answers {job} again.", 1)
    d["home"] = host()
    if owner_round:
        d["answer_round"] = rnd
    if pinned and (problem := rework_path_problem(d, diagnose=True)):
        die(problem, 1)
    reviewed = pinned or (previous if approval else None)
    if not reviewed and retry_approval:
        reviewed = retry["head"]
    if reviewed and head(d) != reviewed:
        die("the reviewed head moved during reopen; check the branch before retrying", 1)
    if to == "approve":
        check_retry_clean(d)
    d.pop("retry_push", None)
    # Fix round m56 (Step 6 review 1, minor 6; spec 5.4): in mode on the
    # port repair and the save run inside parallel.lock, as F init and
    # F wake pick, and a busy lock exits 5 before anything is written.
    # Mode off and shadow: no lock, as today.
    import contextlib
    with (par_lock() if par_mode()[0] == "on" else contextlib.nullcontext()):
        if rework_head:   # GOO-907: checked above, before the owner's prompt
            d.setdefault("reworked_heads", []).append(rework_head)
        folder = JOBS / job
        reopens = d.setdefault("reopens", [])
        k = len(reopens) + 1
        unreviewed = (ph == "escalated" and rnd >= 1
                      and str(rnd) not in (d.get("lenses_round") or {}))
        if to in ("build", "review") and unreviewed:
            # It escalated before this round was reviewed (a blocked build): the
            # round was never used, so the rework continues it. The owner's answer
            # joins that round's rework note.
            dest = folder / f"rework-{rnd}.md"
        elif to in ("build", "review"):
            if rnd >= cap:
                d["max_rounds"] = rnd + 1  # escalated: the owner sanctioned one more round
            d["round"] = rnd + 1
            dest = folder / f"rework-{d['round']}.md"
        elif to == "spec":
            d["round"] = 0
            dest = folder / f"answers-{k}.md"
        else:
            dest = folder / f"answers-{k}.md"
        if note_raw is not None and to in ("build", "review"):
            # GOO-907: always the bytes read before the checks, never the
            # path again: the note may have changed, or become a link to
            # this very file, since.
            if unreviewed and dest.exists():
                # GOO-868: a rerun after a failed save appends nothing twice;
                # nor does a note that is this rework file itself.
                text, old = note_raw.decode(), dest.read_text().rstrip()
                block = "\n\n## After the escalation\n\n" + text
                if old != text.rstrip():   # else the note is this file: left as it is
                    dest.write_text(old + "\n" if old.endswith(block.rstrip()) else old + block)
            else:
                dest.write_bytes(note_raw)
        if saves_answer:
            safe_write(JOBS.resolve(), f"{job}/answers-{k}.md", note_raw)
        inventory = all_jobs()
        if any(o.get("port") == d.get("port") and o.get("phase") in ACTIVE and o["id"] != job
               for o in inventory):
            d["port"] = allocate_port(job)
        if open_q:
            # A CI or review rework of a [needs decision] PR before the owner
            # answered: the question stays open, so the next APPROVE needs
            # an owner answer given after it was asked (provisional_problem),
            # and after any answer already on record, which this rework
            # did not take.
            asked = answer_scope(d)["asked"] or stamp()
            if (epoch(rec.get("at")) or 0) > (epoch(asked) or 0):
                asked = rec["at"]
            d["open_question"] = {"asked": asked, "kind": kind}
        elif answered or (needs and ph == "pr-open"):
            # The owner's answer, or their own authenticated reopen of the
            # PR, settles the question.
            d.pop("open_question", None)
        reopens.append({"from": ph, "to": to,
                        "note": dest.name if (note or to in ("build", "review")) else None,
                        "at": dt.datetime.now().isoformat(timespec="seconds"),
                        **({"answer_sha": note_sha} if saves_answer else {}),
                        **({"answered": answered} if ph == "escalated" else {})})
        check_saved_answers(d)
        d["phase"], d["lease"] = to, None
        d["decision"] = None
        stale = ("kind", "escalated_stage", "escalated_at", "asked_local")
        if to in ("approve", "spec") or ph == "escalated" or answered:
            # The answers are consumed. A CI or review rework of an open PR keeps
            # the ask: the owner may answer while it runs.
            stale += ("asked_at", "asked_q", "reply_cutoff")
        if to != "approve":  # the code may change: reviews and screenshots of the old head lapse
            stale += ("pr_review", "pr_review_changes", "screenshots", "verify_ok", "verify_shots",
                      "waived")
        if to == "spec":  # a new spec: the next `F decisions` pins its plan again
            stale += ("verify_pin", "verify_reproducible", "verify_none_ok")
            if d.get("review_rework"):
                d["review_rework"]["invalidated_at"] = stamp()
        for key in stale:
            d.pop(key, None)
        moved: list[str] = []
        retired: list[str] = []
        if to == "spec":
            # Gap N1, review minors: the old spec's rounds are set aside before
            # the save, so a failed move leaves the job parked as it was and a
            # retry of this reopen finishes the move (same k: nothing was saved).
            archive_round_state(d, k)
            try:
                set_aside_rounds(folder, k, moved)
                retire_verify_records(job, k, retired)
            except OSError as e:
                left = sorted(p.name for p in folder.glob("round-*")
                              if p.is_dir() and re.fullmatch(r"round-\d+", p.name))
                recs = verify_records_left(job)
                die(f"reopen --to spec could not set the old rounds aside: {e}. Nothing was saved: "
                    f"the job is still {ph}. Moved: {', '.join(moved + retired) or 'none'}; still in "
                    f"place: {', '.join(left) or 'none'} (in {folder})"
                    + (f", verify records {', '.join(recs)} (in {VERIFY_PRIV})" if recs else "")
                    + f". Fix the cause and run the reopen again, or move each round folder to "
                    f"round-<N>.pre-respec-{k}/ by hand first.", 1)
        if cleanup:
            queue_answer_label(d, applied=answered)
        archived = archive_decision(folder, k)
        try:
            save(d)
        except (SystemExit, OSError):
            # A refused save leaves the parked question available for retry.
            if archived and not (folder / "decision.md").exists() and archived.exists():
                archived.replace(folder / "decision.md")
            raise
    if cleanup:
        finish_answer_label(d, jobs=inventory)
    print(json.dumps(with_next({"id": job, "phase": to, "round": d.get("round"),
                                "note": reopens[-1]["note"], **({"synced": synced} if synced else {}),
                                **({"set_aside": moved} if moved else {}),
                                **({"verify_set_aside": retired} if retired else {})}, "continue")))


def resolve_order_problem(d: dict, to: str) -> str | None:
    """GOO-827: the owner steps that ship an escalated job's head as it is
    work only in one order: the waivers, the `Owner:` answer, `F answers`,
    `F reopen --to approve`, and only then the label off. `F resolve` runs
    them so. Two wrong orders show in the job, and its reopen refuses them,
    naming `F resolve`:
    - a waiver over the head's CHANGES stands (pr_review over the Claude
      Code review's, or a lens waiver of the round), and the reopen goes
      anywhere but approve (the label came off first, and the loop's own
      reopen, with no `--to`, sends the job to the next build round, which
      drops the waiver). A screenshots or verify_ok waiver answers no
      CHANGES, so it does not count here;
    - the reopen goes to approve, and a CHANGES on the head that nothing
      waives would send it back (a Claude Code review's: the review loop
      reopens it to build at the cap; a lens's: F push refuses), so it
      escalates again. The waiver had to come first."""
    job, h = d["id"], d.get("pushed_head")
    rnd = str(d.get("round") or 0)
    rec = d.get("resolve") or {}

    def clear(held: list) -> str:
        return " ".join(f"{x}=null" if x in WAIVABLE else f"waive:{x}=null" for x in held)

    if (to != "approve" and h and rec.get("head") == h
            and rec.get("escalated_at") == d.get("escalated_at")):
        # M1 (review of #99): an F resolve of this escalation stopped part
        # way. Its waivers may include screenshots or verify_ok, which the
        # rule below does not see; while any of them stands, only the same
        # F resolve finishes it (or the owner clears them to rework).
        held = [w for w in rec.get("waive") or []
                if (d.get(w) == f"waived:{h}" if w in WAIVABLE else lens_waived(d, w, h, rnd))]
        if held:
            return (f"job {job}: the owner's `F resolve {job} --waive {','.join(rec['waive'])} "
                    f"--to approve` of this escalation stopped part way; a reopen --to {to} "
                    f"drops its waiver of {', '.join(held)} and starts the next round. The owner "
                    "runs the same F resolve again from their own terminal to finish it; to rework "
                    f"the job instead, the owner clears the waiver first (F set {job} {clear(held)})")
    if to != "approve":
        held = (["pr_review"] if h and d.get("pr_review") == f"waived:{h}"
                and d.get("pr_review_changes") == h else []) + sorted(lens_waivers(d))
        if not held:
            return None
        return (f"job {job} carries the owner's waiver of {', '.join(held)} on its head: a reopen "
                f"--to {to} drops it and starts the next round. To ship this head, the owner runs "
                f"`F resolve {job} --waive {','.join(held)} --to approve` from their own terminal "
                f"(it reopens before the label comes off); to rework it instead, the owner clears "
                f"the waiver first (F set {job} {clear(held)})")
    unwaived = []
    if h and d.get("pr_review_changes") == h and d.get("pr_review") != f"waived:{h}":
        unwaived.append("pr_review")
    dissent = (d.get("xmodel_dissent") or {}).get(rnd)
    for lens, v in sorted(((d.get("verdicts") or {}).get(rnd) or {}).items()):
        v = v if isinstance(v, dict) else {}
        if (lens == VERIFY_LENS or v.get("verdict") != "CHANGES"
                or lens_waived(d, lens, v.get("head"), rnd) or (lens == "xmodel" and dissent)):
            continue
        unwaived.append(lens)
    if not unwaived:
        return None
    return (f"job {job}: {', '.join(unwaived)} asked for changes on its head and nothing waives "
            "it, so after this approve the job goes back to build (or F push refuses it) and "
            "escalates again at the round cap. To ship this head, the owner runs "
            f"`F resolve {job} --waive {','.join(unwaived)} --to approve` from their own terminal: "
            "it waives first and reopens after")


RESOLVE_USAGE = ("usage: resolve <job> --to approve --waive WHAT[,WHAT...] [--note FILE]  "
                 "(WHAT: pr_review, screenshots, verify_ok, or a lens of the job's round)")
RESOLVE_STEPS = ("waive", "comment", "answers", "reopen", "label")


def cmd_resolve(job: str, argv: list[str]) -> None:
    """GOO-827: F resolve <job> --to approve --waive WHAT[,WHAT...] [--note
    FILE]: the owner ships an escalated job's head as it is, from their own
    terminal, behind one authentication (is_owner). After every check, and
    before anything changes, it asks once; then it runs the owner steps in
    the one safe order:
      1. waive: each WHAT on the head (pr_review, screenshots and verify_ok
         as `waived:<PR head>`, a lens as waived.<lens>), saved with the
         `resolve` record;
      2. comment: the owner's `Owner:` answer on the job's Linear issue
         (`ref <hash>` in it: a rerun finds it and posts nothing twice);
      3. answers: F answers, which writes answers.md;
      4. reopen: F reopen --to approve with that answers.md;
      5. label: factory-escalated comes off the issue, last.
    Until step 5 the label stays on, so no loop resumes the job between
    steps. A step that fails stops the run (its exit code) and names what
    was done; every step finds its own work done on a rerun, so the same
    command finishes it (a reopened job only gets its label taken off).
    What stays with a person: the approver's decision, the push and the
    PR, which the job's session runs from `approve`."""
    to, waive, note = None, [], None
    rest = list(argv)
    while rest:
        a = rest.pop(0)
        if a not in ("--to", "--waive", "--note") or not rest or rest[0].startswith("-"):
            die(RESOLVE_USAGE)
        val = rest.pop(0)
        if a == "--waive":
            waive += [x.strip() for x in val.split(",") if x.strip()]
        elif (to if a == "--to" else note) is not None:
            die(RESOLVE_USAGE)
        elif a == "--to":
            to = val
        else:
            note = val
    if to != "approve" or not waive or not all(re.fullmatch(r"[a-z_]+", w) for w in waive):
        die(RESOLVE_USAGE + ("; F resolve only ships the head as it is: to rework the job, "
                             "answer it and `F reopen` it" if to not in (None, "approve") else ""))
    waive = list(dict.fromkeys(waive))
    if not owner_terminal():
        die(f"F resolve is the owner's, from their own terminal: it waives reviews and reopens job "
            f"{job}. Nothing changed; report the job to the owner with this command line", 1)
    note_text = None
    if note:
        try:
            note_text = Path(note).read_bytes().decode("utf-8").strip()
        except FileNotFoundError:
            die(f"note file {note} not found")
        except (OSError, UnicodeError) as e:
            die(f"note file {note} cannot be read as UTF-8 text ({e})")
    d = load(job)
    rec = d.get("resolve") or {}
    check_saved_answers(d, replacing=d.get("phase") == "escalated")
    if d.get("phase") != "escalated":
        k = rec.get("reopen_k")
        reopens = d.get("reopens") or []
        # Only while that reopen is the job's latest: a later one moved it on.
        if (isinstance(k, int) and 1 <= k == len(reopens) and reopens[k - 1].get("from") == "escalated"
                and reopens[k - 1].get("to") == "approve" and d.get("linear")):
            # A resolve that got through its reopen: only the label may be left.
            is_owner(d, f"remove {ESCALATED_LABEL} from {d['linear']} (the rest of an earlier F resolve)")
            print(json.dumps({"id": job, "phase": d.get("phase"), "head": rec.get("head"),
                              "waived": rec.get("waive"), "steps": {
                                  **{s: "already" for s in RESOLVE_STEPS[:-1]},
                                  "label": resolve_label(d)}}))
            return
        die(f"job {job} is {d.get('phase')}; F resolve acts on an escalated job", 1)
    reask = resolve_checks(d, waive, note_text)
    h = head(d)
    if d.get("pushed_head") and d["pushed_head"] != h:
        die(f"job {job}'s worktree is at {h[:9]}, not the factory's last push "
            f"{d['pushed_head'][:9]}: settle it by hand; nothing changed", 1)
    check_resolve_publication(d, h)
    keys = [w for w in waive if w in WAIVABLE]
    lenses_w = [w for w in waive if w not in WAIVABLE]
    rnd = str(d.get("round"))
    for w in keys:
        if not d.get("pr"):
            die(f"--waive {w}: that waiver names a PR head, and job {job} has no PR yet", 1)
    for lens in lenses_w:
        why = lens_waiver_problem(d, lens, h)
        if why:
            die(f"--waive {lens}: {why}", 1)
    # Nothing else may stop the approve over this head: each other lens of
    # the round passed on it (the verify lens by its own record; a cross-
    # model CHANGES with the dissent recorded on it goes to the approver as
    # before), and no Claude Code review's CHANGES stands.
    dissent = (d.get("xmodel_dissent") or {}).get(rnd) or {}
    for lens in (d.get("lenses_round") or {}).get(rnd) or []:
        if lens in lenses_w or (lens == "xmodel" and dissent.get("head") == h):
            continue
        if lens == VERIFY_LENS:
            if not verify_head_ok(verify_entry(d, rnd), h):
                die(f"the verify lens of round {rnd} does not count on {h[:9]}, and F resolve "
                    "does not waive it: answer the escalation for a rework. Nothing changed", 1)
            continue
        v, rh, _ = review_header(JOBS / job / f"round-{rnd}" / f"review-{lens}.md")
        if v != "VERDICT: PASS" or rh != h:
            die(f"the {lens} review of round {rnd} is {v.removeprefix('VERDICT: ') or 'missing'} on "
                f"{rh[:9] or '-'}, not PASS on {h[:9]}: waive it too (--waive {lens}), or answer the "
                "escalation for a rework. Nothing changed", 1)
    if (d.get("pr_review_changes") == h and "pr_review" not in keys
            and d.get("pr_review") != f"waived:{h}"):
        die(f"a Claude Code review asked for changes on {h[:9]}: add --waive pr_review, or answer "
            "the escalation for a rework. Nothing changed", 1)
    # L1 (review of #99): the answer and the record belong to this
    # escalation and this note: a later escalation of the same head, or
    # another note, is a new answer, posted and recorded again.
    note_sha = hashlib.sha256(note_text.encode()).hexdigest() if note_text else ""
    binding = dialog_binding(d)
    is_owner(d, f"New question for this approval: {reask!r}" if reask else "",
             f"waive {', '.join(waive)} on head {h}",
             f"then: the Owner: answer on {d['linear']}, F answers, F reopen {job} --to approve, "
             f"and {ESCALATED_LABEL} off",
             *([f"note sha256 {note_sha}"] if note_text else []))
    check_resolve_checkout(d)
    if not reask and (problem := question_refresh(d)):
        die(problem, 1)
    # The owner saw h. Neither the local revision nor the published
    # head may change while authentication is in progress.
    if head(d) != h:
        die("The worktree changed during authentication. Review it before retrying.", 1)
    check_resolve_publication(d, h)
    if binding != dialog_binding(d) or (reask and (reask != chat_question(d) or not dialog_consistent(d))):
        die("The question changed during authentication. Review it before retrying.", 1)
    check_saved_answers(d, replacing=True)
    if reask:
        # Only this newly authenticated command can renew a pre-upgrade
        # interrupted resolution. Save the fresh ask and resolve together.
        d.update(escalated_at=dt.datetime.now(dt.timezone.utc).isoformat(), asked_q=chat_qhash(reask))
        retire_answer(d)
    esc_at = d.get("escalated_at") or ""
    key = hashlib.sha256(f"resolve {job} {h} {','.join(sorted(waive))} {esc_at} {note_sha}"
                         .encode()).hexdigest()
    marker = chat_marker(key)
    body = (f"Owner: approve head {h[:9]} as it is. I waive {', '.join(waive)} on this head "
            "(F resolve)." + (f"\n\n{note_text}" if note_text else "")
            + f"\n\n(F resolve, {trailer_host()}, {marker})")
    import contextlib
    import io
    steps: dict = {}
    step = RESOLVE_STEPS[0]
    _OWNER_GRANT["job"] = job
    try:
        changed = False
        for k in keys:
            if d.get(k) != f"waived:{h}":
                d[k], changed = f"waived:{h}", True
        kept = dict(d.get("waived") or {})
        for lens in lenses_w:
            cur = kept.get(lens) or {}
            if not (cur.get("head") == h and str(cur.get("round")) == rnd and cur.get("by") == "owner"):
                kept[lens], changed = {"head": h, "round": rnd, "at": stamp(), "by": "owner"}, True
        if lenses_w:
            d["waived"] = kept
        if ((rec.get("head"), rec.get("waive"), rec.get("escalated_at"), rec.get("note_sha"))
                != (h, waive, esc_at, note_sha)):
            d["resolve"] = {"head": h, "waive": waive, "escalated_at": esc_at, "note_sha": note_sha,
                            "at": stamp(), "reopen_k": len(d.get("reopens") or []) + 1}
            changed = True
        if changed:
            save(d)
        steps[step] = "done" if changed else "already"
        step = RESOLVE_STEPS[1]
        steps[step] = resolve_comment(d, body, key, marker)
        step = RESOLVE_STEPS[2]
        with contextlib.redirect_stdout(io.StringIO()) as out:
            # M1 (review of #99): answers from chat are posted, and the label
            # stays on until step 5.
            cmd_answers(job, posted=[body])
        steps[step] = json.loads(out.getvalue() or "{}").get("file") or "written"
        step = RESOLVE_STEPS[3]
        with contextlib.redirect_stdout(io.StringIO()) as out:
            cmd_reopen(job, ["--to", "approve", "--note", str(JOBS / job / "answers.md")])
        steps[step] = "done"
        step = RESOLVE_STEPS[4]
        steps[step] = resolve_label(d)
    except SystemExit as e:
        if e.code not in (None, 0):
            done = [s for s in RESOLVE_STEPS if s in steps]
            print(f"factory: F resolve stopped at step `{step}` (exit {e.code}). Done: "
                  f"{', '.join(f'{s} ({steps[s]})' for s in done) or 'nothing'}. "
                  + resolve_left(d, step)
                  + "Fix the cause above and run the same F resolve again: it skips each step it "
                  "finds done.", file=sys.stderr)
        raise
    finally:
        _OWNER_GRANT["job"] = None
    print(json.dumps({"id": job, "phase": "approve", "head": h, "waived": waive, "steps": steps}))
    print(f"factory: job {job} is in approve on head {h[:9]}. Its session runs the approver, which "
          "reads the answer and copies `## Waived` into decision.md, then pushes; pr-body.md "
          "needs the same `## Waived` section.", file=sys.stderr)


def resolve_left(d: dict, step: str) -> str:
    """M1 (review of #99): where a stopped F resolve left the job, from the
    job and the label as Linear has them now, not as the run meant them."""
    if step == "label":   # reached only once the reopen is done
        return "The job is reopened to approve; only the label is left. "
    try:
        on = ESCALATED_LABEL in STORE.issue_labels(d["linear"])
    except StoreError:
        on = None
    where = "The job is still escalated"
    if on is True:
        return f"{where} and keeps {ESCALATED_LABEL}, so no loop resumes it. "
    if on is False:
        back = f"F escalate {d['id']} {escalation_kind(d) or '<KIND>'}"
        try:
            # Round 2 of #99: a run that stopped before its waiver was saved
            # leaves nothing for the reopen's guard to hold.
            held = resolve_order_problem(load(d["id"]), "build") is not None
        except StoreError:
            held = False
        if held:
            return (f"{where}, and {ESCALATED_LABEL} is off: a loop may pick it up, and its "
                    f"reopen refuses until this F resolve finishes (or put the label back: "
                    f"{back}). ")
        return (f"{where}, and {ESCALATED_LABEL} is off, with no saved waiver to hold it: a "
                f"loop's reopen would send it to the next build round. Put the label back "
                f"first: {back}. ")
    return f"{where}; Linear did not say whether {ESCALATED_LABEL} is still on {d['linear']}. "


def check_resolve_publication(d: dict, h: str) -> None:
    """A second checkout can publish a different commit before a PR exists."""
    if d.get("pr"):
        on_pr = pr_head(d)
        if on_pr != h:
            die(f"PR #{d['pr']} changed from {h[:9]} to {on_pr[:9]} because someone pushed. "
                "Keep the job escalated and review the new revision. From the owner's terminal, "
                f"use F reopen {d['id']} to synchronize the PR before a fresh decision. "
                "Confirm only if the prompt says "
                "'Synchronize only' and shows the new revision.", 1)
    elif (remote := remote_head(d)) and remote != h:
        die("The published job branch differs from the reviewed head. Check it before resolving.", 1)


def check_retry_clean(d: dict) -> None:
    """A waiver cannot clear edits left by an interrupted push or approval."""
    retry = (d.get("phase") == "escalated" and d.get("escalated_stage") == "approve"
             and isinstance(d.get("retry_push"), dict))
    # An older interrupted resolution may have no push marker or stage.
    interrupted = resolving(d) and d.get("worktree") and Path(d["worktree"]).is_dir()
    if (retry or interrupted) and git("status", "--porcelain", cwd=job_worktree(d)):
        die("the reviewed worktree still has uncommitted changes; leave them for the owner", 1)


def check_resolve_checkout(d: dict) -> None:
    """An unusable checkout never qualifies for a fresh terminal question."""
    if problem := rework_path_problem(d, diagnose=True):
        die(problem, 1)
    check_retry_clean(d)


def resolve_checks(d: dict, waive: list[str], note_text: str | None) -> str | None:
    """F resolve's checks on the escalated job, before its prompt: the
    reopen's own (hold, home Mac, a waiting job, a SENSITIVE escalation's
    written decision) and its own (a Linear issue, a built and reviewed
    head). Return a question only if a legacy interruption needs a fresh
    ask as part of the terminal authorization."""
    job = d["id"]
    if d.get("hold"):
        die(f"job is on hold: {d['hold']}. Never clear a hold to get past this; report it.", 1)
    if d.get("home") not in (None, host()):
        die(f"job {job} lives on {d.get('home')}, with its files and worktree: resolve it there", 1)
    check_resolve_checkout(d)
    if is_waiting(d) and par_mode()[0] == "on":
        die(f"job {job} waits: only F wake sends it back", 1)
    if not d.get("linear"):
        die(f"job {job} has no Linear issue for the owner's answer: answer it and reopen it by hand", 1)
    if d.get("escalated_stage") == "spec" or not d.get("round"):
        die(f"job {job} escalated before anything was built: nothing to approve", 1)
    if not (d.get("lenses_round") or {}).get(str(d["round"])):
        # L2 (review of #99): no lens to check is no review, not a pass.
        die(f"round {d['round']} of job {job} has no recorded review: nothing to approve; "
            "answer the escalation for a rework", 1)
    if escalation_kind(d) not in ("POLICY", "DEFECT") and not note_text:
        die("a SENSITIVE or unclassified escalation needs your decision in writing: pass it with "
            "--note FILE", 1)
    # Fail before authentication, waivers and posting a reply. Check again
    # during collection in case the question changed while resolving.
    reask = None
    if problem := question_refresh(d):
        if resolving(d) and not d.get("asked_q") and dialog_consistent(d):
            reask = chat_question(d)
        if not reask:
            die(problem, 1)
    if par_mode()[0] == "on":
        why = claim_problem(d, "escalated", "approve", owner=True)
        if why:
            die(why, 1)
    return reask


def resolve_comment(d: dict, body: str, key: str, marker: str) -> str:
    """F resolve, step 2: post the owner's `Owner:` answer on the job's
    issue once. A comment of the owner's own Linear user that carries the
    marker is the earlier run's post: nothing is posted again."""
    try:
        me = STORE.viewer_id()
        mine = [c.get("body") or "" for c in STORE.comments(d["linear"])
                if owner_linear(c, me) and owner_prefixed(c.get("body") or "")]
        if any(chat_marked(b, marker) for b in mine):
            return "already"
        STORE.post_comment(d["linear"], body, comment_uuid(key), marker=marker)
    except StoreError as e:
        store_fail(e)
    return "done"


def resolve_label(d: dict) -> str:
    """F resolve, step 5: take factory-escalated off the job's issue."""
    try:
        if ESCALATED_LABEL not in STORE.issue_labels(d["linear"]):
            return "already"
        STORE.remove_label(d["linear"], ESCALATED_LABEL)
    except StoreError as e:
        store_fail(e)
    return "done"


# Gap N1, review minors: the per-round fields of job state. A re-spec starts
# again at round 1, so the old spec's entries move under pre_respec.<k>; else
# `F verify-env <job> 1` on an unchanged head answers `already verified` from
# the old round 1 (collected_on), while its review file has moved.
RESPEC_ARCHIVED = ("lenses_round", "verdicts", "verify_runs", "verify_shadow", "xmodel_skipped",
                   "xmodel_dissent")


def archive_round_state(d: dict, k: int) -> str | None:
    """Move the round entries (digit keys) of RESPEC_ARCHIVED to
    d['pre_respec'][<k>]. Other keys stay where they are (verify_shadow.plan
    is the shadow record of the spec's Verification problems, which the next
    `F decisions` rewrites). Returns the archive key, or None when there was
    nothing to move. The caller saves."""
    old = {}
    for f in RESPEC_ARCHIVED:
        cur = d.get(f)
        if not isinstance(cur, dict):
            continue
        rounds = {r: v for r, v in cur.items() if str(r).isdigit()}
        if not rounds:
            continue
        old[f] = rounds
        rest = {r: v for r, v in cur.items() if not str(r).isdigit()}
        if rest:
            d[f] = rest
        else:
            d.pop(f)
    if not old:
        return None
    arch = d.setdefault("pre_respec", {})
    key, n = str(k), 2
    while key in arch:
        key, n = f"{k}.{n}", n + 1
    arch[key] = old
    return key


def set_aside_rounds(folder: Path, k: int, moved: list[str] | None = None) -> list[str]:
    """Gap N1: a re-spec starts again at round 1, so the earlier spec's
    round-<N>/ folders move to round-<N>.pre-respec-<k>/, k being this
    reopen's number (answers-<k>.md), so one re-spec's folders share a
    suffix. A folder of that name is never overwritten: `.2`, `.3` and on
    follow it. Their reviews may name the same head, and `F verdicts` would
    count them for the new spec's rounds. Appends each new name to `moved`
    as it goes (so a failed rename still reports the earlier ones) and
    returns it. An OSError from a rename propagates."""
    moved = [] if moved is None else moved
    rounds = [p for p in folder.glob("round-*") if p.is_dir() and re.fullmatch(r"round-\d+", p.name)]
    for p in sorted(rounds, key=lambda p: int(p.name[6:])):
        dest, n = p.with_name(f"{p.name}.pre-respec-{k}"), 2
        while dest.exists():
            dest, n = p.with_name(f"{p.name}.pre-respec-{k}.{n}"), n + 1
        p.rename(dest)
        moved.append(dest.name)
    return moved


def retire_verify_records(job: str, k: int, retired: list[str] | None = None) -> list[str]:
    """Gap N1, review minors: the private verify records of the old spec's
    rounds (VERIFY_PRIV/<job>/<N>.json, the store <N>/ and its <N>.attempt*
    copies) move to VERIFY_PRIV/<job>/pre-respec-<k>/, after an env that is
    still open is torn down. The new round 1 then starts with no record: no
    old attempt count, and no old token resolves (the `*/*.json` globs never
    reach that folder). Per round the record <N>.json moves last, so a failed
    rename leaves it in place and a retry of the same reopen (same k: nothing
    was saved) moves the rest into the same folder. A name already in that
    folder is never overwritten: all rounds then go to `.2`, `.3` and on.
    Appends `pre-respec-<k>/<N>` per round to `retired` and returns it. An
    OSError from a rename propagates."""
    retired = [] if retired is None else retired
    jd = VERIFY_PRIV / job
    if not jd.is_dir():
        return retired
    recs = sorted((p for p in jd.glob("*.json") if re.fullmatch(r"\d+", p.stem)),
                  key=lambda p: int(p.stem))
    if not recs:
        return retired
    for p in recs:
        rec = rec_read(job, p.stem) or {}
        if rec.get("state") not in ("collected", "removed", "retry"):
            verify_remove_env(job, p.stem)
    plan = [(p.stem, [s for s in (verify_store(job, p.stem), *sorted(jd.glob(f"{p.stem}.attempt*")), p)
                      if s.exists()]) for p in recs]
    dest, n = jd / f"pre-respec-{k}", 2
    while any((dest / s.name).exists() for _, srcs in plan for s in srcs):
        dest, n = jd / f"pre-respec-{k}.{n}", n + 1
    dest.mkdir(parents=True, exist_ok=True)
    for key, srcs in plan:
        for src in srcs:
            src.rename(dest / src.name)
        retired.append(f"{dest.name}/{key}")
    return retired


def verify_records_left(job: str) -> list[str]:
    """The round records still at VERIFY_PRIV/<job>/<N>.json, for the error
    of a reopen whose move failed."""
    jd = VERIFY_PRIV / job
    if not jd.is_dir():
        return []
    return [f"{jd.name}/{p.name}" for p in sorted(jd.glob("*.json"), key=lambda p: p.stem)
            if re.fullmatch(r"\d+", p.stem)]


# ------------------------------------------------------------------ gc --

VENV_KEEP_DAYS = 7  # escalated and blocked jobs keep their venv this long


def venv_owner(name: str, ids: list[str]) -> str | None:
    """The job a venv folder belongs to: the longest job id that is the folder
    name or a `<id>-` prefix of it (`<id>-lint` belongs to <id>, but a job
    `<id>-2` owns its own venvs)."""
    owners = [i for i in ids if name == i or name.startswith(i + "-")]
    return max(owners, key=len) if owners else None


def listed_worktrees() -> set[str]:
    """The paths `git worktree list` shows, resolved."""
    out = git("worktree", "list", "--porcelain", cwd=CTX.REPO, check=False)
    return {_real_under(l[len("worktree "):]) for l in out.splitlines() if l.startswith("worktree ")}


def gc_stale_env(rec: dict, by_id: dict, apply: bool, acts: list[str]) -> bool:
    """Tear down the worktrees of an env whose job is parked or done and
    whose walls are long past (fix round 2). True when it was torn down (or,
    in a dry run, would be): its paths are then not live."""
    job, key = rec.get("job"), str(rec.get("key"))
    phase = (by_id.get(job) or {}).get("phase")
    if phase not in PARKED + DONE or not job:
        return False
    started = rec.get("started") or 0
    if now() < started + VERIFY_ATTEMPT_WALL + VERIFY_CONFIRM_WALL + VERIFY_STALE_MARGIN:
        return False
    paths = [p for p in list((rec.get("worktrees") or {}).values())
             + list((rec.get("confirm_env") or {}).values()) if p]
    if not paths or any(owner_alive(g) for g in rec.get("groups") or []):
        return False
    acts.append(f"tear down the verify worktrees of {job} {key} (job {phase})")
    if not apply:
        return True
    lock = verify_call_lock(job, key)
    if lock is None:
        acts.append(f"{job} {key}: kept (a verify command holds it)")
        return False
    try:
        for a in verify_kill_groups(job, key, spare="live"):
            acts.append(f"verify group {a}")
        busy = False
        for p in paths:
            if VERIFY_WT_NAME.fullmatch(Path(p).name):
                busy = verify_worktree_remove(p) is False or busy
            elif VERIFY_TOKEN_NAME.fullmatch(Path(p).name):
                remove_tree(p)   # GOO-910 review r2 (2): a run wrote them
                remove_tree(verify_private_dir(Path(p)))
        if busy:
            # git.lock was busy (modes shadow and on): the record keeps its
            # worktrees, and the next gc tears them down.
            acts.append(f"{job} {key}: verify worktrees kept: lock busy")
            return False
        rec_update(job, key, lambda r: r.update(worktrees={"base": None, "head": None},
                                                confirm_env=None))
    finally:
        lock.close()
    return True


def verify_live_jobs() -> set[str]:
    """Jobs with a verify env that is not over and is still inside its
    walls, or has a live helper process in its groups. gc keeps their
    venvs and private store: a backtest (section 8.1) runs on a parked or
    finished job (build step 5)."""
    out: set[str] = set()
    for rf in sorted(VERIFY_PRIV.glob("*/*.json")) if VERIFY_PRIV.is_dir() else []:
        rec = rec_load(rf)
        if rec is None:
            continue
        if not isinstance(rec, dict) or rec.get("state") in VERIFY_DEAD or not rec.get("job"):
            continue
        started = rec.get("started") or 0
        if now() < started + VERIFY_ATTEMPT_WALL + VERIFY_CONFIRM_WALL + VERIFY_STALE_MARGIN or any(
                owner_alive(g) for g in rec.get("groups") or []):
            out.add(rec["job"])
    return out


def gc_verify(by_id: dict, apply: bool) -> list[str]:
    """The verifier's leftovers (sections 4.7, 6.7): the recorded groups
    first, then the helper's own `verify-<token>-<4 hex>` worktrees and env
    folders older than a day, then the private store of finished jobs.

    Groups: an env that is collected, removed or retried is over, so all its
    groups are killed; any other env keeps the groups of a live helper
    process (a late verify-confirm, a verify-prep) and loses only orphans.
    Worktrees: only names of the helper's own form, never one a live env
    record names; a path that `git worktree list` does not show is removed
    only when its name has that form (a folder a failed `worktree remove`
    left).

    Fix round 2: an env that is not over, of a job that is parked or done,
    past its attempt and confirm walls plus a margin, with no live owner in
    its groups and no command holding its call lock, loses its worktrees and
    its confirm leftovers now. The record keeps its state, so a resumed job
    still confirms a frozen reproduction in fresh worktrees."""
    acts: list[str] = []
    live_paths: set[str] = set()
    live_tokens: set[str] = set()
    # Review r2, major: processes of a verify sandbox whose helper is gone
    # (killed before its own reap) end here, whatever their argv, cwd or
    # environment.
    orphans = verify_orphan_sandboxed()
    if orphans:
        acts.append(f"kill {len(orphans)} process(es) left in a verify sandbox by a helper that is gone")
        if apply:
            acts += [f"verify {a}" for a in verify_reap_orphan_sandboxes()]
    elif apply and orphans is not None:
        verify_reap_orphan_sandboxes()   # only drops the marks of dead helpers
    for rf in sorted(VERIFY_PRIV.glob("*/*.json")) if VERIFY_PRIV.is_dir() else []:
        rec = rec_load(rf)   # GOO-863 (6): gc acts on no path or group of a changed record
        if rec is None:
            continue
        dead = rec.get("state") in VERIFY_DEAD
        if not dead and gc_stale_env(rec, by_id, apply, acts):
            live_tokens.add(rec.get("token"))   # the agent's folder (its draft) stays
            continue
        if not dead:
            live_paths |= {_real_under(p) for p in list((rec.get("worktrees") or {}).values())
                           + list((rec.get("confirm_env") or {}).values()) if p}
            live_tokens |= {rec.get("token")} | {Path(str((rec.get("confirm_env") or {}).get("dir")
                                                         or "")).name}
        if rec.get("groups") or (apply and [x for x in verify_env_paths(rec) if x != rec.get("folder")]):
            # Fix round 1 of step 4: with no recorded group left, an orphaned
            # `next dev` in the env's worktrees is still found and killed.
            if apply:
                for a in verify_kill_groups(rec["job"], str(rec["key"]),
                                            spare=None if dead else "live"):
                    acts.append(f"verify group {a}")
            else:
                acts.append(f"kill the {'recorded' if dead else 'orphaned'} groups of "
                            f"{rec['job']} {rec['key']}")
    if CTX.WORKTREES.is_dir():
        listed = listed_worktrees()
        for wt in sorted(CTX.WORKTREES.iterdir()):
            if not VERIFY_WT_NAME.fullmatch(wt.name) or _real_under(wt) in live_paths:
                continue
            if time.time() - wt.lstat().st_mtime > 86400:
                acts.append(f"remove verify worktree {wt.name}"
                            + ("" if _real_under(wt) in listed else " (not a registered worktree)"))
                if apply:
                    for a in verify_reap_strays([wt], []):
                        acts.append(f"verify {a} ({wt.name})")
                    if verify_worktree_remove(wt) is False:
                        acts.append(f"keep verify worktree {wt.name}: lock busy")
    for root in (VERIFY_DIR, VERIFY_PRIV / VERIFY_ENVS):
        if not root.is_dir():
            continue
        for f in sorted(root.iterdir()):
            if (f.is_dir() and VERIFY_TOKEN_NAME.fullmatch(f.name) and f.name not in live_tokens
                    and time.time() - f.stat().st_mtime > 86400):
                acts.append(f"remove verify folder {f.name}")
                if apply:
                    remove_tree(f)
    if VERIFY_PRIV.is_dir():
        live_jobs = verify_live_jobs()
        for jd in sorted(p for p in VERIFY_PRIV.iterdir() if p.is_dir()):
            # Build step 5: a backtest runs on a finished job; its store stays
            # while its env is live.
            if (by_id.get(jd.name) or {}).get("phase") in DONE and jd.name not in live_jobs:
                acts.append(f"remove verify store of {jd.name}")
                if apply:
                    shutil.rmtree(jd, ignore_errors=True)
    return acts


def recorded_sessions() -> set[str]:
    """The ids of the jobs with a session that factory-job-session recorded
    and has not closed yet. A record that cannot be read counts as none, as
    in its read_state()."""
    try:
        got = json.loads((FACTORY / "job-sessions.json").read_text())
    except (OSError, ValueError):
        return set()
    jobs = got.get("jobs") if isinstance(got, dict) else None
    if not isinstance(jobs, dict):
        return set()
    return {k for k, v in jobs.items() if isinstance(v, dict) and isinstance(v.get("agent"), str)}


def gc_worktrees(jobs: list[dict], by_id: dict, apply: bool, acts: list[str]) -> None:
    """gc's worktree part: finished jobs' worktrees, old canary and review
    worktrees, then the verifier's leftovers. Runs inside gc_git_soft(): in
    modes shadow and on a busy git.lock keeps a worktree for the next run
    (a `keep ...: lock busy` line), never an exit 5, and only the first
    busy lock is waited for. GOO-1067: a finished job's session may still be
    open in its worktree, because the watchdog closes sessions after gc; the
    worktree stays until the session's record is gone. gc takes no session
    lock, so the record is read again for each job, and once more under
    git.lock just before the removal."""
    for d in jobs:
        wt = Path(d.get("worktree") or "/nonexistent")
        if d.get("phase") in DONE and wt.is_dir():
            if d.get("id") in recorded_sessions():
                acts.append(f"keep worktree {wt.name}: its session is still open")
                continue
            _gc_job_worktree(d, wt, apply, acts)
    for name in profile_names():
        try:
            read_profile(name)
        except ProfileError as e:
            acts.append(f"skip repo {name}: {e}")
            continue
        with repo_ctx(name):
            _gc_throwaways(apply, acts)
    acts += gc_verify(by_id, apply)


@in_job_repo
def _gc_job_worktree(d: dict, wt: Path, apply: bool, acts: list[str]) -> None:
    """A finished job's worktree, removed in its own repo."""
    try:
        resolved = wt.resolve(strict=True)
        inside = CTX.WORKTREES.resolve(strict=True) in resolved.parents
    except (OSError, RuntimeError):
        inside = False
    if not inside:
        acts.append(f"keep worktree {wt.name}: outside {CTX.WORKTREES} or cannot resolve path")
        return
    if not apply:
        acts.append(f"remove worktree {wt.name} (if clean)")
        return
    took = gc_git_soft.acquire()
    if took is False:
        acts.append(f"keep worktree {wt.name}: lock busy")
        return
    try:
        if d.get("id") in recorded_sessions():   # recorded while gc waited for the lock
            acts.append(f"keep worktree {wt.name}: its session is still open")
            return
        res = subprocess.run(["git", "worktree", "remove", str(resolved)], cwd=CTX.REPO,
                             capture_output=True, text=True)
    finally:
        _GIT_LOCK.release(took)
    acts.append(f"remove worktree {wt.name}" if res.returncode == 0 else
                f"keep worktree {wt.name}: {res.stderr.strip()[:120]}")


def _gc_throwaways(apply: bool, acts: list[str]) -> None:
    """Old canary and review worktrees of the current repo."""
    for cw in [*CTX.WORKTREES.glob("canary-*"), *CTX.WORKTREES.glob("review-*")]:
        if time.time() - cw.stat().st_mtime > 86400:
            acts.append(f"remove canary worktree {cw.name}")
            if apply:
                try:
                    git("worktree", "remove", "--force", str(cw), check=False)
                except GitLockBusy:
                    acts[-1] = f"keep canary worktree {cw.name}: lock busy"


PR_WINDOW = 15  # one picker window
GC_PR_PHASES = ("pr-open", "pushed", "escalated", "blocked")


def pr_window_query(search: bool, size: int) -> str:
    """Two fixed read operations. All input is passed separately as variables."""
    if search:
        field = ("p{0}:search(query:$q{0},type:ISSUE_ADVANCED,first:10){{issueCount "
                 "pageInfo{{hasNextPage}} nodes{{...on PullRequest{{number title body headRefName}}}}}}")
        params = [f"$q{i}:String!" for i in range(size)]
    else:
        field = "p{0}:pullRequest(number:$n{0}){{number state}}"
        params = ["$owner:String!", "$name:String!", *(f"$n{i}:Int!" for i in range(size))]
    fields = " ".join(field.format(i) for i in range(size))
    if not search:
        fields = "repository(owner:$owner,name:$name){nameWithOwner " + fields + "}"
    return "query(" + ",".join(params) + "){" + fields + "}"


def pr_window_args(search: bool, keys: list[str]) -> list[str]:
    args = ["api", "graphql", "-f", "query=" + pr_window_query(search, len(keys))]
    if search:
        for i, key in enumerate(keys):
            # Same advanced search as gh pr list --state all --search '"KEY"'.
            args.extend(["-f", f'q{i}=( "{key}" ) repo:{CTX.GH_REPO} type:pr'])
    else:
        owner, name = CTX.GH_REPO.split("/")
        args.extend(["-f", "owner=" + owner, "-f", "name=" + name])
        for i, key in enumerate(keys):
            args.extend(["-F", f"n{i}={key}"])
    return args


def pr_window_read(search: bool, keys: list[str], timeout: float) -> dict | None:
    """An unsupported or failed bulk read leaves the normal individual checks in place."""
    args = pr_window_args(search, keys)
    res = gh_pr(*args, timeout=timeout)
    if res.returncode:
        return None
    try:
        reply = json.loads(res.stdout)
    except ValueError:
        return None
    if isinstance(reply, dict) and not reply.get("errors") and isinstance(reply.get("data"), dict):
        return reply["data"]
    return None


def gc_open_prs(jobs: list[dict]) -> set[tuple[str, str]]:
    """Only an OPEN result can save a read. Never transition a job on a batch result."""
    groups = {}
    for d in jobs:
        if d.get("phase") in GC_PR_PHASES and re.fullmatch(r"[1-9][0-9]{0,8}", str(d.get("pr"))):
            groups.setdefault(job_repo(d), {})[str(d["pr"])] = None
    opened = set()
    for profile, numbers in groups.items():
        with repo_ctx(profile):
            keys = list(numbers)
            for start in range(0, len(keys), PR_WINDOW):
                group = keys[start:start + PR_WINDOW]
                if len(group) < 2:
                    continue
                data = pr_window_read(False, group, CI_GH_TIMEOUT)
                repo = (data or {}).get("repository")
                if not isinstance(repo, dict) or repo.get("nameWithOwner") != CTX.GH_REPO:
                    continue
                for i, key in enumerate(group):
                    row = repo.get(f"p{i}")
                    if (isinstance(row, dict) and type(row.get("number")) is int
                            and str(row["number"]) == key and row.get("state") == "OPEN"):
                        opened.add((CTX.GH_REPO, key))
    return opened


@in_job_repo
def _gc_job_pr(d: dict, apply: bool, acts: list[str], opened: set[tuple[str, str]]) -> None:
    """gc's PR part for one job, with its repo's constants."""
    # Escalated and blocked jobs too: the owner may answer by merging or
    # closing the PR by hand.
    if d.get("pr") and d.get("phase") in GC_PR_PHASES:
        if (CTX.GH_REPO, str(d["pr"])) in opened:
            return
        res = gh_pr("pr", "view", str(d["pr"]), "--repo", CTX.GH_REPO, "--json", "state")
        state = json.loads(res.stdout).get("state") if res.returncode == 0 else None
        new = {"MERGED": "merged", "CLOSED": "closed"}.get(state or "")
        if new == "closed" and ci_refresh_pending(d):
            # D-d fix 4, fix round 1: F ci-refresh closed it and has not
            # seen it open again. When its closedAt shows that close,
            # gc reopens it (--apply) and never closes the job, whatever
            # its age; a later close (by hand) is read as today.
            pr = str(d["pr"])
            info, err = _gh_json("pr", "view", pr, "--repo", CTX.GH_REPO, "--json", "state,closedAt")
            if info is not None and info.get("state") != "CLOSED":
                acts.append(f"{d['id']}: PR #{pr} is {info.get('state')} again -> kept")
                return
            ours = ci_closed_by_refresh(d, info.get("closedAt")) if info is not None else None
            if ours is None:
                acts.append(f"{d['id']}: PR #{pr} closed with a CI refresh pending; closedAt unread "
                            f"({err or 'none'}) -> kept")
                return
            if ours:
                if not apply:
                    acts.append(f"{d['id']}: PR #{pr} closed by F ci-refresh -> reopen it; kept")
                    return
                ok, why = _ci_try_reopen(d, pr)
                acts.append(f"{d['id']}: PR #{pr} closed by F ci-refresh -> reopened; kept" if ok else
                            f"{d['id']}: PR #{pr} closed by F ci-refresh; the reopen failed ({why}) -> "
                            f"kept; the owner reopens it: gh pr reopen {pr}")
                return
        if new:
            acts.append(f"{d['id']}: PR #{d['pr']} {state.lower()} -> phase {new}")
            closing = apply and queue_answer_closure(d, new)
            d["phase"] = new  # in memory too, so a dry run shows what follows
            if ci_refresh_pending(d):
                # Fix round 2 (minor 4): no reader takes the PR as open now.
                d["ci_refresh"] = {**d["ci_refresh"], "ended": new}
            d["finished"] = dt.datetime.now().isoformat(timespec="seconds")
            if apply:
                save(d)
                if closing:
                    finish_answer_label(d)


def cmd_gc(apply: bool) -> None:
    """F gc [--apply]: collect PRs closed outside the factory, stale venvs,
    finished jobs' worktrees, old canary/review worktrees, verifier leftovers,
    and stale lease-store entries. Without --apply it is a dry run: each
    action is printed but nothing is changed. Prints a summary line and one
    bullet per action."""
    since = time.time()
    jobs = all_jobs()
    ids = [d["id"] for d in jobs]
    acts: list[str] = []
    opened = gc_open_prs(jobs)
    for d in jobs:
        _gc_job_pr(d, apply, acts, opened)
    by_id = {d["id"]: d for d in jobs}
    live_jobs = verify_live_jobs()
    if VENVS.is_dir():
        for v in sorted(p for p in VENVS.iterdir() if p.is_dir()):
            owner = by_id.get(venv_owner(v.name, ids) or "")
            if owner is not None and owner["id"] in live_jobs:
                continue   # a live verify env (a backtest of a finished job) uses it
            ph = owner.get("phase") if owner else None
            idle_days = (time.time() - (last_activity(owner) if owner else v.stat().st_mtime)) / 86400
            verify_venv = owner is not None and v.name.startswith(owner["id"] + "-verify")
            # Verify venvs go for every parked job, pr-open included (6.7).
            if (owner is None and idle_days > VENV_KEEP_DAYS) or ph in DONE or (
                    ph in PARKED and verify_venv) or (
                    ph in ("escalated", "blocked") and idle_days > VENV_KEEP_DAYS):
                acts.append(f"remove venv {v.name} ({ph or 'no job'})")
                if apply:
                    shutil.rmtree(v, ignore_errors=True)
    with gc_git_soft():
        gc_worktrees(jobs, by_id, apply, acts)
    gc_store(jobs, since, apply, acts)   # GOO-883
    next_is("continue" if acts else "none")
    print(("GC applied" if apply else "GC dry run (pass --apply)") + f": {len(acts)} action(s)")
    for a in acts:
        print(f"- {a}")


# -------------------------------------------------- autonomous helpers --

DAILY_CAP = None  # owner removed the daily job cap 2026-11-24


def rebuilt(d: dict) -> bool:
    """A job abandoned for a narrow rebuild: `F set <job> phase=abandoned
    rebuild=yes` (GOO-856). Its issue is free for a fresh job from base."""
    return d.get("phase") == "abandoned" and bool(d.get("rebuild"))


def shortlist_row(row: dict, team: str, profiles: list[dict]):
    """Return only the sort key, repo and resume restriction for discovery."""
    key, priority = row["identifier"], row["priority"]
    created = epoch(row["createdAt"])
    labels, children = row["labels"], row["children"]["nodes"]
    if (row["team"]["key"] != team or not re.fullmatch(team + r"-[0-9]+", key)
            or row["state"]["name"] not in ("Backlog", "Todo")
            or type(priority) is not int or priority not in range(5) or created is None
            or not isinstance(row["title"], str) or not row["title"].strip()
            or not isinstance(children, list) or not isinstance(labels["nodes"], list)
            or labels["pageInfo"]["hasNextPage"] is not False):
        raise StoreError("incomplete Linear shortlist metadata")
    names = {label["name"].strip().casefold() for label in labels["nodes"]}
    if "" in names:
        raise StoreError("missing Linear label name")
    if children or names & {"factory-skip", "security"} or row["title"].lstrip().casefold().startswith("[owner]"):
        return None
    project = row["project"]
    matches = []
    if project is not None:
        if not isinstance(project["name"], str) or not project["name"].strip():
            raise StoreError("missing Linear project name")
        for profile in profiles:
            lin = profile["linear"]
            same_id = lin.get("project_id") and lin["project_id"] == project.get("id")
            if not same_id and lin["project"] != project["name"]:
                continue
            if not profile["autonomous"]:
                return None
            if lin["team"] == team:
                matches.append(profile["name"])
    if len(matches) > 1:
        raise StoreError(f"ambiguous repository for {key}")
    repo = matches[0] if matches else DEFAULT_REPO
    if not any(p["name"] == repo and p["autonomous"] and p["linear"]["team"] == team for p in profiles):
        return None
    return (priority or 5, created, key), repo, "factory-escalated" in names


def scan_cursor() -> str:
    """A missing or obsolete cursor starts at the first rotating issue."""
    try:
        fd = os.open(FACTORY / "scan-cursor.txt", os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        return ""
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise StoreError("not a regular scan cursor")
        return os.read(fd, 128).decode("ascii").strip()
    finally:
        os.close(fd)


def review_evidence(row: dict, repo: str, profiles: list[dict], *, resume: bool) -> dict:
    """Repeat the discovery exclusions before returning any request text.
    A6 still decides scope, written dependencies and whether a comment is safe."""
    state, project = row["state"]["name"], row["project"]
    if (not isinstance(state, str) or not state.strip()
            or project is not None and (not isinstance(project["id"], str) or not project["id"].strip())
            or row["description"] is not None and not isinstance(row["description"], str)):
        raise StoreError("invalid issue detail")
    if state not in ("Backlog", "Todo"):
        return {"excluded": "left Backlog or Todo"}
    item = shortlist_row(row, row["team"]["key"], profiles)
    if not item:
        if row["children"]["nodes"]:
            return {"excluded": "has sub-issues"}
        if row["title"].lstrip().casefold().startswith("[owner]"):
            return {"excluded": "owner-only"}
        if any(n["name"].strip().casefold() in ("security", "factory-skip") for n in row["labels"]["nodes"]):
            return {"excluded": "excluded label"}
        return {"excluded": "manual or unavailable project"}
    if item[1] != repo:
        return {"excluded": "repository changed"}
    if item[2] and not resume:
        return {"excluded": "resume only"}
    return {"state": state, "project": project, "labels": [n["name"] for n in row["labels"]["nodes"]],
            "assignee": row["assignee"], "blockedBy": row["blockedBy"],
            "title": row["title"], "descriptionChars": len(row["description"] or "")}


def request_parts(text: str) -> list[str]:
    """Keep printed JSON lines below 2,000 characters even for escape-heavy code."""
    parts = []
    for i in range(0, len(text), 1000):
        part = text[i:i + 1000]
        if len(json.dumps(part, ensure_ascii=False)) <= 1800:
            parts.append(part)
        else:
            # One control character can require six characters in JSON.
            parts.extend(part[j:j + 300] for j in range(0, len(part), 300))
    return parts


def scope_preview(title: str, text: str) -> list[str]:
    """Quote scope evidence for likely bundles. The caller must still decide
    whether it proves a bundle. Keep ordinary requests and unclear reports whole."""
    if len(text) < 500 or "```" in text or "~~~" in text or ci_measurement(title):
        return []
    if re.search(r"(?im)^[#* \t]*(?:scope|only|non-goals?|out of scope|update|amendment)\b"
                 r"|\b(?:focus on|limit to|(?:address|fix|implement|handle) only|only (?:address|fix|implement|handle))\b",
                 title + "\n" + text):
        return []
    if re.match(r"(?i)^\[CI\]\s+(?:nightly|daily|weekly)\b", title):
        # Require an explicit list of fixes or priorities. A numbered report
        # can just as easily describe several steps of one measurement.
        section = re.search(r"(?im)^## (?:priority|[^\r\n]*\bfixes)[ \t]*$", text)
        if not section:
            return []
        body = re.split(r"(?m)^## ", text[section.end():], maxsplit=1)[0]
        items = re.findall(r"(?m)^(?:### )?\d+[.)][ \t]+[^\r\n]+", body)
        if len(items) < 2:
            return []
        lines = [section.group(), *items]
        lines.extend(re.findall(r"(?im)^priority: [^\r\n]+", text))
    elif re.match(r"(?i)^(?:\[[^\]\r\n]+\]\s*)*(?:low|medium|high|critical)"
                  r"(?:\s+and\s+(?:low|medium|high|critical))?\s+findings\b", title):
        first = text.strip().partition("\n")[0].rstrip()
        items = re.findall(r"(?m)^[*-] [^\r\n]+", text)
        if "findings" not in first.casefold() or len(items) < 2:
            return []
        lines = [first]
        if all(len(item) <= 200 for item in items[:2]):
            lines.extend(items[:2])
    else:
        return []
    # Never cut a heading mid-sentence or produce a long escaped JSON line.
    if any(len(json.dumps(line, ensure_ascii=False)) > 600 for line in lines):
        return []
    return lines if sum(map(len, lines)) < len(text) // 2 else []


def preview_key(repo: str, row: dict) -> str:
    """Bind the fallback read to this issue, repository, text and relations."""
    data = json.dumps([repo, row], sort_keys=True, separators=(",", ":")).encode()
    return row["identifier"] + ":" + hashlib.sha256(data).hexdigest()


def expand_previews(tokens: list[str]) -> None:
    """Return complete current requests together, or none if anything changed."""
    if not READ_ONLY or not 1 <= len(tokens) <= PR_WINDOW or any(
            not re.fullmatch(r"[A-Z][A-Z0-9]*-\d+:[0-9a-f]{64}", key) for key in tokens):
        die("use --read-only shortlist --expand with one window of preview keys")
    keys = [token.split(":")[0] for token in tokens]
    if len(set(keys)) != len(keys):
        die("duplicate issue in preview expansion")
    try:
        profiles = [read_profile(name) for name in profile_names()]
        rows = STORE.dependency_window(keys)
        evidence, requests = {}, {}
        for key, token in zip(keys, tokens):
            row = rows[key]
            entry = review_evidence(row, CTX.REPO_NAME, profiles, resume=False)
            if "excluded" in entry or preview_key(CTX.REPO_NAME, row) != token:
                raise StoreError("preview changed, stop and retry next pass")
            evidence[key] = entry
            requests[key] = request_parts(row["description"] or "")
    except (StoreError, ProfileError, KeyError, AttributeError, TypeError, ValueError, OSError, OverflowError):
        store_fail(StoreError("changed or incomplete preview, stop and retry next pass"))
    print(json.dumps(dict(dependencies=evidence, requests=requests, complete=len(keys)), ensure_ascii=False, indent=1))


def cmd_shortlist(*, with_claims: bool = False, with_dependencies: bool = False, compact: bool = False) -> None:
    """A3–A4 of the autonomous pass. Always return the top window, then rotate
    through the rest once. Only the loop knows which windows it consumed."""
    if (compact and not with_dependencies) or (with_dependencies and not READ_ONLY):
        die("use --read-only shortlist --with-dependencies")
    if with_claims and not READ_ONLY:
        die("use --read-only shortlist --with-claims")
    try:
        profiles = [read_profile(name) for name in profile_names()]
        teams = sorted({p["linear"]["team"] for p in profiles if p["autonomous"]})
        seen, ranked = set(), []
        for team in teams:
            for row in STORE.backlog(team):
                item = shortlist_row(row, team, profiles)
                if row["identifier"] in seen:
                    raise StoreError("Linear backlog changed during pagination")
                seen.add(row["identifier"])
                if item:
                    ranked.append(item)
        cursor = scan_cursor()
    except ProfileError as e:
        die(f"cannot route the backlog: {e}", 2)
    except StoreError as e:
        store_fail(e)
    except (KeyError, AttributeError, TypeError, ValueError, OSError, OverflowError):
        store_fail(StoreError("unreadable scan cursor or incomplete Linear shortlist metadata"))

    ranked.sort()
    keys = [key for (_, _, key), _, _ in ranked]
    tail = keys[PR_WINDOW:]
    start = tail.index(cursor) + 1 if cursor in tail else 0
    order = keys[:PR_WINDOW] + (tail[start:] + tail[:start])[:3 * PR_WINDOW]
    selected = set(order)
    result = {"scanned": len(seen), "candidates": len(keys),
              "windows": [order[i:i + PR_WINDOW] for i in range(0, len(order), PR_WINDOW)],
              "repos": {key: repo for (_, _, key), repo, _ in ranked
                        if key in selected and repo != DEFAULT_REPO},
              "resume_only": [key for (_, _, key), _, only in ranked if key in selected and only]}
    if with_claims or with_dependencies:
        # Share the inventory and branch listing across windows. Keep profile
        # isolation and the existing bounded PR and comment batches.
        groups = {}
        for key in order:
            groups.setdefault(result["repos"].get(key, DEFAULT_REPO), []).append(key)
        checks, review = {}, set()
        for repo, issues in groups.items():
            with repo_ctx(repo):
                check = claimable_result(issues)
            checks[repo] = check
            review.update(check["resume"])
            review.update(key for key in check["free"] if key not in result["resume_only"])
        result["checks"] = checks
        result["review"] = [key for key in order if key in review]
        if with_dependencies:
            # Fetch only confirmed A5 candidates. Fail the whole pass before
            # printing anything if even the last batch is incomplete.
            details = {}
            try:
                for repo, issues in groups.items():
                    candidates = [key for key in issues if key in review]
                    if candidates:
                        with repo_ctx(repo):
                            details.update(STORE.dependency_window(candidates))
                # Put the decision fields together before the long requests.
                # Page by line even when a single paragraph exceeds a tool read.
                evidence, requests = {}, {}
                for key in result["review"]:
                    repo = result["repos"].get(key, DEFAULT_REPO)
                    resume = key in checks[repo]["resume"]
                    entry = evidence[key] = review_evidence(details[key], repo, profiles, resume=resume)
                    if "excluded" in entry:
                        continue
                    text = details[key]["description"] or ""
                    preview = scope_preview(entry["title"], text) if compact and not resume else []
                    if preview:
                        entry["scopePreview"] = preview
                        entry["previewKey"] = preview_key(repo, details[key])
                    else:
                        requests[key] = request_parts(text)
                result.update(dependencies=evidence, requests=requests, complete=len(evidence))
            except StoreError as e:
                store_fail(StoreError(f"incomplete Linear dependency check: {e}"))
            except (KeyError, AttributeError, TypeError, ValueError, OSError, OverflowError):
                store_fail(StoreError("incomplete Linear dependency check, retry next pass"))
    if compact:
        print(json.dumps(result, ensure_ascii=False, indent=0, separators=(",", ":")))
    elif with_dependencies:
        print(json.dumps(result, ensure_ascii=False, indent=1))
    else:
        print(json.dumps(result, separators=(",", ":")))


def cmd_claimable(issues: list[str]) -> None:
    print(json.dumps(claimable_result(issues)))


def claimable_result(issues: list[str]) -> dict:
    """Git-side claim check. Linear-side checks (blockers, state, labels) are
    the orchestrator's job. An issue is free only if no factory job ever
    touched it, no local branch or worktree names it, and no PR claims it
    (the PR of a job abandoned for a narrow rebuild does not count).
    For POLICY and DEFECT, check current replies regardless of label.
    Discovery never writes the answer or updates the issue.
    It is the autonomous loop's check (GOO-879): under a manual-only profile
    (`autonomous: false`) every issue is taken, and so is an issue with a
    job of such a profile or one in such a profile's Linear project. GOO-899:
    the same for a profile whose repo folder is not on this Mac (no session
    could open there), with that reason."""
    res: dict = {"cap_left": None, "free": [], "resume": {}, "elsewhere": {}, "held": {},
                 "taken": {}}
    if not autonomous_ok(CTX.REPO_NAME):
        res["taken"] = {iss: manual_only(CTX.REPO_NAME) for iss in issues}
        return with_next(res, "none")
    missing = repo_folder_missing(CTX.REPO_NAME)
    if missing:
        # GOO-899: no job of this profile could get a session on this Mac.
        res["taken"] = {iss: f"repo profile {CTX.REPO_NAME!r}: {missing}" for iss in issues}
        return with_next(res, "none")
    jobs = all_jobs()
    skip: dict[str, tuple[str | None, str | None]] = {}

    def skip_why(d: dict) -> str | None:
        """Why the loop never resumes nor starts d's issue here: d's profile
        is manual-only (GOO-879, whatever d's phase or home), or d is an
        unfinished job homed here whose repo folder is not on this Mac
        (GOO-899). A finished job needs no folder, and a job homed on
        another Mac has its folder there: the checks below speak for both."""
        name = job_repo(d)
        if name not in skip:
            skip[name] = ((manual_only(name), None) if not autonomous_ok(name)
                          else (None, repo_folder_missing(name)))
        manual, missing = skip[name]
        if manual:
            return manual
        return missing if d.get("phase") not in DONE and d.get("home") in (None, host()) else None

    remote = ""
    if READ_ONLY:
        # A fetch writes refs: read the remote's branches without one. A
        # failure exits 5, as a failed fetch does.
        remote = "\n".join("origin/" + l.split("\t", 1)[1][len("refs/heads/"):]
                           for l in git("ls-remote", "--heads", "origin", net=True).splitlines()
                           if "\trefs/heads/" in l)
    else:
        # A failed fetch would hide a branch the other Mac pushed: never "free".
        git("fetch", "origin", "--quiet", check=False, net=True)
    # A job abandoned for a narrow rebuild (GOO-856) keeps its branch until the
    # owner deletes it, and its worktree until `gc`: neither claims the issue.
    ids = {d["id"].lower() for d in jobs if not rebuilt(d)}
    # Nor does the PR such a job opened: `prs_naming` searches every state, and
    # the old PR still names the issue. The owner closes or leaves it; the fresh
    # job's PR is a different number.
    rebuilt_prs: dict[str, set[int]] = {}
    for d in jobs:
        if rebuilt(d) and str(d.get("pr") or "").isdigit():
            rebuilt_prs.setdefault(d.get("linear"), set()).add(int(d["pr"]))

    def orphan(text: str, pattern: str) -> bool:
        """A factory branch (or its worktree) with no job, or only the job
        abandoned for a rebuild: a failed `init` left it. It claims nothing."""
        m = re.search(pattern, text.strip())
        return bool(m) and m.group(1) not in ids

    listed = git("branch", "-a", "--format=%(refname:short)") + ("\n" + remote if remote else "")
    branches = "\n".join(b for b in listed.lower()
                         .splitlines() if not orphan(b, r"^(?:remotes/)?(?:origin/)?factory/(.+)$"))
    worktrees = "\n".join(w for w in git("worktree", "list").lower().splitlines()
                          if not orphan(w, r"\[factory/([^\]]+)\]$"))
    # Share a deadline across the batch. Local decisions and verified hits
    # still count when a GitHub outage consumes the remaining search budget.
    search_deadline = time.monotonic() + 60
    waiting = {}
    candidates = []
    for iss in issues:
        key = iss.lower()
        why = None
        manual = [d for d in jobs if d.get("linear") == iss and skip_why(d)]
        if manual:
            # Never resumed nor started by the loop, whatever its phase.
            res["taken"][iss] = f"factory job {manual[-1]['id']}: {skip_why(manual[-1])}"
            continue
        # A job init abandoned on its own failure never took the issue: the
        # next pass may init it again. Nor did a job abandoned for a narrow
        # rebuild (`F set <job> phase=abandoned rebuild=yes`, GOO-856): the
        # owner chose a fresh job from base.
        mine = [d for d in jobs if d.get("linear") == iss and d.get("abandoned_by") != "init"
                and not rebuilt(d)]
        if mine:
            # The unfinished job speaks for the issue; an abandoned duplicate
            # (see init) never hides it.
            last = next((d for d in reversed(mine) if d.get("phase") not in DONE), mine[-1])
            kind = escalation_kind(last) if last.get("phase") == "escalated" else None
            if kind in ("POLICY", "DEFECT"):
                # Offered only where `reopen` will take it: on its home Mac and
                # not on hold. Otherwise listed apart, for the loop to skip.
                if last.get("hold"):
                    res["held"][iss] = f"{last['id']} is on hold: {last['hold']}"
                elif last.get("home") not in (None, host()):
                    res["elsewhere"][iss] = (f"{last['id']} escalated on {last.get('home')}: "
                                             "resume it there")
                elif resolving(last):
                    res["taken"][iss] = f"{last['id']} waits for the owner to finish F resolve"
                elif problem := question_refresh(last):
                    # An edit in an obsolete thread cannot be corrected by
                    # another reply. Let the worker repair the ask first.
                    res["taken"][iss] = f"factory job {last['id']}: {problem}"
                else:
                    waiting[iss] = last
                continue
            why = f"factory job {last['id']} is {last.get('phase')}" + (
                f" ({kind or 'unclassified'}; the human does it)"
                if last.get("phase") == "escalated" else "")
        elif re.search(rf"\b{re.escape(key)}\b", branches):
            why = "branch exists"
        elif re.search(rf"\b{re.escape(key)}\b", worktrees):
            why = "worktree exists"
        if why:
            res["taken"][iss] = why
        else:
            candidates.append(iss)
    claims = pr_claims(candidates, search_deadline)
    for iss in candidates:
        prs = claims.get(iss)
        if prs is None:
            res["taken"][iss] = "gh failed; treat as taken"
            res.setdefault("unchecked", []).append(iss)
            continue
        # A rebuilt job's own PR does not hold the issue; any other does.
        prs = [n for n in prs if n not in rebuilt_prs.get(iss, ())]
        if prs:
            res["taken"][iss] = f"PR #{prs[0]} exists"
        else:
            res["free"].append(iss)
    if waiting:
        try:
            comments = STORE.comment_window(list(waiting))
        except StoreError as e:
            store_fail(e)
        for iss, job in waiting.items():
            try:
                edited = last_thread_edit(job, comments.get(iss, []))
                reply = has_new_reply(job, comments[iss], search_deadline, edited) if iss in comments else None
            except SystemExit as exc:
                if exc.code != 4:
                    raise
                reply = None
            if reply is None:
                res.setdefault("unchecked", []).append(iss)
                res["taken"][iss] = "owner replies unavailable; treat as taken"
            elif not reply:
                status = None if edited else answer_processing(job)
                res["taken"][iss] = (f"factory job {job['id']}: {status}" if status else
                                     f"factory job {job['id']} is escalated and waits on the owner")
                if missing_question(job, comments[iss]):
                    res.setdefault("needs_question", {})[iss] = job["id"]
                elif edited:
                    res.setdefault("reply_problem", {})[iss] = EDIT_NOTICE
            elif codex_writers_problem(job):
                res.setdefault("needs_claude", {})[iss] = job["id"]
            else:
                res["resume"][iss] = job["id"]
    titles = {}
    for iss, name in manual_project_issues(res["free"], titles=titles).items():
        res["free"].remove(iss)
        res["taken"][iss] = f"{iss} is in the Linear project of {manual_only(name)}"
    if CTX.REPO_NAME == "nous":
        audits = [iss for iss in res["free"] if ci_measurement(titles.get(iss, ""))]
        if audits:
            res["ci_audits"] = audits
    # Separate a local writer restriction from actual claims. The Claude
    # loop must recheck ownership and dependencies before it takes a job.
    if res["free"] and codex_writers_problem():
        res.setdefault("needs_claude", {}).update(dict.fromkeys(res["free"]))
        res["free"] = []
    if res["free"] or res["resume"]:
        action = "continue"
    elif res.get("unchecked"):
        action = "retry_next_tick"
    elif res.get("needs_claude"):
        action = "hold"
    else:
        action = "none"
    return with_next(res, action)


# Linear's closing words: a PR body links an issue only after one of these.
CLOSING_WORDS = re.compile(
    r"(?<![A-Za-z0-9])(?:(?:clos|resolv|complet)(?:e[sd]?|ing)|fix(?:es|ed|ing)?|"
    r"implement(?:s|ed|ing)?|linear[ \t]+issue):?[ \t]+", re.I)
CLOSING_REF = re.compile(
    r"(?:https?://linear\.app/(?:[^/,\s]+/)?issue/)?"
    r"([A-Za-z][A-Za-z0-9]*-[0-9]+)(?![A-Za-z0-9])(?:/[^,\s]*)?", re.I)
CLOSING_SEPARATOR = re.compile(r"(?:[ \t]*,[ \t]*|[ \t]+)(?:and[ \t]+)?", re.I)


def body_closes_issue(body: str, issue: str) -> bool:
    """Read each same-line list once, stopping at prose or the end of the list."""
    target = issue.upper()
    for keyword in CLOSING_WORDS.finditer(body):
        pos = keyword.end()
        while ref := CLOSING_REF.match(body, pos):
            if ref[1].upper() == target:
                return True
            separator = CLOSING_SEPARATOR.match(body, ref.end())
            if not separator:
                break
            pos = separator.end()
    return False


def pr_claims(issues: list[str], deadline: float) -> dict:
    """Ask only about locally unclaimed issues, preserving the caller's order and deadline."""
    out = {}
    keys = list(dict.fromkeys(issues))
    for start in range(0, len(keys), PR_WINDOW):
        group = keys[start:start + PR_WINDOW]
        left = deadline - time.monotonic()
        if left <= 0:
            break
        data = None
        if len(group) > 1 and all(re.fullmatch(r"[A-Za-z][A-Za-z0-9]*-[0-9]+", k) for k in group):
            data = pr_window_read(True, group, min(15, left))
        for i, issue in enumerate(group):
            if data is not None:
                page = data.get(f"p{i}")
                if not isinstance(page, dict):
                    continue
                info = page.get("pageInfo")
                more = info.get("hasNextPage") if isinstance(info, dict) else None
                hits, count = page.get("nodes"), page.get("issueCount")
                if more is False:
                    if isinstance(hits, list) and type(count) is int and len(hits) == count <= 10:
                        out[issue] = claiming_prs(issue, hits)
                    continue
                if more is not True or type(count) is not int or count >= 200:
                    continue
            # One issue, older GitHub, or a long page. The same 60s covers
            # the batch and every paginated read. Do not lose confirmed peers.
            left = deadline - time.monotonic()
            if left > 0:
                out[issue] = prs_naming(issue, timeout=min(30, left))
    return out


def prs_naming(iss: str, *, timeout: float = 30) -> list[int] | None:
    """PRs that claim the issue: their branch or title names it, or their body
    links it with a closing word ("Fixes GOO-452", "Closes: GOO-1, GOO-452"),
    as Linear links them. A bare mention in a body (a follow-up list, a "see
    also") claims nothing: it once hid three follow-up issues from the loop.
    GitHub splits a bare GOO-452 into GOO and 452, so search the quoted phrase
    and check each hit. None on failure or an incomplete search."""
    # gh paginates up to --limit. At the cap it cannot tell us whether
    # another claim exists, including after a rebuilt job's own PR.
    limit = 200
    try:
        res = gh("pr", "list", "--repo", CTX.GH_REPO, "--state", "all", "--search", f'"{iss}"',
                 "--json", "number,title,body,headRefName", "--limit", str(limit), timeout=timeout)
        if res.returncode != 0:
            return None
        hits = json.loads(res.stdout)
    except (OSError, subprocess.TimeoutExpired, ValueError):
        return None
    if not isinstance(hits, list) or len(hits) >= limit:
        return None
    return claiming_prs(iss, hits)


def claiming_prs(iss: str, hits: list) -> list[int] | None:
    if any(not isinstance(p, dict) or type(p.get("number")) is not int or p["number"] <= 0
           or not isinstance(p.get("body"), str)
           or any(not isinstance(p.get(k), str) or not p[k].strip() for k in ("title", "headRefName"))
           for p in hits):
        return None
    one = rf"(?<![A-Za-z0-9]){re.escape(iss)}(?![0-9])"
    word = re.compile(one, re.I)
    if len({p["number"] for p in hits}) != len(hits):
        return None  # duplicate rows could have displaced a claiming PR
    return [p["number"] for p in hits
            if word.search(p["title"] + " " + p["headRefName"])
            or body_closes_issue(p["body"], iss)]


# statusline-tap writes usage/<session_id>.json per session (and usage.json,
# the last writer's, for older readers). The budget reads only its own
# session's file: another session's reading (a different or stale account
# view) once paused the factory for hours.
USAGE_DIR = "usage"  # under FACTORY
# Start a new job only below these usage levels, leaving headroom for the
# user's own parallel sessions. Owner asked to pace by Claude limits 2026-11-24.
# FACTORY_BUDGET_LIMITS ("seven_day=50" or "five_hour=40,seven_day=50") lowers
# the named windows' limits for ONE session. GOO-825: any session can set its
# own environment, so it never raises one; only a release changes LIMITS. The
# factory loops and skills never set it; they always run on these defaults.
LIMITS = {"five_hour": 75, "seven_day": 85}
BUDGET_LIMITS_ENV = "FACTORY_BUDGET_LIMITS"
USAGE_MAX_AGE = 1800  # seconds; older data means no session refreshed it
USAGE_TRUST = 6 * 3600  # an older reading is ignored: GO


def cmd_budget() -> None:
    """Exit 0: GO. Exit 1: WAIT, with the epoch second to wake at."""
    st = budget_state()
    print(json.dumps(st))
    if not st["go"]:
        sys.exit(1)


def budget_limits() -> tuple[dict, dict]:
    """The limits this session runs on, and the fields they add to the
    budget JSON. Unset (or empty) FACTORY_BUDGET_LIMITS: LIMITS, no fields.
    A valid value ("window=int" items, comma-separated; each window of
    LIMITS at most once; 1 to that window's default) lowers those windows
    only: `limits` and `limits_source: env`. Anything else, a higher limit
    too, fails closed: LIMITS for every window, and `limits_error` says why."""
    raw = os.environ.get(BUDGET_LIMITS_ENV)
    if not raw:
        return dict(LIMITS), {}

    def bad(why: str) -> tuple[dict, dict]:
        return dict(LIMITS), {"limits_error": f"{BUDGET_LIMITS_ENV}: {why}"[:200]}

    caps = dict(LIMITS)
    seen = set()
    for item in raw.split(","):
        item = item.strip()
        if not item:
            return bad("empty item")
        win, eq, val = item.partition("=")
        win, val = win.strip(), val.strip()
        if not eq:
            return bad(f"{item!r} is not window=int")
        if win not in LIMITS:
            return bad(f"unknown window {win!r} (known: {', '.join(LIMITS)})")
        if win in seen:
            return bad(f"{win} given twice")
        if not re.fullmatch(r"[0-9]{1,3}", val) or not 1 <= int(val) <= 100:
            return bad(f"{win} limit {val!r} is not an integer 1..100")
        if int(val) > LIMITS[win]:
            return bad(f"{win} limit {val} is above the default {LIMITS[win]}: a session may only lower it")
        seen.add(win)
        caps[win] = int(val)
    return caps, {"limits": dict(caps), "limits_source": "env"}


def budget_state() -> dict:
    """The budget answer as a dict: {"go": bool, "why", ...}. Reads only
    this session's own status-line reading; without a usable one (none, not
    JSON, older than 6 h, or a full window with no reset time) it is GO, and
    `reading` says why. The limits are LIMITS, or this session's
    FACTORY_BUDGET_LIMITS (budget_limits), whose fields every answer carries."""
    caps, extra = budget_limits()
    st = _budget_state(caps)
    st.update(extra)
    return st


def _budget_state(caps: dict) -> dict:
    t = now()
    sid = usage_session_id()
    f = FACTORY / USAGE_DIR / f"{sid}.json" if re.fullmatch(r"[A-Za-z0-9_-]+", sid) else None
    if f is None or not f.exists():
        why = "no session id" if f is None else "no reading from this session's status line yet"
        return {"go": True, "why": "no usage data; starting", "reading": why}
    try:
        data = json.loads(f.read_text())
        seen = int(data.get("seen_at") or 0)
        limits = data.get("rate_limits") or {}
        if not isinstance(limits, dict):
            raise ValueError("rate_limits is not an object")
        wins = {}
        for win in LIMITS:
            w = limits.get(win) or {}
            pct = w.get("used_percentage")
            wins[win] = (None if pct is None else float(pct), int(w.get("resets_at") or 0))
    except (ValueError, OSError, AttributeError, TypeError) as e:
        return {"go": True, "why": "usage data unreadable; starting",
                          "reading": f"unparsable: {e}"[:200]}
    if t - seen > USAGE_TRUST:
        return {"go": True, "why": "usage data too old; starting",
                          "reading": f"older than {USAGE_TRUST // 3600} h"}
    stale = t - seen > USAGE_MAX_AGE
    wait_until, why, unknown = 0, [], []
    for win, cap in caps.items():
        pct, reset = wins[win]
        if pct is None or (reset and reset <= t):
            continue  # window absent or already reset
        if pct >= cap:
            if not reset:
                unknown.append(f"{win} {pct:.0f}% >= {cap}% but no resets_at")
                continue  # no time to wake at: never a pause without end
            why.append(f"{win} {pct:.0f}% >= {cap}%")
            wait_until = max(wait_until, reset)
    if why:
        return {"go": False, "why": "; ".join(why), "wake_at": wait_until,
                "stale": stale, "reading": "own"}
    return {"go": True, "why": "under limits" + (" (data stale)" if stale else ""),
            "usage": limits,
            "reading": "; ".join(unknown) if unknown else "own"}


def list_row(d: dict, stale: str | None) -> dict:
    """One job of `F list`: the values both forms print. lease is None for a
    job that is not active, and for every job when the list is stale."""
    return {"id": d["id"], "phase": d["phase"], "round": d.get("round"), "pr": d.get("pr") or None,
            "home": d.get("home") or None, "linear": d.get("linear") or None,
            "lease": lease_state(d) if d.get("phase") in ACTIVE and not stale else None}


def cmd_list(as_json: bool = False) -> None:
    """One line per job. `as_json` (`list --json`, GOO-886): the same jobs
    as one JSON object, the stable shape the usage text documents, so a
    tool (the factory UI) reads fields instead of parsing the lines."""
    try:
        shared, stale = STORE.list(), None
        write_targets(shared)  # keep gh-guard's list of factory PRs fresh
        # Only an active lease uses local worktree activity.
        jobs = [merge(s, read_local(s["id"])) if s.get("phase") in ACTIVE else s
                for s in sorted(shared, key=lambda d: d["id"])]
    except StoreError as e:
        jobs, stale = cached_jobs(), str(e)
    rows = [list_row(d, stale) for d in jobs]
    if as_json:
        for job, row in zip(jobs, rows):
            row["owner_status"] = None if stale else owner_status(job)
        print(json.dumps({"offline": stale, "jobs": rows}))
    else:
        if stale:
            print(f"STALE (offline: {stale}); showing this Mac's cache")
        for r in rows:
            print(f"{r['id']:52} {r['phase']:10} round={r['round']} pr={r['pr'] or '-'}"
                  f" home={r['home'] or '-'} lease={r['lease'] or '-'}")
    if stale:
        sys.exit(4)


def cmd_constants() -> None:
    """GOO-886: the constants other tools read instead of copying them (the
    factory UI's budget view and its port check). Prints module values only:
    no job, file, Linear or network access, so it is a read-only command."""
    print(json.dumps({
        "budget_limits": dict(LIMITS),
        "usage_max_age_s": USAGE_MAX_AGE,
        "usage_trust_s": USAGE_TRUST,
        "job_ports": [PORT_LO, PORT_HI],
        "verify_ports": [VERIFY_PORT_LO, VERIFY_PORT_HI],
        "verify_deny_ports": sorted(set(VERIFY_DENY_PORTS)),
    }))


def cmd_show(job: str) -> None:
    try:
        shared = STORE.get(job)
    except StoreError as e:
        loc = read_local(job)
        if not loc.get("cache"):
            store_fail(e)
        age = now() - int(loc.get("cache_at") or 0)
        print(f"STALE (offline: {e}; cache read {age}s ago)", file=sys.stderr)
        d = merge(loc["cache"], loc)
        print(json.dumps({**d, "here": d.get("home") == host()}, indent=2))
        sys.exit(4)
    if shared is None:
        die(f"no job {job!r} in Linear")
    d = merge(shared, read_local(job))
    write_local(d)
    # here: the job's home is this Mac, where reopen, push and rework run.
    # pr_review_doc_matches: the Linear pr-review document holds the findings
    # for the recorded CHANGES head (None without a recorded CHANGES).
    ch = d.get("pr_review_changes")
    doc_head = ((d.get("docs") or {}).get("pr-review") or {}).get("head")
    if d.get("checkpoint"):
        d["checkpoint_current"] = checkpoint_current(d)
    print(json.dumps({**d, "here": d.get("home") == host(),
                      "pr_review_doc_matches": (doc_head == ch) if ch else None}, indent=2))


def existing_worktree_problem(wt: Path, branch: str | None, location: str = "",
                              same_repo: bool = False) -> str | None:
    top = git("rev-parse", "--show-toplevel", cwd=wt, check=False)
    if not top or Path(top).resolve() != wt.resolve():
        if not location:
            return (f"{wt} exists but is not a git worktree of its own (git sees "
                    f"{top or 'no repository'}); settle it by hand")
        problem = "is not a Git checkout of its own"
    else:
        cur = git("branch", "--show-current", cwd=wt, check=False)
        if cur == branch:
            if location == "default" or same_repo:
                common = git("rev-parse", "--path-format=absolute", "--git-common-dir", cwd=wt, check=False)
                if not common or _real(common) != git_common_dir():
                    return (f"The {location or 'job'} worktree does not belong to this repository. "
                            "Check it on the home Mac.")
            return None
        if not location:
            return f"worktree {wt} is on {cur or 'a detached HEAD'}, not {branch}; settle it by hand"
        problem = f"is on {cur or 'a detached HEAD'} instead of {branch}"
    return (f"The {location} worktree {problem}. Keep this job parked. "
            "Report the local job branch on the home Mac. Leave the checkout intact.")


def detached_branch_in_use(branch: str, prunable: set[str]) -> bool:
    """Git keeps a branch busy during rebase and bisect even when HEAD is detached."""
    common = git_common_dir()
    if not common:
        raise OSError("missing Git directory")
    # Read Git's own records, never run commands in another checkout.
    roots = [Path(common)]
    linked = Path(common) / "worktrees"
    if linked.is_symlink():
        raise OSError("unexpected worktree registry")
    if linked.is_dir():
        roots.extend(linked.iterdir())
    for root in roots:
        if root.is_symlink():
            raise OSError("unexpected worktree record")
        for name in ("BISECT_START", "rebase-merge/head-name", "rebase-apply/head-name"):
            p = root / name
            if p.parent.is_symlink():
                raise OSError("unexpected operation record")
            if not p.is_file():
                continue
            data = out_file(p, common, limit=4096, strict=True, scrub=False)
            expected = branch if name == "BISECT_START" else f"refs/heads/{branch}"
            if not data or data.rstrip(b"\n") != expected.encode():
                continue
            if prunable and root != Path(common):
                # Only ignore a reservation Git itself has marked prunable.
                ref = out_file(root / "gitdir", common, limit=4096, strict=True, scrub=False)
                if not ref:
                    raise OSError("missing worktree path")
                path = os.path.normpath(root / os.fsdecode(ref.rstrip(b"\n")))
                if os.path.dirname(path) in prunable:
                    continue
            return True
    return False


def rework_path_problem(d: dict, *, diagnose: bool = False) -> str | None:
    """Check for an unusable path before prompting or recording a waiver."""
    if d.get("home") not in (None, host()):
        return None
    recorded = Path(d.get("worktree") or read_local(d["id"]).get("worktree") or "/nonexistent")
    if recorded.is_symlink():
        return "The recorded worktree is a symlink. Verify the checkout on the home Mac before reopening."
    if recorded.is_dir():
        if job_repo(d) == CTX.REPO_NAME and recorded == CTX.WORKTREES / f"factory-{d['id']}":
            return existing_worktree_problem(recorded, d.get("branch"), "default")
        # PR decisions check the branch and revision in local_rework_tip.
        # First pushes and protected approvals also need a usable checkout.
        if diagnose or first_push_recovery(d) or resolving(d) or not waits_on_owner(d):
            return existing_worktree_problem(recorded, d.get("branch"), "recorded", job_repo(d) == CTX.REPO_NAME)
        return None
    if recorded.exists():
        return "The recorded worktree is not a directory. Check the path on the home Mac."
    if job_repo(d) != CTX.REPO_NAME:
        return None  # Never inspect another profile's default location.
    fallback = CTX.WORKTREES / f"factory-{d['id']}"
    if fallback.is_symlink():
        return f"The default worktree {fallback.name} is a symlink. Check the path on the home Mac."
    if not fallback.exists():
        # Worktree setup prunes stale registrations but cannot take a
        # branch in use elsewhere. NUL separators keep path data distinct.
        unavailable = "Cannot verify the local worktree list. Keep the job parked and check Git on the home Mac."
        try:
            listing = _git_run(["worktree", "list", "--porcelain", "-z"], CTX.REPO, errors="replace")
        except OSError:
            return unavailable
        if listing.returncode or not listing.stdout:
            return unavailable
        busy = ("The local job branch is attached to another worktree. Keep this job parked. "
                "Report the checkout on the home Mac and leave it intact.")
        detached = False
        prunable = set()
        for entry in listing.stdout.split("\0\0"):
            fields = entry.split("\0")
            if any(field.split(" ", 1)[0] == "prunable" for field in fields):
                prunable.add(fields[0].removeprefix("worktree "))
                continue
            if f"branch refs/heads/{d.get('branch')}" in fields:
                return busy
            detached |= "detached" in fields
        try:
            if detached and detached_branch_in_use(d.get("branch") or "", prunable):
                return busy
        except (OSError, OutFileBad):
            return unavailable
    elif not fallback.is_dir():
        return f"The default worktree {fallback.name} is not a directory. Check the path on the home Mac."
    elif problem := existing_worktree_problem(fallback, d.get("branch"), "default"):
        return problem
    # An occupied fallback needs manual recovery. Before publication
    # a terminal waiver can only name the original local checkout.
    unpublished = not d.get("pushed_head") and (d.get("resolve") or {}).get("head")
    if resolving(d) and (fallback.is_dir() or unpublished):
        return ("Verify the job branch and restore the recorded worktree on the home Mac "
                "before retrying F resolve in the owner's terminal. Preserve any local edits.")
    if first_push_recovery(d):
        # Even with a usable fallback the retained branch may have moved.
        retry = d["retry_push"]
        message = "Verify the retained local job branch on the home Mac before resuming this push."
        try:
            tip = git("rev-parse", "--verify", "--quiet", f"refs/heads/{d['branch']}",
                      cwd=CTX.REPO, check=False)
            if not tip or (retry.get("answer_sha") and tip != retry.get("head")):
                return message
        except OSError:
            return message
    return None


def ensure_worktree(d: dict, *, retry_head: str | None = None) -> None:
    """Give a job a worktree on this Mac. An existing local job branch is
    attached as it is, never moved: it may hold commits that exist nowhere
    else (sync_worktree reconciles it with the PR branch). It only
    fast-forwards to the pushed branch when every local commit is on it.
    Without a local branch: from the pushed branch, or off base_sha.
    An existing folder is reused only when it is a worktree of its own (its
    top level is that folder) on the job branch, and it fast-forwards the
    same way: git run inside a plain folder acts on the primary checkout."""
    recorded = Path(d.get("worktree") or "/nonexistent")
    wt = recorded if recorded.is_dir() else CTX.WORKTREES / f"factory-{d['id']}"
    checked = active_pr_rework(d) or resolving(d) or bool(retry_head)
    if checked and (recorded.is_symlink() or wt.is_symlink()):
        die("Verify the local job branch before reopening. The worktree path is a symlink.", 1)
    br = d["branch"]
    existing = wt.is_dir()  # A rerun may find a checkout created before a refusal.
    default = wt == CTX.WORKTREES / f"factory-{d['id']}"
    location = "default" if default and checked else ""
    same_repo = checked and job_repo(d) == CTX.REPO_NAME
    if existing and (problem := existing_worktree_problem(wt, br, location, same_repo)):
        die(problem, 1)
    remote = remote_head(d)
    if retry_head and remote and remote != retry_head:
        die("The published job branch differs from the reviewed push. Check it before retrying.", 1)
    if existing:
        local = git("rev-parse", "HEAD", cwd=wt)
        if retry_head and local != retry_head:
            die("The reviewed branch moved. Check it before retrying the push.", 1)
        if remote and local != remote:
            git("fetch", "origin", f"+refs/heads/{br}:refs/remotes/origin/{br}", "--quiet",
                net=True)
            if is_ancestor(local, remote, wt) and not git("status", "--porcelain", cwd=wt):
                git("merge", "--ff-only", "--quiet", f"origin/{br}", cwd=wt)
        if wt == recorded:
            return
    else:
        CTX.WORKTREES.mkdir(parents=True, exist_ok=True)
        if remote:
            git("fetch", "origin", f"+refs/heads/{br}:refs/remotes/origin/{br}", "--quiet",
                net=True)
        else:
            git("fetch", "origin", CTX.BASE_BRANCH, "--quiet", net=True)
        local = git("rev-parse", "--verify", "--quiet", f"refs/heads/{br}", check=False)
        if retry_head and local != retry_head:
            die("The reviewed branch moved. Check it before retrying the push.", 1)
        # A worktree folder deleted by hand stays registered, and `worktree
        # add` then refuses its path and its branch. Pruned in the repo
        # (cwd REPO), never in a job folder.
        git("worktree", "prune", cwd=CTX.REPO, check=False)
        if local:
            git("worktree", "add", "--quiet", str(wt), br)
            if remote and local != remote and is_ancestor(local, remote, wt):
                git("merge", "--ff-only", "--quiet", f"origin/{br}", cwd=wt)
        elif remote:
            git("worktree", "add", "--quiet", "-b", br, str(wt), f"origin/{br}")
        else:
            git("worktree", "add", "--quiet", "-b", br, str(wt), d["base_sha"])
        git("branch", "--unset-upstream", br, check=False)
    d["worktree"] = str(wt)
    d["port"] = allocate_port(d["id"])


def cmd_adopt(job: str) -> None:
    """Move an active job to this Mac. Only the owner, from their own
    terminal; only when its lease lapsed or is free, and its pushed branch is
    all there is: nothing unpushed is ever lost. The owner authenticates
    once the move can go on (GOO-907)."""
    refusal = ("only the owner moves a job between Macs, from their own terminal; drive it on "
               "its home Mac")
    if not owner_terminal():
        die(refusal, 1)
    d = load(job)
    if d.get("draft_intent"):
        die("draft publication is unresolved; reconcile it on the job's home Mac before moving it", 5)
    if d.get("phase") not in ACTIVE:
        die(f"job is {d.get('phase')}; only active jobs live on one Mac", 1)
    if d.get("home") == host():
        die("the job already lives on this Mac", 1)
    lease = d.get("lease") or {}
    if lease.get("session") and time.time() < float(lease.get("expires") or 0):
        die(f"job {job} is leased on {lease.get('host')} until "
            f"{dt.datetime.fromtimestamp(float(lease['expires'])).isoformat(timespec='minutes')}", 3)
    remote = remote_head(d)
    if d.get("phase") != "spec":
        if not remote or not d.get("pushed_head"):
            die("the branch was never pushed; its commits exist only on "
                f"{d.get('home')}. Push from there first.", 1)
        if remote != d["pushed_head"]:
            die(f"remote head {remote[:9]} != pushed_head {d['pushed_head'][:9]}; "
                "settle that on the other Mac first", 1)
    # A job branch left on this Mac from an earlier stay is attached as it is:
    # it must hold nothing that GitHub lacks.
    local = git("rev-parse", "--verify", "--quiet", f"refs/heads/{d['branch']}", check=False)
    if local and remote and local != remote:
        git("fetch", "origin", f"+refs/heads/{d['branch']}:refs/remotes/origin/{d['branch']}",
            "--quiet", net=True)
        if not is_ancestor(local, remote, CTX.REPO):
            die(f"this Mac's branch {d['branch']} holds commits that are not on GitHub "
                f"({local[:9]}); settle it by hand before adopting", 1)
    if not is_owner(d, f"branch head on GitHub {remote}" if remote else ""):
        die(refusal, 1)
    old = d.get("home")
    d["worktree"] = None
    d["lease"], d["home"] = None, host()
    ensure_worktree(d)
    take_lease(d)
    save(d)
    print(json.dumps({"id": job, "home": host(), "from": old, "worktree": d["worktree"],
                      "port": d.get("port")}))


def cmd_migrate(argv: list[str]) -> None:
    """Copy pre-Linear job.json files into Linear, once, from the Mac that
    built them. Jobs already in Linear are left alone. The upload is the
    owner's (GOO-906: it uploads each job.json as it is): every file is
    checked first, then the owner is asked once (is_owner, GOO-907) before
    anything changes. `--dry-run` changes nothing and asks no one."""
    dry, skip_done = "--dry-run" in argv, "--skip-done" in argv
    todo = []
    for jf in sorted(JOBS.glob("*/job.json")):
        try:
            old = json.loads(jf.read_text())
            if not isinstance(old, dict) or ("cache" not in old and not isinstance(old.get("id"), str)):
                raise ValueError("no job id")
        except (OSError, ValueError) as e:  # GOO-868: was a crash (exit 6)
            die(f"{jf.parent.name}/job.json is not a job file ({e}); fix or move it, "
                "then run migrate again (jobs done so far are skipped)")
        if "cache" in old:
            continue  # already a cache file
        jid = old["id"]
        if skip_done and old.get("phase") in DONE:
            print(f"skip {jid}: {old.get('phase')}"); continue
        if not old.get("linear"):
            print(f"skip {jid}: no Linear issue"); continue
        try:
            if STORE.get(jid) is not None:
                print(f"skip {jid}: already in Linear"); continue
        except StoreError as e:
            store_fail(e)
        if dry:
            print(f"would migrate {jid} -> {old['linear']}")
        todo.append((jf, old))
    if dry or not todo:
        return
    if not is_owner(None, "uploads " + ", ".join(old["id"] for _, old in todo)):
        die("migrate is the owner's, from their own terminal: it uploads job.json files "
            "as they are", 1)
    for jf, old in todo:
        print(f"migrate {old['id']} -> {old['linear']}")
        backup = jf.with_name("job.pre-linear.json")
        if not backup.exists():
            backup.write_text(json.dumps(old, indent=2) + "\n")
        old.setdefault("home", host())
        old["rev"] = 0
        lease = old.get("lease") or {}
        if lease.get("session"):
            lease.setdefault("host", host())
            lease.setdefault("expires", float(lease.get("beat") or 0) + LEASE_STALE)
        save(old)
