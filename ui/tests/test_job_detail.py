"""Acceptance criterion 11: job detail, artifacts, rendering and secrets."""

from __future__ import annotations

import json
import time
from pathlib import Path

import pytest
from conftest import (
    ACTIVE,
    ALL_ROUTES,
    ARTIFACT_KEYS,
    DOCS_VALUE,
    ESCALATED,
    LEASE_SESSION,
    PR_OPEN,
    RERUN_MARKER,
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


# GOO-828: owner text an artifact may hold, one form per line, and what the
# line keeps once it is hidden.
OWNER_LINES = [
    ("Run `F set 2026-01-01-x hold=null` from your terminal.", "Run `(hidden: owner text)` from your terminal."),
    ("Then F reopen 2026-01-01-x --to build --note answers.md", "Then (hidden: owner text)"),
    ("`F release <id>`, then wait.", "`(hidden: owner text)`, then wait."),
    ("`~/.claude/factory/bin/factory reopen GOO-12 --to approve`", "`(hidden: owner text)`"),
    ("Or: factory reopen <id> --to build --note <file>.", "Or: (hidden: owner text)"),
    ("Or F adopt GOO-12 here, or F authorize-rework x", "Or (hidden: owner text)"),
    ("`python3 -I scripts/factory-sync --force skills/x`", "`python3 -I (hidden: owner text)`"),
    ("Type `owner: GOO-12 yes, ship it` in chat.", "Type `(hidden: owner text)` in chat."),
    ("Owner : 2026-01-01-x-job approve", "(hidden: owner text)"),
    ("Type `owner: <job id> <answers>` as a message.", "Type `(hidden: owner text)` as a message."),
    ("Pick one [owner-answer 2026-01-01-x q=0123456789ab] now", "Pick one (hidden: owner text) now"),
    ("The marker: [owner-answer <job> q=<hash>].", "The marker: (hidden: owner text)."),
    ("owner answer recorded for GOO-12; post it now: run `x chat-pending`", "(hidden: owner text)"),
    ("Answer [here](claude://code/new?q=owner%3A%20GOO-12%20yes) today.", "Answer (hidden: owner text) today."),
    ("Or vscode://anthropic.claude-code/open?prompt=x then.", "Or (hidden: owner text) then."),
    ("Web: https://claude.ai/new?q=owner%3A+GOO-1+yes ok", "Web: (hidden: owner text) ok"),
]

# Normal artifact text that names the same words in other forms: untouched.
OWNER_LOOKALIKES = """\
The owner reviewed it; the owner-answer flow is unchanged.
Owner: the decision stands. owner: see above.
`F show 2026-01-01-x` and `F --read-only list --json` are reads.
Set F to 3; the factory release notes; factory reopen logic moved.
`git push --force` stays denied; factory-sync checks files.
F settings, F reopened, bin/factory setup, Fset 1.
See https://claude.ai/code/session_01ABCdefGHIjklMNO and https://claude.com/claude-code.
A [link](https://github.com/goodwiins/swe-factory/pull/1) and claude: notes.
"""


@pytest.mark.parametrize("line,want", OWNER_LINES)
def test_hide_owner_hides_each_form(line: str, want: str) -> None:
    assert reviews.hide_owner(line) == want
    assert reviews.hide(f"# T\n\n{line}\n") == f"# T\n\n{want}\n"


def test_hide_owner_leaves_normal_text_untouched() -> None:
    assert reviews.hide_owner(OWNER_LOOKALIKES) == OWNER_LOOKALIKES
    assert reviews.hide(OWNER_LOOKALIKES) == OWNER_LOOKALIKES


def test_hide_owner_takes_linear_time() -> None:
    """A long line of half-written forms is scanned once, not once per form:
    at 200 KB a pattern that rescans the line takes seconds."""
    n = 200_000
    lines = [
        "[" * n, "[x](" * (n // 4), "[owner-answer " * (n // 14), "owner: <" * (n // 8),
        "factory-sync " * (n // 13), "https://claude.ai/" * (n // 18), "a://" * (n // 4),
        "x/bin/factory" * (n // 13), "owner: 2026-01-01-" + "a-" * (n // 2),
    ]
    start = time.monotonic()
    for line in lines:
        reviews.hide(line)
    assert time.monotonic() - start < 3


def test_owner_text_never_reaches_the_page(factory: Factory, tmp_path: Path) -> None:
    """The server hides owner text in every artifact and in a verify file's
    header; the page renders the placeholder, and normal text is kept."""
    folder = factory.root / "jobs" / PR_OPEN
    owner = "\n\n".join(line for line, _ in OWNER_LINES)
    (folder / "decision.md").write_text(f"ESCALATE\nKIND: POLICY\n\n## For the human\n\n{owner}\n\n{OWNER_LOOKALIKES}")
    shadow = (folder / "round-1" / "shadow-verify.md").read_text()
    (folder / "round-1" / "shadow-verify.md").write_text(shadow.replace("WHY: flip", "WHY: run F release 2026-01-02-y"))
    with_cache = json.loads((folder / "job.json").read_text())
    with_cache["cache"]["verify_shadow"]["1"]["why"] = None
    (folder / "job.json").write_text(json.dumps(with_cache))
    for running in start(factory):
        art = running.get(f"/api/jobs/{PR_OPEN}/artifact/decision")
        detail = running.get(f"/api/jobs/{PR_OPEN}")
        verify = running.get(f"/api/jobs/{PR_OPEN}/artifact/round-1/shadow-verify")
    for body in (art.body, detail.body, verify.body):
        for needle in (
            b"hold=null", b"--note answers.md", b"F release", b"reopen GOO-12", b"reopen <id>", b"F adopt",
            b"--force skills", b"GOO-12 yes", b"Owner : 2026", b"<job id> <answers>", b"[owner-answer",
            b"recorded for", b"claude://", b"anthropic.claude-code", b"claude.ai/new",
        ):
            assert needle not in body, needle
    text = art.json()["text"]
    assert text.count(reviews.OWNER_NOTICE) == len(OWNER_LINES)
    assert OWNER_LOOKALIKES in text
    assert detail.json()["rounds"][0]["verify"]["why"] == "run " + reviews.OWNER_NOTICE
    html = render("markdown", {"text": text}, tmp_path)["html"]
    assert reviews.OWNER_NOTICE in html
    assert "claude://" not in html and "owner: GOO" not in html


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
    for value in ("local-unlisted-5e1a", "shared-unlisted-9c4b", "lease-unlisted-3f7d", "row-unlisted-8a2c", "g" * 36):
        assert value.encode() not in res.body, value
    summary = res.json()["summary"]
    assert set(summary["local"]) <= set(jobs.SUMMARY_LOCAL)
    assert set(summary["cache"]) <= set(jobs.SUMMARY_CACHE)
    assert summary["local"] == {"id": ACTIVE, "worktree": "/srv/example/worktree", "port": 4100}
    assert summary["cache"]["phase"] == "review" and summary["cache"]["verify_runs"]["1"]["verdict"] == "CHANGES"
    assert summary["cache"]["lease"] == {k: doc["cache"]["lease"][k] for k in ("host", "since", "beat", "expires")}
    assert summary["cache"]["sessions"] == [{"host": "mac-a", "since": 1, "session": "ffffffff"}]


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
