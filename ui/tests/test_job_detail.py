"""Acceptance criterion 11: job detail, artifacts, rendering and secrets."""

from __future__ import annotations

import ast
import json
from pathlib import Path

import pytest
from conftest import (
    ACTIVE,
    ALL_ROUTES,
    ARTIFACT_KEYS,
    DOCS_VALUE,
    ESCALATED,
    LEASE_SESSION,
    NO_CACHE,
    PKG_ROOT,
    PR_OPEN,
    RERUN_MARKER,
    STATE_FIELDS,
    WRITE_TOKEN,
    XSS_SPEC,
    Factory,
    Running,
    start,
)
from dom import render
from factory_ui.readers import jobs, reviews


def test_each_artifact_is_returned(running: Running) -> None:
    root = running.factory.root
    for job, keys in ARTIFACT_KEYS.items():
        detail = running.get(f"/api/jobs/{job}").json()
        present = {a["key"] for a in detail["artifacts"] if a["present"]}
        assert present == set(keys), job
        for key in keys:
            res = running.get(f"/api/jobs/{job}/artifact/{key}")
            assert res.status == 200, (job, key)
            data = res.json()
            assert data["key"] == key
            parts = key.split("/")
            disk = (root / "jobs" / job / "/".join(parts)).with_suffix(".md")
            on_disk = disk.read_text()
            if "## Re-run" not in on_disk and not data["truncated"]:
                assert data["text"] == on_disk
    missing = running.get(f"/api/jobs/{ACTIVE}").json()["artifacts"]
    assert {"key": "decision", "present": False} in missing


def test_spec_xss_is_inert_rendered_and_raw(running: Running, tmp_path: Path) -> None:
    text = running.get(f"/api/jobs/{ACTIVE}/artifact/spec").json()["text"]
    assert text == XSS_SPEC
    for view in ("markdown", "raw"):
        out = render(view, {"text": text}, tmp_path)
        assert "script" not in out["tags"] and "img" not in out["tags"]
        assert all(not h.lower().startswith("javascript:") for h in out["hrefs"])
        assert "<script>" not in out["html"] and "<img" not in out["html"]
        assert "&lt;script&gt;alert(1)&lt;/script&gt;" in out["html"]
        assert "onerror=alert(2)" in out["text"]
    md = render("markdown", {"text": text}, tmp_path)
    # Neither link is to GitHub or Linear: both show as text, URL and all.
    assert md["hrefs"] == []
    assert "javascript:alert(3)" in md["text"]
    assert "https://example.org/x" in md["text"]
    for tag in ("h1", "table", "pre", "code"):
        assert tag in md["tags"]


def test_verdict_table_marks_mismatch_and_diff_finding(running: Running) -> None:
    detail = running.get(f"/api/jobs/{ACTIVE}").json()
    (r1,) = detail["rounds"]
    lenses = {x["lens"]: x for x in r1["reviews"]}
    assert lenses["code"]["state"] == "PASS" and lenses["code"]["file"] == "PASS"
    assert lenses["code"]["mismatch"] is False
    assert lenses["security"]["state"] == "CHANGES"
    assert lenses["security"]["file"] == "PASS"
    assert lenses["security"]["mismatch"] is True
    assert lenses["xmodel"]["state"] is None
    v = r1["verify"]
    assert v["field"] == "verify_runs"
    assert (v["verdict"], v["why"], v["mode"]) == ("CHANGES", "flip", "gate")
    assert v["diff_finding"] is True
    other = running.get(f"/api/jobs/{PR_OPEN}").json()
    shadow = {r["round"]: r for r in other["rounds"]}["1"]["verify"]
    assert shadow["field"] == "verify_shadow"
    assert shadow["diff_finding"] is False


def test_diff_finding_from_file_flag_alone(running: Running) -> None:
    text = running.get(f"/api/jobs/{ACTIVE}/artifact/round-1/review-verify").json()
    assert reviews.verify_header(text["text"])["FLAG"] == ["diff-finding"]


def test_rendered_job_view_shows_marker_and_mismatch(
    running: Running, tmp_path: Path
) -> None:
    detail = running.get(f"/api/jobs/{ACTIVE}").json()
    out = render(
        "job", {"detail": detail, "texts": {}, "open": [], "raw": []}, tmp_path
    )
    # The label "diff-finding:" is always printed; check the value and badge.
    assert "diff-finding: yes" in out["text"]
    assert 'class="badge v-warn"' in out["html"]
    assert "mismatch" in out["text"]
    assert "not written yet" in out["text"]


def test_rerun_body_is_hidden_everywhere(running: Running) -> None:
    res = running.get(f"/api/jobs/{ACTIVE}/artifact/round-1/review-verify").json()
    assert reviews.HIDDEN_NOTICE in res["text"]
    assert "## Notes" in res["text"] and "After the hidden section." in res["text"]
    secrets = (RERUN_MARKER, WRITE_TOKEN, LEASE_SESSION, DOCS_VALUE)
    for path in ALL_ROUTES + ["/api/health?refresh=1", "/api/budget?refresh=1"]:
        body = running.get(path).body
        for s in secrets:
            assert s.encode() not in body, (path, s)


def test_hide_rerun_unit() -> None:
    text = "# T\n\n## Re-run\n\nA=1\nB=2\n\n### sub\nC=3\n## Next\nkeep\n"
    out = reviews.hide_rerun(text)
    assert "A=1" not in out and "C=3" not in out
    assert out.endswith("## Next\nkeep\n")
    assert reviews.hide_rerun("## Re-run\nX=1") == "## Re-run\n\n" + (
        reviews.HIDDEN_NOTICE + "\n"
    )
    assert reviews.hide_rerun("no section\n") == "no section\n"


def test_summary_omits_secret_fields(running: Running) -> None:
    detail = running.get(f"/api/jobs/{ACTIVE}").json()
    summary = detail["summary"]
    assert "write_token" not in summary["local"]
    assert "write_token" not in summary["cache"]
    assert "docs" not in summary["cache"]
    assert "session" not in summary["cache"]["lease"]
    assert summary["cache"]["lease"]["host"] == "mac-a"


def test_summary_shows_only_listed_fields(factory: Factory) -> None:
    """GOO-828: the job.json fields fold is an allowlist. A field the helper
    adds later, or one the UI does not list, never reaches the page."""
    path = factory.root / "jobs" / ACTIVE / "job.json"
    doc = json.loads(path.read_text())
    doc["answered"] = {"body": "private reply"}
    doc["cache"]["answered"] = {"scope": {"question": "old question"}, "body": "private reply"}
    doc["unlisted_local"] = "local-unlisted-5e1a"
    doc["cache"]["unlisted_shared"] = {"note": "shared-unlisted-9c4b"}
    doc["cache"]["lease"]["token"] = "lease-unlisted-3f7d"
    doc["cache"]["sessions"] = [
        {"session": "f" * 36, "host": "mac-a", "since": 1, "extra": "row-unlisted-8a2c"},
        "g" * 36,
    ]
    path.write_text(json.dumps(doc))
    for running in start(factory):
        res = running.get(f"/api/jobs/{ACTIVE}")
    assert b"private reply" not in res.body and b"old question" not in res.body
    for value in ("local-unlisted-5e1a", "shared-unlisted-9c4b", "lease-unlisted-3f7d", "row-unlisted-8a2c", "g" * 36):
        assert value.encode() not in res.body, value
    summary = res.json()["summary"]
    assert set(summary["local"]) <= set(jobs.SUMMARY_LOCAL + jobs.SUMMARY_CACHE)
    assert set(summary["cache"]) <= set(jobs.SUMMARY_CACHE)
    assert summary["local"] == {"id": ACTIVE, "worktree": "/srv/example/worktree", "port": 4100}
    assert summary["cache"]["phase"] == "review" and summary["cache"]["verify_runs"]["1"]["verdict"] == "CHANGES"
    assert summary["cache"]["lease"] == {k: doc["cache"]["lease"][k] for k in ("host", "since", "beat", "expires")}
    assert summary["cache"]["sessions"] == [{"host": "mac-a", "since": 1, "session": "ffffffff"}]


def test_summary_shows_the_job_state_the_owner_acts_on(running: Running, tmp_path: Path) -> None:
    """The allowlist keeps what the page showed before it: escalation,
    waivers, verify rules, answer round, rework, overlaps, model choices."""
    detail = running.get(f"/api/jobs/{ESCALATED}").json()
    assert {k: detail["summary"]["cache"].get(k) for k in STATE_FIELDS} == STATE_FIELDS
    html = render("job", {"detail": detail, "texts": {}, "open": [], "raw": []}, tmp_path)["html"]
    for k in STATE_FIELDS:
        assert f"<td>{k}</td>" in html, k
    assert "waived: owner, flaky reproduction" in html


def test_a_job_without_a_cache_shows_its_fields_by_the_same_allowlist(
    factory: Factory, tmp_path: Path
) -> None:
    """A job.json from before the cache holds the whole job at the top
    level. Those fields show under "This Mac's fields" by the cache's
    allowlist; SUMMARY_NEVER and unlisted fields never do."""
    path = factory.root / "jobs" / NO_CACHE / "job.json"
    doc = {
        "id": NO_CACHE,
        "port": 4103,
        "worktree": "/srv/x",
        "phase": "review",
        "verify_ok": "waived: owner, flaky reproduction",
        "writers_pin": "2026-01-01",
        "model_build": "builder-example",
        "lease": {"host": "mac-a", "session": LEASE_SESSION},
        "init_id": "reservation-token-891c",
        "write_token": WRITE_TOKEN,
        "docs": {"spec": DOCS_VALUE},
        "retry_push": {"head": "internal-retry-reference", "round": 2},
        "answer_cleanup": {"token": "internal-cleanup-marker"},
        "unlisted_top": "top-unlisted-6b0e",
    }
    path.write_text(json.dumps(doc))
    for running in start(factory):
        res = running.get(f"/api/jobs/{NO_CACHE}")
    for value in (doc["init_id"], WRITE_TOKEN, DOCS_VALUE, LEASE_SESSION, "internal-retry-reference",
                  "internal-cleanup-marker", "top-unlisted-6b0e"):
        assert value.encode() not in res.body, value
    detail = res.json()
    assert detail["summary"]["cache"] == {}
    hidden = ("init_id", "write_token", "docs", "retry_push", "answer_cleanup", "unlisted_top")
    shown = {k: v for k, v in doc.items() if k not in hidden}
    assert detail["summary"]["local"] == {**shown, "lease": {"host": "mac-a"}}
    html = render("job", {"detail": detail, "texts": {}, "open": [], "raw": []}, tmp_path)["html"]
    for k in shown:
        assert f"<td>{k}</td>" in html, k


HELPER = PKG_ROOT.parent / "payload" / "factory" / "bin" / "helper"
# The helper's lists of job.json fields, by module.
HELPER_LISTS = {
    "jobs.py": ("HELPER_KEYS", "OWNER_KEYS", "WAIVABLE", "SESSION_KEYS", "RESPEC_ARCHIVED"),
    "store.py": ("LOCAL_FIELDS",),
}


def _helper_fields() -> tuple[set[str], set[str], str]:
    """(every job.json field the helper defines, its LOCAL_FIELDS, the
    MODEL_KEY pattern), from its source: the lists in HELPER_LISTS and the
    new-job document _init_job builds."""
    fields: set[str] = set()
    local: set[str] = set()
    model = ""
    for name, lists in HELPER_LISTS.items():
        tree = ast.parse((HELPER / name).read_text())
        found = set()
        for node in tree.body:
            if isinstance(node, ast.Assign) and isinstance(node.targets[0], ast.Name):
                target = node.targets[0].id
                if target in lists and isinstance(node.value, ast.Tuple):
                    values = {e.value for e in node.value.elts if isinstance(e, ast.Constant)}
                    (local if target == "LOCAL_FIELDS" else fields).update(values)
                    found.add(target)
                if target == "MODEL_KEY" and isinstance(node.value, ast.Call):
                    model = node.value.args[0].value  # type: ignore[attr-defined]
            if isinstance(node, ast.FunctionDef) and node.name == "_init_job":
                for sub in ast.walk(node):
                    if isinstance(sub, ast.Assign) and isinstance(sub.value, ast.Dict):
                        if any(isinstance(t, ast.Name) and t.id == "data" for t in sub.targets):
                            fields.update(k.value for k in sub.value.keys if isinstance(k, ast.Constant))
                            found.add("_init_job data")
                    if isinstance(sub, ast.Assign) and isinstance(sub.targets[0], ast.Subscript):
                        t = sub.targets[0]
                        if isinstance(t.value, ast.Name) and t.value.id == "data" and isinstance(t.slice, ast.Constant):
                            fields.add(t.slice.value)
        want = set(lists) | ({"_init_job data"} if name == "jobs.py" else set())
        assert found == want, f"{name}: the helper no longer defines {sorted(want - found)}"
    return fields, local, model


# The helper's names for a job document, or for the changes it applies to
# one (cmd_set's `updates`, abandon_init's `ab`), in every helper module.
JOB_DOCS = ("d", "data", "dd", "doc", "ab", "updates")
# Keys written on those names that are no job.json field.
NOT_JOB_FIELDS = {
    "issues",  # lease.py: reservations on the shared store document
    "checkpoint_current",  # jobs.py: added to `F show`'s output after the save
    "store_running",  # lease.py: a flag on a row of the in-memory job list
    "findings",  # reviews.py: a cross-model review's data, also named `data`
}


def _helper_writes() -> dict[str, set[str]]:
    """Each key the helper writes into a job document under a constant name,
    with where: `d["k"] = ...` (or `data`, ...), `d.update(k=...)`,
    `d.setdefault("k", ...)` and `dict(data, k=...)`, in every module and in
    the core file `bin/factory`."""
    out: dict[str, set[str]] = {}

    def doc_name(node: ast.AST) -> bool:
        return isinstance(node, ast.Name) and node.id in JOB_DOCS

    for path in [*sorted(HELPER.glob("*.py")), HELPER.parent / "factory"]:
        for node in ast.walk(ast.parse(path.read_text())):
            keys: list[str] = []
            if isinstance(node, (ast.Assign, ast.AugAssign, ast.AnnAssign)):
                targets = node.targets if isinstance(node, ast.Assign) else [node.target]
                for t in targets:
                    for e in t.elts if isinstance(t, ast.Tuple) else [t]:
                        if isinstance(e, ast.Subscript) and doc_name(e.value) and isinstance(e.slice, ast.Constant):
                            keys.append(e.slice.value)
            elif isinstance(node, ast.Call):
                f = node.func
                if isinstance(f, ast.Attribute) and f.attr == "update" and doc_name(f.value):
                    keys += [k.arg for k in node.keywords if k.arg]
                elif isinstance(f, ast.Attribute) and f.attr == "setdefault" and doc_name(f.value):
                    keys += [a.value for a in node.args[:1] if isinstance(a, ast.Constant)]
                elif isinstance(f, ast.Name) and f.id == "dict" and node.args and doc_name(node.args[0]):
                    keys += [k.arg for k in node.keywords if k.arg]
            for k in keys:
                if isinstance(k, str):
                    out.setdefault(k, set()).add(f"{path.name}:{node.lineno}")
    return out


@pytest.mark.skipif(not (HELPER / "jobs.py").exists(), reason="the helper's source is not beside ui/")
def test_every_helper_field_is_shown_or_never_shown() -> None:
    """A job.json field the helper defines or writes is either on the page
    (SUMMARY_CACHE, SUMMARY_LOCAL, the model_ family) or in SUMMARY_NEVER:
    a new helper field is a deliberate choice here, not shown by default."""
    fields, local, model = _helper_fields()
    assert len(fields) > 50 and {"phase", "write_token", "verify_ok", "id"} <= fields
    writes = _helper_writes()
    # The collector still finds what it was written for, and each exception
    # is still written somewhere.
    assert {"abandoned_by", "abandoned_for", "abandoned_on", "abandoned_home", "writers_pin"} <= set(writes)
    assert NOT_JOB_FIELDS <= set(writes)
    fields |= set(writes) - NOT_JOB_FIELDS
    assert model == jobs.SUMMARY_CACHE_FAMILY.pattern
    unplaced = {
        f for f in fields - local
        if f not in jobs.SUMMARY_CACHE and f not in jobs.SUMMARY_NEVER and not jobs.SUMMARY_CACHE_FAMILY.fullmatch(f)
    }
    assert unplaced == set(), (
        "list each in readers/jobs.py SUMMARY_CACHE or SUMMARY_NEVER: "
        + "; ".join(f"{f} ({', '.join(sorted(writes.get(f, {'a helper list'})))})" for f in sorted(unplaced))
    )
    assert local <= set(jobs.SUMMARY_LOCAL) | set(jobs.SUMMARY_NEVER)
    assert not set(jobs.SUMMARY_CACHE) & set(jobs.SUMMARY_NEVER)


def test_file_only_verify_round_uses_the_file_header(
    factory: Factory, tmp_path: Path
) -> None:
    """A verify file with no recorded entry: verdict, why and mode come from
    the file's header lines."""
    folder = factory.root / "jobs" / ESCALATED
    (folder / "round-3").mkdir()
    (folder / "round-3" / "shadow-verify.md").write_text(
        "VERDICT: CHANGES\nHEAD: x\nBASE: y\nMODE: shadow\nWHY: flip\n\n## Notes\n"
    )
    for running in start(factory):
        detail = running.get(f"/api/jobs/{ESCALATED}").json()
    v = {r["round"]: r for r in detail["rounds"]}["3"]["verify"]
    assert v["field"] is None
    assert (v["verdict"], v["why"], v["mode"]) == ("CHANGES", "flip", "shadow")
    assert v["key"] == "round-3/shadow-verify"
    assert v["diff_finding"] is False


def test_late_artifact_response_does_not_replace_another_view(
    running: Running, tmp_path: Path
) -> None:
    detail = running.get(f"/api/jobs/{ACTIVE}").json()
    out = render("stale-draw", {"detail": detail}, tmp_path)
    assert out == {"elsewhere": 0, "onPage": 1}


OTHER_LINE_BREAKS = ["\v", "\f", "\x1c", "\x1d", "\x1e", "\x85", "\u2028", "\u2029"]


@pytest.mark.parametrize("brk", OTHER_LINE_BREAKS, ids=lambda c: f"U+{ord(c):04X}")
def test_hide_rerun_hides_heading_text_after_another_line_break(brk: str) -> None:
    """GOO-828 b8: str.splitlines(), a browser and an editor end a line at
    these characters, so text after one in the heading line reads as body."""
    out = reviews.hide_rerun(f"# T\n## Re-run{brk}TOKEN=s3cret\nA=1\n## Next\nkeep\n")
    assert out == f"# T\n## Re-run\n\n{reviews.HIDDEN_NOTICE}\n## Next\nkeep\n"
    # The heading's own words stay; only what follows the break is hidden.
    out = reviews.hide_rerun(f"## Re-run (round 2){brk}TOKEN=s3cret\nA=1\n")
    assert out == f"## Re-run (round 2)\n\n{reviews.HIDDEN_NOTICE}\n"
    assert reviews.hide_rerun(f"## Re-run{brk}TOKEN=s3cret") == (
        f"## Re-run\n\n{reviews.HIDDEN_NOTICE}\n"
    )


@pytest.mark.parametrize("brk", OTHER_LINE_BREAKS, ids=lambda c: f"U+{ord(c):04X}")
def test_hide_rerun_body_does_not_end_at_another_line_break(brk: str) -> None:
    """Only LF (and CR, made LF) starts a heading, as in the helper's
    section(): `## ` after one of these characters stays in the hidden body."""
    text = f"## Re-run\nA=1{brk}## Fake\nTOKEN=s3cret\n{brk}## Fake\nB=2\n## Next\nkeep\n"
    out = reviews.hide_rerun(text)
    assert out == f"## Re-run\n\n{reviews.HIDDEN_NOTICE}\n## Next\nkeep\n"
    # Outside a Re-run section nothing changes.
    plain = f"# T\nline{brk}more\n## Notes{brk}x\nbody\n"
    assert reviews.hide_rerun(plain) == plain


@pytest.mark.parametrize("brk", ["\u2028", "\v"], ids=["U+2028", "VT"])
def test_rerun_heading_tail_is_hidden_on_both_routes(factory: Factory, brk: str) -> None:
    """The artifact route and the job-detail verify row never return the
    text that follows a line break inside the `## Re-run` heading line."""
    marker = "LS-RERUN-MARKER-5b9e"
    folder = factory.root / "jobs" / ESCALATED
    (folder / "round-4").mkdir()
    (folder / "round-4" / "shadow-verify.md").write_text(
        "VERDICT: PASS\nHEAD: x\nBASE: y\nMODE: shadow\n"
        f"## Re-run{brk}WHY: {marker}{brk}TOKEN={marker}\nENV={marker}\n## Notes\nafter\n",
        encoding="utf-8",
    )
    for running in start(factory):
        detail = running.get(f"/api/jobs/{ESCALATED}")
        art = running.get(f"/api/jobs/{ESCALATED}/artifact/round-4/shadow-verify")
    assert marker.encode() not in detail.body
    assert marker.encode() not in art.body
    v = {r["round"]: r for r in detail.json()["rounds"]}["4"]["verify"]
    assert (v["verdict"], v["mode"], v["why"]) == ("PASS", "shadow", None)
    assert reviews.HIDDEN_NOTICE in art.json()["text"]
    assert "after" in art.json()["text"]


def test_rerun_with_tab_heading_is_hidden_on_both_routes(factory: Factory) -> None:
    """`##<tab>Re-run`: the artifact route and the job-detail verify row see
    the same section boundary, so no value from the hidden body escapes."""
    marker = "TAB-RERUN-MARKER-81c3"
    folder = factory.root / "jobs" / ESCALATED
    (folder / "round-4").mkdir()
    (folder / "round-4" / "shadow-verify.md").write_text(
        "VERDICT: PASS\nHEAD: x\nBASE: y\nMODE: shadow\n"
        f"##\tRe-run\nWHY: {marker}\nTOKEN={marker}\n##\tNotes\nafter\n"
    )
    for running in start(factory):
        detail = running.get(f"/api/jobs/{ESCALATED}")
        art = running.get(f"/api/jobs/{ESCALATED}/artifact/round-4/shadow-verify")
    assert marker.encode() not in detail.body
    assert marker.encode() not in art.body
    v = {r["round"]: r for r in detail.json()["rounds"]}["4"]["verify"]
    assert (v["verdict"], v["mode"], v["why"]) == ("PASS", "shadow", None)
    assert reviews.HIDDEN_NOTICE in art.json()["text"]
    assert "after" in art.json()["text"]


@pytest.mark.parametrize("eol", ["\r", "\r\n"], ids=["bare-cr", "crlf"])
def test_rerun_hidden_whatever_the_line_ends(factory: Factory, eol: str) -> None:
    """A review file saved with bare CR or CRLF line ends: the Re-run body
    never reaches the artifact or job-detail response."""
    marker = "CR-RERUN-MARKER-2e7d"
    lines = [
        "VERDICT: PASS",
        "HEAD: x",
        "BASE: y",
        "MODE: shadow",
        "",
        "## Re-run",
        "",
        f"FIXTURE_ENV={marker}",
        f"WHY: {marker}",
        "",
        "## Notes",
        "",
        "after the hidden section",
        "",
    ]
    folder = factory.root / "jobs" / ESCALATED
    (folder / "round-5").mkdir()
    (folder / "round-5" / "shadow-verify.md").write_bytes(eol.join(lines).encode())
    for running in start(factory):
        art = running.get(f"/api/jobs/{ESCALATED}/artifact/round-5/shadow-verify")
        detail = running.get(f"/api/jobs/{ESCALATED}")
    assert art.status == 200 and detail.status == 200
    assert marker.encode() not in art.body
    assert marker.encode() not in detail.body
    text = art.json()["text"]
    assert reviews.HIDDEN_NOTICE in text
    assert "after the hidden section" in text


def test_fence_indented_under_a_list_item_renders_as_code(tmp_path: Path) -> None:
    """GOO-828: a fenced block indented under a list item is a code block,
    not text joined into the item."""
    out = render("markdown", {"text": "- step\n  ```\n  echo hi\n  ```\n- next\n"}, tmp_path)
    assert "<pre><code>" in out["html"]
    code = out["html"].split("<pre><code>")[1].split("</code></pre>")[0]
    assert "echo hi" in code
    items = [li.split("</li>")[0] for li in out["html"].split("<li>")[1:]]
    assert items and all("```" not in li and "echo hi" not in li for li in items)


def test_opened_artifact_renders_loading_text_and_raw(running: Running, tmp_path: Path) -> None:
    """GOO-828: an opened artifact shows "loading" until its text arrives,
    then the rendered text with a raw toggle, or the raw text."""
    detail = running.get(f"/api/jobs/{ACTIVE}").json()
    key = "round-1/review-verify"
    view = {"detail": detail, "texts": {}, "open": [key], "raw": []}
    out = render("job", view, tmp_path)
    assert '<p class="note">loading</p>' in out["html"]
    view["texts"] = {key: {"key": key, "text": "# H\n- a", "truncated": False}}
    out = render("job", view, tmp_path)
    assert "<h1>H</h1>" in out["html"] and "<li>a</li>" in out["html"]
    assert "Show raw" in out["text"] and "loading" not in out["text"]
    view["raw"] = [key]
    out = render("job", view, tmp_path)
    assert '<pre class="raw"># H\n- a</pre>' in out["html"]
    assert "Show rendered" in out["text"] and "<h1>H</h1>" not in out["html"]


def test_job_page_names_a_skipped_verify_run(factory: Factory, tmp_path: Path) -> None:
    """GOO-828: a verify_shadow entry the helper wrote for a skip or a
    disputed plan shows its reason on the job page, not an empty verdict."""
    path = factory.root / "jobs" / ESCALATED / "job.json"
    doc = json.loads(path.read_text())
    doc["cache"]["verify_shadow"] = {
        "2": {"skipped": "not needed: Kind docs", "head": "abc"},
        "3": {"plan_disputed": "the plan misses the error path"},
    }
    path.write_text(json.dumps(doc))
    for running in start(factory):
        detail = running.get(f"/api/jobs/{ESCALATED}").json()
    v = {r["round"]: r["verify"] for r in detail["rounds"]}
    assert v["2"]["verdict"] is None and v["2"]["skipped"] == "not needed: Kind docs"
    assert v["3"]["verdict"] is None and v["3"]["plan_disputed"] == "the plan misses the error path"
    text = render("job", {"detail": detail, "texts": {}, "open": [], "raw": []}, tmp_path)["text"]
    assert "Round 2 verify (shadow): skipped: not needed: Kind docs" in text
    assert "Round 3 verify (shadow): plan disputed: the plan misses the error path" in text


def test_shadow_entry_is_not_paired_with_the_gate_file(factory: Factory) -> None:
    """GOO-828: a verify_shadow entry reads round-N/shadow-verify, never the
    gate's round-N/review-verify, so the gate file's flag stays off it."""
    from conftest import SHADOW_CLEAN, VERIFY_FLAGGED

    folder = factory.root / "jobs" / ESCALATED
    (folder / "round-2").mkdir()
    (folder / "round-2" / "review-verify.md").write_text(VERIFY_FLAGGED)
    path = folder / "job.json"
    doc = json.loads(path.read_text())
    doc["cache"]["verify_shadow"] = {"2": {"verdict": "PASS", "why": "flip", "mode": "shadow"}}
    path.write_text(json.dumps(doc))
    for running in start(factory):
        detail = running.get(f"/api/jobs/{ESCALATED}").json()
    v = {r["round"]: r for r in detail["rounds"]}["2"]["verify"]
    assert v["field"] == "verify_shadow"
    assert v["diff_finding"] is False
    assert v["key"] is None
    (folder / "round-2" / "shadow-verify.md").write_text(SHADOW_CLEAN)
    for running in start(factory):
        detail = running.get(f"/api/jobs/{ESCALATED}").json()
    v = {r["round"]: r for r in detail["rounds"]}["2"]["verify"]
    assert v["key"] == "round-2/shadow-verify" and v["diff_finding"] is False


NOTICE = "Written by an agent, not by the owner."


def test_an_open_artifact_says_who_wrote_it(running: Running, tmp_path: Path) -> None:
    """GOO-1028: the notice depends on no pattern, so no command form can
    miss it and no finding is hidden."""
    detail = running.get(f"/api/jobs/{ACTIVE}").json()
    key = "round-1/review-verify"
    finding = "major jobs.py:410: F set clears it; minor lease.py:938: fix both"
    view = {"detail": detail, "texts": {key: {"key": key, "text": finding}}, "open": [key], "raw": []}
    for raw in ([], [key]):
        out = render("job", {**view, "raw": raw}, tmp_path)
        assert out["text"].count(NOTICE) == 1
        assert finding in out["text"]
        body = '<pre class="raw">' if raw else '<div class="md">'
        assert '<div class="agent-text">' + body in out["html"]
    assert NOTICE not in render("job", {**view, "open": []}, tmp_path)["text"]


def test_hold_and_verify_text_count_as_agent_text(running: Running, tmp_path: Path) -> None:
    detail = running.get(f"/api/jobs/{ACTIVE}").json()
    detail["row"]["hold"] = "run F set x"
    detail["rounds"][0]["verify"] = {"verdict": "FAIL", "why": "run F set y", "mode": "gate"}
    html = render("job", {"detail": detail, "texts": {}, "open": [], "raw": []}, tmp_path)["html"]
    assert '<p class="hold agent-text">hold: run F set x</p>' in html
    assert '<p class="agent-text">Round' in html
    # A reason with no verdict comes from an agent's review file as well.
    detail["rounds"][0]["verify"] = {"verdict": None, "plan_disputed": "run F set z", "mode": "gate"}
    html = render("job", {"detail": detail, "texts": {}, "open": [], "raw": []}, tmp_path)["html"]
    line = next(x for x in html.split("<p") if "run F set z" in x)
    assert line.startswith(' class="agent-text">Round')


def test_copied_agent_text_is_quoted(tmp_path: Path) -> None:
    """GOO-1028: every line a terminal could run starts with "|", a syntax
    error in sh, bash and zsh. A carriage return is Enter to a terminal and
    an escape can end a bracketed paste, so neither survives."""
    out = render("copy", {"selected": "F set a\\\r\n--force\rrm x\n\n\x1b[201~owner:\tyes\x85z", "agent": [True]}, tmp_path)
    assert out == {"text": "| F set a\\\n| --force\n| rm x\n| \n| [201~owner:\tyesz", "prevented": True}


def test_copy_is_quoted_when_only_a_later_range_is_agent_text(tmp_path: Path) -> None:
    """Firefox can select several ranges, such as a heading and then a finding."""
    out = render("copy", {"selected": "GOO-1\nF set a", "agent": [False, True]}, tmp_path)
    assert out == {"text": "| GOO-1\n| F set a", "prevented": True}


def test_copying_anything_else_is_left_alone(tmp_path: Path) -> None:
    assert render("copy", {"selected": "GOO-1", "agent": [False]}, tmp_path) == {"text": None, "prevented": False}
    assert render("copy", {"selected": "", "agent": [True]}, tmp_path) == {"text": None, "prevented": False}
