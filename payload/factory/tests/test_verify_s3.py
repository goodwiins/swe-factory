"""Verifier v1, build step 3: the gates, built and tested but not switched
on. `verdicts` with the verify lens and INCONCLUSIVE, `approval_problems`
(the push gate), `evidence`, the PR line, and the text of the skills,
approver, code reviewer and builder (VERIFIER-SPEC.md sections 6.5, 6.6,
6.8, 6.9 and 7, GitHub).

The numbers in the docstrings are the tests of section 9.1.

Modes off and shadow must not change anything that gates today:
`test_existing_suite_is_unchanged_in_each_mode` runs the whole of
test_factory.py again with the mode file forced to `off`, `shadow`, and
`gate` with a gate date after every test job was made.

Run: cd ~/.claude/factory/tests && uv run -q --no-project --with pytest python -m pytest -q
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import signal
import subprocess
import sys
from pathlib import Path

import pytest

from test_factory import (BIN, F, as_host, call, jobs, make_job, recorded_note,  # noqa: F401
                          recording_run)
from test_verify_s1 import set_mode, spec_text, vjobs  # noqa: F401
from test_verify_s2 import JID, snapshot_entry, to_red_and_flip, vt  # noqa: F401

STAGE = BIN.parent.parent  # mirrors ~/.claude
TESTS = Path(__file__).resolve().parent
H, OLD, B = "c" * 40, "d" * 40, "b" * 40
GATE = "gate 2026-11-01"
NEW, OLDJOB = "2026-11-25T10:00:00", "2026-10-01T10:00:00"
PIN = {"kind": "bug", "reproducible": "yes", "reason": None, "proof": "pytest",
       "surface": "GET /x", "surface_404": False, "spec_sha": "a" * 64, "at": 1}


# Where the helper would write on this Mac if a test lost its redirects
# (read at import, before any fixture patches them).
# Parallel jobs step 1: the parallel mode file, log and lock files too.
LIVE_VERIFY = tuple(getattr(F, n) for n in (
    "VERIFY_MODE_FILE", "VERIFY_DIR", "VERIFY_PRIV", "VERIFY_LIB",
    "VERIFY_BACKTEST", "VERIFY_TIKTOKEN_CACHE",
    "PAR_MODE_FILE", "PAR_LOG", "PAR_LOCK", "PAR_GIT_LOCK") if hasattr(F, n))


# 1.4 minors (N4 guard): the snapshot key that holds the real jobs seen
# when it was taken (not a path; live_writes never lists it).
REAL_JOBS_KEY = "\0real-jobs"


def path_snapshot(paths, jobs=None) -> dict:
    """Every file and folder under `paths`, with its size and mtime (and a
    small .jsonl log's digest, test_verify_s2.snapshot_entry): the
    live-write guard compares two of these. With `jobs` (the live jobs/
    folder), also the real jobs at this moment under REAL_JOBS_KEY: the
    guard counts a job real only if it was real at the before snapshot."""
    snap: dict = {}
    if jobs is not None:
        snap[REAL_JOBS_KEY] = tuple(sorted(real_jobs(jobs)))
    for root in paths:
        root = Path(root)
        for p in ([root] + (sorted(root.rglob("*")) if root.is_dir() else [])):
            try:
                st = p.lstat()
            except OSError:
                snap[str(p)] = None
                continue
            snap[str(p)] = snapshot_entry(p, st)
    return snap


LIVE_VERIFY_DIR, LIVE_VERIFY_PRIV = F.VERIFY_DIR, F.VERIFY_PRIV
LIVE_JOBS = LIVE_VERIFY_PRIV.parent / "jobs"   # the N4 follow-up's real jobs (read only)
# Spec 1.3 (N4): what a concurrent real verify run owns, once seen, for the
# rest of the session (a run's mark lives only while one invocation runs).
CONCURRENT: dict = {"tokens": set(), "nonces": set()}


def concurrent_owned(verify_dir, priv) -> dict:
    """Spec 1.3 (N4): what a real verify run of another process owns now
    under the live folders: the env tokens whose private folder holds the
    profile of a sandbox mark that F.verify_marks_live finds live with an
    owner other than this pytest process, the env tokens (and confirm
    folders) of records whose groups F.owner_alive finds live, and those
    marks' nonces."""
    priv = Path(priv)
    nonces = foreign_live_marks(priv)
    tokens = set()
    envs = priv / "envs"
    for d in (sorted(envs.iterdir()) if envs.is_dir() else []):
        if any((d / f"sandbox-{n}.sb").exists() for n in nonces):
            tokens.add(d.name)
    for rp in sorted(priv.glob("*/*.json")):
        try:
            rec = json.loads(rp.read_text())
        except (OSError, ValueError):
            continue
        if not isinstance(rec, dict):
            continue
        if any(isinstance(g, dict) and F.owner_alive(g) for g in rec.get("groups") or []):
            tokens.add(str(rec.get("token")))
            ce = (rec.get("confirm_env") or {}).get("dir") if isinstance(rec.get("confirm_env"), dict) else None
            if ce:
                tokens.add(Path(ce).name)
    return {"tokens": tokens, "nonces": nonces}


def foreign_live_marks(priv) -> set:
    """Spec 1.3 (N4), the live-owner check: the nonces of the marks under
    `priv`/marks that F.verify_marks_live finds live and whose owner is a
    process other than this pytest process. Read only."""
    priv = Path(priv)
    live, _ = F.verify_marks_live(priv=priv)
    nonces = set()
    for n in live:
        try:
            g = json.loads((priv / F.VERIFY_MARKS / f"{n}.mark").read_text())
            if int(g.get("owner") or 0) != os.getpid():
                nonces.add(n)
        except (OSError, ValueError, TypeError, AttributeError):
            continue
    return nonces


def owned_roots(verify_dir, priv, owned: dict) -> tuple[list, set]:
    """Spec 1.3 (N4): the folders and files `owned` names: each owned env
    folder (verify/<token>, verify-private/envs/<token>), the record, lock
    and store of a record with an owned token (folders), and the live marks
    (files)."""
    verify_dir, priv = Path(verify_dir), Path(priv)
    roots = [r for t in owned["tokens"] for r in (verify_dir / t, priv / "envs" / t)]
    files = {priv / F.VERIFY_MARKS / f"{n}.mark" for n in owned["nonces"]}
    for rp in (sorted(priv.glob("*/*.json")) if owned["tokens"] else []):
        try:
            tok = json.loads(rp.read_text()).get("token")
        except (OSError, ValueError, AttributeError):
            continue
        if tok in owned["tokens"]:
            stem = rp.parent / rp.stem
            roots.append(stem)
            files |= {rp, stem.with_suffix(".lock")}
    return roots, files


def concurrent_path(path: str, roots: list, files: set) -> bool:
    """Is `path` inside what owned_roots named?"""
    p = Path(path)
    return p in files or any(p == r or r in p.parents for r in roots)


# N4 follow-up: folders of verify-private that are never a job's records.
PRIV_NOT_JOBS = ("envs", F.VERIFY_MARKS, "host-tmp")


def plain_name(n) -> bool:
    """A single path part (no separator, not `.` or `..`): safe to join."""
    return isinstance(n, str) and n not in ("", ".", "..") and Path(n).name == n and "\\" not in n


def real_jobs(jobs) -> set:
    """N4 follow-up: the ids of the real jobs, the folders of `jobs` (the
    live ~/.claude/factory/jobs beside the guarded paths) that hold a
    job.json. Read only. The suite's own jobs live in tmp FACTORY folders,
    so a test that leaks a write names a job that is not here."""
    jobs = Path(jobs)
    try:
        names = sorted(os.listdir(jobs))
    except OSError:
        return set()
    return {n for n in names if plain_name(n) and n not in PRIV_NOT_JOBS and (jobs / n / "job.json").is_file()}


def real_job_tokens(priv, real: set) -> set:
    """N4 follow-up: the env tokens a record of a real job names (the
    "token" of verify-private/<real job>/*.json, and its confirm env's
    folder). Read only."""
    tokens = set()
    for j in sorted(real):
        for rp in sorted((Path(priv) / j).glob("*.json")):
            try:
                rec = json.loads(rp.read_text())
            except (OSError, ValueError):
                continue
            if not isinstance(rec, dict):
                continue
            ce = rec.get("confirm_env")
            ce = Path(str(ce.get("dir"))).name if isinstance(ce, dict) and ce.get("dir") else None
            tokens |= {t for t in (rec.get("token"), ce) if plain_name(t)}
    return tokens


def appended_real_rows(path: str, b, a, real: set) -> bool:
    """N4 follow-up, rule (d): did the .jsonl log at `path` only grow, by
    whole appended lines that each name a real job ("job")? The first
    b-size bytes must still have the digest of the before snapshot; every
    line from there to the end of the line the after snapshot stopped in
    must be a JSON object whose "job" is in `real`. Read only."""
    if not (b and a and len(b) == 3 and b[0] >= 0 and a[0] > b[0]):
        return False
    try:
        data = Path(path).read_bytes()
    except OSError:
        return False
    if len(data) < a[0] or hashlib.sha256(data[:b[0]]).hexdigest() != b[2]:
        return False
    end = data.find(b"\n", a[0] - 1)
    if end < 0:
        return False
    for line in data[b[0]:end + 1].splitlines():
        try:
            row = json.loads(line)
        except ValueError:
            return False
        if not (isinstance(row, dict) and isinstance(row.get("job"), str) and row["job"] in real):
            return False
    return True


def live_writes(before: dict, after: dict, verify_dir, priv, owned: dict) -> list:
    """The paths that changed between two snapshots, less what a concurrent
    real verify run owns (spec 1.3, N4) and, N4 follow-up, what a real
    factory session of another process writes (a backtest tester's helper
    calls end before the teardown, so they leave no live owner):

    (b) anything under verify-private/<J>/ where <J> is a real job: a
        folder of the live jobs/ whose job.json was there at the before
        snapshot (its REAL_JOBS_KEY, path_snapshot(..., jobs=)); 1.4
        minors: a job.json made meanwhile (a leak that also writes a job)
        does not count, and a before snapshot without the key has no real
        job;
    (c) anything under verify/<token>/ or verify-private/envs/<token>/
        where <token> is named by a record of a real job, or (the 1.3 rule)
        owned by a live mark or live group owner of another process;
    (d) a .jsonl log (verify-backtest.jsonl, a runs log) that only grew by
        appended lines whose "job" is a real job;
    (a) verify/, verify-private/, verify-private/envs/ or (1.4 minors)
        verify-private/marks/ whose only change is its mtime and none of
        whose changed children is listed (a real session's short-lived
        mark changes marks/' mtime);
    (e) 1.4 minors: a mark file present at the teardown whose owner is a
        live process other than this one (foreign_live_marks, the 1.3
        live-owner check). A mark of this process, or of a dead owner,
        still counts.

    A folder whose only change is its mtime is also let through when it
    holds an ignored path in either snapshot (an ignored child was added
    or removed; any other child that changed is listed on its own). Every
    other change counts: verify.mode, the tiktoken cache, a write naming a
    job that is not real."""
    changed = [k for k in set(before) | set(after) if k != REAL_JOBS_KEY and before.get(k) != after.get(k)]
    if not changed:
        return []
    verify_dir, priv = Path(verify_dir), Path(priv)
    real = {j for j in before.get(REAL_JOBS_KEY) or () if plain_name(j) and j not in PRIV_NOT_JOBS}
    roots, files = owned_roots(verify_dir, priv, owned)
    files |= {priv / F.VERIFY_MARKS / f"{n}.mark" for n in foreign_live_marks(priv)}
    roots += [priv / j for j in sorted(real)]
    roots += [r for t in sorted(real_job_tokens(priv, real)) for r in (verify_dir / t, priv / "envs" / t)]
    ignored = {k for k in set(before) | set(after) if concurrent_path(k, roots, files)} if (roots or files) else set()
    parents = {str(verify_dir), str(priv), str(priv / "envs"), str(priv / F.VERIFY_MARKS)}

    def mtime_only(k) -> bool:
        b, a = before.get(k), after.get(k)
        return bool(b and a and b[0] == -1 and a[0] == -1)

    out = []
    for k in changed:
        if k in ignored or k in parents:
            continue
        if mtime_only(k) and any(Path(k) in Path(i).parents for i in ignored):
            continue
        if k.endswith(".jsonl") and appended_real_rows(k, before.get(k), after.get(k), real):
            continue
        out.append(k)
    # (a), deepest first: verify-private/envs before verify-private.
    for k in sorted((k for k in changed if k in parents), key=lambda k: -len(Path(k).parts)):
        if k in ignored:
            continue
        if mtime_only(k) and (any(Path(k) in Path(i).parents for i in ignored)
                              or not any(Path(k) in Path(o).parents for o in out)):
            continue
        out.append(k)
    return sorted(out)


@pytest.fixture(autouse=True)
def _live_verify_paths_untouched():
    """Fix round 1 (review issue 3): no test of this module writes the live
    verify paths. A first draft of the dispute test called
    `monkeypatch.undo()`, which also undid the fixtures' redirects, and its
    next `set_mode("off")` wrote ~/.claude/factory/verify.mode.

    Spec 1.3 (N4): a concurrent real verify run (another process, with a
    live mark or a live group owner) may write its own env folders, marks
    and record meanwhile; those paths do not fail the test."""
    def owned_now():
        got = concurrent_owned(LIVE_VERIFY_DIR, LIVE_VERIFY_PRIV)
        for k in CONCURRENT:
            CONCURRENT[k] |= got[k]
    owned_now()
    before = path_snapshot(LIVE_VERIFY, jobs=LIVE_JOBS)
    yield
    after = path_snapshot(LIVE_VERIFY)
    owned_now()
    changed = live_writes(before, after, LIVE_VERIFY_DIR, LIVE_VERIFY_PRIV, CONCURRENT)
    assert not changed, f"a test wrote the live verify paths: {changed}"


# ------------------------------------------------------------ harness --

def job(jobs_dir, jid="j", phase="review", lenses=("code", "security", "verify"),
        created=NEW, pin=PIN, **kw) -> dict:
    return make_job(jobs_dir, jid, phase=phase, round=1, created=created,
                    lenses_round={"1": list(lenses)}, verify_pin=pin, **kw)


def review(jobs_dir, jid, lens, verdict="PASS", h=H, b=B, line4=None) -> Path:
    f = jobs_dir / jid / "round-1" / f"review-{lens}.md"
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text(f"VERDICT: {verdict}\nHEAD: {h}\nBASE: {b}\n"
                 + (f"{line4}\n" if line4 else "") + "\n## Findings\nNone.\n")
    return f


def verify_result(jobs_dir, jid, verdict="PASS", h=H, mode="agent", why=None, flip=None,
                  entry=True, rnd="1", **over) -> Path:
    """A review-verify.md as verify-collect writes it, and its state entry
    with the matching review_sha (unless entry=False)."""
    why = why or {"PASS": "flip", "CHANGES": "still-fails"}.get(verdict, "base-not-reproduced")
    text = (f"VERDICT: {verdict}\nHEAD: {h}\nBASE: {B}\nMODE: {mode}\nPROOF: pytest\n"
            f"REPRO-SHA: none\nWHY: {why}\nCLAIMED: -\nOBSERVES: -\n\n## Runs\n")
    f = jobs_dir / jid / f"round-{rnd}" / "review-verify.md"
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text(text)
    if entry:
        e = {"verdict": verdict, "why": why, "head": h, "base": B, "mode": mode,
             "flip": verdict == "PASS" if flip is None else flip,
             "review_sha": hashlib.sha256(text.encode()).hexdigest(),
             "pr_line": (F.verify_pr_line(base=B, head=h, runner="pytest", tests=1)
                         if verdict == "PASS" else None)}
        e.update(over)
        F.STORE.docs[jid].setdefault("verify_runs", {})[rnd] = e
    return f


def verdicts(jid="j", rnd="1", capsys=None):
    code = call(F.cmd_verdicts, jid, rnd)
    out = capsys.readouterr() if capsys else None
    return code, (out.out if out else ""), (out.err if out else "")


def row(out: str, lens: str) -> str:
    return next(l for l in out.splitlines() if l.split()[0] == lens)


@pytest.fixture
def gated(vjobs, monkeypatch):
    """Gate mode since 2026-11-01, head H, a backend change."""
    PRS.clear()
    set_mode(GATE)
    monkeypatch.setattr(F, "head", lambda d: H)
    monkeypatch.setattr(F, "changed_files", lambda d: ["backend/src/a.py"])
    return vjobs


# ----------------------------------------------------------- verdicts --

def test_verdicts_accepts_inconclusive_only_by_design(gated, capsys):
    """9.1 test 51: INCONCLUSIVE counts only for the verify lens and only by
    design; any other INCONCLUSIVE escalates; a verify CHANGES is a rework."""
    job(gated)
    for lens in ("code", "security"):
        review(gated, "j", lens)
    # The by-design result exactly as verify-env writes it.
    d = F.load("j")
    F.write_bydesign(d, "1", "gate", "needs-live-service", H)
    F.save(d)
    code, out, _ = verdicts(capsys=capsys)
    assert code == 0, out
    assert row(out, "verify").split(None, 2)[1:] == [
        "INCONCLUSIVE", "allowed: not reproducible by design; the merge needs the owner's waiver"]
    # The same verdict in agent mode escalates.
    verify_result(gated, "j", "INCONCLUSIVE", why="base-not-reproduced")
    code, out, _ = verdicts(capsys=capsys)
    assert code == 2 and "INCONCLUSIVE (base-not-reproduced): escalate" in row(out, "verify")
    verify_result(gated, "j", "CHANGES")
    code, out, _ = verdicts(capsys=capsys)
    assert code == 1 and row(out, "verify").split()[1] == "CHANGES"
    verify_result(gated, "j", "PASS")
    assert verdicts(capsys=capsys)[0] == 0
    # INCONCLUSIVE is not a verdict of any other lens.
    review(gated, "j", "code", "INCONCLUSIVE")
    code, out, _ = verdicts(capsys=capsys)
    assert code == 2 and "malformed first line" in row(out, "code")


def test_verdicts_reads_shared_state_not_a_local_file(gated, capsys):
    """9.1 test 52: a hand-written or edited review file gives `not written
    by verify-collect`; a local JSON file never stands in for the state."""
    job(gated)
    for lens in ("code", "security"):
        review(gated, "j", lens)
    f = verify_result(gated, "j", "PASS", entry=False)  # hand-written, no entry
    code, out, _ = verdicts(capsys=capsys)
    assert code == 2 and "not written by verify-collect" in row(out, "verify")
    # A local job.json (the file an agent with the job folder could write)
    # claiming the result: ignored, only the Linear state counts.
    text = f.read_text()
    local = json.loads((gated / "j" / "job.json").read_text())
    fake = {"1": {"verdict": "PASS", "head": H, "flip": True, "mode": "agent",
                  "review_sha": hashlib.sha256(text.encode()).hexdigest()}}
    local["verify_runs"] = fake
    local.setdefault("cache", {})["verify_runs"] = fake
    (gated / "j" / "job.json").write_text(json.dumps(local))
    (gated / "j" / "verify-result.json").write_text(json.dumps(fake["1"]))
    assert verdicts(capsys=capsys)[0] == 2
    # Collected, then edited by hand: the SHA no longer matches.
    verify_result(gated, "j", "CHANGES")
    f.write_text(f.read_text().replace("VERDICT: CHANGES", "VERDICT: PASS"))
    code, out, _ = verdicts(capsys=capsys)
    assert code == 2 and "not written by verify-collect" in row(out, "verify")
    # The same bytes, but the entry is for another verdict or head.
    verify_result(gated, "j", "PASS")
    F.STORE.docs["j"]["verify_runs"]["1"]["verdict"] = "CHANGES"
    assert verdicts(capsys=capsys)[0] == 2
    verify_result(gated, "j", "PASS")
    F.STORE.docs["j"]["verify_runs"]["1"]["head"] = OLD
    assert verdicts(capsys=capsys)[0] == 2
    verify_result(gated, "j", "PASS")
    assert verdicts(capsys=capsys)[0] == 0


def test_verdicts_rejects_a_stale_verify_head(gated, capsys):
    """9.1 test 53: a verify result collected on an older head is stale, even
    though the state agrees with the file."""
    job(gated)
    for lens in ("code", "security"):
        review(gated, "j", lens)
    verify_result(gated, "j", "PASS", h=OLD)
    code, out, _ = verdicts(capsys=capsys)
    assert code == 2 and f"stale HEAD {OLD[:9]} != {H[:9]}" in row(out, "verify")
    verify_result(gated, "j", "INCONCLUSIVE", h=OLD, mode="by-design", why="by-design:no-runner")
    assert verdicts(capsys=capsys)[0] == 2


def test_verdicts_escalates_a_disputed_plan(gated, capsys, monkeypatch):
    """9.1 test 54: gate mode escalates `VERIFY-PLAN: DISPUTED`; in shadow mode
    it is recorded in verify_shadow and changes nothing; off ignores it."""
    job(gated, lenses=("code", "security", "verify"))
    review(gated, "j", "code", line4="VERIFY-PLAN: DISPUTED Kind none, but GET /x answers 404 now")
    review(gated, "j", "security")
    verify_result(gated, "j", "PASS")
    code, out, _ = verdicts(capsys=capsys)
    assert code == 2 and "verification plan disputed: escalate to the spec" in row(out, "code")
    review(gated, "j", "code", "CHANGES",
           line4="VERIFY-PLAN: DISPUTED Kind none, but GET /x answers 404 now")
    assert verdicts(capsys=capsys)[0] == 2  # the escalation wins over a rework
    review(gated, "j", "code", line4="VERIFY-PLAN: OK")
    assert verdicts(capsys=capsys)[0] == 0
    # A job made before the gate date is judged as before.
    job(gated, "o", lenses=("code", "security"), created=OLDJOB, pin=None)
    review(gated, "o", "code", line4="VERIFY-PLAN: DISPUTED x")
    review(gated, "o", "security")
    assert verdicts("o", capsys=capsys)[0] == 0
    # Shadow: the same rows and exit code as without the line; recorded.
    set_mode("shadow")
    job(gated, "s", lenses=("code", "security"))
    review(gated, "s", "security")
    review(gated, "s", "code")
    plain = verdicts("s", capsys=capsys)
    review(gated, "s", "code", line4="VERIFY-PLAN: DISPUTED Reproducible no, but a pytest fixture works")
    shadow = verdicts("s", capsys=capsys)
    assert shadow[:2] == plain[:2] and plain[0] == 0
    assert F.STORE.docs["s"]["verify_shadow"]["1"]["plan_disputed"] == \
        "Reproducible no, but a pytest fixture works"
    rev = F.STORE.docs["s"]["rev"]
    assert verdicts("s", capsys=capsys)[:2] == plain[:2]
    assert F.STORE.docs["s"]["rev"] == rev  # recorded once, not on every call
    # A failed record (a concurrent write, Linear) changes nothing either.
    review(gated, "s", "code", line4="VERIFY-PLAN: DISPUTED another reason")
    with monkeypatch.context() as m:
        m.setattr(F, "save", lambda d: F.die("a concurrent write won", 5))
        code, out, err = verdicts("s", capsys=capsys)
    assert (code, out) == plain[:2] and "not recorded in verify_shadow" in err
    # Off: ignored and not recorded.
    set_mode("off")
    job(gated, "f", lenses=("code", "security"))
    review(gated, "f", "security")
    review(gated, "f", "code", line4="VERIFY-PLAN: DISPUTED x")
    assert verdicts("f", capsys=capsys)[0] == 0
    assert "verify_shadow" not in F.STORE.docs["f"]


def test_dispute_line_matches_the_reviewer_template():
    """The code reviewer's documented line 4 is what `verify_dispute` reads."""
    text = (STAGE / "agents" / "factory-reviewer-code.md").read_text()
    assert "VERIFY-PLAN: OK | DISPUTED <one line>" in text
    assert "Line 4 is `VERIFY-PLAN: OK`, or `VERIFY-PLAN: DISPUTED <one line>`" in text


# ------------------------------------------------------------ push gate --

def approve(jobs_dir, jid="j", h=H):
    (jobs_dir / jid / "decision.md").write_text(f"APPROVE\nHEAD: {h}\n")


def test_push_needs_verify_pass_on_the_head_when_gated(gated, monkeypatch, capsys):
    """9.1 test 55, acceptance 3: in gate mode a bug-fix job is pushed only
    with verify PASS (a flip) or INCONCLUSIVE by design on its head; `F push`
    prints `PUSH: REFUSED` and names the lens."""
    pushed = []
    monkeypatch.setattr(F, "remote_head", lambda d: None)
    monkeypatch.setattr(F, "cmd_preflight", lambda job, **k: None)
    monkeypatch.setattr(F.subprocess, "run", recording_run(pushed))
    d = job(gated, phase="approve", lenses=("code", "security"))
    approve(gated)
    for lens in ("code", "security"):
        review(gated, "j", lens)
    assert F.approval_problems(F.load("j")) == ["round 1 lacks the required lens(es) verify"]
    F.STORE.docs["j"]["lenses_round"] = {"1": ["code", "security", "verify"]}
    refused = f"verify review is not PASS on head {H[:9]}"
    cases = [
        ({"verdict": "CHANGES"}, False),
        ({"verdict": "PASS", "flip": False}, False),
        ({"verdict": "PASS", "h": OLD}, False),
        ({"verdict": "INCONCLUSIVE", "why": "flaky"}, False),
        ({"verdict": "INCONCLUSIVE", "mode": "by-design", "why": "by-design:x", "h": OLD}, False),
        ({"verdict": "INCONCLUSIVE", "mode": "by-design", "why": "by-design:x"}, True),
        ({"verdict": "PASS"}, True),
    ]
    for kw, ok in cases:
        verify_result(gated, "j", **kw)
        probs = F.approval_problems(F.load("j"))
        assert probs == ([] if ok else [refused]), (kw, probs)
    # The state says PASS on this head, but the review file is not the one
    # verify-collect wrote for it.
    (gated / "j" / "round-1" / "review-verify.md").unlink()
    assert F.approval_problems(F.load("j")) == [refused]
    # Fix round 1 (review issue 4): a body edited after collect (the header
    # still matches) is not the file verify-collect wrote either.
    rv = verify_result(gated, "j", "PASS")
    assert F.approval_problems(F.load("j")) == []
    rv.write_text(rv.read_text() + "\n## Reproduction files\nEdited after collect.\n")
    assert F.review_header(rv)[:2] == ("VERDICT: PASS", H)   # the header still matches
    assert F.approval_problems(F.load("j")) == [refused]
    verify_result(gated, "j", "CHANGES")
    capsys.readouterr()
    assert call(F.cmd_push, "j") == 1 and not pushed
    out = capsys.readouterr().out
    assert "PUSH: REFUSED" in out and refused in out
    verify_result(gated, "j", "PASS")
    assert call(F.cmd_push, "j") == 0 and len(pushed) == 1
    # Shadow and off: the same job without the lens is pushed as before.
    for mode in ("shadow", "off"):
        set_mode(mode)
        job(gated, f"x{mode}", phase="approve", lenses=("code", "security"))
        approve(gated, f"x{mode}")
        for lens in ("code", "security"):
            review(gated, f"x{mode}", lens)
        assert F.approval_problems(F.load(f"x{mode}")) == []


# ------------------------------------------------------------- evidence --

def pr_job(jobs_dir, monkeypatch, jid="j", pr=7, lenses=("code", "security", "verify"),
           created=NEW, pin=PIN, pr_head=H, **kw):
    job(jobs_dir, jid, phase="pr-open", lenses=lenses, created=created, pin=pin, pr=pr,
        pr_review=pr_head, **kw)
    approve(jobs_dir, jid, pr_head)
    for lens in lenses:
        if lens != "verify":
            review(jobs_dir, jid, lens, h=pr_head)
    PRS[str(pr)] = {"headRefOid": pr_head, "headRefName": f"factory/{jid}",
                    "files": [{"path": "backend/src/a.py"}]}
    monkeypatch.setattr(F, "gh", lambda *a, **k: subprocess.CompletedProcess(
        a, 0, json.dumps(PRS[a[2]]), ""))


PRS: dict = {}   # PR number -> what `gh pr view` answers


def publish(jid="j"):
    F.save(F.load(jid))  # the home Mac publishes the verdicts and the decision


def evidence(pr="7", capsys=None):
    code = call(F.cmd_evidence, pr)
    return code, capsys.readouterr().out.strip() if capsys else ""


def test_evidence_needs_verify_pass_or_a_waived_by_design_result(gated, monkeypatch, capsys):
    """9.1 test 56, acceptance 4: a result on an older head, a missing
    waiver and a waiver for an older head are refused."""
    pr_job(gated, monkeypatch)
    verify_result(gated, "j", "PASS")
    publish()
    assert evidence(capsys=capsys)[0] == 0
    # The PR head moved after the verify result: every lens re-reviewed on
    # the new head, but verify is still on the old one.
    pr_job(gated, monkeypatch, pr_head=OLD)
    publish()
    code, out = evidence(capsys=capsys)
    assert code == 1 and out == f"EVIDENCE: NONE verify review does not PASS on PR head {OLD[:9]}"
    pr_job(gated, monkeypatch)
    verify_result(gated, "j", "PASS", flip=False)
    publish()
    assert evidence(capsys=capsys)[0] == 1
    verify_result(gated, "j", "CHANGES")
    publish()
    assert evidence(capsys=capsys)[0] == 1
    # By design: the merge needs the owner's waiver for this head.
    verify_result(gated, "j", "INCONCLUSIVE", mode="by-design", why="by-design:needs-live-service")
    publish()
    code, out = evidence(capsys=capsys)
    assert code == 1 and out == (
        f"EVIDENCE: NONE verification is INCONCLUSIVE by design on PR head {H[:9]}; the owner "
        "waives it (F set j verify_ok=waived)")
    F.STORE.docs["j"]["verify_ok"] = f"waived:{OLD}"
    assert evidence(capsys=capsys)[0] == 1
    F.STORE.docs["j"]["verify_ok"] = f"waived:{H}"
    code, out = evidence(capsys=capsys)
    assert code == 0 and out.startswith("EVIDENCE: OK") and "verify" in out
    # An agent-mode INCONCLUSIVE is never waived through.
    verify_result(gated, "j", "INCONCLUSIVE", why="flaky")
    publish()
    assert evidence(capsys=capsys)[0] == 1


def test_evidence_needs_a_plan_for_jobs_created_after_the_gate_date(gated, monkeypatch, capsys):
    """9.1 test 57, acceptance 4: no plan on a job made after the gate date
    is NONE; older jobs, and every job in shadow mode, are judged as before."""
    pr_job(gated, monkeypatch, lenses=("code", "security"), pin=None)
    publish()
    assert evidence(capsys=capsys) == (
        1, "EVIDENCE: NONE no verification plan (job created after the gate date)")
    pr_job(gated, monkeypatch, "o", pr=8, lenses=("code", "security"), pin=None, created=OLDJOB)
    publish("o")
    assert evidence("8", capsys=capsys)[0] == 0
    # A pinned bug plan needs the lens; Kind none does not.
    pr_job(gated, monkeypatch, "k", pr=9, lenses=("code", "security"))
    publish("k")
    assert evidence("9", capsys=capsys) == (
        1, "EVIDENCE: NONE round 1 lacks the required lens(es) verify")
    pr_job(gated, monkeypatch, "n", pr=10, lenses=("code", "security"),
           pin={**PIN, "kind": "none", "reproducible": None, "proof": None})
    publish("n")
    # GOO-863 (4): Kind none on a change to backend source needs the owner.
    assert evidence("10", capsys=capsys) == (
        1, "EVIDENCE: NONE Kind: none, but the change touches backend/src/a.py: the owner "
           "accepts it (F set n verify_none_ok=yes) or reopens the spec")
    pr_job(gated, monkeypatch, "n", pr=10, lenses=("code", "security"),
           pin={**PIN, "kind": "none", "reproducible": None, "proof": None},
           verify_none_ok="yes:" + "a" * 64)
    publish("n")
    assert evidence("10", capsys=capsys)[0] == 0
    for mode in ("shadow", "off"):
        set_mode(mode)
        assert evidence("7", capsys=capsys)[0] == 0
        assert evidence("9", capsys=capsys)[0] == 0


def test_evidence_same_on_both_macs_with_verify(gated, tmp_path, monkeypatch, capsys):
    """9.1 test 58, acceptance 10: the other Mac, without the job's files and
    in another mode, answers the same from the shared state."""
    pr_job(gated, monkeypatch)
    verify_result(gated, "j", "INCONCLUSIVE", mode="by-design", why="by-design:no-runner")
    publish()
    answers = []
    for host, mode in (("mini", GATE), ("mbp", GATE), ("mbp", "shadow")):
        if host == "mbp":
            as_host(monkeypatch, tmp_path, "mbp")
        set_mode(mode)
        answers.append(evidence(capsys=capsys))
    assert answers[0][0] == 1 and "INCONCLUSIVE by design" in answers[0][1]
    assert answers[1] == answers[0] == answers[2]
    F.STORE.docs["j"]["verify_ok"] = f"waived:{H}"
    assert evidence(capsys=capsys)[0] == 0
    monkeypatch.setenv("FACTORY_HOST", "mini")
    monkeypatch.setattr(F, "JOBS", gated)
    set_mode(GATE)
    assert evidence(capsys=capsys)[0] == 0


# -------------------------------------------------------------- PR line --

def test_pr_body_needs_the_verification_line_when_gated(gated, monkeypatch, capsys):
    """9.1 test 61: when the round recorded the verify lens, pr-body.md must
    hold verify_runs.<round>.pr_line on a line of its own; `pr-create` and
    `pr-edit` refuse without it."""
    job(gated, phase="pushed", pushed_head=H)
    verify_result(gated, "j", "PASS")
    d = F.load("j")
    line = d["verify_runs"]["1"]["pr_line"]
    body = gated / "j" / "pr-body.md"
    body.write_text("## Summary\nFixes it.\n\n## Review\nRounds: 1. All PASS.\n")
    assert F.scan_pr_body("j", d) == [f"pr-body.md lacks the line: {line}"]
    assert F.scan_pr_body("j") == []  # without the job: the check as before
    body.write_text(f"## Review\nRounds: 1. {line}\n")  # not a line of its own
    assert F.scan_pr_body("j", d) == [f"pr-body.md lacks the line: {line}"]
    body.write_text(f"## Review\nRounds: 1. All PASS.\n{line}\n")
    assert F.scan_pr_body("j", d) == []
    # The lens was recorded but no line exists (no collect, or a CHANGES).
    verify_result(gated, "j", "CHANGES")
    assert "has no verification line" in F.scan_pr_body("j", F.load("j"))[0]
    # A round without the lens needs no line (shadow, off, Kind none).
    F.STORE.docs["j"]["lenses_round"] = {"1": ["code", "security"]}
    body.write_text("## Review\nRounds: 1. All PASS.\n")
    assert F.scan_pr_body("j", F.load("j")) == []
    # pr-create and pr-edit run the same check before any GitHub write.
    F.STORE.docs["j"]["lenses_round"] = {"1": ["code", "security", "verify"]}
    verify_result(gated, "j", "PASS")
    writes = []

    def fake_gh(*a, **k):
        if a[:2] == ("pr", "list"):
            return subprocess.CompletedProcess(a, 0, "[]", "")
        if a[:2] == ("pr", "view"):  # GOO-868: pr-edit checks the PR's head first
            return subprocess.CompletedProcess(a, 0, json.dumps({
                "headRefName": "factory/j", "headRepository": {"nameWithOwner": F.GH_REPO}}), "")
        writes.append(a)
        return subprocess.CompletedProcess(a, 0, "https://github.com/x/y/pull/5\n", "")

    monkeypatch.setattr(F, "gh", fake_gh)
    capsys.readouterr()
    assert call(F.cmd_pr_create, "j", ["--title", "fix: x"]) == 1 and not writes
    assert f"pr-body.md lacks the line: {line}" in capsys.readouterr().out
    F.STORE.docs["j"]["pr"] = 5
    F.STORE.docs["j"]["phase"] = "pr-open"
    assert call(F.cmd_pr_edit, "j", []) == 1 and not writes
    body.write_text(f"## Review\n{line}\n")
    assert call(F.cmd_pr_edit, "j", []) == 0 and len(writes) == 1


def test_pr_line_passes_the_privacy_scan():
    """9.1 test 61, acceptance 8: every form of the line passes `scan`
    (no path, no model name, no session link, no email)."""
    lines = [F.verify_pr_line(base=B, head=H, runner=r, tests=n)
             for r in ("pytest", "vitest", "playwright") for n in (1, 2, 5)]
    lines += [F.verify_pr_line(reason=r) for r in (*F.VERIFY_NOREPRO, "owner")]
    assert lines[0] == (f"Verification: reproduced on base {B[:9]}, fixed on {H[:9]} "
                        "(pytest, 1 test(s), 2 runs per side).")
    assert lines[-1] == "Verification: not reproduced (owner); waits for the owner's waiver."
    for line in lines:
        assert F.scan(line, "pr-body.md") == [], line
        assert F.scan(line, "pr-body.md", provenance_ok=True) == [], line
        assert "\n" not in line and "/" not in line


def test_pr_line_comes_from_the_helper_on_both_paths(gated):
    """The by-design path writes the same line `verify_pr_line` builds."""
    job(gated)
    d = F.load("j")
    e = F.write_bydesign(d, "1", "gate", "timing-or-load", H)
    assert e["pr_line"] == F.verify_pr_line(reason="timing-or-load")


# ------------------------------------------- a gated round, end to end --

def test_gated_round_from_collect_to_push_and_pr_body(vt, capsys, monkeypatch):
    """A real gate-mode round (fake runner, real helper code): collect, the
    lens record, verdicts, the push gate and the PR line agree."""
    set_mode("gate 2026-01-01")
    assert call(F.cmd_set, JID, ["lenses:1=code,security"]) == 1  # verify is required
    to_red_and_flip(vt, capsys)
    assert call(F.cmd_verify_confirm, JID, "1") == 0
    assert call(F.cmd_verify_collect, JID, ["1"]) == 0
    capsys.readouterr()
    assert call(F.cmd_set, JID, ["lenses:1=code,security,verify"]) == 0
    for lens in ("code", "security"):
        f = vt.jobs / JID / "round-1" / f"review-{lens}.md"
        f.write_text(f"VERDICT: PASS\nHEAD: {vt.head}\nBASE: {vt.base}\n"
                     + ("VERIFY-PLAN: OK\n" if lens == "code" else ""))
    capsys.readouterr()
    code, out, _ = verdicts(JID, capsys=capsys)
    assert code == 0 and row(out, "verify").split()[1] == "PASS", out
    d = F.load(JID)
    assert F.summary(d).count("verify PASS") == 1
    (vt.jobs / JID / "decision.md").write_text(f"APPROVE\nHEAD: {vt.head}\n")
    F.STORE.docs[JID]["phase"] = "approve"
    assert F.approval_problems(F.load(JID)) == []
    line = F.STORE.docs[JID]["verify_runs"]["1"]["pr_line"]
    assert line == F.verify_pr_line(base=vt.base, head=vt.head, runner="pytest", tests=1)
    (vt.jobs / JID / "pr-body.md").write_text(f"## Review\n{line}\n")
    assert F.scan_pr_body(JID, F.load(JID)) == []
    # Editing the collected review file afterwards voids it everywhere.
    rv = vt.jobs / JID / "round-1" / "review-verify.md"
    rv.write_text(rv.read_text() + "\nEdited.\n")
    assert verdicts(JID, capsys=capsys)[0] == 2


def test_summary_names_the_verify_verdict_of_the_current_round():
    doc = {"phase": "review", "round": 2, "verify_runs": {"1": {"verdict": "CHANGES"},
                                                           "2": {"verdict": "PASS"}}}
    assert F.summary(doc) == "review · round 2 · verify PASS"
    assert F.summary({"phase": "review", "round": 1}) == "review · round 1"
    assert F.summary({**doc, "round": 3}) == "review · round 3"


# ------------------------------- modes off and shadow change nothing --

PLUGIN = '''
import os
from pathlib import Path

import pytest


MODE = os.environ["FACTORY_TEST_VERIFY_MODE"]


def _F():
    import test_factory
    return test_factory.F


def _write_mode():
    """Write the forced mode where the helper reads it now."""
    F = _F()
    F.VERIFY_MODE_FILE.parent.mkdir(parents=True, exist_ok=True)
    F.VERIFY_MODE_FILE.write_text(MODE + "\\n")
    assert F.verify_mode()[0] == MODE.split()[0]


@pytest.fixture(autouse=True)
def _forced_verify_mode(monkeypatch, tmp_path_factory):
    """Force this Mac's verify mode for every test (the existing tests
    never set it), and keep every verify path in a temporary folder, also
    for tests that do not use the `jobs` fixture."""
    F = _F()
    root = tmp_path_factory.mktemp("verify")
    for name, rel in (("VERIFY_DIR", "verify"), ("VERIFY_PRIV", "verify-private"),
                      ("VERIFY_LIB", "lib"), ("VERIFY_MODE_FILE", "verify.mode"),
                      ("VERIFY_BACKTEST", "verify-backtest.jsonl"),
                      ("VERIFY_TIKTOKEN_CACHE", "cache/tiktoken")):
        monkeypatch.setattr(F, name, root / rel)
    _write_mode()


@pytest.hookimpl(hookwrapper=True)
def pytest_fixture_setup(fixturedef, request):
    """The `jobs` fixture moves the verify paths to its own tmp_path (fix
    round 2): write the forced mode there too, before any later fixture."""
    yield
    if fixturedef.argname == "jobs":
        _write_mode()


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_call(item):
    """Every test body runs in the forced mode, never on a live path."""
    F = _F()
    assert F.verify_mode()[0] == MODE.split()[0], item.nodeid
    with open(os.environ["FACTORY_TEST_MODE_SEEN"], "a") as fh:
        fh.write(F.verify_mode()[0] + " " + str(F.VERIFY_MODE_FILE) + "\\n")
    yield


def pytest_collection_modifyitems(config, items):
    """Deselect test functions by exact name (pytest's -k and --deselect
    both match prefixes or substrings)."""
    names = set(filter(None, os.environ.get("FACTORY_TEST_DESELECT", "").split(",")))
    if not names:
        return
    drop = [it for it in items if getattr(it, "originalname", it.name) in names]
    if drop:
        config.hook.pytest_deselected(items=drop)
        items[:] = [it for it in items if it not in drop]
    out = os.environ.get("FACTORY_TEST_DESELECT_OUT")
    if out:
        Path(out).write_text("\\n".join(it.nodeid for it in drop))
'''

# In gate mode `F decisions` checks every spec for a `## Verification`
# section, whatever the job's age (section 6.4): those tests are expected to
# differ there, and only there.
GATE_ONLY_DIFFERS = ("test_decisions", "test_decisions_kind_from_cited_rules",
                     "test_rule_joins_and_aws_s3", "test_decisions_none_with_a_remark")


def run_parallel(cmds: dict, timeout: float, started: list | None = None) -> dict:
    """Run {key: (argv, env)} at once, each in its own process group; return
    {key: (returncode, output)}. On any error (a timeout included) every
    group still running is killed before the error goes up."""
    started = [] if started is None else started
    procs, res = {}, {}
    try:
        for key, (argv, env) in cmds.items():
            p = subprocess.Popen(argv, cwd=TESTS, env=env, stdout=subprocess.PIPE,
                                 stderr=subprocess.STDOUT, text=True, start_new_session=True)
            started.append(p)
            procs[key] = p
        for key, p in procs.items():
            out = p.communicate(timeout=timeout)[0]
            res[key] = (p.returncode, out)
        return res
    finally:
        for p in started:
            if p.poll() is None:
                try:
                    os.killpg(p.pid, signal.SIGKILL)
                except OSError:
                    pass
                p.wait()


def mode_cmd(tmp_path: Path, key: str, mode: str, deselect=(), select=None) -> tuple:
    env = {**os.environ, "FACTORY_TEST_VERIFY_MODE": mode,
           "FACTORY_TEST_DESELECT": ",".join(deselect),
           "FACTORY_TEST_DESELECT_OUT": str(tmp_path / f"deselected-{key}.txt"),
           "FACTORY_TEST_MODE_SEEN": str(tmp_path / f"mode-seen-{key}.txt"),
           "PYTHONPATH": os.pathsep.join([str(tmp_path), str(TESTS)])}
    env.pop("FACTORY_LIVE", None)
    return ([sys.executable, "-m", "pytest", "-q", "-p", "forced_verify_mode",
             "-p", "no:cacheprovider", "--basetemp", str(tmp_path / f"bt-{key}"),
             str(TESTS / "test_factory.py"), *(["-k", select] if select else [])], env)


def test_existing_suite_is_unchanged_in_each_mode(tmp_path):
    """Modes off and shadow change nothing that gates today: the whole of
    test_factory.py (verdicts, push, preflight, PR writes, evidence, set,
    reopen, decisions, gc) passes with the mode forced to each. Gate mode
    with a gate date after every test job changes only `decisions`, which
    checks every spec in gate mode by design."""
    (tmp_path / "forced_verify_mode.py").write_text(PLUGIN)
    res = run_parallel({
        "off": mode_cmd(tmp_path, "off", "off"),
        "shadow": mode_cmd(tmp_path, "shadow", "shadow"),
        "gate-later": mode_cmd(tmp_path, "gate-later", "gate 2999-01-01",
                               deselect=GATE_ONLY_DIFFERS)}, timeout=300)
    for key, (code, out) in res.items():
        tail = out.strip().splitlines()[-1]
        assert code == 0, f"{key}: {tail}\n{out[-3000:]}"
        assert " passed" in tail and "failed" not in tail and "error" not in tail, tail
        if key != "gate-later":
            assert "deselected" not in tail
    # Fix round 2 (review issue 3): the `jobs` fixture now moves the verify
    # paths to its own tmp_path; every test body still ran in the forced
    # mode, and none read the live verify.mode.
    for key, mode in (("off", "off"), ("shadow", "shadow"), ("gate-later", "gate")):
        seen = (tmp_path / f"mode-seen-{key}.txt").read_text().splitlines()
        tail = res[key][1].strip().splitlines()[-1]
        called = sum(int(n) for n in re.findall(r"(\d+) (?:passed|skipped)\b", tail))
        assert len(seen) == called, (key, len(seen), called)
        for line in seen:
            got, path = line.split(" ", 1)
            assert got == mode and Path(path).is_relative_to(tmp_path / f"bt-{key}"), line
    # Fix round 1 (review issue 6): exactly the 4 functions are left out, by
    # exact name; test_decisions_section_missing still runs in gate mode.
    dropped = (tmp_path / "deselected-gate-later.txt").read_text().splitlines()
    assert {n.split("::")[1].split("[")[0] for n in dropped} == set(GATE_ONLY_DIFFERS)
    assert not any("test_decisions_section_missing" in n for n in dropped)
    assert f"{len(dropped)} deselected" in res["gate-later"][1].strip().splitlines()[-1]
    # The deselected tests do differ in gate mode, which is why they are
    # left out above, and they cover no gate this step changed.
    assert all(n.startswith(("test_decisions", "test_rule_joins")) for n in GATE_ONLY_DIFFERS)


GC_PROBE = '''
import json
import os

import pytest


@pytest.fixture(autouse=True)
def _gc_probe(monkeypatch, _forced_verify_mode):
    import test_factory
    F = test_factory.F

    def rec(by_id, apply):
        with open(os.environ["GC_PROBE_OUT"], "a") as fh:
            fh.write(json.dumps({n: str(getattr(F, n)) for n in (
                "VERIFY_DIR", "VERIFY_PRIV", "VERIFY_LIB", "VERIFY_MODE_FILE",
                "VERIFY_BACKTEST", "VERIFY_TIKTOKEN_CACHE")}) + "\\n")
        return []   # never touches anything
    monkeypatch.setattr(F, "gc_verify", rec)
'''


def test_mode_plugin_keeps_gc_off_the_live_verify_folders(tmp_path):
    """Fix round 1 (review issue 2): under the mode plugin, test_factory.py's
    gc tests reach gc_verify with every verify path in a temporary folder,
    never the live ones. (A recorder stands in for gc_verify.)"""
    (tmp_path / "forced_verify_mode.py").write_text(PLUGIN)
    (tmp_path / "gc_probe.py").write_text(GC_PROBE)
    argv, env = mode_cmd(tmp_path, "gc", "shadow", select="gc")
    env["GC_PROBE_OUT"] = str(tmp_path / "gc.jsonl")
    code, out = run_parallel({"gc": (argv[:4] + ["-p", "gc_probe"] + argv[4:], env)},
                             timeout=120)["gc"]
    assert code == 0, out[-2000:]
    recs = [json.loads(l) for l in (tmp_path / "gc.jsonl").read_text().splitlines()]
    assert recs, "no gc test reached gc_verify"
    live = {str(p) for p in LIVE_VERIFY}
    for r in recs:
        for name, path in r.items():
            assert path not in live and Path(path).is_relative_to(tmp_path / "bt-gc"), (name, path)


def test_run_parallel_kills_every_group_on_a_timeout():
    """Fix round 1 (review issue 6): a hang raises, and no child is left."""
    started: list = []
    slow = ([sys.executable, "-c", "import time; time.sleep(60)"], dict(os.environ))
    with pytest.raises(subprocess.TimeoutExpired):
        run_parallel({"a": slow, "b": slow}, timeout=1, started=started)
    assert len(started) == 2 and all(p.poll() is not None for p in started)


def test_live_guard_sees_a_write(tmp_path):
    """Fix round 1 (review issue 3): the snapshot the live-write guard uses
    notices a new file, a changed file and a new file in a folder."""
    mode, folder = tmp_path / "verify.mode", tmp_path / "verify-private"
    snap = path_snapshot([mode, folder])
    mode.write_text("off\n")
    assert path_snapshot([mode, folder]) != snap
    snap = path_snapshot([mode, folder])
    folder.mkdir()
    (folder / "x.json").write_text("{}")
    assert path_snapshot([mode, folder]) != snap


def test_no_test_undoes_the_fixture_redirects():
    """Fix round 1 (review issue 3): `monkeypatch.undo()` in a test also
    undoes its fixtures' redirects (FACTORY, JOBS, the verify paths, the
    store); use `monkeypatch.context()` instead."""
    calls = [l for l in Path(__file__).read_text().splitlines()
             if l.strip().startswith("monkeypatch.undo(")]
    assert not calls


def test_sheets_refuses_verify_until_step_4(jobs, capsys, monkeypatch):
    """Fix round 1 (review issue 1): `F sheets <id> --verify` exits 1 with
    nothing on stdout, and never falls back to the builder's screenshots/
    (step 4 builds the verifier's sheets). Other extra arguments are a usage
    error; plain `sheets <id>` is unchanged."""
    make_job(jobs, "j")
    shots = jobs / "j" / "screenshots"
    shots.mkdir()
    for side in ("before", "after"):
        (shots / f"login-{side}.png").write_bytes(b"x")
    runs = []

    def fake_run(args, **k):
        runs.append(args)
        out = Path(args[-2])  # sheets.py <source> <output> <root>
        (out / "sheet-01.png").write_bytes(b"x")
        (out / "index.json").write_text(json.dumps({"sheet-01.png": ["login"]}))
        return subprocess.CompletedProcess(args, 0, "", "")

    monkeypatch.setattr(F.subprocess, "run", fake_run)
    # Build step 4 builds `--verify`; with no verify/screenshots/ pairs it
    # still exits 1 with nothing on stdout (message updated by step 4).
    for argv, code, err in ((["--verify"], 1, "no verifier screenshot pairs in verify/screenshots/"),
                            (["--bogus"], 2, "usage: sheets <job>"),
                            (["--verify", "x"], 2, "usage: sheets <job>")):
        monkeypatch.setattr(F.sys, "argv", ["factory", "sheets", "j", *argv])
        assert call(F.main) == code
        o = capsys.readouterr()
        assert o.out == "" and err in o.err
        assert not runs and not (shots / "sheets").exists()
    monkeypatch.setattr(F.sys, "argv", ["factory", "sheets", "j"])
    assert call(F.main) == 0 and len(runs) == 1 and runs[0][-3] == str(shots)
    assert json.loads(capsys.readouterr().out)["states"] == {"sheet-01.png": ["login"]}


# ------------------------------------------------- text of section 6.9 --

def read(rel: str) -> str:
    return (STAGE / rel).read_text()


def swe_factory() -> str:
    """The swe-factory skill, every file (GOO-881 split SKILL.md into a
    router, job.md, loop.md and reference.md)."""
    return "\n".join(read(f"skills/swe-factory/{f}") for f in ("SKILL.md", "job.md", "loop.md", "reference.md"))


def test_swe_factory_skill_text():
    """6.9, swe-factory items 1 to 11, and erratum 3 (RETRY is the first
    stdout line)."""
    s = swe_factory()
    for needle in (
        "reviewer-security, reviewer-ui, reviewer-ux, verifier, approver.",            # 1
        "The verify lens: `factory-verifier` writes a reproduction that is red on",     # 1
        "`verify_shots=<number of states>`",                                            # 2
        "`verify_ok` (the waiver of a by-design verify result or of a PASS",             # 2
        "`security`, `ui`, `ux`, `verify`, `approver`)",                                # 3
        "| 2 | a section (`Decisions needed`, or `Verification` in gate mode) is missing or malformed |",
        "| 3, 4, 5 |",                                                                  # 4
        "~/.claude/factory/bin/factory verify-env <id> <N>",                            # 5
        "| exit 0, `\"run\": \"agent\"` |", "| exit 1, `\"fatal\": true` |", "| exit 2 |",
        "Never pass the verifier the job folder, the job id, the head, or any other",
        "verify-collect <id> <N> --tokens <n> --agent-secs <n>",
        "**and the first line of stdout is exactly `RETRY`**",
        "`not written by verify-collect`",                                              # 6
        "escalate DEFECT now (step 7, reference.md) with the row; never re-run the verifier",
        "verify_runs.<N>.pr_line, verbatim",                                            # 7
        "| Verification | <model_verify, or \"by design\"",
        "`F sheets <id> --verify`",                                                     # 8
        "Factory verifier screenshots for #<pr> (base on the left, head on",
        "`F verify-env` hands back an env with `\"resumed\": true`: follow its `run` value.",  # 9
        "needs your verification waiver",                                               # 10
        "pytest-xdist \"respx>=0.22.0,<0.23\" hypothesis==6.112.2",                      # 11
        "Linear documents on the issue (`Factory <id> ·",
    ):
        assert needle in s, needle
    # The verifier prompt names exactly the six fields verify-env prints.
    prompt = s.split("Verifier prompt, the fields", 1)[1].split("```", 2)[1]
    assert [l.split(":")[0] for l in prompt.strip().splitlines()] == [
        "Verify folder", "Token", "Base worktree", "Base SHA", "Round", "Proof"]


def test_swe_review_and_merge_loop_text():
    """6.9: swe-review gets the verifier screenshots and the waiver line in
    the digest; nous-merge-loop needs no change (it holds on EVIDENCE: NONE)."""
    s = read("skills/swe-review/SKILL.md")
    assert "`F sheets <id> --verify`" in s and "`verify_shots` is unset" in s
    assert ("\"#<pr>: not reproduced (<reason>); waive from your terminal (F set <id> "
            "verify_ok=waived), or answer with steps\"") in s
    m = read("skills/nous-merge-loop/SKILL.md")
    assert "`EVIDENCE: NONE <reason>` (exit 1): hold the PR" in m


def test_approver_reviewer_and_builder_text():
    """6.9: approver (by-design exception, shadow files ignored, reproduction
    read against the spec), code reviewer (VERIFY-PLAN line), builder (the
    verifier's reproduction)."""
    a = read("agents/factory-approver.md")
    assert ("One exception: `review-verify.md` may be `VERDICT: INCONCLUSIVE` when its\n"
            "  `MODE:` line is `by-design`. Ignore `shadow-*.md` files.") in a
    assert "read its `## Reproduction files` against\n  the spec's `## Verification`" in a
    r = read("agents/factory-reviewer-code.md")
    assert "**Verification plan**: write `VERIFY-PLAN: DISPUTED`" in r
    assert "read `review-verify.md` or `shadow-verify.md` in this round's folder." in r
    b = read("agents/factory-builder.md")
    assert "Never edit or delete that file: it is the verifier's." in b
    assert b.index("A finding in `review-verify.md`") < b.index("4. When you are started")
    # Fix round 2 (review issue 1): a shadow result reaches no builder.
    assert ("Ignore `shadow-*.md` files in round folders, and `<job folder>/verify/`\n"
            "   unless a `review-verify.md` finding names it: they are not reviews.") in b
    assert b.index("Ignore `shadow-*.md`") < b.index("4. When you are started")
    assert "every round folder (its\n   `review-*.md` files, as in 3)" in b
    for name in ("factory-approver.md", "factory-reviewer-code.md", "factory-builder.md"):
        head = read(f"agents/{name}").split("---", 2)[1]
        assert "\nmodel:" not in head  # 9.1 test 65 for the files this step changed


# ------------------------------------------------------------ fix round 2 --

def test_shadow_mode_plan_changed_is_recorded_and_skipped(vt, capsys):
    """Fix round 2 (review issue 2), with 9.1 test 6 and acceptance 2: in
    shadow mode a `## Verification` edited after the pin stops no job;
    verify-env records the skip in verify_shadow and exits 1, without
    `fatal`. In gate mode the same edit still exits 2 (test_verify_s2.py)."""
    assert F.verify_mode()[0] == "shadow"
    (vt.jobs / JID / "spec.md").write_text(spec_text().replace("It answers 500", "It answers 502"))
    assert call(F.cmd_verify_env, JID, ["1"]) == 1
    out = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
    assert out["run"] == "skip" and "fatal" not in out
    assert out["why"].startswith("plan changed: ") and "re-pins" in out["why"]
    entry = F.load(JID)["verify_shadow"]["1"]
    assert entry["skipped"] == out["why"] and entry["head"] == vt.head
    assert not F.WORKTREES.exists()


def test_skill_says_exit_2_is_gate_mode_only():
    """Fix round 2 (review issue 2): the orchestrator's table."""
    s = swe_factory()
    assert ("| exit 2 | escalate DEFECT with the message (the pinned plan changed). Gate "
            "mode only: in shadow mode `verify-env` records the skip and exits 1 |") in s


def test_jobs_fixture_keeps_every_verify_path_off_the_live_folders(jobs, tmp_path):
    """Fix round 2 (review issue 3): test_factory.py's `jobs` fixture moves
    every verify path under tmp_path, so its gc tests never reach the live
    verify folders and the live verify.mode is never read (the mode is off)."""
    for name in ("VERIFY_DIR", "VERIFY_PRIV", "VERIFY_LIB", "VERIFY_MODE_FILE",
                 "VERIFY_BACKTEST", "VERIFY_TIKTOKEN_CACHE"):
        path = getattr(F, name)
        assert path not in LIVE_VERIFY and Path(path).is_relative_to(tmp_path), (name, path)
    assert F.verify_mode() == ("off", None)


# ------------------------------------------ fix round 1 of the final review --

from test_verify_s1 import VERIFICATION, spec_text, write_spec  # noqa: E402,F811
from test_verify_s2 import last_json  # noqa: E402


@pytest.mark.parametrize("line4,want", [
    ("**VERIFY-PLAN: DISPUTED** Kind none, but GET /x answers 404", "Kind none, but GET /x answers 404"),
    ("verify-plan: disputed the kind is wrong", "the kind is wrong"),
    ("`VERIFY-PLAN: DISPUTED` x", "x"),
    ("VERIFY-PLAN: maybe", "malformed VERIFY-PLAN line: VERIFY-PLAN: maybe"),
    ("VERIFY-PLAN: OK, but the surface is wrong", "malformed VERIFY-PLAN line: "
                                                  "VERIFY-PLAN: OK, but the surface is wrong"),
])
def test_dispute_parser_fails_closed(gated, capsys, line4, want):
    """Final review, minor (s3 minor 4): a bold, lowercase or otherwise
    malformed VERIFY-PLAN line is read as disputed, with a notice on
    stderr, so gate mode escalates it instead of passing (exit 0)."""
    job(gated, lenses=("code", "security", "verify"))
    review(gated, "j", "code", line4=line4)
    review(gated, "j", "security")
    verify_result(gated, "j", "PASS")
    assert F.verify_dispute("j", "1") == want
    assert "as VERIFY-PLAN: DISPUTED" in capsys.readouterr().err
    code, out, _ = verdicts(capsys=capsys)
    assert code == 2 and "verification plan disputed: escalate to the spec" in row(out, "code")


def test_dispute_parser_reads_ok_and_the_template_form(gated, capsys):
    """Final review, minor: `VERIFY-PLAN: OK` and the template's DISPUTED
    form need no notice; a marked-up OK is OK with a notice; a file with no
    VERIFY-PLAN line reads as OK, with a notice."""
    job(gated, lenses=("code", "security", "verify"))
    review(gated, "j", "code", line4="VERIFY-PLAN: OK")
    assert F.verify_dispute("j", "1") is None and capsys.readouterr().err == ""
    review(gated, "j", "code", line4="VERIFY-PLAN: DISPUTED Kind none")
    assert F.verify_dispute("j", "1") == "Kind none" and capsys.readouterr().err == ""
    review(gated, "j", "code", line4="**VERIFY-PLAN: OK**")
    assert F.verify_dispute("j", "1") is None and "as VERIFY-PLAN: OK" in capsys.readouterr().err
    review(gated, "j", "code")
    assert F.verify_dispute("j", "1") is None
    assert "has no `VERIFY-PLAN:` line 4; read as OK" in capsys.readouterr().err
    # A finding that names the plan, below the header, is not the header line.
    f = review(gated, "j", "code", line4="VERIFY-PLAN: OK")
    f.write_text(f.read_text() + "VERIFY-PLAN: DISPUTED in a finding\n")
    assert F.verify_dispute("j", "1") is None


def test_shadow_plan_change_after_collect_keeps_the_result(vt, capsys):
    """Final review, minor (s3 minor 2): a resume that runs verify-env again
    after a shadow collect, with spec.md's Verification edited since the
    pin, answers `already verified` and leaves the collected entry as it
    was; a skip recorded on a round with a plan_disputed merges into it."""
    to_red_and_flip(vt, capsys)
    assert call(F.cmd_verify_confirm, JID, "1") == 0
    capsys.readouterr()
    assert call(F.cmd_verify_collect, JID, ["1"]) == 0
    capsys.readouterr()
    before = json.loads(json.dumps(F.load(JID)["verify_shadow"]["1"]))
    assert before.get("verdict") and before.get("head") == vt.head
    (vt.jobs / JID / "spec.md").write_text(spec_text().replace("It answers 500", "It answers 502"))
    assert call(F.cmd_verify_env, JID, ["1"]) == 1
    assert last_json(capsys)["why"].startswith("already verified on ")
    assert F.load(JID)["verify_shadow"]["1"] == before
    F.STORE.docs[JID]["verify_shadow"] = {"1": {"plan_disputed": "Kind is wrong"}}
    assert call(F.cmd_verify_env, JID, ["1"]) == 1
    why = last_json(capsys)["why"]
    assert why.startswith("plan changed: ")
    assert F.load(JID)["verify_shadow"]["1"] == {"plan_disputed": "Kind is wrong", "head": vt.head,
                                                 "skipped": why, "skipped_head": vt.head}


def test_respec_on_an_unchanged_head_verifies_round_1_again(vt, capsys):
    """Review minors (gap N1): a re-spec on an unchanged head (the `already
    committed` case) in gate mode. Before, verify-env round 1 answered
    `already verified` from the old spec's verify_runs.1 while
    round-1/review-verify.md had moved, so `F verdicts 1` read verify
    MISSING and the job escalated."""
    from test_verify_s2 import env_start, last_json, pin_for
    set_mode("gate 2026-01-01")
    old = to_red_and_flip(vt, capsys)
    assert call(F.cmd_verify_confirm, JID, "1") == 0
    assert call(F.cmd_verify_collect, JID, ["1"]) == 0
    capsys.readouterr()
    assert F.load(JID)["verify_runs"]["1"]["head"] == vt.head
    assert call(F.cmd_verify_env, JID, ["1"]) == 1
    assert last_json(capsys)["why"].startswith("already verified on ")
    d = F.load(JID)
    d.update(phase="escalated", kind="POLICY", escalated_stage="spec")
    F.save(d)
    (vt.tmp / "a.md").write_text("Owner answered: yes")
    recorded_note(JID, vt.tmp / "a.md")
    assert call(F.cmd_reopen, JID, ["--to", "spec", "--note", str(vt.tmp / "a.md")]) == 0
    assert last_json(capsys)["verify_set_aside"] == ["pre-respec-1/1"]
    d = F.load(JID)
    assert "verify_runs" not in d and d["pre_respec"]["1"]["verify_runs"]["1"]["head"] == vt.head
    assert F.collected_on(d, "1", vt.head) is None and F.rec_read(JID, "1") is None
    assert json.loads((F.VERIFY_PRIV / JID / "pre-respec-1" / "1.json").read_text())["state"] == "collected"
    # The new spec's round 1 on the same head gets a fresh env.
    d.update(phase="review", round=1, verify_pin=pin_for(JID))
    F.save(d)
    env = env_start(vt, capsys)
    assert env["run"] == "agent" and env["token"] != old["token"]
    assert F.rec_read(JID, "1")["attempts"] == 1


def test_shadow_decisions_record_the_verification_problems(vjobs, capsys):
    """Final review, minor (s1 minor 3, spec 3.2 "printed and recorded"):
    in shadow mode the problems of a malformed Verification section are
    kept in verify_shadow.plan (once per set of problems), and F stats
    counts them without reading `plan` as a round. Gate mode exits 2 and
    off reads nothing; neither records."""
    set_mode("shadow")
    make_job(vjobs, "j", phase="spec", round=0)
    write_spec(vjobs, "j", verification=VERIFICATION.replace("Proof: pytest\n", ""))
    assert call(F.cmd_decisions, "j") == 0
    probs = json.loads(capsys.readouterr().out)["verify_problems"]
    plan = F.STORE.docs["j"]["verify_shadow"]["plan"]
    assert probs and plan["problems"] == probs and plan["spec_sha"]
    rev = F.STORE.docs["j"]["rev"]
    assert call(F.cmd_decisions, "j") == 0
    assert F.STORE.docs["j"]["rev"] == rev
    v = F.verify_stats([F.STORE.docs["j"]])
    assert v["plan_problems"]["jobs"] == 1 and sum(v["plan_problems"]["problems"].values()) == len(probs)
    assert v["shadow"]["results"] == 0 and v["shadow"]["skipped"] == {}
    for mode, code in (("gate 2026-11-25", 2), ("off", 0)):
        set_mode(mode)
        make_job(vjobs, f"g{code}", phase="spec", round=0)
        write_spec(vjobs, f"g{code}", verification=VERIFICATION.replace("Proof: pytest\n", ""))
        assert call(F.cmd_decisions, f"g{code}") == code
        assert "verify_shadow" not in F.STORE.docs[f"g{code}"]
        capsys.readouterr()


def test_rework_fallback_never_passes_a_shadow_result():
    """Final review, minor (s3 minor 3, spec 8.2): the rework-<N+1>.md
    fallback lists CHANGES findings from the round folder, where
    shadow-verify.md also sits; the skill says to leave it out."""
    s = " ".join(swe_factory().split())
    part = s[s.index("If the builder can't be resumed"):][:1000]
    # Fix round 2 of the final review: every shadow-*.md, in every mode (a
    # job that ran in shadow mode keeps those files after a switch to gate).
    assert ("Take the findings only from the round's `review-*.md` files. In every mode, never "
            "list a `shadow-*.md` file (`shadow-verify.md` and any later one) or a shadow `VERIFY:` "
            "line in `rework-<N+1>.md`, and never pass them to any agent: they are not findings, "
            "and the builder never sees a shadow result.") in part
    assert "In shadow mode, never list" not in part
