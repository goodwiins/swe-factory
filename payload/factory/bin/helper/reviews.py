# The helper's reviews (GOO-882): review files, verdicts and findings,
# rework, the round cap, the cross-model review, the canary, and `F stats`.
#
# A part of bin/factory, not a module: the helper runs this file in its own
# namespace when it loads its parts (HELPER_PARTS), as if the text stood
# there. Every name here is a name of the helper (F.<name>), and the code
# here calls any other part's names directly. Run the helper, not this file.
from __future__ import annotations

import datetime as dt
import hashlib
import json
import math
import os
import re
import signal
import shutil
import subprocess
import sys
import time
from pathlib import Path


# -------------------------------------------------------------- reviews --

def review_header(path: Path) -> tuple[str, str, str]:
    return _review_header_lines(path.read_text().splitlines() if path.exists() else [])


def _review_header_lines(lines: list[str]) -> tuple[str, str, str]:
    lines = lines[:3] + ["", "", ""]
    return (lines[0].strip(), lines[1].strip().removeprefix("HEAD:").strip(),
            lines[2].strip().removeprefix("BASE:").strip())


def cmd_verdicts(job: str, rnd: str) -> None:
    """Exit 0: all PASS on current head (or verify INCONCLUSIVE by design).
    1: at least one CHANGES. 2: incomplete, stale, or a row that says
    `escalate` (section 6.8).

    The verify lens is judged from the helper-kept state, verify_runs.<round>:
    its review file counts only when that entry names the same head, verdict
    and SHA-256 (section 6.5). The verify lens is recorded only in gate mode,
    so jobs without it are judged exactly as before."""
    d, rows, worst, dispute, _ = round_rows(job, rnd)
    if dispute is not None and verify_mode()[0] == "shadow":
        if READ_ONLY:
            print("factory: read-only: the disputed verification plan was not recorded "
                  "in verify_shadow", file=sys.stderr)
        else:
            record_plan_dispute(job, rnd, dispute)
    for lens, v, p in rows:
        print(f"{lens:9} {v:8} {p}")
    sys.exit(worst)


def round_rows(job: str, rnd: str) -> tuple[dict, list, int, object, str]:
    """The rows `F verdicts` prints, its exit code and the code reviewer's
    verification-plan dispute (None when there is none), and the reviewed head."""
    d = load(job)
    current = head(d)
    lenses = d.get("lenses_round", {}).get(rnd)
    if not lenses:  # an empty list is no review at all
        die(f"round {rnd} has no recorded lenses; run `set {job} lenses:{rnd}=...`")
    rows, worst = [], 0
    dispute = None
    for lens in lenses:
        f = JOBS / job / f"round-{rnd}" / f"review-{lens}.md"
        if not f.exists():
            rows.append((lens, "MISSING", "")); worst = 2; continue
        verdict, h, b = review_header(f)
        problem = ""
        known = ("VERDICT: PASS", "VERDICT: CHANGES") + (
            ("VERDICT: INCONCLUSIVE",) if lens == VERIFY_LENS else ())
        shown = verdict.removeprefix("VERDICT: ")
        if verdict not in known:
            problem, worst = "malformed first line", 2
        elif h != current:
            problem, worst = f"stale HEAD {h[:9] or '-'} != {current[:9]}", 2
        elif b != d["base_sha"]:
            problem, worst = f"BASE {b[:9] or '-'} != {d['base_sha'][:9]}", 2
        elif lens == VERIFY_LENS:
            e = verify_entry(d, rnd)
            if (not e or e.get("head") != h or e.get("verdict") != shown
                    or e.get("review_sha") != file_sha(f)):
                problem, worst = "not written by verify-collect", 2
            elif shown == "INCONCLUSIVE" and e.get("mode") == "by-design":
                problem = ("allowed: not reproducible by design; the merge needs the "
                           "owner's waiver")
            elif shown == "INCONCLUSIVE":
                problem, worst = f"INCONCLUSIVE ({e.get('why') or '-'}): escalate", 2
            elif shown == "CHANGES":
                worst = max(worst, 1)
            elif VERIFY_DIFF_FLAG in (e.get("flags") or []):
                # Spec 1.4 (R3-1): printed, never an exit code of its own;
                # the approver reads the notes (ESCALATE or CHANGES).
                problem = (f"FLAG: {VERIFY_DIFF_FLAG}: the verifier read a broken requirement in "
                           "the diff; not a clean PASS, the approver reads its notes")
        elif verdict == "VERDICT: CHANGES":
            worst = max(worst, 1)
        if lens == "code" and not problem and verify_mode()[0] != "off":
            dispute = verify_dispute(job, rnd)
            if dispute is not None and verify_gated(d):
                problem, worst = "verification plan disputed: escalate to the spec", 2
        rows.append((lens, shown, problem))
    return d, rows, worst, dispute, current


def count_findings(job: str, rnd: int, lenses: list[str]) -> int | None:
    """Numbered items under `## Findings` in round <rnd>'s CHANGES reviews of
    the given lenses (the format every lens writes), or None when that round
    has no review folder."""
    folder = JOBS / job / f"round-{rnd}"
    if not folder.is_dir():
        return None
    n = 0
    for lens in lenses:
        f = folder / f"review-{lens}.md"
        if not f.exists() or review_header(f)[0] != "VERDICT: CHANGES":
            continue
        body = section(f.read_text(), "Findings") or ""
        # A finding names `path:line` or a `[P<n>]` severity; a numbered list
        # inside one (its fix steps) does not. UI and UX may name a page.
        pat = (r"(?m)^\d+[.)][ \t]+\S" if lens in ("ui", "ux")
               else r"(?m)^\d+[.)][ \t]+(?=.*(?:\S:\d|\[P\d\]))\S")
        n += len(re.findall(pat, body))
    return n


# The first `path:line` of a finding (an optional backtick before it).
FINDING_LOC = re.compile(r"`?([\w@+-]*(?:[./][\w@+-]+)+):(\d+)")


def finding_start(lens: str) -> re.Pattern:
    """Where a finding starts under `## Findings`: count_findings' pattern."""
    return re.compile(r"^\d+[.)][ \t]+\S" if lens in ("ui", "ux")
                      else r"^\d+[.)][ \t]+(?=.*(?:\S:\d|\[P\d\]))\S")


def findings_sections(text: str) -> str:
    """The bodies of every `## Findings` section of a review, joined. A
    review that repeats the heading (an empty `## Findings` straight before
    the real one) keeps its findings here; section() reads the first, empty
    one only."""
    return "\n".join(m.group(1).strip() for m in re.finditer(
        r"(?ms)^##[ \t]+Findings[ \t]*\n(.*?)(?=^##[ \t]|\Z)", text))


def round_findings(job: str, rnd: int, lenses: list[str] | None = None,
                   every: bool = False) -> list[dict] | None:
    """Every finding under `## Findings` of round <rnd>'s CHANGES reviews
    (all lenses, or only `lenses`): {lens, file, line, text}, file and line
    from the item's first `path:line` (None without one). None when the
    round has no review folder. `every` reads every `## Findings` section
    of a review (findings_sections), not only the first."""
    folder = JOBS / job / f"round-{rnd}"
    if not folder.is_dir():
        return None
    out = []
    for f in sorted(folder.glob("review-*.md")):
        lens = f.stem[len("review-"):]
        if (lenses is not None and lens not in lenses) or review_header(f)[0] != "VERDICT: CHANGES":
            continue
        start, items = finding_start(lens), []
        text = f.read_text()
        body = findings_sections(text) if every else (section(text, "Findings") or "")
        for ln in body.splitlines():
            if start.match(ln):
                items.append([ln])
            elif items:
                items[-1].append(ln)
        for it in items:
            m = FINDING_LOC.search(it[0])
            out.append({"lens": lens, "file": m.group(1) if m else None,
                        "line": int(m.group(2)) if m else None,
                        "text": re.sub(r"^\d+[.)][ \t]+", "", "\n".join(it).strip())})
    return out


def earlier_files(job: str, rnd: int) -> set[str]:
    """The files any finding of rounds 1..rnd-1 named, every lens."""
    seen: set[str] = set()
    for r in range(1, rnd):
        seen |= {f["file"] for f in round_findings(job, r) or [] if f["file"]}
    return seen


def dedupe_findings(found: list[dict], span: int = 3) -> list[dict]:
    """One entry per defect across lenses: findings on one file within
    `span` lines of each other merge (two lenses that name one bug), keeping
    every lens that saw it. Findings without a path:line stay apart."""
    out: list[dict] = []
    for f in found:
        for g in out:
            if (f["file"] and g["file"] == f["file"]
                    and abs((g["line"] or 0) - (f["line"] or 0)) <= span):
                g["lenses"].append(f["lens"])
                g["also"].append(f)
                break
        else:
            out.append(dict(f, lenses=[f["lens"]], also=[]))
    return out


def cmd_findings(job: str, rnd: str) -> None:
    """F findings <job> <round>: the round's CHANGES findings as one list for
    the builder, deduplicated across lenses, each marked new (its file was
    in no earlier round's findings) or with the earlier round that named the
    file. Read-only."""
    if not rnd.isdigit():
        die("findings <job> <round>: the round is a number")
    n = int(rnd)
    found = round_findings(job, n)
    if found is None:
        die(f"no round-{n} folder for job {job}", 2)
    merged = dedupe_findings(found)
    first_seen: dict[str, int] = {}
    for r in range(1, n):
        for f in round_findings(job, r) or []:
            if f["file"]:
                first_seen.setdefault(f["file"], r)
    new = [g for g in merged if g["file"] and g["file"] not in first_seen]
    print(f"FINDINGS: {len(merged)} distinct ({len(found)} across the lenses); "
          f"new files: {len(new)}")
    for i, g in enumerate(merged, 1):
        where = f"{g['file']}:{g['line']}" if g["file"] else "(no path:line)"
        age = ("new" if g in new else f"file seen in round {first_seen[g['file']]}"
               if g["file"] else "unplaced")
        body = g["text"].replace("\n", "\n   ")
        print(f"{i}. [{', '.join(g['lenses'])}; {age}] {where}\n   {body}")
        for o in g["also"]:
            print(f"   also ({o['lens']}): {o['text'].splitlines()[0]}")


def rework_spec(job: str) -> tuple[str | None, set[str]]:
    """The content hash and explicit file scope of a settled spec."""
    try:
        raw = (JOBS / job / "spec.md").read_bytes()
        spec = raw.decode("utf-8")
    except (OSError, UnicodeError):
        return None, set()
    entries, _ = files_parse(spec)
    paths, problems = files_normalize(entries)
    files = {path for path in paths if not path.endswith("/")}
    if problems or not files or not no_decisions(section(spec, "Decisions needed") or ""):
        return None, set()
    return hashlib.sha256(raw).hexdigest(), files


def cmd_authorize_rework(job: str, rounds: str) -> None:
    refusal = "authorize-rework runs only from the owner's own terminal"
    if not owner_terminal():
        die(refusal, 1)
    if rounds not in tuple(str(n) for n in range(1, MAX_REPAIR_ROUNDS + 1)):
        die(f"authorize-rework takes a number of rounds from 1 to {MAX_REPAIR_ROUNDS}")
    d = load(job)
    parked_defect = (d.get("phase") == "escalated" and d.get("escalated_stage") in ("build", "review", "approve")
                     and escalation_kind(d) == "DEFECT")
    if not (d.get("phase") in ("build", "review", "approve") or parked_defect):
        die("authorize-rework needs a job with an agreed spec in build, review or approval, "
            "or parked for a build, review or approval DEFECT", 1)
    if d.get("home") != host() or d.get("hold"):
        die("authorize-rework needs the job's home Mac and a job without a hold", 1)
    sha, _ = rework_spec(job)
    if not sha or provisional_problem(d):
        die("authorize-rework needs an agreed spec.md with an explicit Files list", 1)
    grant = d.get("review_rework")
    if grant:
        if not grant.get("invalidated_at"):
            die("this job already has a repair authorization", 1)
        if grant.get("source") != "owner-terminal" or grant.get("spec_sha") != sha:
            die("cannot renew a repair authorization for a different spec or source", 1)
        if int(rounds) <= len(grant["uses"]):
            die("the requested total leaves no unused repair rounds", 1)
    # GOO-907: the owner authenticates for this spec, once the grant can go on.
    if not is_owner(d, f"spec sha256 {sha}"):
        die(refusal, 1)
    if grant:
        grant.setdefault("renewals", []).append(
            {key: grant[key] for key in ("at", "host", "rounds", "invalidated_at")})
        del grant["invalidated_at"]
        grant.update(host=host(), at=stamp(), rounds=int(rounds))
    else:
        d["review_rework"] = {"source": "owner-terminal", "host": host(), "at": stamp(),
                              "spec_sha": sha, "rounds": int(rounds), "uses": []}
    save(d)
    print(json.dumps({"id": job, "review_rework": d["review_rework"]}))


def review_rework_uses(d: dict) -> list[dict]:
    return (d.get("review_rework") or {}).get("uses") or []


def active_repair_grant(d: dict) -> dict:
    grant = d.get("review_rework") or {}
    return grant if grant.get("source") == "owner-terminal" and not grant.get("invalidated_at") else {}


def authorized_repair_round(d: dict) -> bool:
    uses = active_repair_grant(d).get("uses") or []
    return bool(uses and uses[-1]["round"] + 1 == d.get("round"))


def repair_scope_problem(d: dict, paths: list[str]) -> str | None:
    if authorized_repair_round(d):
        sha, allowed = rework_spec(d["id"])
        if sha != d["review_rework"]["spec_sha"]:
            return "authorized repair stopped: the approved spec changed"
        outside = sorted(set(paths) - allowed)
        if outside:
            return "authorized repair stopped: outside the approved Files list: " + ", ".join(outside)
    return None


def repair_head_problem(d: dict, current: str) -> str | None:
    if any(old["head"] == current for old in review_rework_uses(d)):
        return f"head {current[:9]} has a confirmed defect and went back for repair; review a repaired head"
    return None


def repair_refused(why: str) -> None:
    print(json.dumps({"action": "escalate", "why": why}))
    sys.exit(1)


def repair_lenses(rows: list) -> list[str]:
    """The CHANGES lenses that can qualify as routine review repairs."""
    if not any(lens == "xmodel" for lens, _, _ in rows):
        return []
    if any(problem or verdict not in ("PASS", "CHANGES")
           or (verdict == "CHANGES" and lens not in ("code", "xmodel"))
           for lens, verdict, problem in rows):
        return []
    return [lens for lens, verdict, _ in rows if verdict == "CHANGES"]


def cap_repair(d: dict, rnd: str, rows: list, worst: int, dispute: object, current: str) -> None:
    """Extend the cap for exact-head findings adjudicated as a routine DEFECT."""
    job, n = d["id"], int(rnd)
    if d.get("phase") != "approve" or n != d.get("round"):
        die("F cap --repair needs the current round in approve", 2)
    if d.get("hold"):
        die(f"job is on hold: {d['hold']}", 1)
    grant = active_repair_grant(d)
    if not grant:
        repair_refused("no active owner repair authorization for this job")
    sha, allowed = rework_spec(job)
    if sha != grant["spec_sha"] or provisional_problem(d):
        repair_refused("the approved spec changed or has unresolved owner decisions")
    folder = JOBS / job
    path = folder / "decision.md"
    verdict = path.read_text() if path.is_file() else ""
    lines = [x.strip() for x in verdict.splitlines()]
    if lines[:2] != ["ESCALATE", "KIND: DEFECT"] or not section(verdict, "For the human"):
        repair_refused("the approver must confirm an ESCALATE / KIND: DEFECT")
    if decision_head(lines) != current:
        repair_refused("the DEFECT decision does not cover the current head")
    if lines[3:4] != ["REWORK: REVIEW"]:
        repair_refused("the approver did not mark the findings as the sole blockers (REWORK: REVIEW)")
    changes = repair_lenses(rows)
    if worst != 1 or dispute is not None or not changes:
        repair_refused("only code and cross-model findings may be open, with all required reviews current")
    record = (d.get("xmodel_dissent") or {}).get(rnd) or {}
    if record.get("asked") or (changes == ["xmodel"] and record.get("head") != current):
        repair_refused("the cross-model dissent needs a current record with no pending owner ask")
    files = changed_files({**d, "branch": current}, include_rename_sources=True)
    if (lens_problems([lens for lens, _, _ in rows], files, rnd, need_verify=verify_needed(d, files))
            or (verify_gated(d) and not d.get("verify_pin")) or verify_none_problem(d, files)):
        repair_refused("required review or verification evidence is missing")
    found = round_findings(job, n, changes) or []
    if {f["lens"] for f in found} != set(changes):
        repair_refused("each CHANGES review needs numbered findings")
    if any(f["file"] not in allowed for f in found) or set(files) - allowed:
        repair_refused("a finding or a candidate file is outside the approved Files list")
    notes = [f["text"].splitlines()[0] for f in found]
    if any(re.search(r"(?i)\[P0\]", note) for note in notes):
        repair_refused("a P0 finding needs the owner")
    # Fingerprint the headline independently of line shifts and severity changes.
    signatures = set()
    for f, note in zip(found, notes):
        headline = re.sub(r"`|\[P\d+\]", "", FINDING_LOC.sub("", note), flags=re.I)
        identity = f["file"] + "\n" + " ".join(headline.casefold().split())
        signatures.add(hashlib.sha256(identity.encode()).hexdigest())
    sites = {f"{f['file']}:{f['line']}" for f in found}
    cap = d.get("max_rounds") or MAX_ROUNDS
    uses = review_rework_uses(d)
    findings = len(dedupe_findings(found))
    use = {"round": n, "head": current, "base": d["base_sha"], "findings": findings,
           "signatures": sorted(signatures), "sites": sorted(sites)}
    remaining = grant["rounds"] - len(uses)
    take_lease(d)
    if head(d) != current:
        die("candidate head moved during F cap --repair; collect fresh reviews", 5)
    if uses and cap == n + 1 and all(uses[-1].get(k) == v for k, v in use.items()):
        # Save succeeded and the caller lost the result before restarting build.
        print(json.dumps({"action": "repair", "max_rounds": cap, "remaining": remaining}))
        return
    if n != cap:
        die("F cap --repair runs at the round cap", 2)
    if remaining <= 0:
        repair_refused("the owner repair authorization is exhausted")
    prior_head = review_header(folder / f"round-{n - 1}" / "review-xmodel.md")[1]
    if current == prior_head or repair_head_problem(d, current):
        repair_refused("the candidate head already went back for a repair")
    if any(signatures.intersection(old["signatures"]) or sites.intersection(old["sites"]) for old in uses):
        repair_refused("a finding repeated after an authorized repair")
    if uses and findings > uses[0]["findings"]:
        repair_refused("the finding count increased beyond the first authorized repair")
    why = claim_problem(d, "approve", "build")
    if why:
        repair_refused(why)
    grant["uses"].append({**use, "at": stamp()})
    d["max_rounds"] = n + 1
    save(d)
    print(json.dumps({"action": "repair", "max_rounds": n + 1, "remaining": remaining - 1}))


# Scope growth (GOO-856): a job whose change kept growing across review rounds
# while only the cross-model lens asked for more is rebuilt narrow, not reworked.
GROWTH_RATIO = 3
GROWTH_MIN_LINES = 300
XMODEL_ONLY_STREAK = 3


def added_lines(base: str, tip: str, cwd: Path) -> int | None:
    """Lines added from base to tip (`git diff --numstat base...tip`), binary
    rows and payload.lock.json left out. None when git cannot tell."""
    if not base or not tip or not cwd.is_dir():
        return None
    out = git("diff", "--no-ext-diff", "--no-textconv", "--numstat", f"{base}...{tip}", cwd=cwd, check=False)
    if not out:
        return None
    rows = [line.split("\t", 2) for line in out.splitlines()]
    return sum(int(r[0]) for r in rows
               if len(r) == 3 and r[0].isdigit() and Path(r[2]).name != "payload.lock.json")


def growth(d: dict, current: str | None = None) -> dict:
    """How far the change grew since round 1, and how many of the latest
    recorded rounds only the cross-model lens asked for changes (`F growth`)."""
    wt = d.get("worktree")
    cwd = Path(wt) if wt and Path(wt).is_dir() else CTX.REPO
    verdicts = d.get("verdicts") or {}
    first_row = next(iter((verdicts.get("1") or {}).values()), None) or {}
    first = added_lines(first_row.get("base") or "", first_row.get("head") or "", cwd)
    if current is None and cwd.is_dir():
        current = git("rev-parse", "--verify", "-q", d.get("branch") or "HEAD",
                       cwd=cwd, check=False)
    now = added_lines(d.get("base_sha") or "", current or "", cwd)
    ratio = round(now / first, 2) if first and now is not None else None
    streak = 0
    for rnd in sorted((r for r in verdicts if r.isdigit()), key=int, reverse=True):
        row = {lens: (v or {}).get("verdict") for lens, v in (verdicts[rnd] or {}).items()}
        if row.get("xmodel") != "CHANGES" or any(
                v != "PASS" for lens, v in row.items() if lens != "xmodel"):
            break
        streak += 1
    rebuild = bool(ratio is not None and ratio >= GROWTH_RATIO and now >= GROWTH_MIN_LINES
                   or streak >= XMODEL_ONLY_STREAK)
    return {"first_added": first, "now_added": now, "ratio": ratio,
            "xmodel_only_streak": streak, "rebuild": rebuild}


def cmd_growth(job: str) -> None:
    """Print growth() for the job as one JSON object."""
    print(json.dumps(growth(load(job))))


# GOO-1047 (the owner, 2026-12-10; policy.md "Rules the owner delegated"): at
# the cap, one automatic repair round, with no owner step, when the open
# findings name one defect with a concrete fix. Its reading of "one defect"
# is its own: count_findings, dedupe_findings and the extend rule read the
# findings as before.
AUTO_REPAIR_LENSES = ("code", "xmodel")
# A finding's first `path:line` (FINDING_LOC), a `path:a-b` read as lines a to b.
# A folder may hold `(` `)` `[` `]` (`app/(dashboard)/projects/[id]/page.tsx`);
# the path never starts with one, so `(a/b.ts:3)` reads as `a/b.ts`.
FINDING_RANGE = re.compile(r"`?((?:[\w@+-][\w@+()\[\]-]*)?(?:[./][\w@+()\[\]-]+)+):(\d+)"
                           r"(?:[-\u2013](\d+))?")
# Findings on one file name one defect when their line ranges overlap or lie
# at most this many lines apart (dedupe_findings' span).
AUTO_REPAIR_SPAN = 3
# A concrete fix: a line of the finding that starts, after its indent and an
# optional list bullet, with the label `Fix:` (bold or not, any case) and
# goes on with text that is no placeholder (`None` is what the cross-model
# review writes for a finding without a fix).
FIX_LINE = re.compile(r"(?im)^[ \t]*(?:[-*+][ \t]+)?(?:\*\*)?Fix:(?:\*\*)?[ \t]*(\S[^\n]*)$")
NO_FIX = re.compile(r"(?i)(?:none|n/?a|tbd|todo|unknown|-+|\?+)\.?")


def same_path(a: str, b: str) -> bool:
    """One file as two lenses spell it: equal, or one ends with `/` and the
    other (`bin/factory` and `payload/factory/bin/factory`)."""
    return a == b or a.endswith("/" + b) or b.endswith("/" + a)


def has_fix(text: str) -> bool:
    """Whether a finding's text has a concrete `Fix:` line (FIX_LINE)."""
    return any(not NO_FIX.fullmatch(m.group(1).strip()) for m in FIX_LINE.finditer(text))


def one_defect(found: list[dict]) -> tuple[dict | None, str]:
    """The one defect the findings name, {file, lines: [first, last]}, or
    None and why not. Each lens names it in one numbered finding: two
    findings of one lens are two defects. Each finding's first line places
    it by its first `path:line` (`path:a-b` is the range a to b) and names
    no other file; all name one file, and their ranges chain into one, each
    overlapping the next or at most AUTO_REPAIR_SPAN lines from it."""
    lenses = [f.get("lens") for f in found]
    many = sorted({lens for lens in lenses if lenses.count(lens) > 1}, key=str)
    if many:
        return None, (f"the {', '.join(map(str, many))} review names more than one finding: "
                      "more than one defect")
    spans = []
    for f in found:
        first = f["text"].splitlines()[0]
        places = list(FINDING_RANGE.finditer(first))
        if not places:
            return None, "a finding names no path:line"
        m = places[0]
        other = sorted({p.group(1) for p in places[1:] if not same_path(m.group(1), p.group(1))})
        if other:
            return None, (f"a finding names more than one file: {m.group(1)} and "
                          + ", ".join(other))
        a, b = int(m.group(2)), int(m.group(3) or m.group(2))
        spans.append((m.group(1), min(a, b), max(a, b)))
    if not spans:
        return None, "no numbered findings"
    path = max((s[0] for s in spans), key=len)
    if not all(same_path(path, s[0]) for s in spans):
        return None, "the findings name more than one file: " + ", ".join(sorted({s[0] for s in spans}))
    spans.sort(key=lambda s: s[1])
    first, last = spans[0][1], spans[0][2]
    for _, a, b in spans[1:]:
        if a > last + AUTO_REPAIR_SPAN:
            return None, f"the findings name more than one defect in {path} (lines {first}-{last} and {a})"
        last = max(last, b)
    return {"file": path, "lines": [first, last]}, ""


def finding_path(f: dict) -> str | None:
    """The file of a finding's first `path:line` (FINDING_RANGE): round_findings'
    `file` with folders that hold `(` `)` `[` `]` read whole."""
    m = FINDING_RANGE.search(f["text"].splitlines()[0]) if f.get("text") else None
    return m.group(1) if m else f.get("file")


def auto_repair_spec(job: str) -> tuple[str | None, list[str], str]:
    """The agreed spec's hash (rework_spec), its `## Files` entries, folder
    entries too, and its text; (None, [], "") without an agreed spec that
    has an explicit Files list."""
    sha, _ = rework_spec(job)
    if not sha:
        return None, [], ""
    text = (JOBS / job / "spec.md").read_text()
    return sha, files_normalize(files_parse(text)[0])[0], text


def auto_repair_covers(d: dict, entries: list[str], path: str) -> bool:
    """Whether the spec's `## Files` entries cover `path`, with the files its
    file entries imply (files_expand: a listed `package.json` brings the
    lock file). A folder entry implies nothing here: files_expand reads a
    new, missing or very large folder as one that may hold a package.json."""
    listed = [e for e in entries if not e.endswith("/")]
    return any(covers(e, path) for e in entries + files_expand(listed, d.get("worktree")))


def escalated_sensitive(d: dict) -> bool:
    """Whether the job was ever escalated SENSITIVE: its kind now, or line 2
    of decision.md or of a decision-<k>.md that a reopen set aside (reopen
    drops the kind; the archived decisions stay). A decision that cannot be
    read counts as SENSITIVE."""
    try:
        if escalation_kind(d) == "SENSITIVE":
            return True
    except (OSError, UnicodeError):  # it reads decision.md
        return True
    folder = JOBS / d["id"]
    for f in [folder / "decision.md", *sorted(folder.glob("decision-*.md"))]:
        if not f.exists():
            continue
        try:
            lines = f.read_text().splitlines()[:2]
        except (OSError, UnicodeError):
            return True
        if len(lines) > 1 and re.fullmatch(r"(?i)KIND:\s*SENSITIVE", lines[1].strip()):
            return True
    return False


def auto_repair(d: dict, n: int, cap: int, rows: list, dispute: object, current: str,
                diverging: bool, grown: dict) -> tuple[dict | None, str]:
    """GOO-1047: the cap_auto_repair record of the one automatic repair round
    `F cap` grants at the cap, or None and why not. All must hold: only code,
    or code and xmodel, ask for changes and every other lens row is PASS
    on the head; no verification-plan dispute, no rebuild, not diverging;
    the job's first round past its cap by any route; no hold; an agreed
    spec with a `## Files` list, no unanswered provisional decision and no
    SENSITIVE rule cited in it; never escalated SENSITIVE
    (escalated_sensitive); the findings name one defect (one_defect), no
    P0, each with a `Fix:` line; an earlier round's findings named its
    file, which the branch changes and the spec's Files list covers. The
    record keeps the job's reopen count: a reopen ends the round's commit
    check (auto_repair_scope_problem), never the record."""
    job = d["id"]
    changes = [lens for lens, v, _ in rows if v == "CHANGES"]
    if d.get("cap_auto_repair"):
        return None, "the automatic repair round is used"
    if d.get("cap_extended"):
        return None, "the one extra round is used"
    if d.get("review_rework"):
        return None, "the owner's repair authorization is this job's route past the cap"
    if d.get("answer_round"):
        return None, "an owner answer already opened a round past the cap"
    if cap > MAX_ROUNDS:
        return None, f"the cap was raised to {cap} already"
    if d.get("hold"):
        return None, f"job is on hold: {d['hold']}"
    if grown.get("rebuild"):
        return None, "growth says rebuild"
    if diverging:
        return None, "not converging"
    if dispute is not None:
        return None, "the code review disputes the verification plan"
    if "code" not in changes or set(changes) - set(AUTO_REPAIR_LENSES):
        return None, f"only code, or code and xmodel, may ask for changes (CHANGES: {', '.join(changes)})"
    other = [f"{lens} {v}" + (f" ({p})" if p else "") for lens, v, p in rows
             if p or (lens not in changes and v != "PASS")]
    if other:
        return None, "every other lens must PASS on the head: " + "; ".join(other)
    sha, entries, spec = auto_repair_spec(job)
    if not sha:
        return None, "the spec has open decisions or no explicit Files list"
    why = provisional_problem(d)
    if why:
        return None, why
    if escalated_sensitive(d):
        return None, "the job was escalated SENSITIVE: the owner decides"
    if decision_kind(cited_rules(spec)) == "SENSITIVE":
        return None, "the spec cites a SENSITIVE rule: the owner decides"
    found = round_findings(job, n, changes, every=True) or []
    if {f["lens"] for f in found} != set(changes):
        return None, "each CHANGES review needs numbered findings"
    if any(re.search(r"(?i)\[P0\]", f["text"].splitlines()[0]) for f in found):
        return None, "a P0 finding needs the owner"
    defect, why = one_defect(found)
    if not defect:
        return None, why
    if not all(has_fix(f["text"]) for f in found):
        return None, "a finding has no concrete `Fix:` line"
    path = defect["file"]
    if not any(finding_path(f) and same_path(path, finding_path(f))
               for r in range(1, n) for f in round_findings(job, r, every=True) or []):
        return None, f"no earlier round's findings named {path}"
    hits = [f for f in changed_files({**d, "branch": current}) if same_path(f, path)]
    if len(hits) != 1:
        return None, f"{path} is not one file this branch changes"
    if not auto_repair_covers(d, entries, hits[0]):
        return None, f"{hits[0]} is outside the spec's Files list: a scope change is the owner's"
    return {"round": n, "from": cap, "head": current, "file": hits[0], "lines": defect["lines"],
            "lenses": changes, "spec_sha": sha, "reopens": len(d.get("reopens") or []),
            "at": stamp()}, ""


def auto_repair_round(d: dict) -> bool:
    """Whether the job's commits are the automatic repair round's: from the
    grant (round still the capped one, max_rounds one past its cap) through
    the next round, and no reopen since (the owner's step then, a re-spec or
    a reopen --to build, leaves the round's limits behind)."""
    rec = d.get("cap_auto_repair") or {}
    if not rec or len(d.get("reopens") or []) != rec.get("reopens", 0):
        return False
    rnd = d.get("round")
    return rnd == rec.get("round", 0) + 1 or (
        rnd == rec.get("round") and d.get("max_rounds") == rec.get("from", 0) + 1)


def auto_repair_scope_problem(d: dict, paths: list[str]) -> str | None:
    """GOO-1047: the automatic repair round (auto_repair_round) commits only
    on the spec it was granted on and inside that spec's `## Files`, with
    the files they imply. None outside that round."""
    if not auto_repair_round(d):
        return None
    rec = d["cap_auto_repair"]
    sha, entries, _ = auto_repair_spec(d["id"])
    if sha != rec.get("spec_sha"):
        return "automatic repair stopped: the spec changed"
    outside = sorted(p for p in set(paths) if not auto_repair_covers(d, entries, p))
    if outside:
        return "automatic repair stopped: outside the spec's Files list: " + ", ".join(outside)
    return None


def cmd_cap(job: str, rnd: str, repair: bool = False) -> None:
    """At the round cap with CHANGES (owner decision 2026-11-29, policy.md
    "Rules the owner delegated"): what happens instead of a DEFECT park.
    Prints one JSON object.
      exit 0 {"action": "extend"}: the open findings fell since the previous
        round; max_rounds goes up by one, once per job. Rework as usual.
      exit 0 {"action": "dissent"}: only the cross-model lens asks for
        changes and every other lens passes on this head; recorded as
        xmodel_dissent.<round>. Go to the approver, who asks the owner on a
        [needs decision] draft PR or confirms a DEFECT.
      exit 0 {"action": "adjudicate"}: an active grant might cover this round's
        ordinary code review findings. The approver judges before any round
        is granted. No dissent or publication exception is recorded.
      exit 0 {"action": "auto-repair"}: none of those, and the open code (or
        code and cross-model) findings name one defect with a fix
        (auto_repair, GOO-1047); max_rounds goes up by one and
        cap_auto_repair is recorded, once per job and never after another
        round past the cap. Rework as usual, inside the spec's Files list.
      exit 1 {"action": "escalate"}: none; escalate as before, with
        "no_auto_repair" saying why auto_repair did not apply. Also first,
        before extend or dissent, when growth() says rebuild (GOO-856).
      Every JSON object carries "growth" (see growth()).
      exit 2: not at the cap, or the round is not plain CHANGES (run F
        verdicts and follow its row)."""
    if not rnd.isdigit():
        die("cap <job> <round>: the round is a number")
    d, rows, worst, dispute, current = round_rows(job, rnd)
    if repair:
        cap_repair(d, rnd, rows, worst, dispute, current)
        return
    if d.get("phase") != "review":
        die(f"job is {d.get('phase')}; F cap runs after F verdicts, in review", 2)
    n, cap = int(rnd), int(d.get("max_rounds") or MAX_ROUNDS)
    if n != int(d.get("round") or 0) or n < cap:
        die(f"round {n} is not the job's round at the cap (round {d.get('round')}, cap {cap}); "
            "rework as usual", 2)
    if worst != 1:
        die("F verdicts does not exit 1 for this round: follow its row instead", 2)
    changes = [lens for lens, v, _ in rows if v == "CHANGES"]
    # Only the lenses both rounds ran are compared: a lens added this round
    # brings new findings, one dropped takes its findings away.
    prev_lenses = (d.get("lenses_round") or {}).get(str(n - 1)) or []
    both = [lens for lens, _, _ in rows if lens in prev_lenses]
    now, prev = count_findings(job, n, both), count_findings(job, n - 1, both)
    held = ((d.get("xmodel_dissent") or {}).get(str(n)) or {}).get("head") == current
    # Not converging: every placed finding of this round is in a file no
    # earlier round's findings named. Fixes are uncovering new defects, not
    # closing old ones, so one more round only finds more: escalate now.
    # Files compare by basename: lenses spell one path differently
    # (`bin/factory` and `payload/factory/bin/factory`).
    placed = [f["file"] for f in round_findings(job, n, changes) or [] if f["file"]]
    seen = {Path(p).name for p in earlier_files(job, n)}
    diverging = bool(placed) and n > 1 and not ({Path(p).name for p in placed} & seen)
    grown = growth(d, current)
    take_lease(d)
    if grown["rebuild"]:
        # GOO-856: more rounds only add machinery the spec never asked for.
        size = (f"scope grew {grown['ratio']}x since round 1 ({grown['first_added']} → "
                f"{grown['now_added']} added lines)" if grown["ratio"] is not None
                else "round-1 size unknown")
        why = (f"{size}; xmodel-only rounds: "
               f"{grown['xmodel_only_streak']}: rebuild narrow from base")
        print(json.dumps({"action": "escalate", "why": why, "changes": changes,
                          "no_auto_repair": "growth says rebuild", "growth": grown}))
        sys.exit(1)
    # now >= 1: a CHANGES round whose findings were not counted (no numbered
    # `## Findings`) never reads as a fall. The automatic repair round
    # (GOO-1047) is the job's one extra round as well.
    after_repair = authorized_repair_round(d)
    if (not d.get("cap_extended") and not d.get("cap_auto_repair") and not after_repair
            and not held and not diverging and prev is not None
            and now is not None and 1 <= now < prev):
        d["cap_extended"] = {"round": n, "from": cap, "findings": [prev, now], "at": stamp()}
        d["max_rounds"] = cap + 1
        save(d)
        print(json.dumps({"action": "extend", "max_rounds": cap + 1,
                          "findings": {"previous": prev, "now": now}, "growth": grown}))
        return
    if changes == ["xmodel"]:
        if not held:  # a second F cap on the same head keeps the first record
            d.setdefault("xmodel_dissent", {})[str(n)] = {
                "head": current, "findings": count_findings(job, n, changes), "at": stamp()}
            save(d)
        print(json.dumps({"action": "dissent", "round": n,
                          "findings": d["xmodel_dissent"][str(n)].get("findings"),
                          "growth": grown}))
        return
    grant = active_repair_grant(d)
    if (grant and grant["rounds"] > len(grant["uses"]) and dispute is None and repair_lenses(rows)):
        print(json.dumps({"action": "adjudicate", "round": n, "growth": grown}))
        return
    # GOO-1047: what would escalate gets the job's one automatic repair round
    # when the findings name one defect (auto_repair has every condition).
    rec, no_repair = auto_repair(d, n, cap, rows, dispute, current, diverging, grown)
    if rec:
        d["cap_auto_repair"] = rec
        d["max_rounds"] = cap + 1
        save(d)
        print(json.dumps({"action": "auto-repair", "max_rounds": cap + 1,
                          "defect": {k: rec[k] for k in ("file", "lines", "lenses")},
                          "growth": grown}))
        return
    used = d.get("cap_auto_repair") or {}
    why = ("an authorized repair came back with other open review findings" if after_repair else
           f"the automatic repair round is used (granted at round {used.get('round')})" if used else
           "the one extra round is used" if d.get("cap_extended") else
           f"not converging: every finding of round {n} is in a file no earlier round named "
           f"({', '.join(sorted(set(placed)))})" if diverging else
           f"the findings did not fall ({prev} then {now})" if prev is not None else
           "no earlier round to compare")
    print(json.dumps({"action": "escalate", "why": why, "changes": changes,
                      "no_auto_repair": no_repair, "growth": grown}))
    sys.exit(1)


def owner_answered_after(d: dict, rec: dict | None, *, retiring: bool = False) -> bool:
    """Whether `F answers` recorded an owner answer (`answered`, helper-kept,
    from a verified reply) given after `rec` was put to the owner on a
    [needs decision] draft PR (`rec.asked`, set by F push). `rec` is the
    `provisional` record or one `xmodel_dissent` entry."""
    asked = epoch((rec or {}).get("asked"))
    answer = d.get("answered") or {}
    t = epoch(answer.get("at"))
    if answer and waits_on_owner(d):
        if not d.get("asked_q"):
            if ANSWER_NEEDS_ASKED_Q:
                return False
        elif retiring:
            # A new file can replace a previously answered question. Settle
            # the original ask only against its original recorded scope.
            if answer.get("scope") != {**answer_scope(d), "question": d["asked_q"]}:
                return False
        elif question_changed(d) or not current_answer(d):
            return False
    # A deliberately deferred answer or a receipt still being rechecked
    # cannot settle a provisional choice, dissent or an open question.
    return not answer.get("deferred") and asked is not None and t is not None and t > asked


def provisional_problem(d: dict) -> str | None:
    """Why an APPROVE may not stand on a job built on provisional decisions,
    or None: the owner has not answered them since they were asked, or the
    spec changed after F decisions recorded them. The same for the question
    of a [needs decision] PR that went back for rework before the owner
    answered it (`open_question`, set by F reopen)."""
    q = d.get("open_question")
    if q and not owner_answered_after(d, q):
        return (f"the job's [needs decision] PR went back for rework before the owner answered "
                f"its {q.get('kind') or 'POLICY'} question: ESCALATE / KIND: POLICY asks it again")
    p = d.get("provisional")
    if not p:
        return None
    sha = file_sha(JOBS / d["id"] / "spec.md")  # None on a Mac without the job's files
    if sha and p.get("spec_sha") and p["spec_sha"] != sha:
        return ("spec.md changed since F decisions recorded the provisional decisions: the "
                "decisions change only through `F reopen --to spec`")
    if not owner_answered_after(d, p):
        return ("the job built provisional decisions (provisional.md) and no owner answer "
                "came after they were asked: ESCALATE / KIND: POLICY asks them")
    return None


def settle_open_question(d: dict) -> None:
    """Drop `open_question` once an owner answer given after it (and not
    deferred) satisfies it, before a step drops that answer (F escalate):
    a later ask never revives a question the owner already answered."""
    q = d.get("open_question")
    if q and owner_answered_after(d, q, retiring=True):
        d.pop("open_question")


def dissent_ok(d: dict, rnd: str, head_sha: str, verdict: str, kind: str | None) -> bool:
    """Whether the cross-model lens's CHANGES on this head is the recorded
    dissent at the cap that a decision may carry: an ESCALATE / POLICY
    ([needs decision] draft PR), or an APPROVE made after the owner answered
    the question that draft PR asked (owner_answered_after)."""
    e = (d.get("xmodel_dissent") or {}).get(str(rnd)) or {}
    if not e or e.get("head") != head_sha:
        return False
    if verdict == "ESCALATE" and kind == "POLICY":
        return True
    return verdict == "APPROVE" and owner_answered_after(d, e)


XREVIEW_PROMPT = """\
You are one lens in an automated code review pipeline for the git repository in
your working directory. Another AI agent built this branch. Review only the
changes it makes over base commit {base}: {diff_source}.
Read changed files in full where the diff is
not enough. Read AGENTS.md, and the nearest AGENTS.md above each changed path,
for the repo's conventions. Commits that reached the base branch after {base}
are not part of this change, and a merge keeps them: never diff HEAD against
{base_ref}, and never report its newer commits as deletions. The factory
checks merge conflicts itself. {pr_note}

The change is meant to meet these acceptance criteria:
{criteria}
{rebuttals}
Report real defects only: wrong behaviour, crashes, data loss, security holes,
an acceptance criterion not met, a test that does not test what it claims, a CI
or config change that will not do what it intends. Every finding needs a
concrete failure scenario: the input or state, and the wrong result. Severity
P0 or P1 when it must be fixed before merging, P2 or P3 when it is minor. Do
not report style, naming or formatting. For every finding set
preexisting_on_base: true when the same defect is already on the base commit
and this change neither adds nor worsens it ({base_check}),
else false; and in_spec_scope: false when fixing it is outside these
acceptance criteria and outside the code this change adds or changes, else
true. Behaviour this change introduces or alters is always in scope. Set
verdict to CHANGES if and only if there is at least one P0 or P1 finding,
otherwise PASS. Never modify files in the repository."""

XREVIEW_REBUTTALS = """
The builder already answered earlier review findings; its report follows. Do
not repeat a finding it refuted unless the refutation is wrong, and then say
why.
<build-report>
{build}
</build-report>
"""
XREVIEW_TIMEOUT = 1800
# Gap G2: the PR opens only after approval. A rework round of an open PR
# (`reopen --to build` or `--to review` from pr-open) has one.
XREVIEW_NO_PR_YET = """The factory opens the pull request, as a draft,
only after the review approves the branch, so no pull request exists yet: a
missing pull request, draft PR or PR body is never a finding."""
XREVIEW_PR_OPEN = """The job's pull request #{pr} is open; the
factory pushes this head to it after approval, so a PR that still shows an
older head is never a finding."""

# A finding that the branch has no (draft) pull request yet (gap G2: GOO-810's
# "required factory draft PR is missing" P1 cost a rework round). The PR opens
# only after approval, so such a finding is never real. Kept to the job's own
# PR: a draft or factory PR, the PR for this branch or job, a PR not opened or
# created yet, or a criterion that needs the PR. A finding about code that
# handles a missing PR ("on push events there is no pull request, so ...")
# stays, and so does one about a PR number or PR-template or PR-body code.
_XPR = r"(?:PR|pull[ -]request)"
_XGONE = (r"\s+(?:(?:is|was|has|have|still|yet)\s+)*(?:missing|absent|does\s+not\s+exist"
          r"|doesn't\s+exist|(?:not|never)\s+(?:yet\s+)?(?:been\s+)?(?:opened|created|found|present"
          r"|exists?))\b")
_XNOUN = (r"(?!\s*(?:#|\d|(?:numbers?|body|description|title|template|checks?|labels?|comments?"
          r"|reviews?|triggers?|events?|workflows?|branch|head|url|link|filters?|handling|support"
          r"|context|permissions?|status|state|flag|mode)\b))")
_XOWN = (r"(?:for\s+(?:this\s+(?:branch|job|change)|the\s+job(?:'s)?\s+branch|the\s+job|factory/\S+)"
         r"|(?:associated\s+with|on|for)\s+(?:this|the(?:\s+job(?:'s)?)?)\s+(?:branch|job|change|commit))")
# "The draft PR required by the spec was never opened."
_XREQ = r"(?:\s+(?:required|needed|expected|asked\s+for)\s+by\s+the\s+(?:spec|job|criteri(?:on|a))(?:\s+\d+)?)?"
XREVIEW_NO_PR = re.compile(
    r"(?i)\b(?:factory\s+draft|factory|draft)\s+" + _XPR + r"(?:\s+" + _XOWN + r")?" + _XREQ + _XGONE
    + r"|\b(?:missing|no|absent|required|requires?\s+an?|needs?\s+an?|without\s+an?)\s+(?:open\s+)?"
      r"(?:factory\s+draft|factory|draft)\s+" + _XPR + r"\b" + _XNOUN
    + r"|\b" + _XPR + r"\s+" + _XOWN + _XGONE
    + r"|\b(?:missing|no|absent)\s+(?:open\s+)?" + _XPR + r"(?:\s+(?:has|have)\s+(?:yet\s+)?been"
      r"\s+(?:opened|created))?\s+(?:(?:exists?|is|was)\s+)?" + _XOWN
    + r"|\bno\s+(?:open\s+|draft\s+)*" + _XPR + r"\s+(?:(?:has|have)\s+(?:yet\s+)?been|was|is)\s+(?:yet\s+)?"
      r"(?:opened|created)\b"
    + r"|\b(?:the|this)\s+(?:job's\s+)?(?:draft\s+)?" + _XPR + r"\s+(?:is|was)\s+(?:still\s+)?(?:missing|absent)\b"
      r"(?=\s*(?:$|[.;:,!?)]|\s+(?:yet|so|because|and|but|for|on)\b))"
    + r"|\b(?:this|the)\s+(?:job\s+)?branch\s+has\s+no\s+(?:open\s+)?(?:draft\s+)?" + _XPR + r"\b"
      + _XNOUN
    + r"|\b" + _XPR + r"(?:\s+that\s+[^.,;:]{0,60}?)?\s+(?:(?:has|have)\s+not|hasn't|haven't)\s+"
      r"(?:yet\s+)?been\s+(?:opened|created)\b"
    + r"|\b" + _XPR + r"\s+(?:is\s+|was\s+)?not\s+(?:been\s+)?(?:opened|created)\s+yet\b")
# A criterion the reviewer marks unmet only because the PR (or its body) is
# not there yet.
XREVIEW_NO_PR_CRITERION = re.compile(
    r"(?is)\A(?=.*\bcriteri(?:on|a)\b)(?=.*\b(?:no|missing|without|absent|not\s+(?:yet\s+)?(?:available"
    r"|exist|opened|created)|does\s+not\s+exist|doesn't\s+exist)\b)(?=.*\b" + _XPR + r"\b)"
    r"(?=.*(?:\bno\s+(?:draft\s+)?" + _XPR + r"\b" + _XNOUN + r"|\b" + _XPR + r"(?:\s+(?:body|description))?"
    r"\s+(?:is\s+|was\s+)?(?:missing|absent|not\s+(?:yet\s+)?(?:available|opened|created)"
    r"|does\s+not\s+exist|doesn't\s+exist)|\bno\s+" + _XPR + r"\s+exists?\b"
    r"|\bdraft\s+" + _XPR + r"\b))")
# Code that branches on a missing PR ("when no PR exists, ...", "if the draft
# PR is missing, ...") is a code finding: it is always kept.
XREVIEW_PR_CONDITION = re.compile(
    r"(?i)\b(?:when|if|whenever|unless|while)\b[^.;:]{0,40}?(?:\b(?:no|missing|absent|without|not)"
    r"\b[^.;:]{0,30}?\b" + _XPR + r"\b|\b" + _XPR + r"\b[^.;:]{0,30}?\b(?:missing|absent|not\s+exists?"
    r"|does\s+not\s+exist|doesn't\s+exist)\b)")

# A declarative sentence about code that meets no PR is a code finding too
# (fix round 1): "... even though no PR was created", "No PR is associated
# with the commit the workflow checks out, so `gh pr view` fails". A tail
# about a criterion, the spec, the review or the approval does not count.
XREVIEW_PR_CODE = re.compile(
    r"(?i)\b(?:even\s+though|although|though|but|despite)\b[^.;:]{0,30}?\bno\s+(?:open\s+|draft\s+)*"
    + _XPR + r"\b"
    r"|\b" + _XPR + r"\b[^.;]{0,80}?,\s*(?:so|and)\s+"
    r"(?![^.;]*\b(?:criteri(?:on|a)|spec|approv\w*|review\w*|verif\w*)\b)"
    r"[^.;]{0,80}?\b(?:fails?|crash(?:es)?|errors?|raises?|throws?|exits?|breaks?|aborts?)\b")


# The job's own PR, or a criterion or the spec: XREVIEW_PR_CODE never keeps
# such a finding ("Criterion 10 needs CI on the PR, but no PR exists for this
# branch"). "the commit" alone is not the job's.
XREVIEW_OWN_PR = re.compile(
    r"(?i)\b(?:factory|draft)\s+" + _XPR + r"\b|\bcriteri(?:on|a)\b|\bspec\b"
    r"|\b(?:for|associated\s+with|on)\s+(?:this\s+(?:branch|job|change|commit)"
    r"|the\s+job(?:'s)?(?:\s+(?:branch|change|commit))?)\b|\bfactory/\S+")


def is_no_pr_finding(problem: str) -> bool:
    if XREVIEW_PR_CONDITION.search(problem):
        return False
    if XREVIEW_PR_CODE.search(problem) and not XREVIEW_OWN_PR.search(problem):
        return False
    return bool(XREVIEW_NO_PR.search(problem) or XREVIEW_NO_PR_CRITERION.search(problem))


def drop_no_pr_findings(data: dict) -> list:
    """Remove the findings whose problem is that the branch has no (draft)
    pull request yet. Returns the dropped findings: render_xreview keeps their
    text in its own section, outside the verdict."""
    findings = data.get("findings") or []
    dropped = [f for f in findings if is_no_pr_finding(str(f.get("problem") or ""))]
    data["findings"] = [f for f in findings if f not in dropped]
    return dropped


def is_followup(f: dict) -> bool:
    """A cross-model P1 that is not this change's: Codex marked it as on the
    base already, or outside the spec and the changed code (owner answers
    GOO-592, GOO-803, GOO-810: ship, and file it). A P0 always blocks, and so
    does a finding without the two fields (an older schema)."""
    return f.get("severity") == "P1" and (f.get("preexisting_on_base") is True
                                          or f.get("in_spec_scope") is False)


def render_xreview(data: dict, head_sha: str, base_sha: str, model: str,
                   dropped: list | None = None, reviewer: str = "codex") -> tuple[str, str]:
    """review-xmodel.md text. The verdict follows the findings, not the model's
    own verdict field: CHANGES if and only if a P0 or P1 finding exists.
    `dropped`: findings drop_no_pr_findings removed, counted under Checks
    and listed in full under `## Dropped (no PR before approval)`."""
    dropped = dropped or []
    findings = data.get("findings") or []
    followups = [f for f in findings if is_followup(f)]
    blocking = [f for f in findings if f.get("severity") in ("P0", "P1") and f not in followups]
    minor = [f for f in findings if f not in blocking and f not in followups]
    verdict = "CHANGES" if blocking else "PASS"

    def one(v) -> str:
        # One line per field: a newline in a model's text could start a
        # `## Notes` header or a numbered finding of its own (count_findings).
        return " ".join(str(v).split())

    def item(i: int, f: dict) -> str:
        return (f"{i}. {one(f.get('file'))}:{one(f.get('line'))} [{one(f.get('severity'))}] "
                f"{one(f.get('problem'))}\n   Failure: {one(f.get('failure_scenario'))}"
                f"\n   Fix: {one(f.get('fix'))}")

    method = (f"Claude CLI, model `{model}`, restricted file reads." if reviewer == "claude"
              else f"Codex CLI `exec`, model `{model}`, read-only sandbox.")
    out = [f"VERDICT: {verdict}", f"HEAD: {head_sha}", f"BASE: {base_sha}", "",
           "## Checks",
           f"Cross-model review: {method}"]
    if dropped:
        out.append(f"Dropped {len(dropped)} finding(s) about the missing pull request: the "
                   "factory opens it only after approval. They are listed under Dropped.")
    if followups:
        out.append(f"Moved {len(followups)} P1 finding(s) that are not this change's (already on "
                   "the base, or outside the spec and the changed code) to Follow-ups: they do "
                   "not block; the approver files each as an issue.")
    out += ["", "## Findings"]
    out += [item(i, f) for i, f in enumerate(blocking, 1)] or ["None."]
    out += ["", "## Notes"]
    out += [item(i, f) for i, f in enumerate(minor, 1)] or ["None."]
    if followups:
        out += ["", "## Follow-ups (not this change: file an issue)"]
        out += [item(i, f) + "\n   Why not this change: "
                + ("already on the base" if f.get("preexisting_on_base") is True
                   else "outside the spec and the changed code")
                for i, f in enumerate(followups, 1)]
    out += ["", "## Summary", str(data.get("summary") or "").strip() or "-", ""]
    if dropped:
        out += ["## Dropped (no PR before approval)",
                *[item(i, f) for i, f in enumerate(dropped, 1)], ""]
    return verdict, "\n".join(out)


def run_group(args: list[str], timeout: int, cwd: Path, env: dict | None = None,
              on_start=None, *, input_text: str | None = None) -> subprocess.CompletedProcess:
    """subprocess.run in a process group of its own. On timeout the whole
    group stops: the npm `codex` launcher runs the real binary as a child,
    which a plain run() would leave running. `env` replaces the whole child
    environment (None: inherit). `on_start(pgid)` runs before the wait, so a
    caller can record the group (verify runs, section 4.7); if it raises, the
    group is killed first. A child env that names FACTORY_VERIFY_REPORT_FD
    (the helper's report pipe of a verify run: pytest since GOO-863, vitest
    and playwright since GOO-874) gets that fd and, with
    FACTORY_VERIFY_NONCE_FD, the nonce pipe, and no other."""
    stdin = subprocess.PIPE if input_text is not None else subprocess.DEVNULL
    fds = [str((env or {}).get(k) or "") for k in ("FACTORY_VERIFY_REPORT_FD", "FACTORY_VERIFY_NONCE_FD")]
    p = subprocess.Popen(args, cwd=cwd, stdin=stdin, stdout=subprocess.PIPE,
                         stderr=subprocess.PIPE, text=True, start_new_session=True, env=env,
                         errors="replace", pass_fds=tuple(int(fd) for fd in fds if fd.isdigit()))
    if on_start is not None:
        try:
            on_start(p.pid)
        except BaseException:
            try:
                os.killpg(p.pid, signal.SIGKILL)
            except (ProcessLookupError, PermissionError):
                pass
            p.communicate()
            raise
    try:
        out, err = p.communicate(input_text, timeout=timeout)
    except subprocess.TimeoutExpired as e:
        # Fix round 1 of step 4: the whole tree, not only this group (a
        # detached child such as Playwright's `next dev` has its own), and
        # the output so far stays on the exception for the caller's log.
        kill_groups({p.pid}, grace=10)
        try:
            e.stdout, e.stderr = p.communicate(timeout=10)
        except subprocess.TimeoutExpired:
            pass
        raise
    return subprocess.CompletedProcess(args, p.returncode, out, err)


def cmd_xreview(job: str, rnd: str) -> None:
    """Run the cross-model lens. Prints XREVIEW: PASS|CHANGES|SKIPPED. A skip
    (reviewer missing, failing or slow) drops the lens from that round's recorded
    lenses, records why, and exits 0: the round goes on without it."""
    d = load(job)
    canary = rnd == "canary"
    if canary:
        c = json.loads((CANARY_DIR / job / "canary.json").read_text())
        wt, head_sha = Path(c["worktree"]), c["head"]
        folder = Path(c.get("folder") or CANARY_DIR / job)
        out_dir = folder / "round-1"
        pidf = CANARY_DIR / job / "xreview.pid"
        pidf.write_text(str(os.getpid()))
        import atexit
        atexit.register(lambda: pidf.unlink(missing_ok=True))
    else:
        if d.get("phase") in ACTIVE:
            take_lease(d)
        wt, head_sha, folder = Path(d.get("worktree") or "/nonexistent"), head(d), JOBS / job
        out_dir = folder / f"round-{rnd}"
    out_dir.mkdir(parents=True, exist_ok=True)

    def skip(why: str) -> None:
        if not canary:
            dd = load(job)
            if review_header(out_dir / "review-xmodel.md")[1:] == (head_sha, dd.get("base_sha")):
                # An earlier run reviewed this head and base (CHANGES maybe):
                # it stands. Dropping the lens would hide it from `verdicts`.
                print(f"XREVIEW: SKIPPED {why[:300]}; the review on file for this head stands")
                sys.exit(0)
            lenses = dd.setdefault("lenses_round", {}).get(rnd)
            if lenses and "xmodel" in lenses:
                lenses.remove("xmodel")
            dd.setdefault("xmodel_skipped", {})[rnd] = why[:300]
            save(dd)
        print(f"XREVIEW: SKIPPED {why[:300]}")
        sys.exit(0)

    reviewer = xmodel_available(d)
    if not reviewer:
        skip("cross-model lens off (reviewer CLI unavailable or xmodel.off present)")
    spec = folder / "spec.md"
    criteria = (section(spec.read_text(), "Acceptance criteria") if spec.exists() else None) \
        or "(no spec found)"
    rebuttals = ""
    build = folder / "build.md"
    if not canary and rnd.isdigit() and int(rnd) > 1 and build.exists():
        rebuttals = XREVIEW_REBUTTALS.format(build=build.read_text()[:12000])
    pr_note = (XREVIEW_PR_OPEN.format(pr=d["pr"]) if d.get("pr") else XREVIEW_NO_PR_YET)
    base = d["base_sha"]
    if reviewer == "claude":
        diff_source = "review the base-to-head git diff supplied at the end of this prompt"
        base_check = "check the removed lines and unchanged context in the supplied diff"
    else:
        diff_source = f"run `git log --oneline {base}..HEAD` and `git diff {base}...HEAD`"
        base_check = f"check `git show {base}:<file>`"
    prompt = XREVIEW_PROMPT.format(base=base, base_ref=d.get("base") or CTX.BASE, criteria=criteria,
                                   rebuttals=rebuttals, pr_note=pr_note, diff_source=diff_source,
                                   base_check=base_check)
    raw = out_dir / "xmodel-raw.json"
    raw.unlink(missing_ok=True)
    try:
        # --ignore-user-config: the owner's Codex config grants full disk access
        # and loads MCP servers (Linear writes, AWS, computer use), and a hung
        # MCP server stalled a trial run for 20 minutes. A reviewer reading
        # untrusted diffs gets none of that: read-only sandbox, no MCP.
        if reviewer == "claude":
            # Supply the exact diff on stdin. The reviewer may read files
            # in the worktree for context, but has no shell or MCP tools.
            diff = git("diff", "--no-ext-diff", "--no-textconv", f"{d['base_sha']}...{head_sha}", cwd=wt)
            res = run_group(
                ["claude", "-p", "--restricted", "--strict-mcp-config", "--tools", "Read,Grep,Glob",
                 "--disable-slash-commands", "--no-session-persistence", "--permission-mode", "dontAsk",
                 "--output-format", "json", "--json-schema", XREVIEW_SCHEMA.read_text()],
                XREVIEW_TIMEOUT, wt, input_text=prompt + "\n\n" + diff)
        else:
            res = run_group(
                ["codex", "exec", "--ephemeral", "--ignore-user-config",
                 "-C", str(wt), "-s", "read-only", "-c", 'approval_policy="never"',
                 "-c", 'model_reasoning_effort="high"', "--output-schema", str(XREVIEW_SCHEMA),
                 "-o", str(raw), prompt], XREVIEW_TIMEOUT, wt)
    except subprocess.TimeoutExpired:
        skip(f"{reviewer} timed out after {XREVIEW_TIMEOUT}s")
    except OSError as err:
        skip(f"{reviewer} could not start: {err.strerror}")
    if res.returncode:
        if reviewer == "codex":
            skip(f"codex exit {res.returncode}: {codex_failure(res.stderr or res.stdout or '')}")
        skip(f"{reviewer} exited with status {res.returncode}")
    try:
        if reviewer == "claude":
            envelope = json.loads(res.stdout)
            if not isinstance(envelope, dict) or envelope.get("is_error") or envelope.get("subtype") != "success":
                skip("Claude did not complete its structured review")
            data = envelope.get("structured_output")
            usage = envelope.get("modelUsage")
            model = ", ".join(usage) if isinstance(usage, dict) and usage else "claude default"
        else:
            data = json.loads(raw.read_text())
            m = re.search(r"(?m)^model:\s*(\S+)", res.stderr or "")
            model = m.group(1) if m else "codex default"
    except (ValueError, OSError):
        skip(f"{reviewer} returned no readable JSON review")
    if (not isinstance(data, dict) or not isinstance(data.get("findings"), list)
            or any(not isinstance(f, dict) or f.get("severity") not in ("P0", "P1", "P2", "P3")
                   for f in data["findings"])):
        skip(f"{reviewer} returned no structured findings")
    if reviewer == "claude":
        raw.write_text(json.dumps(data) + "\n")
    dropped = [] if d.get("pr") else drop_no_pr_findings(data)
    current = head_sha if canary else head(load(job))
    if current != head_sha:
        die("the branch head moved during the review; run it again", 2)
    verdict, text = render_xreview(data, head_sha, d["base_sha"], model, dropped, reviewer)
    (out_dir / "review-xmodel.md").write_text(text)
    if not canary:
        bind_record(job, f"round-{rnd}/review-xmodel.md")
        dd = load(job)
        dd["model_xmodel"] = model
        save(dd)
    n_block = len([f for f in data.get("findings") or [] if f.get("severity") in ("P0", "P1")])
    print(f"XREVIEW: {verdict} ({n_block} blocking, "
          f"{len(data.get('findings') or []) - n_block} minor"
          + (f", {len(dropped)} dropped: no PR yet" if dropped else "") + f") model={model}")


# --------------------------------------------------------------- canary --

CANARY_EVERY = 4  # about one hidden reviewer test per this many reviewed jobs
MUTATIONS = [  # (pattern, replacement); the first that matches a line is used
    (r" === ", " !== "), (r" !== ", " === "), (r" == ", " != "), (r" != ", " == "),
    (r" <= ", " < "), (r" >= ", " > "), (r" < ", " <= "), (r" > ", " >= "),
    (r" and ", " or "), (r" or ", " and "), (r" && ", " || "), (r" \|\| ", " && "),
    (r"\bTrue\b", "False"), (r"\bFalse\b", "True"), (r"\btrue\b", "false"),
    (r"\bfalse\b", "true"), (r"\bnot ", ""), (r"!(?=[A-Za-z_(])", ""),
]
SOURCE_FILE = re.compile(r"\.(py|ts|tsx|js|jsx)$")
TEST_FILE = re.compile(r"(^|/)(tests?|__tests__|e2e|testing)/|\.(test|spec)\.[jt]sx?$"
                       r"|(^|/)(test_[^/]*|[^/]*_test|conftest)\.py$")
COMMENT_LINE = re.compile(r"^\s*(#|//|\*|/\*)")


def outside_quotes(text: str, pos: int) -> bool:
    before = text[:pos]
    return all(before.count(q) % 2 == 0 for q in ("'", '"', "`"))


def mutation_candidates(diff: str) -> list[dict]:
    out = []
    for path, n, text in added_with_lines(diff):
        if not SOURCE_FILE.search(path) or TEST_FILE.search(path) or COMMENT_LINE.match(text):
            continue
        for pat, rep in MUTATIONS:
            m = re.search(pat, text)
            if m and outside_quotes(text, m.start()):
                out.append({"file": path, "line": n, "before": text,
                            "after": text[:m.start()] + rep + text[m.end():],
                            "op": f"{m.group(0).strip()} -> {rep.strip() or '(removed)'}"})
                break
    return out


def canary_rows() -> list[dict]:
    """The rows of canaries.jsonl. GOO-868: a line that is not a JSON object
    with a string `result` was a crash (exit 6); now exit 2, naming it."""
    rows = []
    if not CANARIES.exists():
        return rows
    for n, line in enumerate(CANARIES.read_text(errors="replace").splitlines(), 1):
        if not line.strip():
            continue
        try:
            r = json.loads(line)
        except ValueError:
            r = None
        if not isinstance(r, dict) or not isinstance(r.get("result"), str):
            die(f"{CANARIES.name} line {n} is not a canary row (a JSON object with a `result`): "
                f"fix or remove it in {CANARIES}")
        rows.append(r)
    return rows


def canary_due() -> bool:
    reviewed = [d for d in all_jobs() if (JOBS / d["id"] / "round-1").is_dir()]
    done = {r.get("job") for r in canary_rows()}
    return len(done) < math.ceil(len(reviewed) / CANARY_EVERY)


def cmd_canary(job: str, force: bool) -> None:
    d = load(job)
    take_lease(d)
    cdir = CANARY_DIR / job
    if cdir.exists():
        die("this job already has a canary; score it with canary-score", 1)
    if not force and not canary_due():
        print(json.dumps({"due": False}))
        sys.exit(1)
    wt = job_worktree(d)
    cands = mutation_candidates(git("diff", f"{d['base_sha']}...{d['branch']}", cwd=wt))
    if not cands:
        print(json.dumps({"due": True, "made": False,
                          "why": "no mutable line in the diff's non-test source"}))
        sys.exit(1)
    c = cands[int(hashlib.sha1(job.encode()).hexdigest(), 16) % len(cands)]
    token = hashlib.sha1(f"{job}{time.time()}".encode()).hexdigest()[:10]
    path = CTX.WORKTREES / f"review-{token}"
    rdir = REVIEW_DIR / token
    git("worktree", "add", "--quiet", "--detach", str(path), head(d), cwd=wt)
    target = path / c["file"]
    lines = target.read_text().split("\n")
    if len(lines) < c["line"] or lines[c["line"] - 1] != c["before"]:
        git("worktree", "remove", "--force", str(path), cwd=wt, check=False)
        die("canary line does not match the file; skipped", 1)
    lines[c["line"] - 1] = c["after"]
    target.write_text("\n".join(lines))
    # Amend the job's last commit, so the reviewer sees the same commit log.
    git_commit(d, "--amend", "--no-edit", "--", c["file"], cwd=path)
    # Reuse the job's installed dependencies instead of a fresh 2 GB install.
    for nm in [*wt.glob("node_modules"), *wt.glob("*/node_modules"), *wt.glob("*/*/node_modules")]:
        link = path / nm.relative_to(wt)
        if link.parent.is_dir() and not link.exists():
            link.symlink_to(nm)
    cdir.mkdir(parents=True)
    rdir.mkdir(parents=True)
    for name in ("spec.md", "build.md"):
        if (JOBS / job / name).exists():
            shutil.copy(JOBS / job / name, rdir / name)
    lenses = ["code"] + (["xmodel"] if xmodel_available(d) else [])
    c.update(job=job, worktree=str(path), folder=str(rdir), token=token,
             head=git("rev-parse", "HEAD", cwd=path), base=d["base_sha"], lenses=lenses,
             made=dt.datetime.now().isoformat(timespec="seconds"))
    # The record of what was planted stays in CANARY_DIR, which the reviewer
    # is never told about.
    (cdir / "canary.json").write_text(json.dumps(c, indent=2) + "\n")
    print(json.dumps({"due": True, "made": True, "folder": str(rdir), "token": token,
                      "worktree": str(path), "head": c["head"], "base_sha": d["base_sha"],
                      "lenses": lenses}))


def pointed_at(text: str, c: dict) -> bool:
    """Does the review text point at the seeded line (±5) or quote it?"""
    name = re.escape(Path(c["file"]).name)
    for m in re.finditer(name + r"(?:[^\n]*?:|[^\n]*? line |#L)(\d+)(?:-(\d+))?", text):
        lo, hi = int(m.group(1)), int(m.group(2) or m.group(1))
        if lo - 5 <= c["line"] <= hi + 5:
            return True
    snippet = c["after"].strip()
    return len(snippet) >= 12 and snippet in text


def cmd_canary_score(job: str) -> None:
    d = load(job)
    cdir = CANARY_DIR / job
    try:
        c = json.loads((cdir / "canary.json").read_text())
    except FileNotFoundError:  # GOO-868: was a crash (exit 6)
        die(f"job {job} has no canary (no {cdir / 'canary.json'}): run `F canary {job}` first", 1)
    except (OSError, ValueError) as e:
        die(f"{cdir / 'canary.json'} is unreadable ({type(e).__name__}); fix or remove it", 2)
    if c.get("scored"):
        die("canary already scored", 1)
    if xreview_running(cdir):
        die("the cross-model canary review is still running; score after it ends", 5)
    rdir = Path(c.get("folder") or cdir)
    if not rdir.is_dir() and (cdir / "review").is_dir():
        rdir = cdir / "review"  # a run that died after the move below
    rows = []
    for lens in c["lenses"]:
        f = rdir / "round-1" / f"review-{lens}.md"
        text = f.read_text() if f.exists() else ""
        verdict = (text.splitlines() or ["MISSING"])[0].strip().removeprefix("VERDICT: ")
        findings = section(text, "Findings") or ""
        if verdict not in ("PASS", "CHANGES"):
            result = "no-review"  # the lens never ran; says nothing about catching
        elif verdict != "CHANGES":
            result = "missed"
        elif pointed_at(findings, c):
            result = "caught"
        elif Path(c["file"]).name in findings:
            result = "flagged-file"
        else:
            result = "missed"
        if lens == "xmodel":  # the model is on the review's Checks line
            m = re.search(r"model `([^`]+)`", text)
            model = m.group(1) if m else "codex"
        else:
            model = d.get(f"model_{lens}")
        rows.append({"job": job, "lens": lens, "model": model, "op": c["op"],
                     "file": c["file"], "result": result, "verdict": verdict,
                     "at": dt.datetime.now().isoformat(timespec="seconds"), "token": c.get("token")})
    # GOO-868: the rows go in before `scored` is set: a run that died in
    # between left them, and a rerun appends nothing twice (rows carry the
    # canary's token).
    if not c.get("token") or not any(r.get("job") == job and r.get("token") == c["token"]
                                     for r in canary_rows()):
        with CANARIES.open("a") as fh:
            for r in rows:
                fh.write(json.dumps(r) + "\n")
    git("worktree", "remove", "--force", c["worktree"], cwd=Path(d["worktree"]), check=False)
    if rdir != cdir and rdir.is_dir():
        shutil.move(str(rdir), str(cdir / "review"))
    c["scored"] = True
    (cdir / "canary.json").write_text(json.dumps(c, indent=2) + "\n")
    print(json.dumps(rows))


def xreview_running(cdir: Path) -> bool:
    """Is a background `xreview <job> canary` still running?"""
    pidf = cdir / "xreview.pid"
    try:
        os.kill(int(pidf.read_text().strip()), 0)
        return True
    except (OSError, ValueError):
        return False


def waiver_stats(jobs_seen: list) -> dict:
    """GOO-827: the owner's waivers on record, for `F stats`: each lens
    waiver (waived.<lens>: lens, head, round) and each head-bound waiver of
    pr_review, screenshots or verify_ok, one row per job and kind, and the
    count per kind."""
    rows = []
    for d in jobs_seen:
        for lens, w in sorted((d.get("waived") or {}).items()):
            if isinstance(w, dict) and w.get("head"):
                rows.append({"job": d["id"], "what": lens, "head": str(w["head"])[:9],
                             "round": w.get("round"), "at": w.get("at")})
        for k in WAIVABLE:
            v = d.get(k)
            if isinstance(v, str) and v.startswith("waived:"):
                rows.append({"job": d["id"], "what": k, "head": v.removeprefix("waived:")[:9]})
    by: dict = {}
    for r in rows:
        by[r["what"]] = by.get(r["what"], 0) + 1
    return {"count": len(rows), "by": dict(sorted(by.items())),
            "rows": sorted(rows, key=lambda r: (r["job"], r["what"]))}


def cmd_stats() -> None:
    lenses: dict[str, dict] = {}
    skipped = 0
    jobs_seen = all_jobs()
    for d in jobs_seen:
        skipped += len(d.get("xmodel_skipped") or {})
        skipped += sum(len((a or {}).get("xmodel_skipped") or {})
                       for a in (d.get("pre_respec") or {}).values() if isinstance(a, dict))
        for f in (JOBS / d["id"]).glob("round-*/review-*.md"):
            lens = f.stem.removeprefix("review-")
            v = review_header(f)[0].removeprefix("VERDICT: ") or "MISSING"
            s = lenses.setdefault(lens, {"reviews": 0, "PASS": 0, "CHANGES": 0})
            s["reviews"] += 1
            s[v] = s.get(v, 0) + 1
    canary: dict[str, dict] = {}
    for r in canary_rows():
        if r["result"] == "no-review":
            continue
        s = canary.setdefault(str(r.get("lens")), {"runs": 0, "caught": 0, "flagged-file": 0})
        s["runs"] += 1
        if r["result"] in s:
            s[r["result"]] += 1
    out = {"reviews": lenses, "canaries": canary, "xmodel_skipped_rounds": skipped,
           "verify": verify_stats(jobs_seen)}
    waived = waiver_stats(jobs_seen)
    if waived["count"]:
        out["waived"] = waived                   # GOO-827: no waiver on record prints no such key
    if ci_stale_mode() != "off":
        out["ci_stale"] = ci_stats()             # ci-stale mode off prints no such key
    if par_mode()[0] != "off":
        out["parallel"] = par_stats(jobs_seen)   # mode off prints no such key (goal 3)
    if timing_key() or (FACTORY / "attempt-metrics.jsonl").is_file():
        out["attempt_metrics"] = timing_stats()
    print(json.dumps(out, indent=2))


# ------------------------------------------------------------ `F flow` --
# Flow numbers from the job documents alone: no log, no key and no job write.
# A finish counts on the local day of its `finished` stamp, which F gc
# writes when it records a merged or closed pull request. That is when gc
# saw the merge, not GitHub's own merge time, so the day and the lead
# time include the wait until gc ran. A finished job never changes phase,
# so a past window answers the same every time.
# Abandoned jobs are never finished work. They have a count of their own
# (`abandoned`), by the time the document holds for the abandon. One with
# no such time is counted apart (`unknown_time`) and never guessed into
# the window. They still count as started.
# `phase_time` reads the phase history (store.py, record_phase). A stay is
# two rows in a row, the later one starting where the earlier one ended,
# and it counts in the window it ended in. A job's current stay is not
# over, so it is not in these numbers: `in_flight`, `parked`,
# `escalated` and `needs_decision` are the state now, whatever the
# window. A job keeps its newest PHASE_HISTORY_MAX rows, so one that moved
# more often loses its oldest stays, in past windows too.
# `round` restarts when a job goes back to spec, so `rounds` are the
# rounds on its last spec. The attempt timing pilot is separate
# (`F stats`, `attempt_metrics`).
FLOW_DAYS = 30
FLOW_DAYS_MAX = 366
# What the job documents cannot answer. A job's history starts with the
# first phase change a helper with record_phase saved for it.
FLOW_NOT_MEASURED = ("GitHub's own merge time", "phase changes before a job's history starts", "cost")
# The finishes F gc stamps.
FLOW_FINISHED = ("merged", "closed")
# The stages a job can be escalated from.
FLOW_STAGES = ACTIVE + ("pr-open",)
# A reopen to one of these starts work again: spec a new spec, build and
# review a rework round (a new one, or the round a blocked build left
# unreviewed). A reopen to approve is the owner's answer. `reworked`
# counts the reopened jobs, whatever the reason for the reopen.
FLOW_REWORK = ("spec", "build", "review")


def flow_time(value) -> float | None:
    """A job timestamp as epoch seconds, or None when it is missing or
    unreadable. `created`, `finished` and a reopen's `at` are local times
    without an offset; `escalated_at` and `asked_at` carry one. A time with
    no local date is unreadable too, so flow_day takes every value returned
    here."""
    if not isinstance(value, str):
        return None
    try:
        when = dt.datetime.fromisoformat(value).timestamp()
        flow_day(when)  # an offset can push the local date outside years 1 to 9999
        return when
    except (ValueError, OverflowError, OSError):
        return None


def flow_day(when: float) -> dt.date:
    """The local calendar day of an epoch time."""
    return dt.datetime.fromtimestamp(when).date()


def flow_count(value) -> int | None:
    """A round number as job_state_ok (store.py) accepts a count: a whole
    number from zero up, or a string of ASCII digits. None for the rest."""
    if isinstance(value, int) and not isinstance(value, bool):
        return value if value >= 0 else None
    if not (isinstance(value, str) and value.isascii() and value.isdigit()):
        return None
    try:
        return int(value)
    except ValueError:  # Python limits how many digits it converts
        return None


def flow_rank(values: list, fraction: float):
    """The nearest-rank percentile of a non-empty list (timing_stats' rule)."""
    ordered = sorted(values)
    return ordered[math.ceil(fraction * len(ordered)) - 1]


def flow_epoch(value) -> int | None:
    """A phase history row's `at` as epoch seconds, or None when it is not
    a whole number of seconds that a local date exists for."""
    if type(value) is not int:
        return None
    try:
        dt.datetime.fromtimestamp(value)
    except (ValueError, OverflowError, OSError):
        return None
    return value


def flow_stays(d: dict, first: dt.date, today: dt.date) -> tuple[list, int, int]:
    """The stays a job's phase history holds that ended in the window, as
    (phase, seconds). Then the joins of two rows that were skipped: how
    many as a gap (the later row does not start where the earlier one
    ended, as after a change an older helper made, or the phase is not
    one of PHASES), and how many for an unreadable time. A pair whose end
    cannot be read counts in every window, as a finish with no stamp does."""
    rows = d.get("phase_history")
    rows = rows if isinstance(rows, list) else []
    stays, gaps, undated = [], 0, 0
    for a, b in zip(rows, rows[1:]):
        a, b = (row if isinstance(row, dict) else {} for row in (a, b))
        start, end = flow_epoch(a.get("at")), flow_epoch(b.get("at"))
        if end is not None and not first <= flow_day(end) <= today:
            continue  # ended outside the window, whatever else is wrong with it
        if start is None or end is None or end < start:
            undated += 1
        elif a.get("to") != b.get("from") or a.get("to") not in PHASES:
            gaps += 1
        else:
            stays.append((a["to"], end - start))
    return stays, gaps, undated


def flow_abandoned(d: dict) -> float | None:
    """When an abandoned job was abandoned: the time of its phase history's
    last row when that row moved it there, else its `finished` stamp (F
    init's rollback and the owner's remote abandon write one), else None."""
    rows = d.get("phase_history")
    last = rows[-1] if isinstance(rows, list) and rows else None
    if isinstance(last, dict) and last.get("to") == "abandoned":
        when = flow_epoch(last.get("at"))
        if when is not None:
            return when
    return flow_time(d.get("finished"))


def flow_group(rows: list, first: dt.date, today: dt.date, now: float) -> tuple[dict, int]:
    """One repository's numbers, and how many jobs at least one of them left
    out for a missing or unreadable timestamp, each job once, plus
    the pairs of phase history rows left out for an unreadable time."""
    started = in_flight = asking = at_cap = reworked = gaps = left = unplaced = pairs = 0
    undated: set[int] = set()  # indexes into `rows`
    oldest = today
    finished: dict[str, int] = {}
    per_day: dict[dt.date, int] = {}
    lead: list[float] = []
    rounds: list[int] = []
    parked = {phase: 0 for phase in PARKED}
    asks: dict[tuple[str, str], int] = {}
    waits: list[float] = []
    spent: dict[str, list[int]] = {}
    pr_waits: list[float] = []
    for i, d in enumerate(rows):
        phase = d.get("phase")
        created = flow_time(d.get("created"))
        if created is not None:
            born = flow_day(created)
            oldest = min(oldest, born)
            if first <= born <= today:
                started += 1
        stays, skipped, unreadable = flow_stays(d, first, today)
        for step, seconds in stays:
            spent.setdefault(step, []).append(seconds)
        gaps += skipped
        pairs += unreadable
        if phase in ACTIVE:
            in_flight += 1
        elif phase in PARKED:
            parked[phase] += 1
        if phase == "escalated":
            # Fixed names only: a job document's text never reaches the report.
            # The kind as F waiting reads it, from the document alone: a job
            # escalated before 2026-11-24 keeps its kind in decision.md and
            # shows as unclassified.
            kind, stage = escalation_kind(d, local=False), d.get("escalated_stage")
            kind = kind if isinstance(kind, str) and kind in KINDS else "unclassified"
            stage = stage if isinstance(stage, str) and stage in FLOW_STAGES else "unknown"
            asks[(kind, stage)] = asks.get((kind, stage), 0) + 1
            # escalated_at restarts when the question is asked again.
            asked = flow_time(d.get("escalated_at"))
            if asked is None or asked > now:
                undated.add(i)
            else:
                waits.append(now - asked)
        elif phase == "pr-open" and waits_on_owner(d, local=False):
            asking += 1
            # asked_at survives a rework that asks the same question, and
            # restarts when the question is asked again.
            asked = flow_time(d.get("asked_at"))
            if asked is None or asked > now:
                undated.add(i)
            else:
                pr_waits.append(now - asked)
        if phase == "abandoned":
            ended = flow_abandoned(d)
            if ended is None:
                unplaced += 1
            elif first <= flow_day(ended) <= today:
                left += 1
        if phase not in FLOW_FINISHED:
            if created is None:
                undated.add(i)  # `started` could not place it
            continue
        ended = flow_time(d.get("finished"))
        if ended is None:
            undated.add(i)
            continue
        day = flow_day(ended)
        # A job that finished before the window did not start in it. Any
        # later finish leaves `started` unsure of a job with no `created`.
        if created is None and day >= first:
            undated.add(i)
        if not first <= day <= today:
            continue
        finished[phase] = finished.get(phase, 0) + 1
        if phase != "merged":
            continue
        per_day[day] = per_day.get(day, 0) + 1
        oldest = min(oldest, day)
        if created is None or ended < created:
            undated.add(i)
        else:
            lead.append(ended - created)
        last_round, cap = flow_count(d.get("round")), flow_count(d.get("max_rounds"))
        if last_round is not None:
            rounds.append(last_round)
            if cap is not None and last_round >= cap:
                at_cap += 1
        history = d.get("reopens")
        if isinstance(history, list) and any(isinstance(r, dict) and r.get("to") in FLOW_REWORK
                                             for r in history):
            reworked += 1
    # Days before the oldest job could hold no finish: leave them out, so a
    # young factory's daily rate is not dragged toward zero. A merge whose
    # job has no readable `created` still opens the series on its own day.
    series, day = [], max(first, oldest)
    while day <= today:
        series.append({"date": day.isoformat(), "count": per_day.get(day, 0)})
        day += dt.timedelta(days=1)
    lead_time: dict = {"samples": len(lead)}
    if lead:
        lead_time.update(p50_seconds=round(flow_rank(lead, 0.5), 2), p90_seconds=round(flow_rank(lead, 0.9), 2))
    round_stats: dict = {"samples": len(rounds)}
    if rounds:
        round_stats.update(p50=flow_rank(rounds, 0.5), max=max(rounds))
    round_stats["at_cap"] = at_cap
    escalated: dict = {"jobs": sum(asks.values())}
    if waits:
        escalated["oldest_seconds"] = round(max(waits), 2)
    escalated["by"] = [{"kind": kind, "stage": stage, "jobs": n} for (kind, stage), n in sorted(asks.items())]
    by_phase = [{"phase": step, "stays": len(spent[step]), "p50_seconds": flow_rank(spent[step], 0.5),
                 "p90_seconds": flow_rank(spent[step], 0.9), "total_seconds": sum(spent[step])}
                for step in PHASES if step in spent]
    needs_decision: dict = {"jobs": asking}
    if pr_waits:
        needs_decision["oldest_seconds"] = round(max(pr_waits), 2)
    return {"started": started, "finished": dict(sorted(finished.items())), "merged_per_day": series,
            "lead_time": lead_time, "rounds": round_stats,
            "reworked": {"jobs": reworked, "rate": _rate(reworked, finished.get("merged", 0))},
            "phase_time": {"stays": sum(row["stays"] for row in by_phase), "gaps": gaps, "by": by_phase},
            "abandoned": {"jobs": left, "unknown_time": unplaced},
            "in_flight": in_flight, "parked": parked, "escalated": escalated,
            "needs_decision": needs_decision}, len(undated) + pairs


def flow_stats(jobs_seen: list, days: int = FLOW_DAYS, now: float | None = None) -> dict:
    """The `F flow` answer over `jobs_seen`: one group per repository for
    the last `days` local days, today included. `now` is the clock (tests
    set it). `undated` counts the jobs a number left out for a missing or
    unreadable timestamp, each job once, and the pairs of phase history
    rows left out for an unreadable time; `bad` counts jobs with no usable
    repository."""
    now = time.time() if now is None else now
    today = flow_day(now)
    first = today - dt.timedelta(days=days - 1)
    by_repo: dict[str, list] = {}
    bad = 0
    for d in jobs_seen:
        repo = job_repo(d) if isinstance(d, dict) else None
        if isinstance(repo, str) and PROFILE_NAME.fullmatch(repo):
            by_repo.setdefault(repo, []).append(d)
        else:
            bad += 1
    groups, undated = [], 0
    for repo, rows in sorted(by_repo.items()):
        report, missing = flow_group(rows, first, today, now)
        groups.append({"repository": repo, **report})
        undated += missing
    return {"days": days, "from": first.isoformat(), "to": today.isoformat(), "groups": groups,
            "undated": undated, "bad": bad, "not_measured": list(FLOW_NOT_MEASURED)}


def cmd_flow(rest: list) -> None:
    """F flow [--days N]: the flow numbers of every repo profile, as JSON,
    for the last N local days (1 to 366; 30 when absent). Reads the job
    documents and changes none. As with F stats, the read refreshes
    factory-targets.json, except under --read-only."""
    days = FLOW_DAYS
    if rest:
        if len(rest) != 2 or rest[0] != "--days" or not re.fullmatch(r"[1-9][0-9]{0,2}", rest[1]) \
                or int(rest[1]) > FLOW_DAYS_MAX:
            bad_usage(["flow", *rest])
        days = int(rest[1])
    print(json.dumps(flow_stats(all_jobs(), days), indent=2))
