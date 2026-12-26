"""Jobs from `jobs/*/job.json`, read the way the helper's cached_jobs and
merge read them: the `cache` object is the last shared state this Mac read
from Linear, the top-level fields are this Mac's own."""

from __future__ import annotations

import datetime as dt
import math
import os
import re
import stat
import time
from pathlib import Path
from typing import Any

from .. import config, paths
from . import as_dict, as_list, is_round, loads, natural, profiles, reviews, sessions

# The job.json fields the job page's "job.json fields" fold shows: an
# allowlist (GOO-828), so a field the helper adds later stays off the page
# until it is listed here or in SUMMARY_NEVER. The source is the helper's
# own field lists (helper/jobs.py HELPER_KEYS, OWNER_KEYS, WAIVABLE,
# SESSION_KEYS, RESPEC_ARCHIVED, MODEL_KEY; store.py LOCAL_FIELDS), the
# new-job document (_init_job) and the fields the helper writes into a job
# document under a constant name; test_job_detail checks every one of them
# is in one of the lists here.
SUMMARY_LOCAL = ("id", "worktree", "folder", "port")
SUMMARY_CACHE = (
    # The new-job document, and what the helper records as the job goes.
    "id",
    "request",
    "linear",
    "repo",
    "branch",
    "base",
    "base_sha",
    "created",
    "registered_at",
    "finished",
    "pr",
    "pr_title",
    "adopts",
    "lease",
    "sessions",
    "ci_refresh",
    # SESSION_KEYS: what a session sets.
    "phase",
    "round",
    "screenshots",
    "hold",
    "verify_shots",
    "rebuild",
    # WAIVABLE: the owner's waivers.
    "pr_review",
    "verify_ok",
    # OWNER_KEYS: what only the owner sets.
    "kind",
    "escalated_stage",
    "escalated_at",
    "asked_at",
    "max_rounds",
    "pushed_head",
    "reopens",
    "verify_reproducible",
    "verify_review",
    "verify_none_ok",
    "overlap_ok",
    # HELPER_KEYS: what only the helper sets (less SUMMARY_NEVER).
    "rev",
    "schema",
    "updated_by",
    "updated_at",
    "verdicts",
    "lease_generation",
    "draft_intent",
    "checkpoint",
    "commit_gate",
    "decision",
    "home",
    "pr_review_changes",
    "reworked_heads",
    "hold_by",
    "builder_runtime",
    "verify_pin",
    "verify_runs",
    "verify_shadow",
    "pre_respec",
    "files",
    "waits_on",
    "waiting_since",
    "overlaps",
    "provisional",
    "cap_extended",
    "cap_auto_repair",
    "xmodel_dissent",
    "answer_round",
    "review_rework",
    # The hash of the question F escalate or F push asked, and a [needs
    # decision] PR's rework that went back before the owner answered.
    "asked_q",
    "asked_local",
    "reply_cutoff",
    "open_question",
    # helper/store.py record_phase: each change of phase, with its time.
    "phase_history",
    # RESPEC_ARCHIVED, beyond the above.
    "lenses_round",
    "xmodel_skipped",
    # Written outside those lists. helper/jobs.py abandon_init, when an init
    # rolls back its own document: who abandoned it and, when another job
    # won the issue, that job.
    "abandoned_by",
    "abandoned_for",
    # helper/jobs.py cmd_set, when the owner abandons a job whose home Mac is
    # off (GOO-803): abandoned_by "owner", the Mac it was abandoned on and
    # the job's home then.
    "abandoned_on",
    "abandoned_home",
    # helper/publish.py project_local, on the job's home Mac: the stored
    # writer-check decision, so a later mode change does not move it
    # (GOO-880, GOO-906). writers_pin "on" (a date from an older helper also
    # reads as on), or writers_off true; the owner changes either with
    # `F set <id> writers_pin=on|off` (helper/jobs.py cmd_set).
    "writers_pin",
    "writers_off",
    # helper/jobs.py, GOO-827: the owner's head-bound lens waivers
    # (`F set <id> waive:<lens>=<head>`, by lens: head and round), and the
    # record of an `F resolve` run (head, escalation, note hash, waived items,
    # steps), which lets a stopped run resume.
    "waived",
    "resolve",
)
# The field family the helper names by a pattern, its MODEL_KEY
# (`model_<lens>`): the same pattern.
SUMMARY_CACHE_FAMILY = re.compile(r"model_[a-z]+")
# Fields the helper defines that are never shown.
SUMMARY_NEVER = (
    "init_id",  # internal token linking a job to its issue reservation
    "write_token",  # a credential-like token: who may write the document
    "commit_email",  # the identity F preflight holds the job's commits to
    "docs",  # the Linear document links of the owner's workspace
    "answered",  # private reply receipt, never a current decision by itself
    "answer_cleanup",  # local label retry marker
    "retry_push",  # internal checkpoint, not a push authorization or a pending action
)
# Within `lease` and each `sessions` row: never the session that holds the
# lease; a row's session id is shown shortened (sessions.short).
LEASE_FIELDS = ("host", "since", "beat", "expires", "handoff")
SESSION_FIELDS = ("host", "since", "rc")
FINISHED_PHASES = ("merged", "closed", "abandoned")
STANDARD_KEYS = ("spec", "build", "decision", "pr-body", "related-tests")
# Cache fields the Jobs view prints as text. One that is an object or an
# array would make the page throw, so that job shows as unreadable instead.
SHOWN_FIELDS = (
    "phase",
    "round",
    "max_rounds",
    "pr",
    "home",
    "kind",
    "hold",
    "linear",
    "repo",
)
_ROUND_DIR = re.compile(r"^round-([1-9][0-9]{0,2})$")


def _load(root: Path, job: str) -> tuple[dict[str, Any] | None, bool]:
    """(job.json as a dict, readable). A missing file reads as {}."""
    read = paths.safe_read(root, paths.jobs_dir(root) / job / "job.json")
    if read is None:
        return {}, True
    try:
        doc = loads(read.text)
    except ValueError:
        return None, False
    if not isinstance(doc, dict):
        return None, False
    return doc, True


def _epoch(value: Any) -> float | None:
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        try:
            t = float(value)
        except OverflowError:
            return None
        return t if math.isfinite(t) else None
    if isinstance(value, str) and value:
        try:
            return dt.datetime.fromisoformat(value).timestamp()
        except ValueError:
            return None
    return None


def _age(now: float, value: Any) -> int | None:
    t = _epoch(value)
    return None if t is None else max(0, int(now - t))


def _title(cache: dict[str, Any]) -> str:
    if cache.get("pr_title"):
        return str(cache["pr_title"])
    return str(cache.get("request") or "")[: config.TITLE_CHARS]


def _row(job: str, doc: dict[str, Any] | None, readable: bool, now: float) -> dict:
    if not readable or doc is None:
        return {"id": job, "group": "unreadable"}
    cache = doc.get("cache")
    if not isinstance(cache, dict) or not cache:
        return {"id": job, "group": "no-cache"}
    lease = as_dict(cache.get("lease"))
    shown = [cache.get(k) for k in SHOWN_FIELDS] + [lease.get("host")]
    if any(isinstance(v, (dict, list)) for v in shown):
        return {"id": job, "group": "unreadable"}
    finished = cache.get("phase") in FINISHED_PHASES and cache.get("finished")
    return {
        "id": job,
        "repo": profiles.repo_of(cache.get("repo")),
        "phase": cache.get("phase"),
        "round": cache.get("round"),
        "max_rounds": cache.get("max_rounds"),
        "pr": cache.get("pr"),
        "home": cache.get("home"),
        "lease": (
            {"host": lease.get("host"), "beat": lease.get("beat")}
            if lease.get("host")
            else None
        ),
        "group": "cached",
        "title": _title(cache),
        "kind": cache.get("kind"),
        "hold": cache.get("hold"),
        "linear": cache.get("linear"),
        "age_s": _age(now, cache.get("finished") if finished else cache.get("created")),
        "cache_age_s": _age(now, doc.get("cache_at")),
        "lease_beat_age_s": _age(now, lease.get("beat")) if lease.get("host") else None,
        "verify_runs": _verify_entries(cache.get("verify_runs")),
        "verify_shadow": _verify_entries(cache.get("verify_shadow")),
        "verify_pre_respec": _pre_respec(cache.get("pre_respec")),
        "waits_on": _waits_on(cache.get("waits_on")),
    }


def _waits_on(value: Any) -> list[dict[str, str]]:
    """The jobs a parked job waits on (parallel mode on): job id and kind,
    strings only; anything else is dropped."""
    out = []
    for w in value if isinstance(value, list) else []:
        if isinstance(w, dict) and isinstance(w.get("job"), str):
            kind = w.get("kind")
            out.append({"job": w["job"], "kind": kind if isinstance(kind, str) else ""})
    return out


def _pre_respec(value: Any) -> dict[str, dict[str, Any]]:
    """The verify entries a re-spec archived: pre_respec.<k> holds the old
    spec's verify_runs and verify_shadow rounds (the helper's
    archive_round_state). Keyed by <k>; an archive without verify rounds is
    left out."""
    out = {}
    for k, arch in as_dict(value).items():
        if not isinstance(arch, dict):
            continue
        runs = _verify_entries(arch.get("verify_runs"))
        shadow = _verify_entries(arch.get("verify_shadow"))
        if runs or shadow:
            out[str(k)] = {"verify_runs": runs, "verify_shadow": shadow}
    return out


def verify_entry(e: dict[str, Any]) -> dict[str, Any]:
    """One verify round entry as the pages show it: verdict, why and mode
    when they are strings (GOO-828: an object there broke the job page),
    flags as strings. An entry with no verdict is no run: the helper's skip
    record (`skipped`) or disputed plan (`plan_disputed`), kept when set."""
    verdict = _text(e.get("verdict")) or None
    out: dict[str, Any] = {
        "verdict": verdict,
        "why": _text(e.get("why")),
        "mode": _text(e.get("mode")),
        "flags": [str(f) for f in as_list(e.get("flags"))],
    }
    if verdict is None:
        for k in ("skipped", "plan_disputed"):
            if _text(e.get(k)):
                out[k] = e[k]
    return out


def _text(value: Any) -> str | None:
    return value if isinstance(value, str) else None


def _verify_entries(value: Any) -> dict[str, dict[str, Any]]:
    """Round entries of verify_runs or verify_shadow (verify_entry). Other
    keys (a plan, say) are skipped, as the helper skips them."""
    if not isinstance(value, dict):
        return {}
    return {str(rnd): verify_entry(e) for rnd, e in value.items() if isinstance(e, dict) and is_round(rnd)}


def read_jobs(root: Path, now: float | None = None) -> list[dict[str, Any]]:
    """One row per listed job folder: cached, no-cache or unreadable."""
    now = time.time() if now is None else now
    rows = []
    for job in paths.listed_jobs(root):
        doc, readable = _load(root, job)
        try:
            rows.append(_row(job, doc, readable, now))
        except (ValueError, TypeError, OverflowError, AttributeError):
            # A job.json that parses but holds odd values is this job's
            # problem only: it shows as unreadable, the others still render.
            rows.append(_row(job, None, False, now))
    return rows


def _sanitize(
    doc: dict[str, Any], fields: tuple[str, ...], family: re.Pattern[str] | None = None
) -> dict[str, Any]:
    """The fields of `doc` that `fields` lists or `family` matches whole, in
    the document's order."""
    out = {k: v for k, v in doc.items() if k in fields or (family is not None and family.fullmatch(k))}
    if isinstance(out.get("lease"), dict):
        out["lease"] = {k: v for k, v in out["lease"].items() if k in LEASE_FIELDS}
    if isinstance(out.get("sessions"), list):
        out["sessions"] = [
            {**{k: v for k, v in r.items() if k in SESSION_FIELDS},
             **({"session": sessions.short(r["session"])} if isinstance(r.get("session"), str) else {})}
            for r in out["sessions"]
            if isinstance(r, dict)
        ]
    return out


def _regular(path: Path) -> bool:
    try:
        return stat.S_ISREG(os.lstat(path).st_mode)
    except OSError:
        return False


def _artifacts(folder: Path) -> list[dict[str, Any]]:
    """The artifact keys of a job folder: the standard ones always (present
    or not), the others when a regular file has their name."""
    present = set()
    try:
        names = os.listdir(folder)
    except OSError:
        names = []
    for name in names:
        if name.endswith(".md") and paths.key_parts(name[:-3]):
            if _regular(folder / name):
                present.add(name[:-3])
        if _ROUND_DIR.match(name) and stat.S_ISDIR(_lmode(folder / name)):
            try:
                subs = os.listdir(folder / name)
            except OSError:
                continue
            for sub in subs:
                key = f"{name}/{sub[:-3]}"
                if sub.endswith(".md") and paths.key_parts(key):
                    if _regular(folder / name / sub):
                        present.add(key)
    keys = list(STANDARD_KEYS) + sorted(present - set(STANDARD_KEYS), key=natural)
    return [{"key": k, "present": k in present} for k in keys]


def _lmode(path: Path) -> int:
    try:
        return os.lstat(path).st_mode
    except OSError:
        return 0


def _rounds(
    root: Path, folder: Path, cache: dict[str, Any], artifacts: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    verdicts = as_dict(cache.get("verdicts"))
    runs = _verify_entries(cache.get("verify_runs"))
    shadow = _verify_entries(cache.get("verify_shadow"))
    files = {a["key"] for a in artifacts if a["present"]}
    numbers = {str(n) for n in verdicts if is_round(n)} | set(runs) | set(shadow)
    numbers |= {k.split("/")[0].removeprefix("round-") for k in files if "/" in k}
    out = []
    for n in sorted(numbers, key=int):
        state = as_dict(verdicts.get(n))
        lenses = set(state) | {
            k.split("/review-")[1] for k in files if k.startswith(f"round-{n}/review-")
        }
        rows = []
        for lens in sorted(lenses):
            entry = as_dict(state.get(lens))
            key = f"round-{n}/review-{lens}"
            fv = _file_verdict(root, folder, key) if key in files else None
            sv = entry.get("verdict")
            rows.append(
                {
                    "lens": lens,
                    "state": sv,
                    "file": fv,
                    "key": key if key in files else None,
                    "mismatch": sv is not None and fv is not None and sv != fv,
                }
            )
        out.append(
            {
                "round": n,
                "reviews": rows,
                "verify": _verify_round(root, folder, n, runs, shadow, files),
            }
        )
    return out


def _file_verdict(root: Path, folder: Path, key: str) -> str | None:
    parts = paths.key_parts(key)
    read = paths.safe_read(root, folder.joinpath(*parts)) if parts else None
    return reviews.file_verdict(read.text) if read else None


def _verify_round(
    root: Path,
    folder: Path,
    n: str,
    runs: dict[str, dict[str, Any]],
    shadow: dict[str, dict[str, Any]],
    files: set[str],
) -> dict[str, Any] | None:
    field, entry = (
        ("verify_runs", runs[n])
        if n in runs
        else ("verify_shadow", shadow[n]) if n in shadow else (None, None)
    )
    file_flags: list[str] = []
    header: dict[str, object] = {}
    key = None
    # GOO-828: an entry reads its own field's file (verify_runs the gate's
    # review-verify, verify_shadow shadow-verify), so a shadow result never
    # takes the gate file's flags. A file with no entry: the first present.
    cands = {
        "verify_runs": (f"round-{n}/review-verify",),
        "verify_shadow": (f"round-{n}/shadow-verify",),
    }.get(field or "", (f"round-{n}/review-verify", f"round-{n}/shadow-verify"))
    for cand in cands:
        if cand in files:
            key = cand
            parts = paths.key_parts(cand)
            read = paths.safe_read(root, folder.joinpath(*parts)) if parts else None
            if read:
                header = reviews.verify_header(read.text)
                flags = header["FLAG"]
                file_flags += flags if isinstance(flags, list) else []
            break
    if entry is None and key is None:
        return None
    entry = entry or {}
    # The recorded entry first; the file's header fills what it lacks.
    out = {
        "field": field,
        "verdict": entry.get("verdict") or header.get("VERDICT"),
        "why": entry.get("why") or header.get("WHY"),
        "mode": entry.get("mode") or header.get("MODE"),
        "key": key,
        "diff_finding": "diff-finding" in (entry.get("flags") or [])
        or "diff-finding" in file_flags,
    }
    if out["verdict"] is None:
        # GOO-828: no run, and why: a skip or a disputed plan.
        out.update({k: entry[k] for k in ("skipped", "plan_disputed") if k in entry})
    return out


def job_detail(root: Path, job: str, now: float | None = None) -> dict[str, Any]:
    """Everything the job page shows except the artifact texts."""
    now = time.time() if now is None else now
    doc, readable = _load(root, job)
    folder = paths.jobs_dir(root) / job
    artifacts = _artifacts(folder)
    cache = as_dict((doc or {}).get("cache"))
    local = {k: v for k, v in (doc or {}).items() if k not in ("cache", "cache_at")}
    row = _row(job, doc, readable, now)
    if row.get("group") == "cached":
        row["sessions"] = sessions.for_job(root, job, cache, now)
    return {
        "id": job,
        "row": row,
        "summary": {
            # A job.json from before the cache holds the whole job at the
            # top level: the same allowlist applies there.
            "local": _sanitize(local, SUMMARY_LOCAL + SUMMARY_CACHE, SUMMARY_CACHE_FAMILY),
            "cache": _sanitize(cache, SUMMARY_CACHE, SUMMARY_CACHE_FAMILY),
            "cache_at": (doc or {}).get("cache_at"),
        },
        "artifacts": artifacts,
        "rounds": _rounds(root, folder, cache, artifacts),
    }


def artifact(root: Path, job: str, key: str) -> dict[str, Any] | None:
    """The text of one artifact with every `## Re-run` body hidden, or None."""
    parts = paths.key_parts(key)
    if parts is None:
        return None
    read = paths.safe_read(root, (paths.jobs_dir(root) / job).joinpath(*parts))
    if read is None:
        return None
    text = reviews.hide_rerun(read.text)
    if read.truncated:
        text += paths.CUT_NOTICE
    return {"key": key, "text": text, "truncated": read.truncated}
